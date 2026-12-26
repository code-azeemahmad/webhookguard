"""The shared Redis ACL rules stay least-privilege (ADR-023)."""

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from app.common.rate_limits import KEY_PREFIX as RATE_LIMIT_PREFIX
from app.workers.celery_app import KEY_PREFIX
from tests.redis_acl import ACL_RULES_PATH, load_acl_rules


def test_expected_users_only() -> None:
    assert set(load_acl_rules()) == {"wg_api", "wg_worker", "wg_dispatcher"}


def test_api_user_may_only_count_requests() -> None:
    commands = ["+ping", "+multi", "+exec", "+incrby", "+expire"]
    assert load_acl_rules()["wg_api"] == [f"~{RATE_LIMIT_PREFIX}*", *commands]


def test_worker_user_is_limited_to_the_celery_prefix() -> None:
    rules = load_acl_rules()["wg_worker"]
    assert [r for r in rules if r.startswith(("~", "%", "allkeys"))] == [f"~{KEY_PREFIX}*"]
    assert "-@dangerous" in rules
    assert "-@scripting" in rules
    assert rules.index("+@all") < rules.index("-@dangerous") < rules.index("-@scripting")


def test_worker_scripting_exceptions_are_exactly_what_kombu_needs() -> None:
    rules = load_acl_rules()["wg_worker"]
    after_deny = rules[rules.index("-@scripting") + 1 :]
    assert after_deny[:2] == ["+evalsha", "+script|load"]
    assert [r for r in after_deny if r.startswith("+")] == ["+evalsha", "+script|load"]


def test_worker_cannot_enumerate_keys_or_switch_database() -> None:
    rules = load_acl_rules()["wg_worker"]
    for denied in ("-scan", "-randomkey", "-dbsize", "-select", "-pubsub"):
        assert denied in rules


def test_dispatcher_may_only_push_to_the_queue() -> None:
    # Write-only access to the one queue key; no categories, no reads, no scripting.
    assert load_acl_rules()["wg_dispatcher"] == ["%W~wg:celery:deliveries", "+ping", "+lpush"]


@pytest.mark.parametrize("line", ["wg_x (+ping", "wg_x +ping)"])
def test_unbalanced_selectors_are_rejected(tmp_path: Path, line: str) -> None:
    path = tmp_path / "acl.rules"
    path.write_text(line + "\n", encoding="ascii")
    with pytest.raises(ValueError, match="unbalanced"):
        load_acl_rules(path)


def test_inline_comments_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "acl.rules"
    path.write_text("wg_api +ping # readiness\n", encoding="ascii")
    with pytest.raises(ValueError, match="inline comments"):
        load_acl_rules(path)


ENTRYPOINT = ACL_RULES_PATH.parent / "entrypoint.sh"
PASSWORDS = {
    "WG_REDIS_API_PASSWORD": "api-pw-zz9",
    "WG_REDIS_WORKER_PASSWORD": "worker pw zz9",
    "WG_REDIS_DISPATCHER_PASSWORD": "dispatcher-pw-zz9",
}


def _render(
    tmp_path: Path, rules: Path = ACL_RULES_PATH, **env: str
) -> subprocess.CompletedProcess[str]:
    """Run the real entrypoint with a stub redis-server that only records its argv."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / "redis-server"
    stub.write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/argv\n', encoding="ascii")
    stub.chmod(0o755)
    return subprocess.run(  # noqa: S603  # fixed script, test-controlled env
        ["/bin/sh", str(ENTRYPOINT)],
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "WG_REDIS_ACL_RULES": str(rules),
            "WG_REDIS_CONF": str(tmp_path / "redis.conf"),
            "WG_REDIS_ACL_FILE": str(tmp_path / "users.acl"),
            **PASSWORDS,
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.skipif(shutil.which("sha256sum") is None, reason="needs coreutils sha256sum")
def test_entrypoint_renders_hashed_users_with_default_disabled(tmp_path: Path) -> None:
    result = _render(tmp_path)

    assert result.returncode == 0, result.stderr
    acl = (tmp_path / "users.acl").read_text(encoding="ascii").splitlines()
    assert acl[0] == "user default off resetpass resetkeys resetchannels -@all"
    worker_hash = hashlib.sha256(PASSWORDS["WG_REDIS_WORKER_PASSWORD"].encode()).hexdigest()
    rules = " ".join(load_acl_rules()["wg_worker"])
    assert f"user wg_worker reset on #{worker_hash} {rules}" in acl
    rendered = "\n".join(acl) + (tmp_path / "redis.conf").read_text(encoding="ascii")
    for password in PASSWORDS.values():
        assert password not in rendered
    conf = (tmp_path / "redis.conf").read_text(encoding="ascii")
    assert "maxmemory 64mb" in conf and "maxmemory-policy noeviction" in conf
    assert (tmp_path / "argv").read_text(encoding="ascii").strip() == str(tmp_path / "redis.conf")
    assert oct((tmp_path / "users.acl").stat().st_mode & 0o777) == "0o600"


@pytest.mark.parametrize(
    ("rules_text", "env", "error"),
    [
        ("wg_api +ping # readiness\n", {}, "inline comments"),
        ("api +ping\n", {}, "invalid user name"),
        ("wg_api_x +ping\n", {}, "invalid user name"),
        ("wg_api +ping\n", {"WG_REDIS_API_PASSWORD": ""}, "WG_REDIS_API_PASSWORD is not set"),
        ("wg_api +ping\n", {"WG_REDIS_MAXMEMORY": "64mb; x"}, "invalid WG_REDIS_MAXMEMORY"),
    ],
)
def test_entrypoint_fails_closed(
    tmp_path: Path, rules_text: str, env: dict[str, str], error: str
) -> None:
    rules = tmp_path / "acl.rules"
    rules.write_text(rules_text, encoding="ascii")

    result = _render(tmp_path, rules, **env)

    assert result.returncode != 0
    assert error in result.stderr
    assert not (tmp_path / "argv").exists()
    for password in PASSWORDS.values():
        assert password not in result.stderr


@pytest.mark.parametrize("user", ["wg_api", "wg_worker", "wg_dispatcher"])
def test_no_user_gets_channels_passwords_or_extra_users(user: str) -> None:
    for rule in load_acl_rules()[user]:
        assert not rule.startswith(("&", ">", "<", "#", "!", "nopass", "allchannels", "on", "off"))
        assert rule not in {"allcommands", "+@dangerous", "+@admin", "+@scripting", "+eval"}
