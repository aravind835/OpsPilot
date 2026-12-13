import unittest

from app.dashboard import collection_summary
from app.finance import settled_total
from tests.helpers import memory_db

DAY = "2026-12-10"


class DashboardTests(unittest.TestCase):
    # BR-002: collection figures count SETTLED payments only.

    def test_settled_payments_are_summed(self):
        conn = memory_db([(1000, "SETTLED"), (2500, "SETTLED")])
        self.assertEqual(collection_summary(conn, DAY)["total_collected"], 3500)

    def test_reversed_payments_are_excluded(self):
        conn = memory_db([(1000, "SETTLED"), (400, "REVERSED")])
        summary = collection_summary(conn, DAY)
        self.assertEqual(summary["total_collected"], 1000)
        self.assertEqual(summary["payment_count"], 1)

    def test_chargebacks_and_pending_are_excluded(self):
        conn = memory_db([(1000, "SETTLED"), (300, "CHARGEBACK"), (200, "PENDING")])
        summary = collection_summary(conn, DAY)
        self.assertEqual(summary["total_collected"], 1000)
        self.assertEqual(summary["payment_count"], 1)

    def test_dashboard_matches_finance_settlement(self):
        conn = memory_db([(1000, "SETTLED"), (400, "REVERSED"), (300, "CHARGEBACK"), (50, "PENDING")])
        self.assertEqual(collection_summary(conn, DAY)["total_collected"],
                         settled_total(conn, DAY)["settled_total"])

    def test_empty_day(self):
        conn = memory_db([])
        self.assertEqual(collection_summary(conn, DAY)["total_collected"], 0)


if __name__ == "__main__":
    unittest.main()
