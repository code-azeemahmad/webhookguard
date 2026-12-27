"""Which database roles the migrations restrict or grant rights to (ADR-019, ADR-045)."""

from collections.abc import Callable, Mapping

from sqlalchemy import Connection

from app.common.config import DEPLOYED_ENVS, AppEnv
from migrations.privileges import (
    grant_dispatcher_role,
    grant_monitor_role,
    grant_sweeper_role,
    grant_worker_role,
    restrict_app_role,
)

ROLE_GRANTS: Mapping[str, Callable[[Connection, str], None]] = {
    "MIGRATION_APP_ROLE": restrict_app_role,
    "MIGRATION_DISPATCHER_ROLE": grant_dispatcher_role,
    "MIGRATION_WORKER_ROLE": grant_worker_role,
    "MIGRATION_SWEEPER_ROLE": grant_sweeper_role,
    "MIGRATION_MONITOR_ROLE": grant_monitor_role,
}


def deployed_env(environ: Mapping[str, str]) -> str | None:
    """``staging`` or ``production``; None in development, in tests and if APP_ENV is not set."""
    name = environ.get("APP_ENV", "").strip().lower()
    if name and name not in {env.value for env in AppEnv}:
        raise RuntimeError("APP_ENV is not a known environment")
    return name if name in {env.value for env in DEPLOYED_ENVS} else None


def configured_roles(environ: Mapping[str, str]) -> dict[str, str]:
    """``{setting: role}``. In staging and production all of them must be set: otherwise the
    application could change its audit log, and nothing would say so."""
    deployed = deployed_env(environ)
    names = {setting: environ.get(setting, "").strip() for setting in ROLE_GRANTS}
    missing = [setting for setting, role in names.items() if not role]
    if missing and deployed:
        raise RuntimeError(f"Missing required settings for {deployed}: {', '.join(missing)}")
    return {setting: role for setting, role in names.items() if role}
