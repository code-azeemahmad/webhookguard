import io
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import ProgrammingError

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


def test_migrations_restrict_app_role_on_migration_state_and_audit_log(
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
                (table, p): conn.execute(
                    text("SELECT has_table_privilege(:r, :t, :p)"),
                    {"r": role, "t": table, "p": p},
                ).scalar_one()
                for table in (
                    "alembic_version",
                    "audit_logs",
                    "delivery_attempts",
                    "webhook_endpoints",
                )
                for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
            }
        granted = {key for key, allowed in privileges.items() if allowed}
        assert granted == {
            ("alembic_version", "SELECT"),
            # Append-only audit log (ADR-019).
            ("audit_logs", "SELECT"),
            ("audit_logs", "INSERT"),
            ("delivery_attempts", "SELECT"),
            # Ordinary tables keep DML (TRUNCATE is never granted by default privileges).
            ("webhook_endpoints", "SELECT"),
            ("webhook_endpoints", "INSERT"),
            ("webhook_endpoints", "UPDATE"),
            ("webhook_endpoints", "DELETE"),
        }

        # As the app role: audit rows cannot be changed, nor removed through their user (ADR-051).
        with engine.connect() as conn, conn.begin():
            user_id = conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, is_active, created_at) "
                    "VALUES (gen_random_uuid(), 'cascade@example.com', 'x', true, now()) "
                    "RETURNING id"
                )
            ).scalar_one()
            conn.execute(
                text(
                    "INSERT INTO audit_logs (id, user_id, action, resource_type, resource_id, "
                    "actor_type, details, created_at) VALUES (gen_random_uuid(), :u, "
                    "'endpoint.created', 'endpoint', gen_random_uuid(), 'session', '{}', now())"
                ),
                {"u": user_id},
            )
            conn.execute(text(f'SET LOCAL ROLE "{role}"'))
            with pytest.raises(ProgrammingError, match="permission denied"):
                with conn.begin_nested():
                    conn.execute(text("UPDATE audit_logs SET action = 'forged'"))
            with pytest.raises(ProgrammingError, match="permission denied"):
                with conn.begin_nested():
                    conn.execute(text("DELETE FROM users"))
            for function in (  # sweeper only
                "delete_old_audit_logs",
                "delete_ended_sessions",
                "delete_revoked_keys",
            ):
                with pytest.raises(ProgrammingError, match="permission denied"):
                    with conn.begin_nested():
                        conn.execute(text(f"SELECT {function}(1)"))
            conn.execute(text("RESET ROLE"))
            conn.execute(text("DELETE FROM users WHERE id = :u"), {"u": user_id})
            remaining = conn.execute(text("SELECT count(*) FROM audit_logs")).scalar_one()
        assert remaining == 0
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


def test_deployed_migration_without_every_role_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    config = _config(monkeypatch, scratch_database_url)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MIGRATION_APP_ROLE", "app")

    with pytest.raises(RuntimeError, match="MIGRATION_WORKER_ROLE"):
        command.upgrade(config, "head")

    engine = create_migration_engine(scratch_database_url)
    try:
        assert inspect(engine).get_table_names() == []
    finally:
        engine.dispose()


