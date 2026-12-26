"""RBAC (docs/17 §3): IdP groups map to kit roles; each operation names the roles that may call it."""
from __future__ import annotations

# operation -> roles that may call it. "viewer" is implied by every other role for read operations.
READ = ("viewer", "sme:business", "sme:ops", "sme:security", "sme:data", "sme:architecture",
        "environment-owner", "approver:release", "approver:architecture", "approver:budget", "delivery-engineer")
SME = tuple(r for r in READ if r.startswith("sme:"))
APPROVER = ("approver:release", "approver:architecture", "approver:budget")

OPERATION_ROLES: dict[str, tuple[str, ...]] = {
    "status": READ, "events": READ, "logs": READ, "questions": READ, "inbox": READ, "show": READ,
    "approvals": READ, "budget": READ, "doctor": READ,
    "answer": SME + ("delivery-engineer",),
    "approve": APPROVER, "reject": APPROVER,
    "budget_set": ("approver:budget",),
    "pause": ("delivery-engineer",), "resume": ("delivery-engineer",), "units": READ,
    "unit_resume": ("delivery-engineer",), "unit_skip": ("delivery-engineer",), "phase_resume": ("delivery-engineer",),
    "release": ("delivery-engineer",), "notify_prefs": READ, "specs_render": ("delivery-engineer",),
    "search": READ, "readiness": READ + ("environment-owner",),
    "readiness_provide": ("environment-owner", "delivery-engineer"),
    "readiness_verify": READ,
    "question_show": READ, "question_assign": ("delivery-engineer",),
    "pack_send": ("delivery-engineer",), "pack_deadline": ("delivery-engineer",),
    "pack_status": READ, "pack_export": READ,
    "approval_show": READ, "cancel": ("delivery-engineer",), "rerun": ("delivery-engineer",),
    "incident_file": ("delivery-engineer",),
    "run": ("delivery-engineer",), "stop": ("delivery-engineer",), "retry": ("delivery-engineer",),
    "reopen": ("delivery-engineer",), "doctor_smoke": ("delivery-engineer",),
    "e2e_prod_setup": ("delivery-engineer",), "e2e_run": ("delivery-engineer",), "env": ("delivery-engineer",),
    "migrate": ("delivery-engineer",), "init": ("delivery-engineer",),
    "graph": READ, "graph_node": READ, "harvest": ("delivery-engineer",),
    "ingest": ("delivery-engineer",), "csm_build": ("delivery-engineer",),
    "stack_generate": ("delivery-engineer",), "parity_replay": ("delivery-engineer",),
}


class AccessError(RuntimeError):
    def __init__(self, message: str, status: int = 403):
        super().__init__(message)
        self.status = status


def roles_for(groups: list[str], mapping: dict) -> list[str]:
    """Map IdP group names or ids onto kit roles. A user may hold several roles."""
    held = []
    groupset = {g for g in groups if g}
    for role, names in (mapping or {}).items():
        if any(n in groupset for n in (names or [])):
            held.append(role)
    if held and "viewer" not in held:
        held.append("viewer")
    return held


def require(operation: str, roles: list[str], service_scopes: list[str] | None = None) -> str:
    """Return the role used. Service tokens may only hold read/run; named-person actions are refused."""
    allowed = OPERATION_ROLES.get(operation)
    if allowed is None:
        raise AccessError(f"unknown operation {operation}", 404)
    if service_scopes is not None:
        if operation in ("answer", "approve", "reject", "budget_set"):
            raise AccessError("this action needs a named person; service tokens cannot answer or approve")
        need = "run" if operation in ("run", "stop", "retry", "reopen", "pause", "resume", "cancel",
                                      "unit_resume", "unit_skip", "phase_resume", "rerun", "release") else "read"
        if need not in service_scopes and "read" not in service_scopes:
            raise AccessError(f"service token lacks the {need} scope")
        if need == "run" and "run" not in service_scopes:
            raise AccessError("service token lacks the run scope")
        return f"service:{need}"
    for role in roles:
        if role in allowed:
            return role
    raise AccessError(f"none of your roles ({', '.join(roles) or 'none'}) may {operation}")
