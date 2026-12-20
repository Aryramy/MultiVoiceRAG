"""Settings. Environment variables (prefix VR_) select every adapter."""

import base64
import json
import secrets
from enum import StrEnum
from pathlib import Path

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[3]


class DeploymentMode(StrEnum):
    LOCAL = "local"
    HOSTED = "hosted"


class EmailBackend(StrEnum):
    FILE = "file"
    SMTP = "smtp"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VR_", env_file=ROOT / ".env", extra="ignore")

    deployment_mode: DeploymentMode = DeploymentMode.LOCAL
    data_dir: Path = ROOT / "var"
    database_url: str = ""
    web_origins: list[str] = ["http://127.0.0.1:3000", "http://localhost:3000"]

    # Signs password-reset links.
    secret_key: SecretStr = SecretStr("")
    # Base64 of 32 random bytes. Encrypts secrets at rest.
    master_key: SecretStr = SecretStr("")

    session_hours: int = 12
    invitation_hours: int = 72
    # Failed or pending attempts allowed in each window, per account and per address.
    attempt_window_minutes: int = 15
    attempts_per_account: int = 5
    attempts_per_address: int = 50

    email_backend: EmailBackend = EmailBackend.FILE
    email_from: str = "no-reply@localhost"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")

    @property
    def hosted(self) -> bool:
        return self.deployment_mode is DeploymentMode.HOSTED

    @property
    def public_url(self) -> str:
        return self.web_origins[0]

    @model_validator(mode="after")
    def _complete(self) -> "Settings":
        if self.hosted:
            self._require_hosted_settings()
        else:
            if not self.database_url:
                path = (self.data_dir / "voicerag.db").as_posix()
                self.database_url = f"sqlite+aiosqlite:///{path}"
            if not (self.secret_key.get_secret_value() and self.master_key.get_secret_value()):
                self._load_local_secrets()
        if len(base64.b64decode(self.master_key.get_secret_value(), validate=True)) != 32:
            raise ValueError("VR_MASTER_KEY must be the base64 form of 32 bytes")
        return self

    def _require_hosted_settings(self) -> None:
        problems = []
        if not self.database_url.startswith("postgresql+asyncpg://"):
            problems.append("VR_DATABASE_URL must be a postgresql+asyncpg address")
        if len(self.secret_key.get_secret_value()) < 32:
            problems.append("VR_SECRET_KEY must have at least 32 characters")
        if not self.master_key.get_secret_value():
            problems.append("VR_MASTER_KEY is required")
        if self.email_backend is not EmailBackend.SMTP or not self.smtp_host:
            problems.append("VR_EMAIL_BACKEND=smtp and VR_SMTP_HOST are required")
        if not self.web_origins or any(not o.startswith("https://") for o in self.web_origins):
            problems.append("VR_WEB_ORIGINS must list only https addresses")
        if problems:
            raise ValueError("; ".join(problems))

    def _load_local_secrets(self) -> None:
        """Create development-only secrets once, so a laptop needs no setup."""
        path = self.data_dir / "dev-secrets.json"
        if not path.exists():
            self.data_dir.mkdir(parents=True, exist_ok=True)
            values = {
                "secret_key": secrets.token_urlsafe(48),
                "master_key": base64.b64encode(secrets.token_bytes(32)).decode(),
            }
            path.write_text(json.dumps(values), encoding="utf-8")
        values = json.loads(path.read_text(encoding="utf-8"))
        if not self.secret_key.get_secret_value():
            self.secret_key = SecretStr(values["secret_key"])
        if not self.master_key.get_secret_value():
            self.master_key = SecretStr(values["master_key"])
