"""Per-case working memory. Persisted as JSON on the case row after every agent step."""

TYPES = ["bug", "feature", "enhancement", "config_or_operational", "duplicate"]

PHASES = ["intake", "investigating", "fixing", "pr_review", "prd_drafting", "awaiting_approval",
          "in_delivery", "awaiting_validation", "explained", "escalated", "closed", "duplicate", "reopened"]

OPEN_PHASES = set(PHASES) - {"closed", "duplicate"}


def new_state(opening):
    return {
        "opening": opening,
        "phase": "intake",
        "turn": 0,
        "cycle": 1,
        "facts": {},
        "flags": {},
        "asked": [],
        "pending_slots": [],
        "question_rounds": 0,
        "waiting_on": None,
        "classification": None,
        "classification_history": [],
        "dup_checked": False,
        "similar": [],
        "kb_hits": [],
        "kb_queries": [],
        "evidence": [],
        "hypotheses": [],
        "fix_attempts": [],
        "files": {},
        "conclusion": None,
        "linked": {"duplicate_of": None, "related": [], "prd_id": None, "pr_ids": [],
                   "tickets": [], "approvals": []},
        "watchers": [],
        "stakeholders": [],
        "previous_cycles": [],
        "inflight": None,
        "degraded": False,
        "events": [],
    }


def fact(state, key, default=None):
    item = state["facts"].get(key)
    return item["value"] if item else default


def evidence_of(state, tool, **match):
    """Most recent evidence item produced by `tool` in the current cycle (optionally matching args)."""
    for item in reversed(state["evidence"]):
        if item["tool"] == tool and item.get("cycle", 1) == state["cycle"] and \
                all(item["args"].get(k) == v for k, v in match.items()):
            return item
    return None


def current_attempts(state):
    return [a for a in state["fix_attempts"] if a["cycle"] == state["cycle"]]
