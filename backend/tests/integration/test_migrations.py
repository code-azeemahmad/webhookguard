import io
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from app.db.engine import create_migration_engine

pytestmark = pytest.mark.integration

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _config(monkeypatch: pytest.MonkeyPatch, database_url: str) -> Config:
    # Migrations need only a DB URL: no APP_ENV, REDIS_URL or SECRET_KEY (review M5).
    monkeypatch.setenv("MIGRATION_DATABASE_URL", database_url)
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.attributes["configure_logger"] = False
    return config


def test_upgrade_downgrade_round_trip(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    config = _config(monkeypatch, scratch_database_url)
    head = ScriptDirectory.from_config(config).get_current_head()
    engine = create_migration_engine(scratch_database_url)
    try:
        command.upgrade(config, "head")
        with engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == head

        command.downgrade(config, "base")
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM alembic_version")).scalar() == 0

        command.upgrade(config, "head")
    finally:
        engine.dispose()


def test_models_match_migrations(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    config = _config(monkeypatch, scratch_database_url)
    command.upgrade(config, "head")

    command.check(config)  # raises if autogenerate detects drift

    engine = create_migration_engine(scratch_database_url)
    try:
        assert "alembic_version" in inspect(engine).get_table_names()
    finally:
        engine.dispose()


def test_migration_url_falls_back_to_database_url(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", scratch_database_url)
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.attributes["configure_logger"] = False

    command.upgrade(config, "head")

    command.downgrade(config, "base")


def test_offline_mode_emits_sql_without_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    secret_url = "postgresql://wg:offline-pw-123@db.invalid/wg_test"  # noqa: S105 - fake
    buffer = io.StringIO()
    config = Config(str(BACKEND_ROOT / "alembic.ini"), output_buffer=buffer)
    config.attributes["configure_logger"] = False
    monkeypatch.setenv("MIGRATION_DATABASE_URL", secret_url)

    command.upgrade(config, "head", sql=True)

    output = buffer.getvalue()
    assert "alembic_version" in output
    assert "offline-pw-123" not in output


def test_concurrent_migration_waits_on_advisory_lock_and_times_out(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    from sqlalchemy.exc import OperationalError

    from migrations.locking import MIGRATION_LOCK_KEY

    config = _config(monkeypatch, scratch_database_url)
    monkeypatch.setenv("MIGRATION_LOCK_TIMEOUT", "200ms")
    holder = create_migration_engine(scratch_database_url)
    try:
        with holder.connect() as conn, conn.begin():
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MIGRATION_LOCK_KEY})

            with pytest.raises(OperationalError, match="lock timeout"):
                command.upgrade(config, "head")
    finally:
        holder.dispose()


def test_migrations_revoke_app_role_writes_on_alembic_version(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    import uuid

    role = f"wg_app_{uuid.uuid4().hex[:8]}"
    config = _config(monkeypatch, scratch_database_url)
    monkeypatch.setenv("MIGRATION_APP_ROLE", role)
    engine = create_migration_engine(scratch_database_url)
    try:
        with engine.connect() as conn, conn.begin():
            conn.execute(text(f'CREATE ROLE "{role}"'))
            # Mirrors the default privileges from infrastructure/postgres/init/01-roles.sh.
            grant = "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES"
            conn.execute(text(f'ALTER DEFAULT PRIVILEGES {grant} TO "{role}"'))

        command.upgrade(config, "head")

        with engine.connect() as conn:
            privileges = {
                p: conn.execute(
                    text("SELECT has_table_privilege(:r, 'alembic_version', :p)"),
                    {"r": role, "p": p},
                ).scalar_one()
                for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
            }
        assert privileges == {
            "SELECT": True,
            "INSERT": False,
            "UPDATE": False,
            "DELETE": False,
            "TRUNCATE": False,
        }
    finally:
        with engine.connect() as conn, conn.begin():
            conn.execute(text(f'DROP OWNED BY "{role}"'))
            conn.execute(text(f'DROP ROLE "{role}"'))
        engine.dispose()


def test_migrations_reject_invalid_app_role_name(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    config = _config(monkeypatch, scratch_database_url)
    monkeypatch.setenv("MIGRATION_APP_ROLE", 'x"; DROP TABLE alembic_version; --')

    with pytest.raises(ValueError, match="MIGRATION_APP_ROLE"):
        command.upgrade(config, "head")
