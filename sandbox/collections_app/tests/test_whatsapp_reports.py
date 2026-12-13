import unittest

from app.reports import daily_report
from app.whatsapp import send_reminder
from tests.helpers import memory_db


class WhatsappTests(unittest.TestCase):
    def test_unapproved_template_is_not_sent(self):
        config = {"templates": {"t": {"status": "PENDING_APPROVAL"}}}
        self.assertEqual(send_reminder(config, "t", "+91")["error"], "TEMPLATE_NOT_APPROVED")

    def test_approved_template_is_sent(self):
        config = {"templates": {"t": {"status": "APPROVED"}}}
        self.assertTrue(send_reminder(config, "t", "+91")["sent"])


class ReportTests(unittest.TestCase):
    def test_report_lists_settled_payments_only(self):
        conn = memory_db([(1000, "SETTLED"), (400, "REVERSED")])
        rows = daily_report(conn, "2026-12-10")
        self.assertEqual([r["amount"] for r in rows], [1000])


if __name__ == "__main__":
    unittest.main()
