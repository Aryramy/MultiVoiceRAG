"""AES-256-GCM for secrets at rest. Stored as "v<key version>:<base64 nonce + ciphertext>"."""

import base64
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import Settings


class UnknownKeyVersion(RuntimeError):
    """A value was sealed with a master key that is no longer configured."""


class SecretBox:
    """New values use the current master key. Previous keys are only for reading old values."""

    def __init__(
        self, master_key: str, version: int = 1, previous: dict[int, str] | None = None
    ) -> None:
        self.version = version
        self._keys = {
            number: AESGCM(base64.b64decode(key, validate=True))
            for number, key in {**(previous or {}), version: master_key}.items()
        }

    @property
    def current_prefix(self) -> str:
        return f"v{self.version}:"

    def encrypt(self, plaintext: str, context: str) -> str:
        """`context` ties the value to its record, so it cannot be copied to another one."""
        nonce = os.urandom(12)
        sealed = self._keys[self.version].encrypt(nonce, plaintext.encode(), context.encode())
        return self.current_prefix + base64.b64encode(nonce + sealed).decode()

    def decrypt(self, stored: str, context: str) -> str:
        version, _, payload = stored.partition(":")
        raw = base64.b64decode(payload, validate=True)
        key = self._keys.get(int(version.removeprefix("v")))
        if key is None:
            raise UnknownKeyVersion(f"No master key for version {version}")
        return key.decrypt(raw[:12], raw[12:], context.encode()).decode()


def build_box(settings: Settings) -> SecretBox:
    return SecretBox(
        settings.master_key.get_secret_value(),
        settings.master_key_version,
        {n: key.get_secret_value() for n, key in settings.previous_master_keys.items()},
    )
