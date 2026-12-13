"""SQLite persistence. One file holds workflow state, audit trail, knowledge and telemetry."""
import json
import sqlite3
import threading
from datetime import datetime, timezone

JSON_COLS = {"state", "meta", "detail", "content", "existing", "proposed", "test_report",
             "tags", "files", "depends_on", "old_value", "new_value"}


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_iso(value):
    return datetime.fromisoformat(value)


SCHEMA = """
CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, team TEXT, api_key TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY, title TEXT, requester_id TEXT, status TEXT, classification TEXT,
    confidence REAL, state TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, role TEXT, author_id TEXT,
    content TEXT, meta TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, case_id TEXT, actor TEXT, action TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS tickets (
    id TEXT PRIMARY KEY, case_id TEXT, kind TEXT, title TEXT, description TEXT, status TEXT,
    assignee_role TEXT, blocked_reason TEXT, depends_on TEXT, last_pinged_at TEXT,
    created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS prds (
    id INTEGER PRIMARY KEY AUTOINCREMENT, prd_id TEXT, case_id TEXT, version INTEGER, status TEXT,
    content TEXT, change_note TEXT, created_by TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY, case_id TEXT, kind TEXT, target_id TEXT, required_role TEXT, summary TEXT,
    status TEXT, requested_by TEXT, requested_at TEXT, decided_by TEXT, decided_at TEXT,
    comment TEXT, last_reminded_at TEXT);
CREATE TABLE IF NOT EXISTS conflicts (
    id TEXT PRIMARY KEY, case_id TEXT, prd_id TEXT, topic TEXT, existing TEXT, proposed TEXT,
    status TEXT, resolution TEXT, resolved_by TEXT, created_at TEXT, resolved_at TEXT);
CREATE TABLE IF NOT EXISTS pull_requests (
    id TEXT PRIMARY KEY, case_id TEXT, title TEXT, summary TEXT, workspace TEXT, files TEXT,
    diff TEXT, test_report TEXT, status TEXT, created_at TEXT, reviewed_by TEXT,
    reviewed_at TEXT, review_comment TEXT, last_reminded_at TEXT);
CREATE TABLE IF NOT EXISTS knowledge (
    id TEXT PRIMARY KEY, kind TEXT, title TEXT, body TEXT, topic TEXT, tags TEXT, version INTEGER,
    status TEXT, supersedes TEXT, source TEXT, created_at TEXT, reviewed_at TEXT);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, kind TEXT, old_value TEXT, new_value TEXT,
    comment TEXT, user_id TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, brain TEXT, model TEXT, prompt_tokens INTEGER,
    completion_tokens INTEGER, latency_ms INTEGER, cost_usd REAL, ok INTEGER, error TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS tool_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, tool TEXT, scope TEXT, brain TEXT, ok INTEGER,
    latency_ms INTEGER, error TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, to_user TEXT, channel TEXT, subject TEXT,
    body TEXT, created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_messages_case ON messages(case_id);
CREATE INDEX IF NOT EXISTS ix_audit_case ON audit(case_id);
CREATE INDEX IF NOT EXISTS ix_tickets_case ON tickets(case_id);
CREATE INDEX IF NOT EXISTS ix_prds_case ON prds(case_id);
"""


class Store:
    def __init__(self, path):
        self.path = str(path)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        if self.path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    @staticmethod
    def _encode(value):
        if isinstance(value, (dict, list)):
            return json.dumps(value, default=str)
        return value

    @staticmethod
    def _decode(row):
        if row is None:
            return None
        out = dict(row)
        for key in JSON_COLS & out.keys():
            val = out[key]
            if isinstance(val, str) and val[:1] in "[{":
                try:
                    out[key] = json.loads(val)
                except ValueError:
                    pass
        return out

    def query(self, sql, params=()):
        with self._lock:
            return [self._decode(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql, params=()):
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql, params=()):
        with self._lock:
            return self.conn.execute(sql, params).lastrowid

    def insert(self, table, row):
        cols = list(row)
        sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})"
        with self._lock:
            rowid = self.conn.execute(sql, [self._encode(row[c]) for c in cols]).lastrowid
        return row.get("id", rowid)

    def update(self, table, key, fields, key_col="id"):
        if not fields:
            return
        sets = ", ".join(f"{c} = ?" for c in fields)
        with self._lock:
            self.conn.execute(f"UPDATE {table} SET {sets} WHERE {key_col} = ?",
                              [self._encode(v) for v in fields.values()] + [key])

    def next_id(self, prefix):
        with self._lock:
            self.conn.execute("INSERT INTO counters(name, value) VALUES (?, 1) "
                              "ON CONFLICT(name) DO UPDATE SET value = value + 1", (prefix,))
            value = self.conn.execute("SELECT value FROM counters WHERE name = ?", (prefix,)).fetchone()[0]
        return f"{prefix}-{value:04d}"

    def get(self, table, key):
        return self.one(f"SELECT * FROM {table} WHERE id = ?", (key,))
