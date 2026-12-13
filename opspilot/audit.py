"""Append-only audit trail of every decision and action, human or agent."""
import json
import logging

from opspilot.db import now_iso

log = logging.getLogger("opspilot.audit")


def record(store, case_id, actor, action, **detail):
    store.insert("audit", {"ts": now_iso(), "case_id": case_id, "actor": actor,
                           "action": action, "detail": detail})
    log.info(json.dumps({"case": case_id, "actor": actor, "action": action,
                         "detail": {k: str(v)[:200] for k, v in detail.items()}}))


def trail(store, case_id=None, limit=500):
    if case_id:
        return store.query("SELECT * FROM audit WHERE case_id = ? ORDER BY id", (case_id,))
    return store.query("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))
