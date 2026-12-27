"""Audit details for endpoint changes (ADR-019): destination URL values are never stored."""

import json

from app.modules.endpoints.audit import EndpointSettings, changed_details, created_details

SECRET = "s3cr3t"
BEFORE = EndpointSettings(
    name="Stripe",
    destination_url=f"https://old.example.com/h?token={SECRET}",
    max_attempts=8,
    timeout_seconds=10,
    dedupe_strategy="none",
    dedupe_header=None,
    hidden_fields=["taxId"],
)


def test_created_details_record_destination_host_only() -> None:
    details = created_details(BEFORE)

    assert details == {
        "name": "Stripe",
        "destination_host": "old.example.com",
        "max_attempts": 8,
        "timeout_seconds": 10,
        "dedupe_strategy": "none",
        "dedupe_header": None,
        "hidden_fields": ["taxId"],
    }
    assert SECRET not in json.dumps(details)


def test_changed_details_list_old_and_new_values_for_non_secret_fields() -> None:
    after = EndpointSettings(
        name="Stripe live",
        destination_url=BEFORE.destination_url,
        max_attempts=3,
        timeout_seconds=10,
        dedupe_strategy="header",
        dedupe_header="idempotency-key",
        hidden_fields=[],
    )

    assert changed_details(BEFORE, after) == {
        "changes": {
            "name": {"old": "Stripe", "new": "Stripe live"},
            "max_attempts": {"old": 8, "new": 3},
            "dedupe_strategy": {"old": "none", "new": "header"},
            "dedupe_header": {"old": None, "new": "idempotency-key"},
            "hidden_fields": {"old": ["taxId"], "new": []},
        }
    }


def test_changed_destination_records_only_that_it_changed_and_the_new_host() -> None:
    after = EndpointSettings(
        name=BEFORE.name,
        destination_url=f"https://new.example.com:8443/h?token={SECRET}2",
        max_attempts=BEFORE.max_attempts,
        timeout_seconds=BEFORE.timeout_seconds,
        dedupe_strategy=BEFORE.dedupe_strategy,
        dedupe_header=BEFORE.dedupe_header,
        hidden_fields=BEFORE.hidden_fields,
    )

    details = changed_details(BEFORE, after)

    assert details == {
        "changes": {"destination_url": {"changed": True, "new_host": "new.example.com"}}
    }
    assert SECRET not in json.dumps(details)


def test_no_changes_give_empty_details() -> None:
    assert changed_details(BEFORE, BEFORE) == {}
