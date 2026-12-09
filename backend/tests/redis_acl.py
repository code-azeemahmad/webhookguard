"""Load the Redis ACL rules shared with Compose (infrastructure/redis/acl.rules).

Tests apply the same rules to the test Redis with ``ACL SETUSER``, so they exercise the
permissions the deployed stack uses.
"""

import secrets
from pathlib import Path

from redis import Redis

ACL_RULES_PATH = Path(__file__).resolve().parents[2] / "infrastructure" / "redis" / "acl.rules"


def load_acl_rules(path: Path = ACL_RULES_PATH) -> dict[str, list[str]]:
    users: dict[str, list[str]] = {}
    for raw in path.read_text(encoding="ascii").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "#" in line:
            # Same rule as infrastructure/redis/entrypoint.sh: "#<hex>" would be a password hash.
            raise ValueError("inline comments are not allowed in acl.rules")
        name, *rules = line.split()
        if name in users:
            raise ValueError(f"duplicate ACL user {name}")
        users[name] = rules
    return users


def apply_acl_rules(admin: Redis, host: str, port: int, db: int = 0) -> dict[str, str]:
    """Create every user with a random password; return ``{user: redis_url}``."""
    urls: dict[str, str] = {}
    for name, rules in load_acl_rules().items():
        password = secrets.token_urlsafe(24)
        admin.execute_command(  # type: ignore[no-untyped-call]  # redis-py leaves it untyped
            "ACL", "SETUSER", name, "reset", "on", f">{password}", *rules
        )
        urls[name] = f"redis://{name}:{password}@{host}:{port}/{db}"
    return urls
