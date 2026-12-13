"""Outbound dialer call-permission checks."""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "..", "config", "dialer.json")


def load_policy(path=CONFIG_PATH):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def can_call(policy, local_time):
    """Return whether an agent may call a customer at the customer's local time (HH:MM)."""
    window = policy["calling_window"]
    if not (window["start"] <= local_time < window["end"]):
        return {
            "allowed": False,
            "reason": "outside_calling_window",
            "window": f"{window['start']}-{window['end']}",
            "policy_ref": policy.get("policy_ref"),
        }
    return {"allowed": True, "reason": None, "window": f"{window['start']}-{window['end']}"}
