"""Static guard: tenant-owned models are queried only through scoped repositories (ADR-017).

Scans app/ source for direct statements on TenantOwned models — select/update/delete/
insert(Model), session.get(Model, ...), session.merge(...) — outside TenantScopedRepository
subclasses and the named unscoped classes below. Also restricts where TenantContext is built.
"""

import ast
from pathlib import Path

from app.db.base import Base
from app.db.tenancy import TenantOwned
from app.models import Base as RegisteredBase  # noqa: F401  (registers all models)

APP_ROOT = Path(__file__).resolve().parents[3] / "app"

# Classes allowed to query tenant-owned models without a tenant: (module, class) -> the
# tenant models it may touch, and the reason. Any other tenant model there is a violation.
UNSCOPED_ALLOWED: dict[tuple[str, str], tuple[frozenset[str], str]] = {
    ("app/modules/api_keys/repository.py", "ApiKeyCredentialLookup"): (
        frozenset({"ApiKey"}),
        "authentication: resolves the tenant from a presented key hash",
    ),
    ("app/modules/endpoints/capture.py", "CaptureTokenLookup"): (
        frozenset({"WebhookEndpoint"}),
        "ingestion: resolves the endpoint (and tenant) from a capture token",
    ),
    ("app/modules/outbox/claims.py", "OutboxClaimer"): (
        frozenset({"OutboxRecord", "WebhookEvent", "WebhookEndpoint"}),
        "dispatcher (system process): claims due outbox records by lease (ADR-024), and counts"
        " deliveries in progress per tenant (ADR-029)",
    ),
    ("app/modules/delivery/claims.py", "DeliveryClaimer"): (
        frozenset({"WebhookEvent", "WebhookEndpoint", "EndpointSigningSecret"}),
        "worker (system process): claims one event by lease (ADR-025) and reads the secrets to"
        " sign it with (ADR-034)",
    ),
    ("app/modules/signing/reencrypt.py", "SecretReencryptor"): (
        frozenset({"EndpointSigningSecret", "EndpointVerificationSecret"}),
        "command (system process): encrypts every secret with the new key (ADR-034)",
    ),
    ("app/modules/delivery/attempts.py", "AttemptRecorder"): (
        frozenset({"DeliveryAttempt", "WebhookEvent"}),
        "worker (system process): records the attempts of claimed events (ADR-028)",
    ),
    ("app/modules/events/retention.py", "ExpiredEventPurger"): (
        frozenset({"WebhookEvent"}),
        "sweeper (system process): deletes events past their retention period (ADR-050)",
    ),
    ("app/modules/delivery/recovery.py", "StalledEventRequeuer"): (
        frozenset({"WebhookEvent", "WebhookEndpoint", "OutboxRecord"}),
        "sweeper (system process): queues stalled events again (ADR-027)",
    ),
    ("app/modules/monitoring/state.py", "DeliveryStateReader"): (
        frozenset({"WebhookEvent", "WebhookEndpoint", "OutboxRecord", "DeliveryAttempt"}),
        "monitor (system process): counts over all tenants, returns no IDs (ADR-042)",
    ),
}
# Modules allowed to construct TenantContext from an id.
TENANT_CONTEXT_FACTORIES = {
    "app/api/principal.py",
    "app/db/tenancy.py",
    # Login and logout: the verified password or the session row identifies the tenant.
    "app/modules/auth/service.py",
    # Ingestion: the capture token, not a principal, identifies the tenant (ADR-017 cat. 2).
    "app/modules/endpoints/capture.py",
    # Worker: the claimed row, never the message, identifies the tenant (ADR-017 cat. 3).
    "app/modules/delivery/claims.py",
}

STATEMENT_FUNCS = {"select", "update", "delete", "insert"}
SESSION_METHODS = {"get", "merge", "get_one"}


def _tenant_model_names() -> set[str]:
    return {m.class_.__name__ for m in Base.registry.mappers if issubclass(m.class_, TenantOwned)}


