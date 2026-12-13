"""The agent's tools and the gateway that enforces policy around them.

Scopes
  state         internal working memory (facts, classification, hypotheses)
  conversation  messages to the requester (ask_user / reply)
  read          read-only integrations (knowledge, logs, SQL, API, config, code, tests on prod copy)
  sandbox       writes inside an isolated workspace copy (patches, tests there)
  propose       artefacts that need a human decision (PR, ticket, PRD, approval request, escalation)

There is deliberately no scope that writes to production: merges happen only through the
human approval endpoint. The autonomy setting can further remove the sandbox scope.
"""
import json
import re
import time
from collections import Counter
from dataclasses import dataclass, field

from opspilot import audit, prd as prdlib
from opspilot.agent.state import PHASES, TYPES, current_attempts
from opspilot.auth import APPROVAL_PERMISSION
from opspilot.db import now_iso
from opspilot.integrations.notify import notify_role, notify_user
from opspilot.integrations.sandbox import IntegrationError
from opspilot.nlp import kv_pairs, similarity, truncate

AUTONOMY_SCOPES = {
    "investigate_only": {"state", "conversation", "read", "propose"},
    "propose_fix": {"state", "conversation", "read", "sandbox", "propose"},
}
ROLES_FOR_ROUTING = ["engineer", "pm", "compliance", "admin"]
INVESTIGATIVE = {"read_logs", "query_db", "call_api", "read_config", "run_tests", "search_code", "read_file"}


class ToolError(Exception):
    pass


@dataclass
class Tool:
    name: str
    scope: str
    description: str
    params: dict
    handler: object = None
    terminal: bool = False
    required: list = field(default_factory=list)

    def schema(self):
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": {"type": "object", "properties": self.params, "required": self.required}}}


def _s(desc, **extra):
    return {"type": "string", "description": desc, **extra}


