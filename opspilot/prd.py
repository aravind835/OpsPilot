"""PRD versioning with protected decisions.

A PRD is stored as immutable versions. Decisions inside it move proposed -> agreed (on stakeholder
approval). An agreed decision is never changed by the agent: contradicting input becomes a
conflict record that a PM must resolve, and the resolution is appended to the decision history.
"""
import copy

from opspilot import audit
from opspilot.db import now_iso

SECTIONS = ["title", "problem_statement", "background", "affected_users", "goals", "non_goals", "constraints",
            "current_state", "proposed_solution", "alternatives_considered", "requirements",
            "decisions", "edge_cases", "acceptance_criteria", "success_metrics", "dependencies",
            "risks", "open_questions", "assumptions", "engineering_tickets"]


def current(store, case_id):
    return store.one("SELECT * FROM prds WHERE case_id = ? ORDER BY version DESC LIMIT 1", (case_id,))


def history(store, case_id):
    return store.query("SELECT * FROM prds WHERE case_id = ? ORDER BY version", (case_id,))


def save_version(store, case_id, prd_id, content, status, note, actor):
    prev = current(store, case_id)
    version = (prev["version"] + 1) if prev else 1
    store.insert("prds", {"prd_id": prd_id, "case_id": case_id, "version": version, "status": status,
                          "content": content, "change_note": note, "created_by": actor,
                          "created_at": now_iso()})
    audit.record(store, case_id, actor, "prd_version_saved", prd_id=prd_id, version=version,
                 status=status, note=note)
    return version


def _decision(topic, value, by, rationale=""):
    return {"topic": topic, "value": value, "status": "proposed", "proposed_by": by,
            "rationale": rationale, "history": [{"value": value, "status": "proposed", "by": by, "at": now_iso()}]}


def normalise_decisions(decisions, default_by):
    out = []
    for i, d in enumerate(decisions or [], start=1):
        item = _decision(d["topic"], d["value"], d.get("proposed_by") or default_by, d.get("rationale", ""))
        item["id"] = d.get("id") or f"D{i}"
        out.append(item)
    return out


def merge_draft(existing, incoming, default_by):
    """Apply a re-drafted PRD on top of the existing one without touching agreed decisions."""
    merged = copy.deepcopy(existing)
    warnings = []
    for key in SECTIONS:
        if key != "decisions" and key in incoming and incoming[key]:
            merged[key] = incoming[key]
    by_topic = {d["topic"]: d for d in merged.get("decisions", [])}
    for d in incoming.get("decisions", []) or []:
        cur = by_topic.get(d["topic"])
        if cur is None:
            new = _decision(d["topic"], d["value"], d.get("proposed_by") or default_by, d.get("rationale", ""))
            new["id"] = f"D{len(merged.setdefault('decisions', [])) + 1}"
            merged["decisions"].append(new)
        elif cur["value"] != d["value"]:
            if cur["status"] == "agreed":
                warnings.append(f"decision {cur['id']} ({cur['topic']}) is agreed as '{cur['value']}'; "
                                f"not changed. Use record_requirements to raise a conflict.")
            else:
                cur["history"].append({"value": d["value"], "status": "proposed", "by": default_by,
                                       "at": now_iso(), "note": "redrafted"})
                cur["value"] = d["value"]
    return merged, warnings


def apply_requirements(store, case_id, content, items, default_stakeholder):
    """Returns (new_content, result). Creates conflict rows for contradictions."""
    content = copy.deepcopy(content)
    decisions = content.setdefault("decisions", [])
    result = {"added": [], "updated": [], "consistent": [], "conflicts": []}
    for item in items:
        topic, value = item["topic"], item["value"]
        who = item.get("stakeholder") or default_stakeholder
        cur = next((d for d in decisions if d["topic"] == topic and d["status"] != "superseded"), None)
        if cur is None:
            new = _decision(topic, value, who, item.get("statement", ""))
            new["id"] = f"D{len(decisions) + 1}"
            decisions.append(new)
            result["added"].append(new["id"])
        elif str(cur["value"]).lower() == str(value).lower():
            result["consistent"].append(cur["id"])
        elif cur["status"] == "agreed" or cur["proposed_by"] != who:
            open_conflict = store.one("SELECT id FROM conflicts WHERE case_id = ? AND topic = ? AND status = 'open'",
                                      (case_id, topic))
            if open_conflict:
                result["conflicts"].append(open_conflict["id"])
                continue
            conflict_id = store.next_id("CONF")
            store.insert("conflicts", {
                "id": conflict_id, "case_id": case_id, "prd_id": content.get("prd_id"), "topic": topic,
                "existing": {"decision_id": cur["id"], "value": cur["value"], "status": cur["status"],
                             "by": cur.get("agreed_by") or cur["proposed_by"], "proposed_by": cur["proposed_by"]},
                "proposed": {"value": value, "by": who, "statement": item.get("statement", "")},
                "status": "open", "created_at": now_iso()})
            cur["contested_by"] = conflict_id
            result["conflicts"].append(conflict_id)
            audit.record(store, case_id, "agent", "conflict_detected", conflict=conflict_id, topic=topic,
                         existing=cur["value"], proposed=value, proposed_by=who)
        else:
            cur["history"].append({"value": value, "status": "proposed", "by": who, "at": now_iso(),
                                   "note": "updated by the same stakeholder"})
            cur["value"] = value
            result["updated"].append(cur["id"])
    return content, result


def agree_all(content, approver):
    content = copy.deepcopy(content)
    for d in content.get("decisions", []):
        if d["status"] == "proposed" and not d.get("contested_by"):
            d["status"] = "agreed"
            d["agreed_by"] = approver
            d["history"].append({"value": d["value"], "status": "agreed", "by": approver, "at": now_iso()})
    return content


def resolve(content, conflict, choice, resolver, rationale, custom_value=None):
    """Apply a PM's resolution. The losing value stays in the decision history."""
    content = copy.deepcopy(content)
    d = next(x for x in content["decisions"] if x["id"] == conflict["existing"]["decision_id"])
    d.pop("contested_by", None)
    if choice == "keep":
        d["history"].append({"value": conflict["proposed"]["value"], "status": "rejected",
                             "by": resolver, "at": now_iso(),
                             "note": f"{conflict['id']}: proposal by {conflict['proposed']['by']} declined - {rationale}"})
        return content, d["value"]
    new_value = conflict["proposed"]["value"] if choice == "accept" else custom_value
    d["history"].append({"value": d["value"], "status": "superseded", "by": resolver, "at": now_iso(),
                         "note": f"{conflict['id']}: replaced - {rationale}"})
    d["history"].append({"value": new_value, "status": "agreed", "by": resolver, "at": now_iso(),
                         "note": f"{conflict['id']}: resolution ({choice})"})
    d["value"] = new_value
    d["status"] = "agreed"
    d["agreed_by"] = resolver
    return content, new_value
