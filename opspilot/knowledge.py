"""Organisational knowledge: business rules, product docs, resolved bugs, PRDs, service catalog,
and human corrections of earlier AI decisions.

Every item has a topic and a version. Adding a newer item on the same topic supersedes the old
one (kept for history, excluded from retrieval). When two *active* items on one topic disagree
(e.g. two sources that cannot be ranked), both are kept and flagged as a conflict so the agent
surfaces it instead of silently picking one.
"""
import json
from datetime import timedelta

from opspilot import audit
from opspilot.db import now_iso, parse_iso
from opspilot.nlp import TfIdf

KINDS = {"business_rule", "product_doc", "resolved_bug", "prd", "service_catalog", "feedback", "runbook"}
STALE_AFTER_DAYS = 365


class KnowledgeBase:
    def __init__(self, store):
        self.store = store

    def add(self, kind, title, body, topic=None, tags=(), source="", supersede=True,
            actor="system", reviewed_at=None, case_id=None):
        if kind not in KINDS:
            raise ValueError(f"unknown knowledge kind {kind}")
        topic = topic or title.lower()
        active = self.store.query("SELECT * FROM knowledge WHERE topic = ? AND status = 'active'", (topic,))
        version = 1 + max([a["version"] for a in active] + [0])
        item_id = self.store.next_id("KB")
        if supersede:
            for old in active:
                self.store.update("knowledge", old["id"], {"status": "superseded"})
        self.store.insert("knowledge", {
            "id": item_id, "kind": kind, "title": title, "body": body, "topic": topic, "tags": list(tags),
            "version": version, "status": "active",
            "supersedes": ",".join(a["id"] for a in active) if (supersede and active) else None,
            "source": source, "created_at": now_iso(), "reviewed_at": reviewed_at or now_iso()})
        audit.record(self.store, case_id, actor, "knowledge_added", id=item_id, kind=kind, topic=topic,
                     superseded=[a["id"] for a in active] if supersede else [],
                     conflicts_with=[] if supersede else [a["id"] for a in active])
        return self.store.get("knowledge", item_id)

    def retract(self, item_id, actor, reason):
        self.store.update("knowledge", item_id, {"status": "retracted"})
        audit.record(self.store, None, actor, "knowledge_retracted", id=item_id, reason=reason)

    def items(self, kinds=None, include_inactive=False):
        rows = self.store.query("SELECT * FROM knowledge ORDER BY id")
        return [r for r in rows if (include_inactive or r["status"] == "active")
                and (not kinds or r["kind"] in kinds)]

    def search(self, query, kinds=None, k=5, min_score=0.05):
        items = [i for i in self.items(kinds) if i["kind"] != "service_catalog"]
        if not items:
            return []
        index = TfIdf([f"{i['title']} {i['title']} {i['topic']} {' '.join(i['tags'] or [])} {i['body']}" for i in items])
        scored = sorted(zip(index.scores(query), items), key=lambda p: -p[0])
        conflicts = self.conflicting_topics()
        out = []
        for score, item in scored[:k]:
            if score < min_score:
                break
            out.append({
                "id": item["id"], "kind": item["kind"], "title": item["title"], "topic": item["topic"],
                "version": item["version"], "score": round(score, 3), "source": item["source"],
                "snippet": item["body"][:600],
                "stale": self._stale(item),
                "conflicts_with": [i for i in conflicts.get(item["topic"], []) if i != item["id"]],
            })
        return out

    def _stale(self, item):
        try:
            reviewed = parse_iso(item["reviewed_at"])
            return (parse_iso(now_iso()) - reviewed) > timedelta(days=STALE_AFTER_DAYS)
        except (TypeError, ValueError):
            return False

    def conflicting_topics(self):
        topics = {}
        for item in self.items():
            topics.setdefault(item["topic"], []).append(item["id"])
        return {t: ids for t, ids in topics.items() if len(ids) > 1}

    def catalog(self):
        return [json.loads(i["body"]) for i in self.items(["service_catalog"])]

    def find_component(self, text):
        """Best catalog entry whose alias appears in the text (longest alias wins)."""
        low = (text or "").lower()
        best, best_len = None, 0
        for entry in self.catalog():
            for alias in [entry["component"]] + entry.get("aliases", []):
                if alias in low and len(alias) > best_len:
                    best, best_len = entry, len(alias)
        return best

    def component(self, name):
        for entry in self.catalog():
            if entry["component"] == name:
                return entry
        return None

    def rule(self, rule_id):
        for item in self.items(["business_rule"]):
            if item["topic"].upper() == rule_id.upper() or item["title"].upper().startswith(rule_id.upper()):
                return item
        return None

    def feedback_examples(self, text, k=3, min_score=0.3):
        items = self.items(["feedback"])
        if not items:
            return []
        index = TfIdf([i["body"] for i in items])
        ranked = sorted(zip(index.scores(text), items), key=lambda p: -p[0])
        return [{"id": i["id"], "request": i["body"], "label": (i["tags"] or [None])[0],
                 "note": i["title"], "score": round(s, 3)} for s, i in ranked[:k] if s >= min_score]

    def seed(self, directory):
        if self.store.one("SELECT id FROM knowledge LIMIT 1"):
            return
        for name in ("business_rules", "product_docs", "resolved_bugs", "prds", "runbooks"):
            path = directory / f"{name}.json"
            if not path.exists():
                continue
            for item in json.loads(path.read_text(encoding="utf-8")):
                self.add(item["kind"], item["title"], item["body"], topic=item.get("topic"),
                         tags=item.get("tags", []), source=item.get("source", "seed"),
                         supersede=item.get("supersede", True), reviewed_at=item.get("reviewed_at"))
        catalog = directory / "service_catalog.json"
        if catalog.exists():
            for entry in json.loads(catalog.read_text(encoding="utf-8")):
                self.add("service_catalog", entry["component"], json.dumps(entry),
                         topic=f"catalog:{entry['component']}", source="platform-team")
