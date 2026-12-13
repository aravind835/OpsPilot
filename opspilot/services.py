"""Human-in-the-loop actions. Every function checks the caller's role, records an audit entry and,
where the workflow continues, hands control back to the agent through an event."""
from opspilot import audit, prd as prdlib
from opspilot.agent.state import TYPES
from opspilot.auth import APPROVAL_PERMISSION, Forbidden, require
from opspilot.db import now_iso
from opspilot.integrations.notify import notify_role, notify_user


class ServiceError(Exception):
    pass


class Services:
    def __init__(self, rt):
        self.rt = rt

    @property
    def store(self):
        return self.rt.store

    def _system_message(self, case_id, author, text):
        self.store.insert("messages", {"case_id": case_id, "role": "system", "author_id": author, "content": text,
                                       "meta": {"kind": "human_action"}, "created_at": now_iso()})

    # ------------------------------------------------------------------ approvals
    def decide_approval(self, user, approval_id, decision, comment=""):
        approval = self.store.get("approvals", approval_id)
        if not approval:
            raise ServiceError("no such approval")
        if approval["status"] != "pending":
            raise ServiceError(f"approval already {approval['status']}")
        if decision not in ("approve", "reject"):
            raise ServiceError("decision must be approve or reject")
        if approval["kind"] == "conflict":
            raise ServiceError("conflicts are decided with resolve_conflict (keep / accept / custom)")
        require(user, APPROVAL_PERMISSION[approval["kind"]])
        case = self.store.get("cases", approval["case_id"])
        if case["requester_id"] == user["id"]:
            raise Forbidden("separation of duties: requesters cannot approve their own requests")
        status = "approved" if decision == "approve" else "rejected"
        self.store.update("approvals", approval_id, {"status": status, "decided_by": user["id"],
                                                     "decided_at": now_iso(), "comment": comment})
        audit.record(self.store, case["id"], user["id"], "approval_decided", approval=approval_id,
                     kind=approval["kind"], decision=status, comment=comment)
        self._system_message(case["id"], user["id"], f"{user['name']} {status} {approval_id} ({approval['kind']}). {comment}")
        handler = getattr(self, f"_after_{approval['kind']}")
        return handler(user, case, approval, status == "approved", comment)

    def _after_pr(self, user, case, approval, approved, comment):
        pr = self.store.get("pull_requests", approval["target_id"])
        state = self.store.get("cases", case["id"])["state"]
        attempt = next((a for a in state["fix_attempts"] if a["workspace"] == pr["workspace"]), None)
        if not approved:
            self.store.update("pull_requests", pr["id"], {"status": "rejected", "reviewed_by": user["id"],
                                                          "reviewed_at": now_iso(), "review_comment": comment})
            if attempt:
                attempt["status"] = "rejected_in_review"
                attempt["review_comment"] = comment
                self.store.update("cases", case["id"], {"state": state})
            self.rt.orchestrator.emit(case["id"], "pr_rejected", {"pr_id": pr["id"], "reviewer": user["name"],
                                                                  "comment": comment}, user["id"])
            return {"pr": pr["id"], "status": "rejected"}
        backup = {f: (self.rt.sandbox.prod / f).read_text(encoding="utf-8") for f in pr["files"]}
        self.rt.sandbox.merge(pr["workspace"], pr["files"])
        post = self.rt.sandbox.run_tests()
        if not post["passed"]:
            for f, text in backup.items():
                (self.rt.sandbox.prod / f).write_text(text, encoding="utf-8")
            self.store.update("pull_requests", pr["id"], {"status": "reverted", "reviewed_by": user["id"],
                                                          "reviewed_at": now_iso(),
                                                          "review_comment": f"post-merge tests failed: {post['failed']}"})
            audit.record(self.store, case["id"], "platform", "merge_reverted", pr=pr["id"], failed=post["failed"])
            if attempt:
                attempt["status"] = "rejected_in_review"
                attempt["review_comment"] = f"post-merge tests failed {post['failed']}; automatically reverted"
                self.store.update("cases", case["id"], {"state": state})
            self.rt.orchestrator.emit(case["id"], "pr_rejected", {"pr_id": pr["id"], "reviewer": "post-merge checks",
                                                                  "comment": f"reverted: {post['failed']}"}, "platform")
            return {"pr": pr["id"], "status": "reverted"}
        self.store.update("pull_requests", pr["id"], {"status": "merged", "reviewed_by": user["id"],
                                                      "reviewed_at": now_iso(), "review_comment": comment})
        audit.record(self.store, case["id"], user["id"], "pr_merged", pr=pr["id"], files=pr["files"],
                     post_merge_tests=post["ran"])
        self.rt.orchestrator.emit(case["id"], "pr_merged", {"pr_id": pr["id"], "reviewer": user["name"],
                                                            "post_merge_tests": f"{post['ran']} passed"}, user["id"])
        return {"pr": pr["id"], "status": "merged"}

    def _after_prd(self, user, case, approval, approved, comment):
        current = prdlib.current(self.store, case["id"])
        if approved:
            content = prdlib.agree_all(current["content"], user["id"])
            prdlib.save_version(self.store, case["id"], current["prd_id"], content, "approved",
                                f"approved by {user['name']}: {comment}", user["id"])
            self.rt.orchestrator.emit(case["id"], "prd_approved", {"prd_id": current["prd_id"], "approver": user["name"]},
                                      user["id"])
        else:
            prdlib.save_version(self.store, case["id"], current["prd_id"], current["content"], "changes_requested",
                                f"changes requested by {user['name']}: {comment}", user["id"])
            self.rt.orchestrator.emit(case["id"], "prd_rejected", {"prd_id": current["prd_id"], "approver": user["name"],
                                                                   "comment": comment}, user["id"])
        return {"prd": current["prd_id"], "approved": approved}

    def _after_compliance_exception(self, user, case, approval, approved, comment):
        self.rt.orchestrator.emit(case["id"], "compliance_decided", {
            "decision": "approved" if approved else "rejected", "approver": user["name"], "comment": comment}, user["id"])
        return {"approved": approved}

    # ------------------------------------------------------------------ conflicts
    def resolve_conflict(self, user, conflict_id, choice, rationale, value=None):
        require(user, "conflict:resolve")
        conflict = self.store.get("conflicts", conflict_id)
        if not conflict or conflict["status"] != "open":
            raise ServiceError("no open conflict with that id")
        if choice not in ("keep", "accept", "custom") or (choice == "custom" and not value):
            raise ServiceError("choice must be keep, accept, or custom with a value")
        if not rationale:
            raise ServiceError("a rationale is required; it is kept in the decision history")
        case_id = conflict["case_id"]
        current = prdlib.current(self.store, case_id)
        content, final = prdlib.resolve(current["content"], conflict, choice, user["id"], rationale, value)
        self.store.update("conflicts", conflict_id, {"status": "resolved", "resolved_by": user["id"],
                                                     "resolved_at": now_iso(),
                                                     "resolution": f"{choice}: {final} - {rationale}"})
        remaining = self.store.query("SELECT id FROM conflicts WHERE case_id = ? AND status = 'open'", (case_id,))
        was_approved = any(v["status"] == "approved" for v in prdlib.history(self.store, case_id))
        status = "has_conflicts" if remaining else ("approved" if was_approved else "draft")
        prdlib.save_version(self.store, case_id, current["prd_id"], content, status,
                            f"{conflict_id} resolved by {user['name']} ({choice}): {rationale}", user["id"])
        changed = final != conflict["existing"]["value"]
        if changed:
            for t in self.store.query("SELECT * FROM tickets WHERE case_id = ? AND status != 'done'", (case_id,)):
                self.store.update("tickets", t["id"], {
                    "description": t["description"] + f"\n\n[Requirement change {conflict_id}] {conflict['topic']}: "
                                                      f"'{conflict['existing']['value']}' -> '{final}'",
                    "updated_at": now_iso()})
        if not remaining:
            for a in self.store.query("SELECT id FROM approvals WHERE case_id = ? AND kind = 'conflict' AND "
                                      "status = 'pending'", (case_id,)):
                self.store.update("approvals", a["id"], {"status": "approved", "decided_by": user["id"],
                                                         "decided_at": now_iso(), "comment": "conflicts resolved"})
        audit.record(self.store, case_id, user["id"], "conflict_resolved", conflict=conflict_id, choice=choice,
                     final=final, rationale=rationale)
        summary = (f"{conflict['topic'].replace('_', ' ')}: '{final}' "
                   f"({'kept' if not changed else 'changed from ' + repr(conflict['existing']['value'])}) - {rationale}")
        self.rt.orchestrator.emit(case_id, "conflict_resolved", {"conflict": conflict_id, "resolver": user["name"],
                                                                 "summary": summary}, user["id"])
        return {"final": final, "remaining_conflicts": [r["id"] for r in remaining]}

    # ------------------------------------------------------------------ tickets
    def update_ticket(self, user, ticket_id, status, note="", blocked_reason=None):
        require(user, "ticket:update")
        if status not in ("todo", "in_progress", "blocked", "done"):
            raise ServiceError("bad status")
        ticket = self.store.get("tickets", ticket_id)
        if not ticket:
            raise ServiceError("no such ticket")
        self.store.update("tickets", ticket_id, {"status": status, "updated_at": now_iso(),
                                                 "blocked_reason": blocked_reason if status == "blocked" else None})
        audit.record(self.store, ticket["case_id"], user["id"], "ticket_updated", ticket=ticket_id,
                     status=status, note=note, blocked_reason=blocked_reason)
        self._system_message(ticket["case_id"], user["id"],
                             f"{ticket_id} -> {status}" + (f" (blocked: {blocked_reason})" if blocked_reason else "") +
                             (f". {note}" if note else ""))
        case = self.store.get("cases", ticket["case_id"])
        if status == "blocked":
            notify_user(self.store, case["id"], case["requester_id"], f"{ticket_id} is blocked",
                        f"{ticket['title']}: {blocked_reason}")
            notify_role(self.store, case["id"], "pm", f"{ticket_id} is blocked", f"{ticket['title']}: {blocked_reason}")
        tickets = self.store.query("SELECT * FROM tickets WHERE case_id = ?", (case["id"],))
        if status == "done" and all(t["status"] == "done" for t in tickets) and \
                case["state"]["phase"] in ("in_delivery", "escalated"):
            self.rt.orchestrator.emit(case["id"], "tickets_done", {"tickets": [t["id"] for t in tickets]}, "platform")
        return self.store.get("tickets", ticket_id)

    # ------------------------------------------------------------------ learning from corrections
    def override_classification(self, user, case_id, new_type, comment):
        require(user, "classification:override")
        if new_type not in TYPES:
            raise ServiceError(f"type must be one of {TYPES}")
        case = self.store.get("cases", case_id)
        state = case["state"]
        old = (state["classification"] or {}).get("type")
        self.store.insert("feedback", {"case_id": case_id, "kind": "classification", "old_value": old,
                                       "new_value": new_type, "comment": comment, "user_id": user["id"],
                                       "created_at": now_iso()})
        self.rt.kb.add("feedback", f"{case_id}: {old} -> {new_type} ({user['name']}: {comment})", state["opening"],
                       topic=f"feedback:{case_id}", tags=[new_type], source=f"human correction by {user['name']}",
                       actor=user["id"], case_id=case_id)
        entry = {"type": new_type, "confidence": 1.0, "rationale": f"Human override by {user['name']}: {comment}",
                 "at": now_iso(), "turn": state["turn"], "by": user["id"]}
        state["classification_history"].append(entry)
        state["classification"] = entry
        if state["phase"] not in ("closed",):
            state["phase"] = "intake"
        self.store.update("cases", case_id, {"state": state, "classification": new_type, "confidence": 1.0})
        audit.record(self.store, case_id, user["id"], "classification_overridden", old=old, new=new_type, comment=comment)
        self.rt.orchestrator.emit(case_id, "classification_overridden", {"old": old, "new": new_type,
                                                                         "by": user["name"]}, user["id"])
        return entry
