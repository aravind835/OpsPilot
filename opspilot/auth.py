"""Role-based access control. Users authenticate with an API key (X-API-Key header)."""

import secrets

PERMISSIONS = {
    "requester": {"case:create", "case:reply", "case:read_team", "case:validate"},
    "pm": {"case:create", "case:reply", "case:read_all", "prd:approve", "conflict:resolve",
           "classification:override", "ticket:update", "knowledge:write"},
    "engineer": {"case:create", "case:reply", "case:read_all", "pr:review", "ticket:update",
                 "classification:override", "knowledge:write"},
    "compliance": {"case:reply", "case:read_all", "compliance:approve", "knowledge:write"},
    "admin": {"case:create", "case:reply", "case:read_all", "classification:override",
              "ticket:update", "knowledge:write", "admin:faults", "admin:reset", "followup:run",
              "metrics:read"},
}
for _role in ("pm", "engineer"):
    PERMISSIONS[_role].add("metrics:read")
    PERMISSIONS[_role].add("followup:run")

# who may decide which kind of approval
APPROVAL_PERMISSION = {
    "pr": "pr:review",
    "prd": "prd:approve",
    "conflict": "conflict:resolve",
    "compliance_exception": "compliance:approve",
}

SEED_USERS = [
    {"id": "u-priya", "name": "Priya Nair", "role": "requester", "team": "collections-ops"},
    {"id": "u-rahul", "name": "Rahul Verma", "role": "requester", "team": "collections-ops"},
    {"id": "u-meera", "name": "Meera Iyer", "role": "pm", "team": "product"},
    {"id": "u-arjun", "name": "Arjun Rao", "role": "engineer", "team": "engineering"},
    {"id": "u-sara", "name": "Sara Khan", "role": "compliance", "team": "legal"},
    {"id": "u-admin", "name": "Platform Admin", "role": "admin", "team": "platform"},
]


class Forbidden(Exception):
    pass


def seed_users(store):
    for user in SEED_USERS:
        if not store.get("users", user["id"]):
            store.insert("users", {**user, "api_key": secrets.token_urlsafe(32)})


def user_by_key(store, key):
    return store.one("SELECT * FROM users WHERE api_key = ?", (key,)) if key else None


def can(user, perm):
    return perm in PERMISSIONS.get(user["role"], set())


def require(user, perm):
    if not user or not can(user, perm):
        raise Forbidden(f"{user['role'] if user else 'anonymous'} lacks permission {perm}")


def can_read_case(store, user, case):
    if can(user, "case:read_all") or case["requester_id"] == user["id"]:
        return True
    if can(user, "case:read_team"):
        requester = store.get("users", case["requester_id"])
        return requester is not None and requester["team"] == user["team"]
    return False


def users_with_role(store, role):
    return store.query("SELECT * FROM users WHERE role = ?", (role,))
