"""Ownership after hand-off: a periodic sweep that chases approvals, nudges silent requesters,
surfaces blocked tickets and their dependencies, and asks requesters to validate delivered work.

Deterministic on purpose: when and whom to chase is policy, not something to improvise. Every
action is audited and posted to the case thread so the requester sees progress.
"""
from datetime import datetime, timedelta, timezone

from opspilot import audit
from opspilot.db import now_iso, parse_iso
from opspilot.integrations.notify import notify_role, notify_user

WAITING_PHASES = ("intake", "investigating", "explained", "prd_drafting", "awaiting_validation", "reopened")


class FollowUps:
    def __init__(self, rt):
        self.rt = rt

    def _hours(self, now, iso):
        return (now - parse_iso(iso)).total_seconds() / 3600 if iso else 1e9

    def _post(self, case_id, text):
        self.rt.store.insert("messages", {"case_id": case_id, "role": "agent", "author_id": "opspilot",
                                          "content": text, "meta": {"kind": "followup"}, "created_at": now_iso()})

    def run(self, now=None):
        now = now or datetime.now(timezone.utc)
        s = self.rt.settings
        store = self.rt.store
        actions = []

        for a in store.query("SELECT * FROM approvals WHERE status = 'pending'"):
            age = self._hours(now, a["last_reminded_at"] or a["requested_at"])
            if age >= s.approval_sla_hours:
                notify_role(store, a["case_id"], a["required_role"], f"Reminder: {a['id']} awaiting your decision",
                            a["summary"])
                store.update("approvals", a["id"], {"last_reminded_at": now.isoformat()})
                self._post(a["case_id"], f"Follow-up: {a['id']} ({a['kind']}) has been pending "
                                         f"{self._hours(now, a['requested_at']):.0f}h; reminded the {a['required_role']} team.")
                audit.record(store, a["case_id"], "followup", "approval_reminder", approval=a["id"])
                actions.append(("approval_reminder", a["id"]))

        tickets_by_case = {}
        for t in store.query("SELECT * FROM tickets"):
            tickets_by_case.setdefault(t["case_id"], []).append(t)
        for case_id, tickets in tickets_by_case.items():
            by_id = {t["id"]: t for t in tickets}
            for t in tickets:
                if t["status"] == "done":
                    continue
                pending_deps = [d for d in (t["depends_on"] or []) if by_id.get(d, {}).get("status") != "done"]
                since_ping = self._hours(now, t["last_pinged_at"] or t["updated_at"])
                if t["status"] == "blocked" and since_ping >= s.approval_sla_hours:
                    case = store.get("cases", case_id)
                    msg = f"{t['id']} is blocked: {t['blocked_reason'] or 'no reason given'}"
                    notify_user(store, case_id, case["requester_id"], f"Blocker on {case_id}", msg)
                    notify_role(store, case_id, "pm", f"Blocker on {case_id}", msg)
                    self._post(case_id, f"Follow-up: {msg}. I've informed the PM and will keep checking.")
                    store.update("tickets", t["id"], {"last_pinged_at": now.isoformat()})
                    audit.record(store, case_id, "followup", "blocker_escalated", ticket=t["id"])
                    actions.append(("blocker", t["id"]))
                elif pending_deps and since_ping >= s.ticket_stale_hours:
                    self._post(case_id, f"Follow-up: {t['id']} is waiting on {', '.join(pending_deps)}.")
                    store.update("tickets", t["id"], {"last_pinged_at": now.isoformat()})
                    actions.append(("dependency", t["id"]))
                elif since_ping >= s.ticket_stale_hours:
                    notify_role(store, case_id, t["assignee_role"], f"Status check: {t['id']}",
                                f"No update on '{t['title']}' for {since_ping:.0f}h. Any blockers?")
                    store.update("tickets", t["id"], {"last_pinged_at": now.isoformat()})
                    audit.record(store, case_id, "followup", "ticket_status_check", ticket=t["id"])
                    actions.append(("ticket_ping", t["id"]))

        for case in store.query("SELECT * FROM cases"):
            st = case["state"]
            if st["phase"] in ("in_delivery", "escalated"):
                tickets = tickets_by_case.get(case["id"], [])
                if tickets and all(t["status"] == "done" for t in tickets):
                    self.rt.orchestrator.emit(case["id"], "tickets_done", {"tickets": [t["id"] for t in tickets]},
                                              "followup")
                    actions.append(("validation_requested", case["id"]))
                    continue
            if st.get("waiting_on") != "requester" or st["phase"] not in WAITING_PHASES:
                continue
            last = store.one("SELECT created_at FROM messages WHERE case_id = ? AND role = 'agent' "
                             "AND json_extract(meta, '$.kind') != 'followup' ORDER BY id DESC LIMIT 1", (case["id"],))
            last_nudge = st["flags"].get("last_nudge_at")
            sla = s.validation_sla_hours if st["phase"] == "awaiting_validation" else s.reply_sla_hours
            if not last or self._hours(now, last_nudge or last["created_at"]) < sla:
                continue
            nudges = st["flags"].get("nudges", 0)
            if nudges < 2:
                pending = st["asked"][-1]["question"] if st["asked"] and st["pending_slots"] else None
                text = ("Gentle reminder: I'm waiting on you to move this forward." +
                        (f" Open question: {pending}" if pending else "") +
                        (" Is the delivered change solving the original problem?" if st["phase"] == "awaiting_validation" else ""))
                notify_user(store, case["id"], case["requester_id"], f"Waiting on you: {case['id']}", text)
                self._post(case["id"], text)
                st["flags"]["nudges"] = nudges + 1
                actions.append(("nudge", case["id"]))
            else:
                notify_role(store, case["id"], "pm", f"{case['id']} stalled",
                            f"No response from requester after {nudges} reminders (phase {st['phase']}).")
                self._post(case["id"], "Follow-up: no response after two reminders; flagged to the PM as stalled.")
                st["flags"]["nudges"] = nudges + 1
                st["flags"]["stalled"] = True
                actions.append(("stalled", case["id"]))
            st["flags"]["last_nudge_at"] = now.isoformat()
            store.update("cases", case["id"], {"state": st})
            audit.record(store, case["id"], "followup", "requester_nudged", count=st["flags"]["nudges"])
        return actions

    def simulate(self, hours):
        """Run the sweep as if `hours` had passed (demo / evaluation helper)."""
        return self.run(datetime.now(timezone.utc) + timedelta(hours=hours))