class ToolGateway:
    def __init__(self, rt):
        self.rt = rt
        self.tools = {t.name: t for t in self._define()}

    # ------------------------------------------------------------------ registry
    def _define(self):
        T = Tool
        return [
            T("record_facts", "state", "Store facts learned from the conversation or investigation so they are "
              "never asked again. Keys are short slot names (e.g. component, date, metric, expected_value, "
              "actual_value, affected_users, baseline_metric, target_outcome, constraints). Values may be "
              "{value, confidence: high|low}.", {"facts": {"type": "object"}}, self.record_facts, required=["facts"]),
            T("classify", "state", "Set or revise the request classification with an explanation. Call again "
              "whenever new evidence changes your view.",
              {"type": _s("one of " + ", ".join(TYPES), enum=TYPES), "confidence": {"type": "number"},
               "rationale": _s("why, citing evidence")}, self.classify, required=["type", "confidence", "rationale"]),
            T("ask_user", "conversation", "Ask the requester a focused question (max two topics). Ends the turn. "
              "Rejected if the slots are already known or were already asked.",
              {"question": _s("the message to send"), "slots": {"type": "array", "items": {"type": "string"}},
               "reason": _s("why this is needed")}, self.ask_user, terminal=True, required=["question", "slots"]),
            T("reply", "conversation", "Send an update or explanation to the requester and end the turn. "
              "Optionally move the case to a new phase.",
              {"message": _s("message"), "phase": _s("optional new phase", enum=PHASES)},
              self.reply, terminal=True, required=["message"]),
            T("find_similar_cases", "read", "Find earlier cases that look like this one (duplicates/recurrences).",
              {"query": _s("description")}, self.find_similar_cases, required=["query"]),
            T("link_duplicate", "propose", "Link this request to an OPEN case describing the same problem and "
              "subscribe the requester to it. Ends the turn.",
              {"case_id": _s("original case id"), "rationale": _s("why it is the same")},
              self.link_duplicate, terminal=True, required=["case_id", "rationale"]),
            T("search_knowledge", "read", "Search business rules, product docs, resolved bugs, PRDs, runbooks "
              "and past human corrections.",
              {"query": _s("search text"), "kinds": {"type": "array", "items": {"type": "string"}}},
              self.search_knowledge, required=["query"]),
            T("lookup_component", "read", "Return the service-catalog entry (code paths, tests, config, API, "
              "diagnostic SQL, owner) for a component name.", {"name": _s("component")},
              self.lookup_component, required=["name"]),
            T("read_logs", "read", "Search the application log with a regex.",
              {"pattern": _s("regex"), "level": _s("INFO|WARN|ERROR"), "limit": {"type": "integer"}},
              self.read_logs, required=["pattern"]),
            T("query_db", "read", "Run a read-only SELECT against the service database. Named params like :date.",
              {"sql": _s("SELECT ..."), "params": {"type": "object"}}, self.query_db, required=["sql"]),
            T("call_api", "read", "Call a read-only service API endpoint to reproduce behaviour.",
              {"endpoint": _s("e.g. dashboard.summary"), "params": {"type": "object"}}, self.call_api,
              required=["endpoint"]),
            T("read_config", "read", "Read a configuration file of the service.", {"path": _s("config/x.json")},
              self.read_config, required=["path"]),
            T("search_code", "read", "Regex search over the service source.", {"pattern": _s("regex")},
              self.search_code, required=["pattern"]),
            T("read_file", "read", "Read a source file of the deployed service.", {"path": _s("relative path")},
              self.read_file, required=["path"]),
            T("run_tests", "read", "Run the service test suite on the deployed copy (to reproduce) or, with "
              "attempt=N, inside fix workspace N.", {"pattern": _s("test module, optional"),
                                                     "attempt": {"type": "integer"}},
              self.run_tests),
            T("record_hypothesis", "state", "Record or update a root-cause hypothesis and its status.",
              {"statement": _s("hypothesis"), "status": _s("open|confirmed|rejected",
                                                          enum=["open", "confirmed", "rejected"]),
               "evidence": _s("supporting or refuting evidence")}, self.record_hypothesis,
              required=["statement", "status"]),
            T("propose_patch", "sandbox", "Create a fresh isolated workspace and apply one exact-match edit. "
              "Never touches production. Then call run_tests with the returned attempt number.",
              {"file": _s("relative path"), "old": _s("exact text to replace"), "new": _s("replacement"),
               "hypothesis": _s("the hypothesis this patch tests")}, self.propose_patch,
              required=["file", "old", "new", "hypothesis"]),
            T("open_pull_request", "propose", "Open a PR for human review from the latest attempt. Only "
              "allowed when that attempt's full test suite passed.",
              {"title": _s("PR title"), "summary": _s("root cause, evidence, change, tests")},
              self.open_pull_request, required=["title", "summary"]),
            T("escalate", "propose", "Hand over to a human team with the complete investigation dossier. "
              "Ends the turn.", {"reason": _s("why autonomous resolution stopped"),
                                 "summary": _s("what is known"),
                                 "assignee_role": _s("engineer|pm|compliance|admin", enum=ROLES_FOR_ROUTING)},
              self.escalate, terminal=True, required=["reason", "summary"]),
            T("create_ticket", "propose", "Create an actionable ticket for a team.",
              {"title": _s("title"), "description": _s("what/why/acceptance"),
               "kind": _s("task|config_change|ops|engineering"),
               "assignee_role": _s("role", enum=ROLES_FOR_ROUTING),
               "depends_on": {"type": "array", "items": {"type": "string"}}},
              self.create_ticket, required=["title", "description"]),
            T("draft_prd", "propose", "Create or revise the PRD for this case. Sections: " +
              ", ".join(prdlib.SECTIONS) + ". decisions = [{topic, value, rationale}]. Agreed decisions "
              "are never overwritten.", {"prd": {"type": "object"}}, self.draft_prd, required=["prd"]),
            T("record_requirements", "propose", "Record requirement statements from a stakeholder as PRD "
              "decisions. Contradictions with agreed decisions or another stakeholder's proposal open a "
              "conflict instead of overwriting.",
              {"items": {"type": "array", "items": {"type": "object", "properties": {
                  "topic": {"type": "string"}, "value": {"type": "string"},
                  "stakeholder": {"type": "string"}, "statement": {"type": "string"}}}}},
              self.record_requirements, required=["items"]),
            T("request_approval", "propose", "Ask a role to approve something (prd, conflict, "
              "compliance_exception). Ends the turn.",
              {"kind": _s("prd|conflict|compliance_exception", enum=["prd", "conflict", "compliance_exception"]),
               "summary": _s("what is being approved and why"), "target_id": _s("optional")},
              self.request_approval, terminal=True, required=["kind", "summary"]),
            T("notify", "propose", "Send a notification to a role or user.",
              {"role": _s("role"), "user_id": _s("user id"), "subject": _s("subject"), "body": _s("body")},
              self.notify, required=["subject", "body"]),
            T("add_knowledge", "propose", "Save a lesson (e.g. a resolved bug) to the knowledge base.",
              {"kind": _s("resolved_bug|runbook|product_doc"), "title": _s("title"), "body": _s("body"),
               "topic": _s("topic")}, self.add_knowledge, required=["kind", "title", "body"]),
            T("reopen_case", "state", "Reopen the case because the delivered resolution did not solve the problem. "
              "Archives the current investigation cycle and starts a fresh one.", {"reason": _s("why")},
              self.reopen_case, required=["reason"]),
        ]

    def specs(self, autonomy):
        allowed = AUTONOMY_SCOPES.get(autonomy, AUTONOMY_SCOPES["investigate_only"])
        return [t for t in self.tools.values() if t.scope in allowed]

    # ------------------------------------------------------------------ execution
    def execute(self, case, state, action, brain_name="?"):
        tool = self.tools.get(action.tool)
        started = time.perf_counter()
        error, data = None, None
        allowed = AUTONOMY_SCOPES.get(self.rt.settings.autonomy, AUTONOMY_SCOPES["investigate_only"])
        try:
            if tool is None:
                raise ToolError(f"unknown tool '{action.tool}'")
            if tool.scope not in allowed:
                raise ToolError(f"policy: '{tool.name}' ({tool.scope}) is not permitted at autonomy "
                                f"level '{self.rt.settings.autonomy}'")
            missing = [p for p in tool.required if p not in (action.args or {})]
            if missing:
                raise ToolError(f"missing arguments: {missing}")
            if self.rt.faults.active(f"tool_down:{tool.name}") or \
                    (self.rt.faults.active("tool_down:*") and tool.scope in ("read", "sandbox")):
                raise ToolError(f"injected fault: {tool.name} integration unavailable")
            data = tool.handler(case, state, dict(action.args or {}))
            if tool.name in INVESTIGATIVE and state["phase"] in ("intake", "reopened"):
                self._set_phase(case, state, "investigating")
        except (ToolError, IntegrationError, KeyError, ValueError, TypeError, OSError) as exc:
            error = f"{type(exc).__name__}: {exc}" if not isinstance(exc, (ToolError, IntegrationError)) else str(exc)
        latency = int((time.perf_counter() - started) * 1000)
        scope = tool.scope if tool else "unknown"
        self.rt.store.insert("tool_calls", {"case_id": case["id"], "tool": action.tool, "scope": scope,
                                            "brain": brain_name, "ok": int(error is None),
                                            "latency_ms": latency, "error": error, "created_at": now_iso()})
        audit.record(self.rt.store, case["id"], f"agent:{brain_name}", f"tool:{action.tool}",
                     thought=action.thought, args=truncate(json.dumps(action.args, default=str), 600),
                     ok=error is None, error=error, result=truncate(json.dumps(data, default=str), 600),
                     latency_ms=latency)
        return {"ok": error is None, "data": data, "error": error,
                "terminal": bool(tool and tool.terminal and error is None)}

    # ------------------------------------------------------------------ helpers
    def _say(self, case, text, meta=None):
        self.rt.store.insert("messages", {"case_id": case["id"], "role": "agent", "author_id": "opspilot",
                                          "content": text, "meta": meta or {}, "created_at": now_iso()})

    def _evidence(self, state, tool, args, summary, data):
        item = {"id": f"E{len(state['evidence']) + 1}", "tool": tool, "args": args, "summary": summary,
                "data": data, "cycle": state["cycle"], "at": now_iso()}
        state["evidence"].append(item)
        return item

    def _author(self, state):
        trig = (state.get("inflight") or {}).get("trigger") or {}
        return trig.get("author") or "unknown"

    # ------------------------------------------------------------------ state tools
    def record_facts(self, case, state, args):
        facts = args["facts"]
        if not isinstance(facts, dict):
            raise ToolError("facts must be an object")
        recorded, changed = [], []
        for key, raw in facts.items():
            if key.startswith("_"):
                state["flags"][key] = raw
                continue
            value, conf = (raw.get("value"), raw.get("confidence", "high")) if isinstance(raw, dict) and "value" in raw \
                else (raw, "high")
            if value in (None, "", [], {}):
                continue
            prev = state["facts"].get(key)
            if prev and prev["confidence"] == "high" and conf == "low":
                continue
            entry = {"value": value, "confidence": conf, "turn": state["turn"], "source": self._author(state)}
            if prev and prev["value"] != value:
                entry["previous"] = prev["value"]
                changed.append(key)
            state["facts"][key] = entry
            recorded.append(key)
        state["pending_slots"] = [s for s in state["pending_slots"] if s not in recorded]
        if changed:
            audit.record(self.rt.store, case["id"], "agent", "facts_changed", keys=changed)
        return {"recorded": recorded, "changed": changed, "still_pending": state["pending_slots"]}

    def classify(self, case, state, args):
        ctype = args["type"]
        if ctype not in TYPES:
            raise ToolError(f"type must be one of {TYPES}")
        conf = max(0.0, min(1.0, float(args["confidence"])))
        prev = state["classification"]
        entry = {"type": ctype, "confidence": round(conf, 2), "rationale": args["rationale"],
                 "at": now_iso(), "turn": state["turn"]}
        changed = prev is None or prev["type"] != ctype
        if not changed and abs(prev["confidence"] - entry["confidence"]) < 0.01 and prev["rationale"] == entry["rationale"]:
            return {"current": ctype, "changed": False, "note": "unchanged"}
        state["classification_history"].append(entry)
        state["classification"] = entry
        self.rt.store.update("cases", case["id"], {"classification": ctype, "confidence": entry["confidence"]})
        if prev and changed:
            audit.record(self.rt.store, case["id"], "agent", "reclassified", old=prev["type"], new=ctype,
                         rationale=args["rationale"])
        return {"previous": prev["type"] if prev else None, "current": ctype, "changed": changed}

    def record_hypothesis(self, case, state, args):
        for h in state["hypotheses"]:
            if h["statement"] == args["statement"] and h.get("cycle") == state["cycle"]:
                h["status"] = args["status"]
                if args.get("evidence"):
                    h["evidence"].append(args["evidence"])
                return h
        h = {"id": f"H{len(state['hypotheses']) + 1}", "statement": args["statement"], "status": args["status"],
             "evidence": [args["evidence"]] if args.get("evidence") else [], "cycle": state["cycle"]}
        state["hypotheses"].append(h)
        return h

    # ------------------------------------------------------------------ conversation
    def ask_user(self, case, state, args):
        slots = [s for s in (args.get("slots") or []) if s]
        question = args["question"].strip()
        if not slots:
            raise ToolError("name the slots this question fills")
        known = [s for s in slots if s in state["facts"] and state["facts"][s]["confidence"] == "high"]
        if known and len(known) == len(slots):
            raise ToolError("redundant: already known -> " +
                            "; ".join(f"{k}={state['facts'][k]['value']!r}" for k in known))
        asked_before = {s for q in state["asked"] for s in q["slots"]}
        repeat = [s for s in slots if s in asked_before and not s.startswith("clarify:")]
        if repeat and len(repeat) == len(slots):
            raise ToolError(f"redundant: already asked about {repeat}. Use the answer given, or ask a "
                            f"clarifying question using slots named 'clarify:<slot>'.")
        if any(q["question"].lower() == question.lower() for q in state["asked"]):
            raise ToolError("redundant: identical question already asked")
        if state["question_rounds"] >= self.rt.settings.max_question_rounds:
            raise ToolError("question budget exhausted: proceed with what is known and record the gaps as "
                            "open questions / assumptions")
        state["question_rounds"] += 1
        state["asked"].append({"round": state["question_rounds"], "question": question, "slots": slots,
                               "reason": args.get("reason", ""), "turn": state["turn"]})
        state["pending_slots"] = [s.replace("clarify:", "") for s in slots]
        state["waiting_on"] = "requester"
        self._say(case, question, {"kind": "question", "slots": slots})
        return {"asked": True, "round": state["question_rounds"]}

    def reply(self, case, state, args):
        phase = args.get("phase")
        if phase:
            if phase not in PHASES:
                raise ToolError(f"unknown phase {phase}")
            self._set_phase(case, state, phase)
        state["waiting_on"] = "requester" if state["phase"] in ("explained", "awaiting_validation") else None
        self._say(case, args["message"], {"kind": "reply"})
        if state["phase"] in ("closed", "explained", "awaiting_validation"):
            for watcher in state.get("watchers", []):
                notify_user(self.rt.store, case["id"], watcher, f"Update on {case['id']}", args["message"])
        return {"sent": True, "phase": state["phase"]}

    def _set_phase(self, case, state, phase):
        if state["phase"] != phase:
            audit.record(self.rt.store, case["id"], "agent", "phase_changed", old=state["phase"], new=phase)
            state["phase"] = phase

    # ------------------------------------------------------------------ duplicates & knowledge
    def find_similar_cases(self, case, state, args):
        component = (state["facts"].get("component") or {}).get("value")
        day = (state["facts"].get("date") or {}).get("value")
        out = []
        for other in self.rt.store.query("SELECT * FROM cases WHERE id != ?", (case["id"],)):
            ost = other["state"] or {}
            ofacts = ost.get("facts", {})
            text = " ".join([ost.get("opening", "")] + [str(v.get("value")) for v in ofacts.values()][:12])
            cos = similarity(args["query"], text)
            comp_match = bool(component) and (ofacts.get("component") or {}).get("value") == component
            date_match = bool(day) and (ofacts.get("date") or {}).get("value") == day
            score = 0.55 * cos + 0.3 * comp_match + 0.15 * date_match
            if score >= 0.25:
                out.append({"id": other["id"], "title": other["title"], "phase": ost.get("phase"),
                            "classification": other["classification"], "score": round(score, 2),
                            "same_component": comp_match, "same_date": date_match,
                            "open": ost.get("phase") not in ("closed", "duplicate")})
        out.sort(key=lambda r: -r["score"])
        state["dup_checked"] = True
        state["similar"] = out[:3]
        return {"similar": out[:3]}

    def link_duplicate(self, case, state, args):
        original = self.rt.store.get("cases", args["case_id"])
        if not original:
            raise ToolError("no such case")
        ost = original["state"]
        if ost["phase"] in ("closed", "duplicate"):
            raise ToolError(f"{original['id']} is {ost['phase']}; treat this as a recurrence (investigate and "
                            f"reference it) rather than a duplicate")
        state["linked"]["duplicate_of"] = original["id"]
        if case["requester_id"] not in ost.setdefault("watchers", []):
            ost["watchers"].append(case["requester_id"])
        self.rt.store.update("cases", original["id"], {"state": ost})
        self._set_phase(case, state, "duplicate")
        self._say(case, f"This is the same problem as {original['id']} (\"{original['title']}\"), which is "
                        f"currently '{ost['phase']}'. {args['rationale']} I've linked your report to it and "
                        f"you'll get the same updates. If your situation is different, reply and I'll reopen "
                        f"this separately.", {"kind": "duplicate", "of": original["id"]})
        audit.record(self.rt.store, original["id"], "agent", "duplicate_linked", duplicate=case["id"])
        return {"linked_to": original["id"]}

    def search_knowledge(self, case, state, args):
        hits = self.rt.kb.search(args["query"], kinds=args.get("kinds"), k=6)
        state["kb_queries"].append(args["query"])
        seen = {h["id"] for h in state["kb_hits"]}
        state["kb_hits"].extend(h for h in hits if h["id"] not in seen)
        state["kb_hits"] = sorted(state["kb_hits"], key=lambda h: -h["score"])[:12]
        return {"hits": hits}

    def lookup_component(self, case, state, args):
        entry = self.rt.kb.component(args["name"]) or self.rt.kb.find_component(args["name"])
        if not entry:
            raise ToolError(f"no catalog entry for '{args['name']}'. Known: "
                            f"{[c['component'] for c in self.rt.kb.catalog()]}")
        return entry

    # ------------------------------------------------------------------ read-only investigation
    def read_logs(self, case, state, args):
        res = self.rt.sandbox.read_logs(args["pattern"], args.get("level"), int(args.get("limit") or 40))
        levels = Counter(l.split()[1] for l in res["lines"] if len(l.split()) > 1)
        reasons = Counter()
        for line in res["lines"]:
            kv = kv_pairs(line)
            for k in ("reason", "error", "status"):
                if k in kv:
                    reasons[f"{k}={kv[k]}"] += 1
        summary = (f"{res['total_matches']} lines match /{args['pattern']}/; levels {dict(levels)}; "
                   f"codes {dict(reasons.most_common(5))}")
        res["codes"] = dict(reasons.most_common(8))
        self._evidence(state, "read_logs", args, summary, {"codes": res["codes"], "sample": res["lines"][-8:],
                                                           "total": res["total_matches"]})
        return res

    def query_db(self, case, state, args):
        res = self.rt.sandbox.query(args["sql"], args.get("params"))
        self._evidence(state, "query_db", args, f"{len(res['rows'])} rows", res["rows"][:20])
        return res

    def call_api(self, case, state, args):
        res = self.rt.sandbox.call_api(args["endpoint"], args.get("params") or {})
        self._evidence(state, "call_api", args, f"{args['endpoint']} -> {truncate(json.dumps(res), 200)}", res)
        return res

    def read_config(self, case, state, args):
        res = self.rt.sandbox.read_config(args["path"])
        self._evidence(state, "read_config", args, f"{args['path']}: {truncate(json.dumps(res['content']), 200)}",
                       res["content"])
        return res

    def search_code(self, case, state, args):
        res = self.rt.sandbox.search_code(args["pattern"])
        self._evidence(state, "search_code", args, f"{res['total']} matches", res["matches"][:10])
        return res

    def read_file(self, case, state, args):
        res = self.rt.sandbox.read_file(args["path"])
        state["files"][args["path"]] = res["content"]
        return res

    def run_tests(self, case, state, args):
        attempt_no = args.get("attempt")
        attempt = None
        if attempt_no is not None:
            attempt = next((a for a in state["fix_attempts"] if a["n"] == int(attempt_no)), None)
            if not attempt:
                raise ToolError(f"no fix attempt {attempt_no}")
        res = self.rt.sandbox.run_tests(attempt["workspace"] if attempt else None, args.get("pattern"))
        if attempt:
            attempt["tests"] = res
            attempt["status"] = "tests_passed" if res["passed"] else "tests_failed"
            audit.record(self.rt.store, case["id"], "agent", "fix_attempt_tested", attempt=attempt["n"],
                         passed=res["passed"], failed=res["failed"])
        where = f"attempt {attempt_no}" if attempt else "production copy"
        self._evidence(state, "run_tests", args,
                       f"tests on {where}: {'PASS' if res['passed'] else 'FAIL'} ({res['ran']} ran, failed {res['failed']})",
                       {"passed": res["passed"], "failed": res["failed"], "details": res["failure_details"][:3]})
        return res

    # ------------------------------------------------------------------ fixing
    def propose_patch(self, case, state, args):
        attempts = current_attempts(state)
        if len(attempts) >= self.rt.settings.max_fix_attempts:
            raise ToolError(f"fix-attempt budget ({self.rt.settings.max_fix_attempts}) exhausted for this "
                            f"cycle: escalate with the investigation")
        for a in attempts:
            if a["file"] == args["file"] and a["new"] == args["new"]:
                raise ToolError(f"identical patch already tried as attempt {a['n']} ({a['status']})")
        n = len(state["fix_attempts"]) + 1
        ws = self.rt.sandbox.create_workspace(case["id"], n)
        diff = self.rt.sandbox.apply_edit(ws, args["file"], args["old"], args["new"])
        state["fix_attempts"].append({"n": n, "cycle": state["cycle"], "hypothesis": args["hypothesis"],
                                      "file": args["file"], "old": args["old"], "new": args["new"],
                                      "workspace": str(ws), "diff": diff, "tests": None,
                                      "status": "pending_tests", "at": now_iso()})
        self._set_phase(case, state, "fixing")
        return {"attempt": n, "diff": diff}

    def open_pull_request(self, case, state, args):
        attempts = current_attempts(state)
        if not attempts or attempts[-1]["status"] != "tests_passed":
            raise ToolError("policy: a pull request requires the latest fix attempt to pass the full test suite")
        if self.rt.store.one("SELECT id FROM pull_requests WHERE case_id = ? AND status = 'open'", (case["id"],)):
            raise ToolError("a pull request for this case is already open")
        att = attempts[-1]
        pr_id = self.rt.store.next_id("PR")
        self.rt.store.insert("pull_requests", {
            "id": pr_id, "case_id": case["id"], "title": args["title"], "summary": args["summary"],
            "workspace": att["workspace"], "files": [att["file"]], "diff": att["diff"],
            "test_report": att["tests"], "status": "open", "created_at": now_iso()})
        approval_id = self._new_approval(case, state, "pr", pr_id, f"Review {pr_id}: {args['title']}")
        state["linked"]["pr_ids"].append(pr_id)
        self._set_phase(case, state, "pr_review")
        return {"pr_id": pr_id, "approval_id": approval_id, "reviewers": "engineer"}

    def _new_approval(self, case, state, kind, target_id, summary):
        role = {"pr": "engineer", "prd": "pm", "conflict": "pm", "compliance_exception": "compliance"}[kind]
        assert kind in APPROVAL_PERMISSION
        dup = self.rt.store.one("SELECT id FROM approvals WHERE case_id = ? AND kind = ? AND target_id = ? "
                                "AND status = 'pending'", (case["id"], kind, target_id))
        if dup:
            raise ToolError(f"approval {dup['id']} for this is already pending")
        approval_id = self.rt.store.next_id("APR")
        self.rt.store.insert("approvals", {"id": approval_id, "case_id": case["id"], "kind": kind,
                                           "target_id": target_id, "required_role": role, "summary": summary,
                                           "status": "pending", "requested_by": "opspilot",
                                           "requested_at": now_iso()})
        state["linked"]["approvals"].append(approval_id)
        notify_role(self.rt.store, case["id"], role, f"Approval needed: {kind} on {case['id']}", summary)
        audit.record(self.rt.store, case["id"], "agent", "approval_requested", approval=approval_id, kind=kind,
                     role=role, target=target_id)
        return approval_id

    # ------------------------------------------------------------------ hand-offs
    def escalate(self, case, state, args):
        role = args.get("assignee_role") or "engineer"
        dossier = compose_dossier(case, state, args["reason"], args["summary"])
        ticket_id = self._ticket(case, state, f"[Escalation] {case['title']}", dossier, "escalation", role)
        self._set_phase(case, state, "escalated")
        self._say(case, f"I couldn't close this out on my own: {args['reason']} I've handed it to the {role} "
                        f"team as {ticket_id} with everything I found, so nobody has to start from scratch. "
                        f"I'll keep tracking it and update you here.", {"kind": "escalation", "ticket": ticket_id})
        return {"ticket_id": ticket_id, "assignee_role": role}

    def create_ticket(self, case, state, args):
        tid = self._ticket(case, state, args["title"], args["description"], args.get("kind") or "task",
                           args.get("assignee_role") or "engineer", args.get("depends_on") or [])
        return {"ticket_id": tid}

    def _ticket(self, case, state, title, description, kind, role, depends_on=()):
        tid = self.rt.store.next_id("T")
        self.rt.store.insert("tickets", {"id": tid, "case_id": case["id"], "kind": kind, "title": title,
                                         "description": description, "status": "todo", "assignee_role": role,
                                         "depends_on": list(depends_on), "created_at": now_iso(),
                                         "updated_at": now_iso()})
        state["linked"]["tickets"].append(tid)
        notify_role(self.rt.store, case["id"], role, f"New ticket {tid}: {title}", description[:500])
        return tid

    # ------------------------------------------------------------------ product management
    def draft_prd(self, case, state, args):
        incoming = args["prd"]
        if not isinstance(incoming, dict):
            raise ToolError("prd must be an object")
        existing = prdlib.current(self.rt.store, case["id"])
        author = case["requester_id"]
        if existing:
            content, warnings = prdlib.merge_draft(existing["content"], incoming, author)
            status = existing["status"] if existing["status"] != "approved" else "approved"
            prd_id = existing["prd_id"]
            note = "revised draft"
        else:
            prd_id = self.rt.store.next_id("PRD")
            content = {k: incoming.get(k) for k in prdlib.SECTIONS if k in incoming}
            content["decisions"] = prdlib.normalise_decisions(incoming.get("decisions"), author)
            content["prd_id"] = prd_id
            warnings, status, note = [], "draft", "initial draft"
        version = prdlib.save_version(self.rt.store, case["id"], prd_id, content, status, note, "agent")
        state["linked"]["prd_id"] = prd_id
        if state["phase"] not in ("awaiting_approval", "in_delivery"):
            self._set_phase(case, state, "prd_drafting")
        return {"prd_id": prd_id, "version": version, "warnings": warnings}

    def record_requirements(self, case, state, args):
        items = args["items"]
        if not isinstance(items, list) or not all(isinstance(i, dict) and i.get("topic") for i in items):
            raise ToolError("items must be a list of {topic, value}")
        author = self._author(state)
        if author not in state["stakeholders"]:
            state["stakeholders"].append(author)
        existing = prdlib.current(self.rt.store, case["id"])
        if not existing:
            reqs = state["facts"].setdefault("requirements", {"value": [], "confidence": "high", "turn": state["turn"]})
            for i in items:
                reqs["value"].append({**i, "stakeholder": i.get("stakeholder") or author})
            return {"stored_as_fact": len(items)}
        content, result = prdlib.apply_requirements(self.rt.store, case["id"], existing["content"], items, author)
        if result["added"] or result["updated"] or result["conflicts"]:
            if result["conflicts"]:
                status = "has_conflicts"
            elif existing["status"] == "approved":
                status = "amended"   # additions to an approved PRD need re-approval
            else:
                status = existing["status"]
            note = f"stakeholder input from {author}: " + json.dumps({k: v for k, v in result.items() if v})
            prdlib.save_version(self.rt.store, case["id"], existing["prd_id"], content, status, note, "agent")
        return result

    def request_approval(self, case, state, args):
        kind = args["kind"]
        target = args.get("target_id")
        if kind == "prd":
            current = prdlib.current(self.rt.store, case["id"])
            if not current:
                raise ToolError("draft a PRD first")
            if self.rt.store.one("SELECT id FROM conflicts WHERE case_id = ? AND status = 'open'", (case["id"],)):
                raise ToolError("open conflicts must be resolved before PRD approval")
            target = current["prd_id"]
        elif kind == "conflict":
            open_ids = [c["id"] for c in self.rt.store.query(
                "SELECT id FROM conflicts WHERE case_id = ? AND status = 'open'", (case["id"],))]
            if not open_ids:
                raise ToolError("no open conflicts")
            target = ",".join(open_ids)
        elif kind == "compliance_exception":
            target = target or case["id"]
        approval_id = self._new_approval(case, state, kind, target, args["summary"])
        self._set_phase(case, state, "awaiting_approval")
        role = {"prd": "product (PM)", "conflict": "product (PM)", "compliance_exception": "compliance"}[kind]
        self._say(case, f"I've asked the {role} team for a decision ({approval_id}) and will chase it if it "
                        f"stalls:\n{args['summary']}", {"kind": "approval_request", "approval": approval_id})
        return {"approval_id": approval_id}

    def notify(self, case, state, args):
        if args.get("role"):
            return {"sent_to": notify_role(self.rt.store, case["id"], args["role"], args["subject"], args["body"])}
        if args.get("user_id"):
            notify_user(self.rt.store, case["id"], args["user_id"], args["subject"], args["body"])
            return {"sent_to": [args["user_id"]]}
        raise ToolError("give role or user_id")

    def reopen_case(self, case, state, args):
        cycle = state["cycle"]
        state["previous_cycles"].append({
            "cycle": cycle, "reason": args["reason"], "phase_before": state["phase"], "at": now_iso(),
            "hypotheses": [h["statement"] + f" [{h['status']}]" for h in state["hypotheses"] if h.get("cycle") == cycle],
            "attempts": [a["n"] for a in state["fix_attempts"] if a["cycle"] == cycle]})
        state["cycle"] = cycle + 1
        state["pending_slots"] = []
        self._set_phase(case, state, "reopened")
        audit.record(self.rt.store, case["id"], "agent", "case_reopened", cycle=state["cycle"], reason=args["reason"])
        return {"cycle": state["cycle"]}

    def add_knowledge(self, case, state, args):
        item = self.rt.kb.add(args["kind"], args["title"], args["body"], topic=args.get("topic"),
                              source=f"case {case['id']}", actor="agent", case_id=case["id"])
        return {"id": item["id"]}