def test_deployed_migrations_cannot_be_exported_as_sql(monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config(monkeypatch, "postgresql://u:p@db/wg")
    config.output_buffer = io.StringIO()
    monkeypatch.setenv("APP_ENV", "staging")

    with pytest.raises(RuntimeError, match="--sql"):
        command.upgrade(config, "head", sql=True)

    assert config.output_buffer.getvalue() == ""


def test_outbox_claim_columns_backfill_existing_records(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    from tests.integration.seeding import seed_captures

    config = _config(monkeypatch, scratch_database_url)
    command.upgrade(config, "head")
    seed_captures(scratch_database_url, 2)
    command.downgrade(config, "0007")  # records now predate the claim columns
    engine = create_migration_engine(scratch_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(text("UPDATE outbox SET created_at = created_at - interval '1 hour'"))
        command.upgrade(config, "0008")
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT available_at = created_at, claim_token IS NULL,"
                    " publish_attempts, last_publish_error IS NULL FROM outbox"
                )
            ).all()
    finally:
        engine.dispose()

    assert [tuple(r) for r in rows] == [(True, True, 0, True)] * 2


def test_dispatcher_role_can_dispatch_but_not_read_tenant_data(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    import uuid

    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import sessionmaker

    from app.common.config import AppEnv, Settings
    from app.db.engine import create_sync_db_engine
    from app.workers.dispatcher import OutboxDispatcher
    from tests.integration.seeding import seed_captures

    role, password = f"wg_disp_{uuid.uuid4().hex[:8]}", uuid.uuid4().hex
    config = _config(monkeypatch, scratch_database_url)
    monkeypatch.setenv("MIGRATION_DISPATCHER_ROLE", role)
    admin = create_migration_engine(scratch_database_url)
    with admin.begin() as conn:  # mirrors 01-roles.sh: login, no default privileges
        conn.execute(text(f"CREATE ROLE \"{role}\" LOGIN PASSWORD '{password}'"))
    role_url = make_url(scratch_database_url).set(username=role, password=password)
    dispatcher_engine = create_sync_db_engine(
        Settings(app_env=AppEnv.TEST, database_url=role_url.render_as_string(False))
    )
    try:
        command.upgrade(config, "head")
        command.upgrade(config, "head")  # idempotent on a re-run
        [event_id] = seed_captures(scratch_database_url, 1)

        published: list[uuid.UUID] = []
        sessions = sessionmaker(dispatcher_engine, expire_on_commit=False)
        dispatcher = OutboxDispatcher(sessions, published.append, tenant_limit=1)
        assert dispatcher.dispatch_once().published == 1
        assert published == [event_id]
        assert not dispatcher.dispatch_once().held_back

        denied = [
            "SELECT body FROM webhook_events",
            "SELECT headers FROM webhook_events",
            "SELECT id FROM endpoint_signing_secrets",
            "SELECT id FROM endpoint_verification_secrets",
            "SELECT destination_url FROM webhook_endpoints",
            "SELECT email FROM users",
            "SELECT last_publish_error FROM outbox",
            "UPDATE webhook_events SET status = 'dead'",
            "UPDATE webhook_endpoints SET paused_at = now()",
            "INSERT INTO outbox (id, user_id, event_id, created_at, available_at)"
            " VALUES (gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), now(), now())",
            "DELETE FROM outbox",
            "UPDATE outbox SET event_id = gen_random_uuid()",
            "TRUNCATE outbox",
        ]
        for statement in denied:
            with dispatcher_engine.connect() as conn:
                with pytest.raises(ProgrammingError, match="permission denied"):
                    conn.execute(text(statement))
    finally:
        dispatcher_engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP OWNED BY "{role}"'))
            conn.execute(text(f'DROP ROLE "{role}"'))
        admin.dispose()


def test_migrations_reject_invalid_dispatcher_role_name(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    config = _config(monkeypatch, scratch_database_url)
    monkeypatch.setenv("MIGRATION_DISPATCHER_ROLE", 'x"; DROP TABLE outbox; --')

    with pytest.raises(ValueError, match="MIGRATION_DISPATCHER_ROLE"):
        command.upgrade(config, "head")


def test_delivery_state_columns_upgrade_and_downgrade_existing_events(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    from sqlalchemy.exc import DBAPIError, IntegrityError

    from tests.integration.seeding import seed_captures

    config = _config(monkeypatch, scratch_database_url)
    command.upgrade(config, "head")
    seed_captures(scratch_database_url, 2)
    command.downgrade(config, "0008")  # events now predate the delivery state
    command.upgrade(config, "0009")
    engine = create_migration_engine(scratch_database_url)
    try:
        with engine.begin() as conn:
            rows = conn.execute(
                text(
                    "SELECT status, current_generation, attempt_count, next_attempt_at,"
                    " claim_token, lease_expires_at FROM webhook_events"
                )
            ).all()
            conn.execute(text("UPDATE webhook_events SET status = 'delivered'"))
        assert [tuple(r) for r in rows] == [("pending", 1, 0, None, None, None)] * 2

        # The old schema cannot represent a delivered event: refuse, never rewrite state.
        with pytest.raises(IntegrityError, match="ck_webhook_events_status_known"):
            command.downgrade(config, "0008")
        with engine.connect() as conn:
            version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert version == "0009"

        # Pending again, but with an attempt used: dropping the count would lose history.
        with engine.begin() as conn:
            conn.execute(text("UPDATE webhook_events SET status = 'pending', attempt_count = 1"))
        with pytest.raises(DBAPIError, match="refusing to downgrade"):
            command.downgrade(config, "0008")
    finally:
        engine.dispose()


def test_attempts_are_never_dropped_by_a_downgrade(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    from sqlalchemy.exc import DBAPIError

    from tests.integration.seeding import seed_captures

    config = _config(monkeypatch, scratch_database_url)
    command.upgrade(config, "head")
    seed_captures(scratch_database_url, 1)
    engine = create_migration_engine(scratch_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO delivery_attempts (id, user_id, event_id, generation,"
                    " attempt_number, status, started_at)"
                    " SELECT gen_random_uuid(), user_id, id, 1, 1, 'started', now()"
                    " FROM webhook_events"
                )
            )
        with pytest.raises(DBAPIError, match="refusing to downgrade"):
            command.downgrade(config, "0010")
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM delivery_attempts"))
        command.downgrade(config, "0010")
        command.upgrade(config, "head")  # with an event and an outbox record present
    finally:
        engine.dispose()


SEED_SIGNING_SECRET = """
    INSERT INTO endpoint_signing_secrets (id, user_id, endpoint_id, key_id, ciphertext, created_at)
    SELECT gen_random_uuid(), user_id, id, 'k1', decode(repeat('00', 60), 'hex'), now()
    FROM webhook_endpoints
"""


def test_signing_secrets_migration_refuses_to_drop_secrets(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    from sqlalchemy.exc import IntegrityError

    from tests.integration.seeding import seed_captures

    config = _config(monkeypatch, scratch_database_url)
    command.upgrade(config, "head")
    seed_captures(scratch_database_url, 1)
    engine = create_migration_engine(scratch_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(text(SEED_SIGNING_SECRET))
        with pytest.raises(IntegrityError, match="uq_endpoint_signing_secrets_current"):
            with engine.begin() as conn:  # only one current secret per endpoint
                conn.execute(text(SEED_SIGNING_SECRET))
        with pytest.raises(Exception, match="refusing to downgrade"):
            command.downgrade(config, "0013")
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM webhook_endpoints"))  # takes its secrets along
        command.downgrade(config, "0013")
        command.upgrade(config, "head")
    finally:
        engine.dispose()


SEED_VERIFICATION_SECRET = """
    INSERT INTO endpoint_verification_secrets
        (id, user_id, endpoint_id, provider, key_id, ciphertext, created_at)
    SELECT gen_random_uuid(), user_id, id, 'github', 'k1', decode(repeat('00', 44), 'hex'), now()
    FROM webhook_endpoints
"""


def test_verification_migration_keeps_events_and_refuses_to_drop_secrets(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    from sqlalchemy.exc import IntegrityError

    from tests.integration.seeding import seed_captures

    config = _config(monkeypatch, scratch_database_url)
    command.upgrade(config, "head")
    seed_captures(scratch_database_url, 1)
    engine = create_migration_engine(scratch_database_url)
    try:
        command.downgrade(config, "0014")
        command.upgrade(config, "head")  # with an event stored before the column existed
        with engine.begin() as conn:
            found = conn.execute(text("SELECT signature_verified FROM webhook_events"))
            assert found.scalars().all() == [False]
            conn.execute(text(SEED_VERIFICATION_SECRET))
        for statement, constraint in (
            (SEED_VERIFICATION_SECRET, "uq_endpoint_verification_secrets_current"),
            ("UPDATE endpoint_verification_secrets SET provider = 'x'", "provider_known"),
            (
                "UPDATE endpoint_verification_secrets SET last_rejected_at = now()",
                "rejection_has_reason",
            ),
            (
                "UPDATE endpoint_verification_secrets"
                " SET last_rejected_at = now(), last_rejection_reason = 'verified'",
                "rejection_reason_known",
            ),
        ):
            with pytest.raises(IntegrityError, match=constraint):
                with engine.begin() as conn:
                    conn.execute(text(statement))
        with pytest.raises(Exception, match="refusing to downgrade"):
            command.downgrade(config, "0014")
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM webhook_endpoints"))  # takes its secrets along
        command.downgrade(config, "0014")
        command.upgrade(config, "head")
    finally:
        engine.dispose()


def test_worker_role_can_deliver_but_not_read_secrets_or_erase_history(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    import uuid
    from datetime import timedelta

    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session

    from app.common.config import AppEnv, Settings
    from app.db.engine import create_sync_db_engine
    from app.modules.delivery.claims import ClaimRefusal, DeliveryClaim, DeliveryClaimer
    from app.modules.delivery.forwarding import AttemptResult
    from app.modules.events.models import EventStatus
    from app.workers.delivery import check_database
    from tests.integration.seeding import seed_captures

    role, password = f"wg_worker_{uuid.uuid4().hex[:8]}", uuid.uuid4().hex
    config = _config(monkeypatch, scratch_database_url)
    monkeypatch.setenv("MIGRATION_WORKER_ROLE", role)
    admin = create_migration_engine(scratch_database_url)
    with admin.begin() as conn:  # mirrors 01-roles.sh: login, no default privileges
        conn.execute(text(f"CREATE ROLE \"{role}\" LOGIN PASSWORD '{password}'"))
    role_url = make_url(scratch_database_url).set(username=role, password=password)
    worker_engine = create_sync_db_engine(
        Settings(app_env=AppEnv.TEST, database_url=role_url.render_as_string(False))
    )
    try:
        command.upgrade(config, "0008")  # a no-op grant before the columns exist
        command.upgrade(config, "head")
        settings = Settings(app_env=AppEnv.TEST, database_url=role_url.render_as_string(False))
        check_database(settings)
        with admin.begin() as conn:
            conn.execute(text(f'REVOKE UPDATE (claim_token) ON webhook_events FROM "{role}"'))
            conn.execute(text(f'GRANT SELECT, DELETE ON webhook_events TO "{role}"'))
        with pytest.raises(SystemExit):  # one missing column grant is enough
            check_database(settings)
        command.upgrade(config, "head")  # restores the grants and removes the extra ones
        check_database(settings)
        [event_id] = seed_captures(scratch_database_url, 1)
        with admin.begin() as conn:
            conn.execute(text(SEED_SIGNING_SECRET))

        # Every write path: claim, load, release, claim again, settle, lose, cancel.
        with Session(worker_engine) as session:
            claimer = DeliveryClaimer(session)

            def claim(lease: int = 60) -> DeliveryClaim | ClaimRefusal:
                return claimer.claim(event_id, uuid.uuid4(), timedelta(seconds=lease), 1, 1)

            claimed = claim()
            assert isinstance(claimed, DeliveryClaim)
            webhook = claimer.load_request(claimed)
            assert webhook.body == b"{}" and len(webhook.signing_secrets) == 1
            assert claimer.release(claimed, "proxy_unavailable", timedelta(0)) is True
            claimed = claim()
            assert isinstance(claimed, DeliveryClaim)
            failed = AttemptResult(
                duration_ms=1,
                error_type="http_status",
                http_status_code=500,
                response_headers=(("a", "b"),),
                response_body_excerpt="x",
            )
            assert claimer.settle(claimed, failed, timedelta(0)) is EventStatus.RETRY_SCHEDULED
            session.commit()
            assert isinstance(claim(lease=-1), DeliveryClaim)
            session.commit()
            with admin.begin() as conn:
                conn.execute(text("UPDATE webhook_endpoints SET deleted_at = now()"))
            assert claim() is ClaimRefusal.CANCELLED
            session.commit()

        denied = [
            "SELECT capture_token_hash FROM webhook_endpoints",
            "SELECT email FROM users",
            "SELECT password_hash FROM users",
            "UPDATE users SET is_active = true",
            "SELECT id FROM outbox",
            "SELECT dedupe_key FROM webhook_events",
            "SELECT response_body_excerpt FROM delivery_attempts",
            "UPDATE delivery_attempts SET attempt_number = 9",
            "UPDATE delivery_attempts SET user_id = gen_random_uuid()",
            "DELETE FROM delivery_attempts",
            "UPDATE webhook_events SET user_id = gen_random_uuid()",
            "UPDATE webhook_events SET body = ''",
            "UPDATE webhook_events SET current_generation = 2",
            "UPDATE webhook_endpoints SET paused_at = NULL",
            "DELETE FROM webhook_events",
            "TRUNCATE webhook_events",
            "SELECT created_at FROM endpoint_signing_secrets",
            "UPDATE endpoint_signing_secrets SET expires_at = NULL",
            "DELETE FROM endpoint_signing_secrets",
            "SELECT id FROM endpoint_verification_secrets",
        ]
        for statement in denied:
            with worker_engine.connect() as conn:
                with pytest.raises(ProgrammingError, match="permission denied"):
                    conn.execute(text(statement))
    finally:
        worker_engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP OWNED BY "{role}"'))
            conn.execute(text(f'DROP ROLE "{role}"'))
        admin.dispose()


def test_sweeper_role_can_requeue_but_change_or_read_nothing_else(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str, tmp_path: Path
) -> None:
    import uuid

    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import sessionmaker

    from app.common.config import AppEnv, Settings
    from app.db.engine import create_sync_db_engine
    from app.workers.sweeper import Sweeper
    from tests.integration.seeding import seed_captures

    role, password = f"wg_sweep_{uuid.uuid4().hex[:8]}", uuid.uuid4().hex
    config = _config(monkeypatch, scratch_database_url)
    monkeypatch.setenv("MIGRATION_SWEEPER_ROLE", role)
    admin = create_migration_engine(scratch_database_url)
    with admin.begin() as conn:  # mirrors 01-roles.sh: login, no default privileges
        conn.execute(text(f"CREATE ROLE \"{role}\" LOGIN PASSWORD '{password}'"))
    role_url = make_url(scratch_database_url).set(username=role, password=password)
    engine = create_sync_db_engine(
        Settings(app_env=AppEnv.TEST, database_url=role_url.render_as_string(False))
    )
    try:
        command.upgrade(config, "0005")  # a no-op grant before the tables exist
        command.upgrade(config, "head")
        with admin.begin() as conn:
            conn.execute(text(f'GRANT DELETE ON outbox TO "{role}"'))
        command.upgrade(config, "head")  # removes the extra grant
        seed_captures(scratch_database_url, 1)
        with admin.begin() as conn:
            conn.execute(
                text(
                    "UPDATE outbox SET created_at = now() - interval '1 hour',"
                    " published_at = now() - interval '1 hour'"
                )
            )

        sessions = sessionmaker(engine, expire_on_commit=False)
        sweeper = Sweeper(sessions, heartbeat_path=tmp_path / "beat")
        assert sweeper.sweep_once() == 1
        with admin.begin() as conn:
            conn.execute(text("UPDATE webhook_events SET received_at = now() - interval '31 days'"))
            conn.execute(text("UPDATE audit_logs SET created_at = now() - interval '2 years'"))
        assert sweeper.purge() == 1  # with its outbox records, which the role cannot delete itself
        sweeper.clean_up()  # through functions, which delete nothing younger (ADR-051)
        with admin.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM audit_logs")).scalar_one() == 0

        denied = [
            "SELECT body FROM webhook_events",
            "SELECT headers FROM webhook_events",
            "SELECT id FROM endpoint_signing_secrets",
            "SELECT id FROM endpoint_verification_secrets",
            "UPDATE webhook_events SET status = 'pending'",
            "SELECT destination_url FROM webhook_endpoints",
            "UPDATE webhook_endpoints SET paused_at = NULL",
            "SELECT email FROM users",
            "SELECT last_publish_error FROM outbox",
            "INSERT INTO outbox (id, user_id, event_id, available_at) VALUES"
            " (gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), now())",
            "SELECT id FROM delivery_attempts",
            "UPDATE outbox SET published_at = NULL",
            "DELETE FROM outbox",
            "TRUNCATE outbox",
            "SELECT id FROM audit_logs",
            "DELETE FROM audit_logs",
            "SELECT token_hash FROM user_sessions",
            "DELETE FROM user_sessions",
            "SELECT key_hash FROM api_keys",
            "DELETE FROM api_keys",
        ]
        for statement in denied:
            with engine.connect() as conn:
                with pytest.raises(ProgrammingError, match="permission denied"):
                    conn.execute(text(statement))
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP OWNED BY "{role}"'))
            conn.execute(text(f'DROP ROLE "{role}"'))
        admin.dispose()


def test_monitor_role_reads_state_only(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    import uuid

    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session

    from app.common.config import AppEnv, Settings
    from app.db.engine import create_sync_db_engine
    from app.modules.monitoring.state import DeliveryStateReader
    from tests.integration.seeding import seed_captures

    role, password = f"wg_mon_{uuid.uuid4().hex[:8]}", uuid.uuid4().hex
    config = _config(monkeypatch, scratch_database_url)
    monkeypatch.setenv("MIGRATION_MONITOR_ROLE", role)
    admin = create_migration_engine(scratch_database_url)
    with admin.begin() as conn:  # mirrors 01-roles.sh: login, no default privileges
        conn.execute(text(f"CREATE ROLE \"{role}\" LOGIN PASSWORD '{password}'"))
    role_url = make_url(scratch_database_url).set(username=role, password=password)
    engine = create_sync_db_engine(
        Settings(app_env=AppEnv.TEST, database_url=role_url.render_as_string(False))
    )
    try:
        command.upgrade(config, "0010")  # a no-op grant before the tables exist
        command.upgrade(config, "head")
        with admin.begin() as conn:
            conn.execute(text(f'GRANT SELECT ON users TO "{role}"'))
        command.upgrade(config, "head")  # removes the extra grant
        seed_captures(scratch_database_url, 1)

        with Session(engine) as session:
            assert DeliveryStateReader(session).read().due["pending"] == 1

        denied = [
            "SELECT body FROM webhook_events",
            "SELECT headers FROM webhook_events",
            "SELECT query_string FROM webhook_events",
            "SELECT last_error FROM webhook_events",
            "SELECT destination_url FROM webhook_endpoints",
            "SELECT capture_token_hash FROM webhook_endpoints",
            "SELECT email FROM users",
            "SELECT response_body_excerpt FROM delivery_attempts",
            "SELECT id FROM endpoint_signing_secrets",
            "SELECT id FROM endpoint_verification_secrets",
            "SELECT id FROM audit_logs",
            "SELECT id FROM user_sessions",
            "SELECT id FROM api_keys",
            "UPDATE webhook_events SET status = 'pending'",
            "INSERT INTO outbox (id, user_id, event_id) VALUES"
            " (gen_random_uuid(), gen_random_uuid(), gen_random_uuid())",
            "DELETE FROM outbox",
            "DELETE FROM delivery_attempts",
        ]
        for statement in denied:
            with engine.connect() as conn:
                with pytest.raises(ProgrammingError, match="permission denied"):
                    conn.execute(text(statement))
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP OWNED BY "{role}"'))
            conn.execute(text(f'DROP ROLE "{role}"'))
        admin.dispose()


@pytest.mark.parametrize(
    "setting", ["MIGRATION_WORKER_ROLE", "MIGRATION_SWEEPER_ROLE", "MIGRATION_MONITOR_ROLE"]
)
def test_migrations_reject_invalid_system_role_names(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str, setting: str
) -> None:
    config = _config(monkeypatch, scratch_database_url)
    monkeypatch.setenv(setting, 'x"; DROP TABLE outbox; --')

    with pytest.raises(ValueError, match=setting):
        command.upgrade(config, "head")
