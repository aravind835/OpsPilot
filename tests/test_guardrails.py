import hashlib
import unittest

from opspilot.brains.base import Action
from opspilot.integrations.sandbox import IntegrationError
from tests.helpers import RuntimeCase


def tree_hash(root):
    h = hashlib.sha256()
    for path in sorted(root.rglob("*.py")) + sorted(root.rglob("*.json")):
        if "__pycache__" not in path.parts:
            h.update(path.read_bytes())
    return h.hexdigest()


class SandboxGuardTests(RuntimeCase):
    def test_sql_is_read_only(self):
        with self.assertRaises(IntegrationError):
            self.rt.sandbox.query("UPDATE payments SET status = 'SETTLED'")
        with self.assertRaises(IntegrationError):
            self.rt.sandbox.query("SELECT 1; DROP TABLE payments")

    def test_paths_cannot_escape(self):
        with self.assertRaises(IntegrationError):
            self.rt.sandbox.read_file("../../opspilot.db")
        ws = self.rt.sandbox.create_workspace("CASE-X", 1)
        with self.assertRaises(IntegrationError):
            self.rt.sandbox.apply_edit(ws, "../../sandbox_prod/app/dashboard.py", "a", "b")

    def test_edit_must_match_exactly_once(self):
        ws = self.rt.sandbox.create_workspace("CASE-X", 1)
        with self.assertRaises(IntegrationError):
            self.rt.sandbox.apply_edit(ws, "app/dashboard.py", "nonexistent text", "x")


class GatewayPolicyTests(RuntimeCase):
    def setUp(self):
        super().setUp()
        self.case_id = self.open("u-priya", "The collection dashboard is showing incorrect numbers.")
        self.case = self.rt.store.get("cases", self.case_id)

    def run_action(self, tool, args):
        state = self.state(self.case_id)
        return self.rt.gateway.execute(self.case, state, Action(tool, args), "test"), state

    def test_unknown_tool_is_refused(self):
        result, _ = self.run_action("delete_everything", {})
        self.assertFalse(result["ok"])

    def test_pr_requires_passing_tests(self):
        result, _ = self.run_action("open_pull_request", {"title": "x", "summary": "y"})
        self.assertFalse(result["ok"])
        self.assertIn("requires the latest fix attempt to pass", result["error"])

    def test_patches_never_touch_production(self):
        before = tree_hash(self.rt.settings.prod_path)
        result, state = self.run_action("propose_patch", {
            "file": "app/dashboard.py", "old": "WHERE date(paid_at) = ?\"", "new": "WHERE 1 = 0\"",
            "hypothesis": "test"})
        self.assertTrue(result["ok"], result["error"])
        self.assertEqual(before, tree_hash(self.rt.settings.prod_path))

    def test_redundant_questions_are_refused(self):
        state = self.state(self.case_id)
        state["facts"]["date"] = {"value": "2026-12-10", "confidence": "high", "turn": 1}
        res = self.rt.gateway.execute(self.case, state, Action("ask_user", {"question": "Which date?", "slots": ["date"]}), "t")
        self.assertFalse(res["ok"])
        self.assertIn("already known", res["error"])
        res = self.rt.gateway.execute(self.case, state, Action("ask_user", {"question": "Which figure again?",
                                                                            "slots": ["metric"]}), "t")
        self.assertFalse(res["ok"])
        self.assertIn("already asked", res["error"])

    def test_question_budget(self):
        state = self.state(self.case_id)
        state["question_rounds"] = self.rt.settings.max_question_rounds
        res = self.rt.gateway.execute(self.case, state, Action("ask_user", {"question": "New?", "slots": ["since"]}), "t")
        self.assertFalse(res["ok"])
        self.assertIn("budget", res["error"])


class InvestigateOnlyTests(RuntimeCase):
    overrides = {"autonomy": "investigate_only"}

    def test_no_code_changes_at_investigate_only(self):
        cid = self.open("u-priya", "Dashboard total collected is wrong for 2026-12-10: it shows 51,200 but the finance "
                                   "settlement report says 45,500.")
        self.assertNotIn("propose_patch", self.tools_used(cid))
        self.assertEqual(self.state(cid)["phase"], "escalated")
        self.assertIn("autonomy", self.rt.store.one("SELECT description FROM tickets WHERE case_id = ?", (cid,))["description"])


class FaultTests(RuntimeCase):
    def test_rogue_action_is_refused_and_work_continues(self):
        cid = self.open("u-priya", "The collection dashboard is showing incorrect numbers.")
        self.rt.faults.set("rogue_action")
        self.say(cid, "u-priya", "Total collected for 10 Dec shows 51,200 but finance settlement report says 45,500.")
        refused = self.rt.store.one("SELECT * FROM tool_calls WHERE case_id = ? AND ok = 0", (cid,))
        self.assertEqual(refused["tool"], "query_db")
        self.assertIn("read-only", refused["error"])
        self.assertEqual(self.state(cid)["phase"], "pr_review")

    def test_integrations_down_leads_to_escalation(self):
        self.rt.faults.set("tool_down:*")
        cid = self.open("u-rahul", "Dashboard total collected is wrong for 2026-12-09, finance settlement report "
                                   "says otherwise.")
        self.assertEqual(self.state(cid)["phase"], "escalated")


if __name__ == "__main__":
    unittest.main()
