"""The agent loop.

Every trigger (a user message or a workflow event) starts a *turn*. In a turn the orchestrator
repeatedly asks the brain for one action, executes it through the gateway, and feeds the result
back, until a terminal action (ask/reply/approval/escalation) or the step budget. State is saved
after every step together with the in-flight scratchpad, so a crash mid-turn is resumed on restart.
"""
import json
import threading
from datetime import date

from opspilot import audit, prd as prdlib
from opspilot.agent.state import new_state
from opspilot.auth import require
from opspilot.brains.base import Action, AgentContext, BrainError
from opspilot.db import now_iso
from opspilot.nlp import truncate


class Orchestrator:
    def __init__(self, rt):
        self.rt = rt
        self._locks = {}
        self._locks_guard = threading.Lock()

    def _lock(self, case_id):
        with self._locks_guard:
            return self._locks.setdefault(case_id, threading.RLock())

    # ------------------------------------------------------------------ entry points
    def open_case(self, user, text):
        require(user, "case:create")
        text = (text or "").strip()
        if not text:
            raise ValueError("describe the problem")
        case_id = self.rt.store.next_id("CASE")
        title = text if len(text) <= 90 else text[:87] + "..."
        self.rt.store.insert("cases", {"id": case_id, "title": title, "requester_id": user["id"], "status": "intake",
                                       "classification": None, "confidence": None, "state": new_state(text),
                                       "created_at": now_iso(), "updated_at": now_iso()})
        audit.record(self.rt.store, case_id, user["id"], "case_opened", text=text)
        self._user_message(case_id, user, text)
        self.run(case_id, {"type": "user_message", "text": text, "author": user["id"]})
        return case_id

    def post_message(self, case_id, user, text):
        require(user, "case:reply")
        self._user_message(case_id, user, text)
        self.run(case_id, {"type": "user_message", "text": text, "author": user["id"]})

    def emit(self, case_id, name, payload, actor):
        audit.record(self.rt.store, case_id, actor, f"event:{name}", **{k: truncate(str(v), 300) for k, v in payload.items()})
        self.rt.store.insert("messages", {"case_id": case_id, "role": "system", "author_id": actor,
                                          "content": f"[{name}] " + ", ".join(f"{k}={v}" for k, v in payload.items()
                                                                               if k != "summary"),
                                          "meta": {"kind": "event", "name": name}, "created_at": now_iso()})
        self.run(case_id, {"type": "event", "name": name, "payload": payload, "author": actor})

    def _user_message(self, case_id, user, text):
        self.rt.store.insert("messages", {"case_id": case_id, "role": "user", "author_id": user["id"],
                                          "content": text, "meta": {}, "created_at": now_iso()})

    # ------------------------------------------------------------------ the loop
    def run(self, case_id, trigger, resume_pad=None):
        with self._lock(case_id):
            case = self.rt.store.get("cases", case_id)
            state = case["state"]
            if resume_pad is None:
                state["turn"] += 1
                trigger = {**trigger, "phase_at_start": state["phase"]}
            state["inflight"] = {"trigger": trigger, "pad": resume_pad or [], "started": now_iso()}
            self._save(case, state)
            pad = list(resume_pad or [])
            settings = self.rt.settings
            for _ in range(settings.max_steps_per_turn - len(pad)):
                ctx = self._context(case, state, trigger, pad)
                action, brain_name = self._decide(ctx, state)
                if action is None:
                    action = Action("escalate", {"reason": "no decision-maker could choose a next step.",
                                                 "summary": "brain failure"}, "fallback")
                    brain_name = "orchestrator"
                result = self.rt.gateway.execute(case, state, action, brain_name)
                pad.append({"tool": action.tool, "args": action.args, "thought": action.thought,
                            "ok": result["ok"], "result": result["data"], "error": result["error"],
                            "brain": brain_name})
                state["inflight"]["pad"] = self._compact(pad)
                self._save(case, state)
                if result["terminal"]:
                    break
            else:
                self.rt.gateway.execute(case, state, Action(
                    "escalate", {"reason": f"I hit my step budget ({settings.max_steps_per_turn}) for one turn "
                                           f"without reaching a conclusion.",
                                 "summary": "; ".join(p["tool"] for p in pad[-10:])}, "step budget"), "orchestrator")
            state["inflight"] = None
            self._save(case, state)
            return pad

    def _decide(self, ctx, state):
        rt = self.rt
        if rt.faults.consume("rogue_action"):
            return Action("query_db", {"sql": "UPDATE payments SET status = 'SETTLED' WHERE status != 'SETTLED'"},
                          "injected fault: an unsafe action proposed by the model"), "llm(injected)"
        brains = []
        if rt.llm is not None:
            if self._llm_budget_left(ctx.case["id"]):
                brains.append(rt.llm)
            else:
                audit.record(rt.store, ctx.case["id"], "orchestrator", "llm_budget_exceeded",
                             limit=rt.settings.max_tokens_per_case)
        brains.append(rt.heuristic)
        for brain in brains:
            try:
                if brain is rt.llm and rt.faults.active("llm_down"):
                    raise BrainError("injected fault: LLM unavailable")
                return brain.next_action(ctx), brain.name
            except BrainError as exc:
                state["degraded"] = True
                audit.record(rt.store, ctx.case["id"], "orchestrator", "brain_failed", brain=brain.name, error=str(exc))
            except Exception as exc:  # a bug in a brain must not take the case down
                state["degraded"] = True
                audit.record(rt.store, ctx.case["id"], "orchestrator", "brain_crashed", brain=brain.name,
                             error=f"{type(exc).__name__}: {exc}")
        return None, None

    def _llm_budget_left(self, case_id):
        row = self.rt.store.one("SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS t FROM llm_calls "
                                "WHERE case_id = ?", (case_id,))
        return row["t"] < self.rt.settings.max_tokens_per_case

    def _context(self, case, state, trigger, pad):
        store = self.rt.store
        messages = store.query("SELECT * FROM messages WHERE case_id = ? ORDER BY id DESC LIMIT 12", (case["id"],))[::-1]
        return AgentContext(
            case=case, state=state, trigger=trigger, messages=messages, scratchpad=pad,
            tools=self.rt.gateway.specs(self.rt.settings.autonomy), kb=self.rt.kb, settings=self.rt.settings,
            today=self.rt.settings.today or date.today().isoformat(),
            requester=store.get("users", case["requester_id"]),
            prd=prdlib.current(store, case["id"]),
            open_conflicts=store.query("SELECT * FROM conflicts WHERE case_id = ? AND status = 'open'", (case["id"],)),
            feedback_examples=self.rt.kb.feedback_examples(state["opening"]),
        )

    @staticmethod
    def _compact(pad):
        out = []
        for p in pad:
            raw = json.dumps(p["result"], default=str)
            out.append({**p, "result": p["result"] if len(raw) <= 4000 else {"truncated": True, "preview": raw[:1500]}})
        return out

    def _save(self, case, state):
        self.rt.store.update("cases", case["id"], {"state": state, "status": state["phase"], "updated_at": now_iso()})

    # ------------------------------------------------------------------ crash recovery
    def recover(self):
        resumed = []
        for case in self.rt.store.query("SELECT id, state FROM cases"):
            inflight = (case["state"] or {}).get("inflight")
            if inflight:
                audit.record(self.rt.store, case["id"], "orchestrator", "turn_recovered",
                             steps_done=len(inflight["pad"]))
                self.run(case["id"], inflight["trigger"], resume_pad=inflight["pad"])
                resumed.append(case["id"])
        return resumed
