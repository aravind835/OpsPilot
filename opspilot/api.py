"""HTTP API and static UI.  Run: uvicorn opspilot.api:app --port 8000"""
import threading
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from opspilot import audit, prd as prdlib
from opspilot.auth import APPROVAL_PERMISSION, Forbidden, can, can_read_case, require, user_by_key
from opspilot.faults import KNOWN as KNOWN_FAULTS
from opspilot.runtime import Runtime
from opspilot.services import ServiceError

WEB = Path(__file__).resolve().parent / "web"
app = FastAPI(title="OpsPilot", version="0.1.0")
app.mount("/static", StaticFiles(directory=WEB), name="static")

_rt = None
_rt_lock = threading.Lock()


def rt():
    global _rt
    with _rt_lock:
        if _rt is None:
            _rt = Runtime()
            _rt.orchestrator.recover()
        return _rt


def current_user(x_api_key: Optional[str] = Header(default=None)):
    user = user_by_key(rt().store, x_api_key)
    if not user:
        raise HTTPException(401, "missing or invalid X-API-Key")
    return user


@app.exception_handler(Forbidden)
def _forbidden(_: Request, exc: Forbidden):
    return JSONResponse({"detail": str(exc)}, status_code=403)


@app.exception_handler(ServiceError)
def _service_error(_: Request, exc: ServiceError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.exception_handler(ValueError)
def _value_error(_: Request, exc: ValueError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


class TextIn(BaseModel):
    text: str


class DecisionIn(BaseModel):
    decision: str
    comment: str = ""


class ConflictIn(BaseModel):
    choice: str
    rationale: str
    value: Optional[str] = None


class TicketIn(BaseModel):
    status: str
    note: str = ""
    blocked_reason: Optional[str] = None


class ClassificationIn(BaseModel):
    type: str
    comment: str


class KnowledgeIn(BaseModel):
    kind: str
    title: str
    body: str
    topic: Optional[str] = None
    supersede: bool = True


class FaultIn(BaseModel):
    name: str
    on: bool = True


class FollowupIn(BaseModel):
    hours_ahead: float = 0


def _case_or_404(case_id, user):
    case = rt().store.get("cases", case_id)
    if not case:
        raise HTTPException(404, "no such case")
    if not can_read_case(rt().store, user, case):
        raise Forbidden("you cannot view this case")
    return case


# ------------------------------------------------------------------ pages & identity
@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


@app.get("/api/health")
def health():
    r = rt()
    return {"ok": True, "brain": r.settings.resolved_brain(), "autonomy": r.settings.autonomy,
            "faults": r.faults.list()}


@app.get("/api/users")
def users():
    if not rt().settings.demo_mode:
        raise HTTPException(404, "disabled")
    return [{k: u[k] for k in ("id", "name", "role", "team", "api_key")} for u in rt().store.query("SELECT * FROM users")]


@app.get("/api/me")
def me(user=Depends(current_user)):
    from opspilot.auth import PERMISSIONS
    return {**{k: user[k] for k in ("id", "name", "role", "team")}, "permissions": sorted(PERMISSIONS[user["role"]])}


# ------------------------------------------------------------------ cases
@app.get("/api/cases")
def list_cases(user=Depends(current_user)):
    store = rt().store
    out = []
    for c in store.query("SELECT * FROM cases ORDER BY updated_at DESC"):
        if can_read_case(store, user, c):
            requester = store.get("users", c["requester_id"])
            out.append({"id": c["id"], "title": c["title"], "status": c["status"], "classification": c["classification"],
                        "confidence": c["confidence"], "requester": requester["name"], "updated_at": c["updated_at"],
                        "degraded": c["state"].get("degraded", False)})
    return out


@app.post("/api/cases")
def create_case(body: TextIn, user=Depends(current_user)):
    case_id = rt().orchestrator.open_case(user, body.text)
    return case_detail(case_id, user)


@app.get("/api/cases/{case_id}")
def case_detail(case_id: str, user=Depends(current_user)):
    store = rt().store
    case = _case_or_404(case_id, user)
    state = dict(case["state"])
    state["files"] = sorted(state.get("files", {}))
    names = {u["id"]: u["name"] for u in store.query("SELECT id, name FROM users")}
    messages = store.query("SELECT * FROM messages WHERE case_id = ? ORDER BY id", (case_id,))
    for m in messages:
        m["author_name"] = names.get(m["author_id"], m["author_id"])
    usage = store.one("SELECT COUNT(*) AS calls, COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS tokens, "
                      "COALESCE(SUM(cost_usd), 0) AS cost FROM llm_calls WHERE case_id = ?", (case_id,))
    tools = store.one("SELECT COUNT(*) AS calls, COALESCE(SUM(1 - ok), 0) AS errors FROM tool_calls WHERE case_id = ?",
                      (case_id,))
    return {
        "case": {k: case[k] for k in ("id", "title", "status", "classification", "confidence", "created_at", "updated_at")},
        "requester": names.get(case["requester_id"]),
        "state": state,
        "messages": messages,
        "audit": audit.trail(store, case_id),
        "prd_versions": prdlib.history(store, case_id),
        "pull_requests": store.query("SELECT * FROM pull_requests WHERE case_id = ?", (case_id,)),
        "tickets": store.query("SELECT * FROM tickets WHERE case_id = ?", (case_id,)),
        "approvals": store.query("SELECT * FROM approvals WHERE case_id = ?", (case_id,)),
        "conflicts": store.query("SELECT * FROM conflicts WHERE case_id = ?", (case_id,)),
        "usage": {"llm": usage, "tools": tools},
        "can": {p: can(user, p) for p in ("pr:review", "prd:approve", "conflict:resolve", "compliance:approve",
                                          "ticket:update", "classification:override")},
        "user_names": names,
    }


@app.post("/api/cases/{case_id}/messages")
def post_message(case_id: str, body: TextIn, user=Depends(current_user)):
    _case_or_404(case_id, user)
    rt().orchestrator.post_message(case_id, user, body.text)
    return case_detail(case_id, user)


@app.post("/api/cases/{case_id}/classification")
def override_classification(case_id: str, body: ClassificationIn, user=Depends(current_user)):
    _case_or_404(case_id, user)
    rt().services.override_classification(user, case_id, body.type, body.comment)
    return case_detail(case_id, user)


# ------------------------------------------------------------------ approvals, conflicts, tickets
@app.get("/api/approvals")
def approvals(status: str = "pending", user=Depends(current_user)):
    rows = rt().store.query("SELECT * FROM approvals WHERE status = ? ORDER BY requested_at DESC", (status,))
    return [a for a in rows if can(user, APPROVAL_PERMISSION.get(a["kind"], "-")) or can(user, "case:read_all")]


@app.post("/api/approvals/{approval_id}")
def decide(approval_id: str, body: DecisionIn, user=Depends(current_user)):
    return rt().services.decide_approval(user, approval_id, body.decision, body.comment)


@app.post("/api/conflicts/{conflict_id}/resolve")
def resolve_conflict(conflict_id: str, body: ConflictIn, user=Depends(current_user)):
    return rt().services.resolve_conflict(user, conflict_id, body.choice, body.rationale, body.value)


@app.get("/api/tickets")
def tickets(user=Depends(current_user)):
    store = rt().store
    rows = store.query("SELECT * FROM tickets ORDER BY created_at DESC")
    return [t for t in rows if can_read_case(store, user, store.get("cases", t["case_id"]))]


@app.patch("/api/tickets/{ticket_id}")
def update_ticket(ticket_id: str, body: TicketIn, user=Depends(current_user)):
    return rt().services.update_ticket(user, ticket_id, body.status, body.note, body.blocked_reason)


# ------------------------------------------------------------------ knowledge & notifications
@app.get("/api/knowledge")
def knowledge(q: str = "", user=Depends(current_user)):
    kb = rt().kb
    if q:
        return kb.search(q, k=10)
    return [{k: i[k] for k in ("id", "kind", "title", "topic", "version", "status", "source", "reviewed_at")}
            for i in kb.items(include_inactive=True)]


@app.post("/api/knowledge")
def add_knowledge(body: KnowledgeIn, user=Depends(current_user)):
    require(user, "knowledge:write")
    return rt().kb.add(body.kind, body.title, body.body, topic=body.topic, source=f"added by {user['name']}",
                       supersede=body.supersede, actor=user["id"])


@app.get("/api/outbox")
def outbox(user=Depends(current_user)):
    return rt().store.query("SELECT * FROM outbox WHERE to_user = ? ORDER BY id DESC LIMIT 100", (user["id"],))


# ------------------------------------------------------------------ operations
@app.post("/api/followups/run")
def run_followups(body: FollowupIn, user=Depends(current_user)):
    require(user, "followup:run")
    r = rt()
    actions = r.followups.simulate(body.hours_ahead) if body.hours_ahead else r.followups.run()
    return {"actions": actions}


@app.get("/api/metrics")
def metrics(user=Depends(current_user)):
    require(user, "metrics:read")
    s = rt().store
    one = lambda sql, p=(): s.one(sql, p)  # noqa: E731
    return {
        "cases_by_phase": s.query("SELECT status, COUNT(*) AS n FROM cases GROUP BY status"),
        "cases_by_type": s.query("SELECT classification, COUNT(*) AS n FROM cases GROUP BY classification"),
        "reclassifications": one("SELECT COUNT(*) AS n FROM audit WHERE action = 'reclassified'")["n"],
        "human_overrides": one("SELECT COUNT(*) AS n FROM feedback WHERE kind = 'classification'")["n"],
        "escalations": one("SELECT COUNT(*) AS n FROM tickets WHERE kind = 'escalation'")["n"],
        "pull_requests": s.query("SELECT status, COUNT(*) AS n FROM pull_requests GROUP BY status"),
        "approvals_pending": one("SELECT COUNT(*) AS n FROM approvals WHERE status = 'pending'")["n"],
        "conflicts": s.query("SELECT status, COUNT(*) AS n FROM conflicts GROUP BY status"),
        "tool_calls": s.query("SELECT tool, COUNT(*) AS calls, SUM(1 - ok) AS errors, ROUND(AVG(latency_ms)) AS avg_ms "
                              "FROM tool_calls GROUP BY tool ORDER BY calls DESC"),
        "llm": one("SELECT COUNT(*) AS calls, SUM(1 - ok) AS failures, COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens, "
                   "COALESCE(SUM(completion_tokens), 0) AS completion_tokens, ROUND(COALESCE(SUM(cost_usd), 0), 4) AS "
                   "cost_usd, ROUND(AVG(latency_ms)) AS avg_latency_ms FROM llm_calls"),
        "brain_failures": one("SELECT COUNT(*) AS n FROM audit WHERE action IN ('brain_failed', 'brain_crashed')")["n"],
        "policy_refusals": one("SELECT COUNT(*) AS n FROM tool_calls WHERE ok = 0 AND (error LIKE 'policy:%' OR "
                               "error LIKE 'read-only%' OR error LIKE 'path escapes%')")["n"],
        "questions_per_case": one("SELECT ROUND(AVG(json_extract(state, '$.question_rounds')), 2) AS avg FROM cases")["avg"],
    }


@app.get("/api/admin/faults")
def faults(user=Depends(current_user)):
    require(user, "admin:faults")
    return {"active": rt().faults.list(), "known": KNOWN_FAULTS}


@app.post("/api/admin/faults")
def set_fault(body: FaultIn, user=Depends(current_user)):
    require(user, "admin:faults")
    rt().faults.set(body.name, body.on)
    audit.record(rt().store, None, user["id"], "fault_toggled", name=body.name, on=body.on)
    return {"active": rt().faults.list()}


@app.post("/api/admin/reset")
def reset(user=Depends(current_user)):
    require(user, "admin:reset")
    global _rt
    with _rt_lock:
        settings = _rt.settings
        _rt.close()
        _rt = Runtime(settings, fresh=True)
    return {"ok": True}
