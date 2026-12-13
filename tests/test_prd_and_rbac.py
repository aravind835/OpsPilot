import unittest

from opspilot import prd as prdlib
from opspilot.auth import Forbidden
from opspilot.db import Store
from opspilot.services import ServiceError
from tests.helpers import RuntimeCase


class PrdDecisionTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        content = {"decisions": prdlib.normalise_decisions([{"topic": "export_format", "value": "CSV"}], "u-priya")}
        self.agreed = prdlib.agree_all(content, "u-meera")

    def test_redraft_cannot_change_agreed_decision(self):
        merged, warnings = prdlib.merge_draft(self.agreed, {"decisions": [{"topic": "export_format", "value": "PDF"}]}, "x")
        self.assertEqual(merged["decisions"][0]["value"], "CSV")
        self.assertTrue(warnings)

    def test_contradiction_opens_conflict_without_overwrite(self):
        content, result = prdlib.apply_requirements(self.store, "CASE-1", self.agreed,
                                                    [{"topic": "export_format", "value": "Excel"}], "u-rahul")
        self.assertEqual(len(result["conflicts"]), 1)
        self.assertEqual(content["decisions"][0]["value"], "CSV")
        self.assertEqual(content["decisions"][0]["contested_by"], result["conflicts"][0])

    def test_resolution_keeps_history(self):
        content, result = prdlib.apply_requirements(self.store, "CASE-1", self.agreed,
                                                    [{"topic": "export_format", "value": "Excel"}], "u-rahul")
        conflict = self.store.get("conflicts", result["conflicts"][0])
        resolved, final = prdlib.resolve(content, conflict, "accept", "u-meera", "finance prefers Excel")
        self.assertEqual(final, "Excel")
        values = [h["value"] for h in resolved["decisions"][0]["history"]]
        self.assertIn("CSV", values)
        self.assertIn("superseded", [h["status"] for h in resolved["decisions"][0]["history"]])


class RbacTests(RuntimeCase):
    def test_requester_cannot_approve_and_separation_of_duties(self):
        cid = self.open("u-priya", "The collection dashboard is showing incorrect numbers.")
        self.say(cid, "u-priya", "Total collected for 10 Dec shows 51,200 but finance settlement report says 45,500.")
        approval = self.pending(cid, "pr")
        with self.assertRaises(Forbidden):
            self.rt.services.decide_approval(self.u("u-priya"), approval["id"], "approve")
        with self.assertRaises(Forbidden):
            self.rt.services.decide_approval(self.u("u-meera"), approval["id"], "approve")
        own = self.rt.orchestrator.open_case(self.u("u-arjun"), "The collection dashboard is showing incorrect numbers "
                                                                 "for 2026-12-11, finance settlement report differs.")
        own_approval = self.pending(own, "pr")
        if own_approval:
            with self.assertRaises(Forbidden):
                self.rt.services.decide_approval(self.u("u-arjun"), own_approval["id"], "approve")

    def test_conflicts_need_rationale_and_pm(self):
        with self.assertRaises(ServiceError):
            self.rt.services.resolve_conflict(self.u("u-meera"), "CONF-9999", "keep", "")
        with self.assertRaises(Forbidden):
            self.rt.services.resolve_conflict(self.u("u-arjun"), "CONF-9999", "keep", "x")

    def test_team_visibility(self):
        from opspilot.auth import can_read_case
        cid = self.open("u-priya", "We need an option to download reports.")
        case = self.rt.store.get("cases", cid)
        self.assertTrue(can_read_case(self.rt.store, self.u("u-rahul"), case))   # same team
        self.assertTrue(can_read_case(self.rt.store, self.u("u-sara"), case))    # read_all
        outsider = {"id": "u-x", "role": "requester", "team": "finance"}
        self.assertFalse(can_read_case(self.rt.store, outsider, case))


if __name__ == "__main__":
    unittest.main()