def compose_dossier(case, state, reason, summary):
    lines = [f"## Escalation for {case['id']}: {case['title']}", "", f"**Why escalated:** {reason}", "",
             f"**Summary:** {summary}", "", f"**Original report:** {state['opening']}", "", "### Facts gathered"]
    lines += [f"- {k}: {v['value']} ({v['confidence']})" for k, v in state["facts"].items()] or ["- none"]
    lines += ["", "### Classification history"]
    lines += [f"- {c['type']} ({c['confidence']}): {c['rationale']}" for c in state["classification_history"]]
    lines += ["", "### Evidence"]
    lines += [f"- {e['id']} [{e['tool']}] {e['summary']}" for e in state["evidence"]] or ["- none"]
    lines += ["", "### Hypotheses"]
    lines += [f"- {h['id']} [{h['status']}] {h['statement']} — {'; '.join(h['evidence'])}" for h in state["hypotheses"]] or ["- none"]
    lines += ["", "### Fix attempts"]
    for a in state["fix_attempts"]:
        tests = a.get("tests") or {}
        lines += [f"- attempt {a['n']} ({a['status']}): {a['hypothesis']}",
                  f"  failed tests: {tests.get('failed')}", "```diff", a["diff"].strip(), "```"]
    if not state["fix_attempts"]:
        lines.append("- none")
    lines += ["", "### Knowledge consulted"]
    lines += [f"- {h['id']} {h['title']}" for h in state["kb_hits"][:6]] or ["- none"]
    return "\n".join(lines)
