"""The five mandatory scenarios plus reopen, learning, duplicates, recovery and LLM fallback."""
import json
import unittest

import httpx

from opspilot.brains.base import BrainError
from opspilot.brains.llm import LLMBrain
from tests.helpers import RuntimeCase

DASH_ANSWER = "Total collected for 10 Dec shows 51,200 on the dashboard but the finance settlement report says 45,500."


class Scenario1AmbiguousBug(RuntimeCase):
    def test_investigates_fixes_and_validates(self):
        cid = self.open("u-priya", "The collection dashboard is showing incorrect numbers.")
        st = self.state(cid)
        self.assertEqual(st["classification"]["type"], "bug")
        self.assertEqual(st["question_rounds"], 1)
        self.assertEqual(set(st["asked"][0]["slots"]), {"metric", "date", "expected_value"})

        self.say(cid, "u-priya", DASH_ANSWER)
        st = self.state(cid)
        self.assertEqual(st["phase"], "pr_review")
        self.assertEqual(st["question_rounds"], 1, "no further questions once facts are known")
        tools = self.tools_used(cid)
        for needed in ("read_logs", "call_api", "query_db", "run_tests", "propose_patch", "open_pull_request"):
            self.assertIn(needed, tools)
        pr = self.rt.store.one("SELECT * FROM pull_requests WHERE case_id = ?", (cid,))
        self.assertIn("status = 'SETTLED'", pr["diff"])
        self.assertTrue(pr["test_report"]["passed"])

        self.rt.services.decide_approval(self.u("u-arjun"), self.pending(cid, "pr")["id"], "approve", "ok")
        self.assertEqual(self.state(cid)["phase"], "awaiting_validation")
        self.assertIn("45,500", self.last_agent_message(cid).replace("45500.0", "45,500"))
        self.say(cid, "u-priya", "Yes, it matches finance now. Thanks!")
        self.assertEqual(self.state(cid)["phase"], "closed")
        lesson = self.rt.kb.search("dashboard total collected settled reversed", kinds=["resolved_bug"])
        self.assertTrue(any(cid in h["title"] for h in lesson), "resolution is saved as knowledge")


class Scenario2AmbiguousRequirement(RuntimeCase):
    def test_turns_vague_ask_into_prd_without_inventing(self):
        cid = self.open("u-rahul", "We need AI to improve agent productivity.")
        st = self.state(cid)
        self.assertEqual(st["classification"]["type"], "feature")
        self.assertIn("Before we decide that AI is the answer", self.last_agent_message(cid))
        self.say(cid, "u-rahul", "Our 120 tele-collection agents make about 9 connected calls per hour. Supervisors "
                                 "say they spend a lot of time writing call notes after each call.")
        self.assertIn("unverified assumption", self.last_agent_message(cid), "hearsay is challenged")
        self.say(cid, "u-rahul", "Dialer analytics shows average wrap-up of 95 seconds per call. We want 12 connected "
                                 "calls per hour per agent by end of Q1, without changing compliance scripts.")
        prd = self.rt.store.one("SELECT * FROM prds WHERE case_id = ? ORDER BY version DESC", (cid,))
        c = prd["content"]
        self.assertEqual(c["success_metrics"][0]["baseline"], "9 connected calls per hour")
        self.assertIn("12 connected calls", c["success_metrics"][0]["target"])
        self.assertTrue(any(a["ai"] is False for a in c["alternatives_considered"]), "non-AI alternatives considered")
        self.assertTrue(c["acceptance_criteria"] and c["edge_cases"] and c["engineering_tickets"])
        self.assertIsNotNone(self.pending(cid, "prd"))
        self.rt.services.decide_approval(self.u("u-meera"), self.pending(cid, "prd")["id"], "approve", "go")
        self.assertEqual(self.state(cid)["phase"], "in_delivery")
        self.assertEqual(len(self.rt.store.query("SELECT * FROM tickets WHERE case_id = ?", (cid,))),
                         len(c["engineering_tickets"]))


class Scenario3Reclassification(RuntimeCase):
    def test_bug_framing_is_revised_to_compliance_config(self):
        cid = self.open("u-priya", "The system is not allowing agents to call customers after 7 PM. Please fix this.")
        st = self.state(cid)
        types = [c["type"] for c in st["classification_history"]]
        self.assertEqual(types[0], "bug")
        self.assertEqual(types[-1], "config_or_operational")
        self.assertEqual(st["phase"], "explained")
        self.assertNotIn("propose_patch", self.tools_used(cid))
        msg = self.last_agent_message(cid)
        self.assertIn("BR-001", msg)
        self.assertIn("superseded", msg)
        self.say(cid, "u-priya", "We need an exception to call until 8 PM for the festive drive, 15-31 Dec.")
        approval = self.pending(cid, "compliance_exception")
        self.assertIsNotNone(approval)
        self.rt.services.decide_approval(self.u("u-sara"), approval["id"], "approve", "Time-boxed to 31 Dec.")
        ticket = self.rt.store.one("SELECT * FROM tickets WHERE case_id = ?", (cid,))
        self.assertEqual(ticket["kind"], "config_change")
        self.assertEqual(ticket["assignee_role"], "admin")


