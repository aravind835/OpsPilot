"""Read-only service API exposed to authorised integrations.

Usage: python -m app.api <endpoint> '<json params>'
"""
import json
import sys

from app import dashboard, dialer, finance, reports, whatsapp
from app.db import connect


def handle(endpoint, params):
    if endpoint == "dashboard.summary":
        return dashboard.collection_summary(connect(), params["day"])
    if endpoint == "finance.settled_total":
        return finance.settled_total(connect(), params["day"])
    if endpoint == "reports.daily":
        rows = reports.daily_report(connect(), params["day"])
        return {"day": params["day"], "rows": len(rows), "sample": rows[:5]}
    if endpoint == "dialer.can_call":
        return dialer.can_call(dialer.load_policy(), params["local_time"])
    if endpoint == "whatsapp.template_status":
        return whatsapp.template_status(whatsapp.load_config())
    raise KeyError(f"unknown endpoint: {endpoint}")


ENDPOINTS = ["dashboard.summary", "finance.settled_total", "reports.daily",
             "dialer.can_call", "whatsapp.template_status"]


def main(argv):
    endpoint = argv[1]
    params = json.loads(argv[2]) if len(argv) > 2 else {}
    try:
        print(json.dumps({"ok": True, "result": handle(endpoint, params)}))
    except Exception as exc:  # surfaced to the caller as data, not a crash
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))


if __name__ == "__main__":
    main(sys.argv)
