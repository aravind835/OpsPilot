import unittest

from app.dialer import can_call, load_policy


class CallingWindowTests(unittest.TestCase):
    # BR-001: customers may only be called 08:00-19:00 in their local time.

    def setUp(self):
        self.policy = load_policy()

    def test_calls_allowed_inside_window(self):
        self.assertTrue(can_call(self.policy, "08:00")["allowed"])
        self.assertTrue(can_call(self.policy, "18:59")["allowed"])

    def test_calls_blocked_from_seven_pm(self):
        result = can_call(self.policy, "19:00")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "outside_calling_window")

    def test_calls_blocked_before_eight_am(self):
        self.assertFalse(can_call(self.policy, "07:59")["allowed"])

    def test_policy_references_business_rule(self):
        self.assertEqual(self.policy["policy_ref"], "BR-001")


if __name__ == "__main__":
    unittest.main()
