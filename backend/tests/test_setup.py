"""Settings, encryption and migrations."""

import base64
import os

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from cryptography.exceptions import InvalidTag
from pydantic import ValidationError

from app.core.config import Settings
from app.core.crypto import SecretBox
from app.db.models import Base

KEY = base64.b64encode(os.urandom(32)).decode()
HOSTED = {
    "deployment_mode": "hosted",
    "database_url": "postgresql+asyncpg://app@db/voicerag",
    "secret_key": "s" * 40,
    "master_key": KEY,
    "web_origins": ["https://app.example.com"],
    "email_backend": "smtp",
    "smtp_host": "mail.example.com",
    "ocr_backend": "vision",
    "answer_backend": "provider",
    "speech_backend": "provider",
    "verifier_backend": "local",
    "livekit_url": "wss://voice.example.com",
    "livekit_api_key": "a-real-key",
    "livekit_api_secret": "l" * 32,
    "voice_worker_secret": "w" * 32,
}


def test_hosted_settings_are_accepted():
    assert Settings(_env_file=None, **HOSTED).hosted


@pytest.mark.parametrize(
    "change",
    [
        {"database_url": "sqlite+aiosqlite:///x.db"},
        {"secret_key": "short"},
        {"master_key": ""},
        {"master_key": base64.b64encode(b"short").decode()},
        {"web_origins": ["http://app.example.com"]},
        {"email_backend": "file"},
        {"allow_private_endpoints": True},
        {"ocr_backend": "simulated"},
        {"answer_backend": "simulated"},
        {"speech_backend": "simulated"},
        {"verifier_backend": "simulated"},
        {"livekit_url": "ws://voice.example.com"},
        {"livekit_api_key": "devkey"},
        {"livekit_api_secret": "secret"},
        {"voice_worker_secret": ""},
        {"previous_master_keys": {1: KEY}},
        {"previous_master_keys": {2: "c2hvcnQ="}, "master_key_version": 3},
    ],
)
def test_hosted_refuses_unsafe_settings(change):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **(HOSTED | change))


def test_local_secrets_are_created_once(tmp_path):
    first = Settings(_env_file=None, data_dir=tmp_path)
    second = Settings(_env_file=None, data_dir=tmp_path)
    assert first.master_key == second.master_key
    assert first.master_key.get_secret_value() not in repr(first)


def test_encrypted_values_cannot_move_between_records():
    box = SecretBox(KEY)
    sealed = box.encrypt("secret", "record:1")
    assert box.decrypt(sealed, "record:1") == "secret"
    assert sealed != box.encrypt("secret", "record:1")
    with pytest.raises(InvalidTag):
        box.decrypt(sealed, "record:2")


async def test_migrations_match_the_models(database):
    def differences(connection):
        context = MigrationContext.configure(connection, opts={"compare_type": False})
        return compare_metadata(context, Base.metadata)

    async with database.engine.connect() as connection:
        assert await connection.run_sync(differences) == []
