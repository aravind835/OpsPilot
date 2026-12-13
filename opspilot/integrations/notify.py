"""Outbound notifications. Messages land in the outbox table; a Slack/e-mail adapter would drain it."""
from opspilot.auth import users_with_role
from opspilot.db import now_iso


def notify_user(store, case_id, user_id, subject, body, channel="inbox"):
    store.insert("outbox", {"case_id": case_id, "to_user": user_id, "channel": channel,
                            "subject": subject, "body": body, "created_at": now_iso()})


def notify_role(store, case_id, role, subject, body):
    users = users_with_role(store, role)
    for user in users:
        notify_user(store, case_id, user["id"], subject, body)
    return [u["id"] for u in users]
