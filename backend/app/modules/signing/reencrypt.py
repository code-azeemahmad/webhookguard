"""Encrypt every stored secret with the first key of ``ENCRYPTION_KEYS`` (ADR-034).

``python -m app.modules.signing.reencrypt``, with the API's environment. Run it after a new key
was put first and before the old one is removed. Safe to run again, and while the API and the
worker are running. Exits with 1 if a secret could not be decrypted: keep the old key then.
"""

import logging
import uuid
from collections import Counter
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import DEPLOYED_ENVS, get_settings
from app.common.encryption import EncryptedValue, SecretCipher, UndecryptableError
from app.common.logging import configure_logging
from app.db.engine import create_sync_db_engine
from app.modules.signing.models import EndpointSigningSecret
from app.modules.signing.secrets import encryption_context as signing_context
from app.modules.verification.models import EndpointVerificationSecret
from app.modules.verification.secrets import encryption_context as verification_context

logger = logging.getLogger(__name__)

type StoredSecret = EndpointSigningSecret | EndpointVerificationSecret
type SecretModel = type[EndpointSigningSecret] | type[EndpointVerificationSecret]
# Every table with encrypted secrets. One missing here is lost when the old key is removed.
SECRET_MODELS: tuple[SecretModel, ...] = (EndpointSigningSecret, EndpointVerificationSecret)


def _context(secret: StoredSecret) -> bytes:
    build = signing_context if isinstance(secret, EndpointSigningSecret) else verification_context
    return build(secret.user_id, secret.endpoint_id, secret.id)


class _Outcome(StrEnum):
    CHANGED = "changed"
    UNCHANGED = "unchanged"  # the first key already decrypts it
    FAILED = "failed"


@dataclass(frozen=True)
class ReencryptionResult:
    changed: int = 0
    unchanged: int = 0
    failed: int = 0


class SecretReencryptor:
    """System process: works through the secrets of all tenants (ADR-017 category 3)."""

    def __init__(self, sessions: sessionmaker[Session], cipher: SecretCipher) -> None:
        self._sessions = sessions
        self._cipher = cipher

    def run(self) -> ReencryptionResult:
        with self._sessions() as session:
            found = [
                (model, secret_id)
                for model in SECRET_MODELS
                for secret_id in session.scalars(select(model.id))
            ]
        counts = Counter(self._process(model, secret_id) for model, secret_id in found)
        return ReencryptionResult(
            counts[_Outcome.CHANGED], counts[_Outcome.UNCHANGED], counts[_Outcome.FAILED]
        )

    def _process(self, model: SecretModel, secret_id: uuid.UUID) -> _Outcome | None:
        """One transaction per secret: holding several could deadlock with a rotation. None if
        the secret was deleted meanwhile."""
        with self._sessions() as session:
            statement = select(model).where(model.id == secret_id).with_for_update()
            secret = cast(StoredSecret | None, session.scalar(statement))
            if secret is None:
                return None
            outcome = self._reencrypt(secret)
            session.commit()
            return outcome

    def _reencrypt(self, secret: StoredSecret) -> _Outcome:
        context = _context(secret)
        try:
            # Also when it names the first key already: that ID may have been used before for
            # another key, which must then not be removed.
            plaintext = self._cipher.decrypt(
                EncryptedValue(secret.key_id, secret.ciphertext), context
            )
        except UndecryptableError:
            logger.error(
                "reencryption_failed",
                extra={
                    "endpoint_id": str(secret.endpoint_id),
                    "encryption_key_id": secret.key_id,
                },
            )
            return _Outcome.FAILED
        if secret.key_id == self._cipher.primary_key_id:
            return _Outcome.UNCHANGED
        value = self._cipher.encrypt(plaintext, context)
        secret.key_id, secret.ciphertext = value.key_id, value.ciphertext
        return _Outcome.CHANGED


def main() -> None:
    settings = get_settings()
    configure_logging(
        settings.log_level,
        include_exception_messages=settings.app_env not in DEPLOYED_ENVS,
    )
    cipher = settings.secret_cipher
    if cipher is None:
        logger.error("encryption_keys_not_configured")
        raise SystemExit(1)
    engine = create_sync_db_engine(settings)
    try:
        result = SecretReencryptor(sessionmaker(engine), cipher).run()
    finally:
        engine.dispose()
    logger.info(
        "reencryption_finished",
        extra={"encryption_key_id": cipher.primary_key_id, **asdict(result)},
    )
    if result.failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