class Scenario4Conflicts(RuntimeCase):
    def test_conflicting_stakeholders_do_not_overwrite_agreed(self):
        cid = self.open("u-priya", "We need an option to download reports.")
        self.assertEqual(self.state(cid)["classification"]["type"], "enhancement")
        self.say(cid, "u-priya", "Team leads copy the daily collection report into spreadsheets by hand every "
                                 "morning, about 2 hours a day. Give us a CSV download that every collections user can use.")
        self.say(cid, "u-priya", "We want the manual copying down to zero within a month.")
        self.rt.services.decide_approval(self.u("u-meera"), self.pending(cid, "prd")["id"], "approve", "ok")
        self.say(cid, "u-rahul", "The download should be Excel only, and only team leads should be allowed to "
                                 "download because the report has customer phone numbers.")
        conflicts = self.rt.store.query("SELECT * FROM conflicts WHERE case_id = ?", (cid,))
        self.assertEqual({c["topic"] for c in conflicts}, {"export_format", "access_scope"})
        prd = self.rt.store.one("SELECT * FROM prds WHERE case_id = ? ORDER BY version DESC", (cid,))
        decisions = {d["topic"]: d for d in prd["content"]["decisions"]}
        self.assertEqual(decisions["export_format"]["value"], "CSV")
        self.assertEqual(decisions["export_format"]["status"], "agreed")
        self.assertIsNotNone(self.pending(cid, "conflict"))
        for c in conflicts:
            self.rt.services.resolve_conflict(self.u("u-meera"), c["id"], "accept", "BR-003 and finance needs")
        prd = self.rt.store.one("SELECT * FROM prds WHERE case_id = ? ORDER BY version DESC", (cid,))
        decisions = {d["topic"]: d for d in prd["content"]["decisions"]}
        self.assertEqual(decisions["export_format"]["value"], "Excel")
        self.assertIn("CSV", [h["value"] for h in decisions["export_format"]["history"]])
        self.assertEqual(prd["status"], "approved")
        self.assertIsNone(self.pending(cid, "conflict"))


class Scenario5FailedResolution(RuntimeCase):
    def test_failed_attempt_is_revisited(self):
        cid = self.open("u-rahul", "Collection numbers on the dashboard are wrong for 2026-12-10: total collected "
                                   "shows 51,200 but finance settlement report says 45,500.")
        st = self.state(cid)
        statuses = [a["status"] for a in st["fix_attempts"]]
        self.assertEqual(statuses, ["tests_failed", "tests_passed"])
        rejected = [h for h in st["hypotheses"] if h["status"] == "rejected"]
        self.assertEqual(len(rejected), 1)
        self.assertTrue(any("business rule" in q for q in st["kb_queries"]), "assumptions revisited via rules")

    def test_escalates_with_dossier_when_budget_exhausted(self):
        self.rt.settings.max_fix_attempts = 1
        cid = self.open("u-rahul", "Collection numbers on the dashboard are wrong for 2026-12-10: total collected "
                                   "shows 51,200 but finance settlement report says 45,500.")
        self.assertEqual(self.state(cid)["phase"], "escalated")
        ticket = self.rt.store.one("SELECT * FROM tickets WHERE case_id = ? AND kind = 'escalation'", (cid,))
        for section in ("### Evidence", "### Hypotheses", "### Fix attempts", "failed tests", "next hypothesis"):
            self.assertIn(section.lower(), ticket["description"].lower())

    def test_reviewer_rejection_triggers_new_attempt(self):
        cid = self.open("u-rahul", "Collection numbers on the dashboard are wrong for 2026-12-10: total collected "
                                   "shows 51,200 but finance settlement report says 45,500.")
        self.rt.services.decide_approval(self.u("u-arjun"), self.pending(cid, "pr")["id"], "reject",
                                         "Should be fixed in a shared helper, not inline SQL.")
        st = self.state(cid)
        self.assertEqual(st["phase"], "escalated")   # no further credible hypotheses -> human takes over
        self.assertTrue(any("reviewer rejected" in " ".join(h["evidence"]) for h in st["hypotheses"]))