def _call_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _named_in_args(call: ast.Call) -> list[str]:
    """Every name in the arguments, also inside ``Model.column`` or ``func.count(Model.id)``."""
    nodes = (node for arg in call.args for node in ast.walk(arg))
    return list(dict.fromkeys(node.id for node in nodes if isinstance(node, ast.Name)))


class _Scanner(ast.NodeVisitor):
    def __init__(self, path: str, tenant_models: set[str]) -> None:
        self.path = path
        self.tenant_models = tenant_models
        self.classes: list[ast.ClassDef] = []
        self.violations: list[str] = []

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.classes.append(node)
        self.generic_visit(node)
        self.classes.pop()

    def _allowed(self, target: str | None) -> bool:
        for cls in self.classes:
            bases = {
                b.value.id
                if isinstance(b, ast.Subscript) and isinstance(b.value, ast.Name)
                else getattr(b, "id", None)
                for b in cls.bases
            }
            if "TenantScopedRepository" in bases:
                return True
            models, _reason = UNSCOPED_ALLOWED.get((self.path, cls.name), (frozenset(), ""))
            if target in models:
                return True
        return False

    def visit_Call(self, node: ast.Call) -> None:
        name = _call_name(node)
        targets = [n for n in _named_in_args(node) if n in self.tenant_models]
        where = f"{self.path}:{node.lineno}"
        if name == "TenantContext" and self.path not in TENANT_CONTEXT_FACTORIES:
            self.violations.append(f"{where}: TenantContext built outside principal.py")
        if name in STATEMENT_FUNCS or name in SESSION_METHODS:
            unknown: list[str | None] = [None] if name == "merge" else []
            for target in targets or unknown:
                if not self._allowed(target):
                    self.violations.append(f"{where}: unscoped {name}({target or '...'})")
        self.generic_visit(node)


def _scan(source: str, path: str) -> list[str]:
    scanner = _Scanner(path, _tenant_model_names())
    scanner.visit(ast.parse(source))
    return scanner.violations


def test_app_code_never_queries_tenant_models_unscoped() -> None:
    violations = []
    for file in sorted(APP_ROOT.rglob("*.py")):
        relative = file.relative_to(APP_ROOT.parent).as_posix()
        violations += _scan(file.read_text(), relative)

    assert violations == []


def test_guard_detects_unscoped_access() -> None:
    source = """
class EndpointService:
    async def leak(self, session, key_id):
        await session.execute(select(ApiKey).where(ApiKey.id == key_id))
        await session.get(ApiKey, key_id)
        await session.execute(delete(ApiKey))
        await session.execute(select(func.now(), WebhookEvent.body))
        await session.execute(select(func.count(ApiKey.id)))
        return TenantContext(key_id)
"""
    violations = _scan(source, "app/modules/x/service.py")

    assert len(violations) == 6


def test_guard_allows_scoped_repositories_and_named_lookups() -> None:
    source = """
class ApiKeyRepository(TenantScopedRepository[ApiKey]):
    async def raw(self):
        return select(ApiKey)

class ApiKeyCredentialLookup:
    async def find(self):
        return select(ApiKey, User)
"""
    assert _scan(source, "app/modules/api_keys/repository.py") == []


def test_guard_limits_named_lookups_to_their_module_and_models() -> None:
    source = """
class OutboxClaimer:
    def claim(self):
        select(OutboxRecord.id, OutboxRecord.available_at)
        update(OutboxRecord)
        select(DeliveryAttempt.status)
        update(ApiKey)
"""
    allowed_here = _scan(source, "app/modules/outbox/claims.py")
    elsewhere = _scan(source, "app/modules/other/claims.py")

    assert [v.split(": ", 1)[1] for v in allowed_here] == [
        "unscoped select(DeliveryAttempt)",
        "unscoped update(ApiKey)",
    ]
    assert len(elsewhere) == 4
