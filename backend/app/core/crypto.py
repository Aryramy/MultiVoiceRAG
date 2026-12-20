"""AES-256-GCM for secrets at rest. Stored as "v<key version>:<base64 nonce + ciphertext>"."""

import base64
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_VERSION = 1


class SecretBox:
    def __init__(self, master_key: str) -> None:
        self._keys = {KEY_VERSION: AESGCM(base64.b64decode(master_key, validate=True))}

    def encrypt(self, plaintext: str, context: str) -> str:
        """`context` ties the value to its record, so it cannot be copied to another one."""
        nonce = os.urandom(12)
        sealed = self._keys[KEY_VERSION].encrypt(nonce, plaintext.encode(), context.encode())
        return f"v{KEY_VERSION}:{base64.b64encode(nonce + sealed).decode()}"

    def decrypt(self, stored: str, context: str) -> str:
        version, _, payload = stored.partition(":")
        raw = base64.b64decode(payload, validate=True)
        key = self._keys[int(version.removeprefix("v"))]
        return key.decrypt(raw[:12], raw[12:], context.encode()).decode()