class ReopenAndDuplicates(RuntimeCase):
    def test_reopen_when_validation_fails(self):
        cid = self.open("u-priya", "The collection dashboard is showing incorrect numbers.")
        self.say(cid, "u-priya", DASH_ANSWER)
        self.rt.services.decide_approval(self.u("u-arjun"), self.pending(cid, "pr")["id"], "approve", "ok")
        self.say(cid, "u-priya", "No, it is still wrong for me.")
        st = self.state(cid)
        self.assertEqual(st["cycle"], 2)
        self.assertEqual(len(st["previous_cycles"]), 1)
        self.assertIn("matches the reference", self.last_agent_message(cid))

    def test_duplicate_of_open_case_is_linked(self):
        first = self.open("u-priya", "The collection dashboard is showing incorrect numbers.")
        self.say(first, "u-priya", DASH_ANSWER)
        dup = self.open("u-rahul", "Total collected on the collection dashboard for 10 Dec is wrong.")
        st = self.state(dup)
        self.assertEqual(st["phase"], "duplicate")
        self.assertEqual(st["linked"]["duplicate_of"], first)
        self.assertIn("u-rahul", self.state(first)["watchers"])


class LearningFromFeedback(RuntimeCase):
    def test_human_override_becomes_precedent(self):
        cid = self.open("u-priya", "Agents cannot see the promise-to-pay field on the dispositions screen.")
        self.rt.services.override_classification(self.u("u-arjun"), cid, "config_or_operational",
                                                 "field is hidden by role permissions, not a defect")
        st = self.state(cid)
        st["phase"] = "closed"   # resolved; the same symptom later is a recurrence, not a duplicate
        self.rt.store.update("cases", cid, {"state": st})
        again =self.open("u-rahul", "Agents cannot see the promise-to-pay field on the dispositions screen anymore.")
        first = self.state(again)["classification_history"][0]
        self.assertEqual(first["type"], "config_or_operational")
        self.assertIn("corrected", first["rationale"])


class RecoveryAndBrains(RuntimeCase):
    def test_inflight_turn_is_resumed_after_crash(self):
        cid = self.open("u-priya", "The collection dashboard is showing incorrect numbers.")
        self.rt.orchestrator._user_message(cid, self.u("u-priya"), DASH_ANSWER)
        case = self.rt.store.get("cases", cid)
        st = case["state"]
        st["turn"] += 1
        st["inflight"] = {"trigger": {"type": "user_message", "text": DASH_ANSWER, "author": "u-priya",
                                      "phase_at_start": st["phase"]}, "pad": []}
        self.rt.store.update("cases", cid, {"state": st})   # simulate a crash right after the message arrived
        resumed = self.rt.orchestrator.recover()
        self.assertEqual(resumed, [cid])
        self.assertEqual(self.state(cid)["phase"], "pr_review")
        self.assertIsNone(self.state(cid)["inflight"])

    def test_llm_failure_falls_back_to_heuristic(self):
        class Broken:
            name = "llm"

            def next_action(self, ctx):
                raise BrainError("timeout")

        self.rt.llm = Broken()
        cid = self.open("u-priya", "The collection dashboard is showing incorrect numbers.")
        self.assertEqual(self.state(cid)["question_rounds"], 1)
        self.assertTrue(self.state(cid)["degraded"])
        self.assertTrue(self.rt.store.one("SELECT * FROM audit WHERE action = 'brain_failed'"))

    def test_llm_brain_parses_tool_calls_and_tracks_usage(self):
        def handler(request):
            body = json.loads(request.content)
            assert body["tool_choice"] == "required" and body["tools"]
            return httpx.Response(200, json={
                "choices": [{"message": {"content": "Need the date first.", "tool_calls": [{
                    "id": "c1", "type": "function",
                    "function": {"name": "ask_user", "arguments": json.dumps(
                        {"question": "Which date?", "slots": ["date"]})}}]}}],
                "usage": {"prompt_tokens": 1200, "completion_tokens": 40}})

        self.rt.settings.llm_api_key = "test"
        self.rt.llm = LLMBrain(self.rt.settings, on_usage=self.rt._record_llm,
                               client=httpx.Client(transport=httpx.MockTransport(handler)))
        cid = self.open("u-priya", "The collection dashboard is showing incorrect numbers.")
        self.assertEqual(self.last_agent_message(cid), "Which date?")
        usage = self.rt.store.one("SELECT SUM(prompt_tokens) AS p, SUM(cost_usd) AS c FROM llm_calls")
        self.assertEqual(usage["p"], 1200)
        self.assertGreater(usage["c"], 0)


class FollowUpTests(RuntimeCase):
    def test_reminders_and_validation_request(self):
        cid = self.open("u-priya", "Customers are not receiving WhatsApp messages.")
        self.say(cid, "u-priya", "Since 8 Dec. For example account AC0012 got no reminder.")
        st = self.state(cid)
        self.assertEqual(st["classification"]["type"], "config_or_operational")
        ticket = self.rt.store.one("SELECT * FROM tickets WHERE case_id = ?", (cid,))
        actions = self.rt.followups.simulate(80)
        self.assertIn(("ticket_ping", ticket["id"]), actions)
        self.rt.services.update_ticket(self.u("u-admin"), ticket["id"], "done", "template re-approved")
        self.assertEqual(self.state(cid)["phase"], "awaiting_validation")
        actions = self.rt.followups.simulate(80)
        self.assertIn(("nudge", cid), actions)


if __name__ == "__main__":
    unittest.main()
