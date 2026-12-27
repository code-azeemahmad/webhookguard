"""Upgrading a database that is in use must keep its data (T063)."""

# ruff: noqa: S608 - SQL from the constants below only

from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, text

from app.db.engine import create_migration_engine
from tests.integration.conftest import BACKEND_ROOT

pytestmark = pytest.mark.integration

# Fixed: the statements below fit this revision, and every later migration runs on their rows.
# When a migration adds a table, add a second step for that revision instead of changing this one.
SEEDED_AT = "0015"
USER = "'00000000-0000-0000-0000-000000000001'"
ENDPOINT = "'00000000-0000-0000-0000-000000000002'"
KEY = "'00000000-0000-0000-0000-000000000003'"
HASH = "decode(repeat('ab', 32), 'hex')"
CIPHERTEXT = "decode(repeat('cd', 60), 'hex')"
SEED = (
    f"INSERT INTO users (id, email, password_hash) VALUES ({USER}, 'a@example.com', 'x')",
    f"""INSERT INTO user_sessions (id, user_id, token_hash, created_at, last_seen_at, expires_at)
        VALUES (gen_random_uuid(), {USER}, {HASH}, now(), now(), now() + interval '1 day')""",
    f"""INSERT INTO api_keys (id, user_id, name, key_prefix, key_hash, created_at)
        VALUES ({KEY}, {USER}, 'CI', 'wgk_12345678', {HASH}, now())""",
    f"""INSERT INTO webhook_endpoints (id, user_id, name, capture_token_hash, capture_token_prefix,
            destination_url, max_attempts, timeout_seconds, created_at, updated_at,
            dedupe_strategy, dedupe_header)
        VALUES ({ENDPOINT}, {USER}, 'Orders', {HASH}, 'wgc_12345678',
            'https://r.example.com/h', 5, 10, now(), now(), 'header', 'X-Id')""",
    f"""INSERT INTO endpoint_signing_secrets (id, user_id, endpoint_id, key_id, ciphertext,
            created_at)
        VALUES (gen_random_uuid(), {USER}, {ENDPOINT}, 'k1', {CIPHERTEXT}, now())""",
    f"""INSERT INTO endpoint_verification_secrets (id, user_id, endpoint_id, provider, key_id,
            ciphertext, created_at)
        VALUES (gen_random_uuid(), {USER}, {ENDPOINT}, 'stripe', 'k1', {CIPHERTEXT}, now())""",
    # One event in each state.
    f"""INSERT INTO webhook_events (id, user_id, endpoint_id, method, query_string, headers, body,
            content_type, status, received_at, created_at, dedupe_key, dedupe_outcome,
            attempt_count, next_attempt_at, claim_token, lease_expires_at, delivered_at, last_error)
        SELECT gen_random_uuid(), {USER}, {ENDPOINT}, 'POST', 'a=1', '[["x-id", "1"]]', '\\x00ff',
            'text/plain', status, now(), now(), status, 'keyed', 1,
            CASE status WHEN 'retry_scheduled' THEN now() END,
            CASE status WHEN 'processing' THEN gen_random_uuid() END,
            CASE status WHEN 'processing' THEN now() END,
            CASE status WHEN 'delivered' THEN now() END,
            CASE status WHEN 'dead' THEN 'http_500' END
        FROM unnest(ARRAY['pending', 'processing', 'retry_scheduled', 'delivered', 'dead',
            'cancelled']) AS status""",
    f"""INSERT INTO outbox (id, user_id, event_id, created_at, published_at)
        SELECT gen_random_uuid(), {USER}, id, now(), CASE status WHEN 'pending' THEN NULL
            ELSE now() END FROM webhook_events""",
    f"""INSERT INTO delivery_attempts (id, user_id, event_id, generation, attempt_number, status,
            http_status_code, duration_ms, response_headers, response_body_excerpt, started_at,
            completed_at)
        SELECT gen_random_uuid(), {USER}, id, 1, 1, 'failed', 500, 12, '[]', 'no', now(), now()
        FROM webhook_events WHERE status IN ('dead', 'retry_scheduled')""",
    f"""INSERT INTO audit_logs (id, user_id, action, resource_type, resource_id, actor_type,
            actor_api_key_id, actor_api_key_prefix, details, created_at)
        VALUES (gen_random_uuid(), {USER}, 'endpoint.updated', 'endpoint', {ENDPOINT}, 'api_key',
            {KEY}, 'wgk_12345678', '{{"name": 1}}', now())""",
)


def _rows(engine: Engine) -> dict[str, dict[str, dict[str, Any]]]:
    """``{table: {id: row}}`` for every table except Alembic's own."""
    with engine.connect() as conn:
        tables = conn.scalars(
            text(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = 'public' AND table_name <> 'alembic_version'"
            )
        ).all()
        return {
            table: {
                row["id"]: row for row in conn.scalars(text(f'SELECT to_jsonb(t) FROM "{table}" t'))
            }
            for table in tables
        }


def test_upgrade_keeps_existing_data(
    monkeypatch: pytest.MonkeyPatch, scratch_database_url: str
) -> None:
    monkeypatch.setenv("MIGRATION_DATABASE_URL", scratch_database_url)
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.attributes["configure_logger"] = False
    engine = create_migration_engine(scratch_database_url)
    try:
        command.upgrade(config, SEEDED_AT)
        with engine.begin() as conn:
            for statement in SEED:
                conn.exec_driver_sql(statement)
        before = _rows(engine)
        assert all(before.values()), "every table needs a row"

        command.upgrade(config, "head")
        after = _rows(engine)
    finally:
        engine.dispose()

    for table, rows in before.items():
        assert after[table].keys() == rows.keys(), table
        for key, row in rows.items():
            # New columns are fine; the old ones keep their values.
            assert {column: after[table][key].get(column) for column in row} == row, table
