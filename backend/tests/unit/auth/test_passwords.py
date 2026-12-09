import asyncio
import threading

import pytest
from argon2 import PasswordHasher
from argon2.profiles import RFC_9106_LOW_MEMORY

from app.common.errors import AppError
from app.modules.auth import passwords
from app.modules.auth.passwords import (
    burn_dummy_verification,
    hash_password,
    needs_rehash,
    verify_password,
)

PASSWORD = "correct horse battery staple"


async def test_hash_is_argon2id_and_never_contains_password() -> None:
    hashed = await hash_password(PASSWORD)

    assert hashed.startswith("$argon2id$")
    assert PASSWORD not in hashed


async def test_hashes_are_salted() -> None:
    assert await hash_password(PASSWORD) != await hash_password(PASSWORD)


async def test_verify_accepts_correct_and_rejects_wrong_password() -> None:
    hashed = await hash_password(PASSWORD)

    assert await verify_password(hashed, PASSWORD) is True
    assert await verify_password(hashed, PASSWORD + "x") is False


@pytest.mark.parametrize("bad_hash", ["", "not-a-hash", "$argon2id$v=19$m=1,t=1,p=1$xx$yy"])
async def test_verify_returns_false_for_malformed_hashes(bad_hash: str) -> None:
    assert await verify_password(bad_hash, PASSWORD) is False


async def test_current_hashes_do_not_need_rehash() -> None:
    assert needs_rehash(await hash_password(PASSWORD)) is False


async def test_burn_dummy_verification_runs_a_real_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    original = passwords._verify_sync

    def spy(stored_hash: str, password: str) -> bool:
        calls.append(stored_hash)
        return original(stored_hash, password)

    monkeypatch.setattr(passwords, "_verify_sync", spy)

    await burn_dummy_verification(PASSWORD)

    assert len(calls) == 1
    assert calls[0].startswith("$argon2id$")


def test_hashing_parameters_are_pinned_to_rfc_9106_low_memory() -> None:
    profile_hash = PasswordHasher.from_parameters(RFC_9106_LOW_MEMORY).hash(PASSWORD)

    assert needs_rehash(profile_hash) is False
    assert needs_rehash(PasswordHasher(memory_cost=8, time_cost=1, parallelism=1).hash("x"))


async def test_hash_pool_rejects_work_beyond_its_queue_limit() -> None:
    pool = passwords.HashPool(workers=1, max_pending=1)
    release = threading.Event()
    try:
        busy = asyncio.ensure_future(pool.run(release.wait))
        await asyncio.sleep(0)  # let the first job occupy the only slot

        with pytest.raises(AppError) as excinfo:
            await pool.run(lambda: True)

        assert excinfo.value.status_code == 503
        assert excinfo.value.code == "SERVICE_BUSY"
        release.set()
        assert await busy is True
        assert await pool.run(lambda: "ok") == "ok"  # slot released after completion
    finally:
        release.set()
        pool.shutdown()


async def test_hash_pool_releases_slot_when_job_fails() -> None:
    pool = passwords.HashPool(workers=1, max_pending=1)

    def boom() -> None:
        raise RuntimeError("boom")

    try:
        with pytest.raises(RuntimeError):
            await pool.run(boom)
        assert await pool.run(lambda: 1) == 1
    finally:
        pool.shutdown()
