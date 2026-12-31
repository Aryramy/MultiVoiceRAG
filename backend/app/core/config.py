"""Settings. Environment variables (prefix VR_) select every adapter."""

import base64
import json
import secrets
from enum import StrEnum
from pathlib import Path

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[3]


class DeploymentMode(StrEnum):
    LOCAL = "local"
    HOSTED = "hosted"


class EmailBackend(StrEnum):
    FILE = "file"
    SMTP = "smtp"


class EmbeddingBackend(StrEnum):
    # Deterministic and offline; understands nothing. For the laptop and tests.
    FAKE = "fake"
    # A model run in this process on the CPU. Needs the `embed` extra and the model's files.
    LOCAL = "local"


class OcrBackend(StrEnum):
    # Offline and free: fixed text for every page. For the laptop and tests.
    SIMULATED = "simulated"
    # The workspace's own vision model, through its saved key.
    VISION = "vision"


class AnswerBackend(StrEnum):
    # Offline and free: answers copied from the passages found. For the laptop and tests.
    SIMULATED = "simulated"
    # The workspace's own language model, through its saved key.
    PROVIDER = "provider"


class VerificationMode(StrEnum):
    # The answer model's own answer, from the passages found and with citations. The v1 default.
    STANDARD = "standard"
    # A second model checks every sentence first, and the first that fails stops the answer.
    STRICT = "strict"


class SpeechBackend(StrEnum):
    # Offline and free: hears only prepared test audio and speaks a tone. For the laptop and tests.
    SIMULATED = "simulated"
    # The workspace's own speech models, through their saved keys.
    PROVIDER = "provider"


class TtsProvider(StrEnum):
    # The speaking model each workspace chose, through its saved key.
    WORKSPACE = "workspace"
    # One model on this server's CPU, for every workspace. Local instances only.
    SUPERTONIC = "supertonic"


def local_worker_secret(data_dir: Path) -> str:
    """Shared by the API and the voice worker on one laptop. A file of its own, because the
    worker must never open the one with the master key."""
    path = data_dir / "voice-worker.secret"
    if not path.exists():
        data_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_urlsafe(32), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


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
    # Raise this when the master key changes, and keep the old key below until rotation is done.
    master_key_version: int = Field(default=1, ge=1)
    # JSON object of version to key, for example {"1": "base64..."}.
    previous_master_keys: dict[int, SecretStr] = {}

    # Only for instances that run models on their own network. Never for the hosted service.
    allow_private_endpoints: bool = False

    session_hours: int = 12
    invitation_hours: int = 72
    # Failed or pending attempts allowed in each window, per account and per address.
    attempt_window_minutes: int = 15
    attempts_per_account: int = 5
    attempts_per_address: int = 50

    max_upload_bytes: int = Field(default=200 * 1024 * 1024, gt=0)
    upload_reservation_minutes: int = Field(default=60, gt=0)
    upload_max_minutes: int = Field(default=60, gt=0)
    upload_idle_seconds: float = Field(default=60, gt=0)
    # Limits for the separate process that opens an untrusted file.
    file_check_seconds: int = Field(default=60, gt=0)
    file_check_memory_mb: int = Field(default=512, gt=0)

    # Empty: embedded Qdrant in data_dir, one process only. Otherwise a Qdrant server address.
    vector_store_url: str = ""
    vector_store_api_key: SecretStr = SecretStr("")
    embedding_backend: EmbeddingBackend = EmbeddingBackend.FAKE
    # With the local backend: the model, the folder holding its files (default: data_dir/models)
    # and the CPU threads to use (0 lets the runtime choose).
    embedding_model: str = "bge-m3"
    embedding_model_dir: Path | None = None
    embedding_threads: int = Field(default=0, ge=0)
    # The API process runs the ingestion worker too. Embedded Qdrant needs exactly that.
    run_worker: bool = True
    ingestion_batch_pages: int = Field(default=8, gt=0, le=50)
    ingestion_lease_seconds: int = Field(default=300, ge=2)
    # Claims of one job, crashes included, before it is marked failed.
    ingestion_max_attempts: int = Field(default=3, gt=0)
    ingestion_poll_seconds: float = Field(default=5, gt=0)

    ocr_backend: OcrBackend = OcrBackend.SIMULATED
    # One page, one call. Slow models can take a minute.
    ocr_seconds: float = Field(default=120, gt=0)
    # Further tries of a page after a busy or unreachable provider, then the job pauses.
    ocr_retries: int = Field(default=2, ge=0, le=5)
    ocr_retry_seconds: float = Field(default=5, ge=0)

    answer_backend: AnswerBackend = AnswerBackend.SIMULATED
    # One answer: the whole stream, and the longest wait for its next part.
    answer_seconds: float = Field(default=90, gt=0)
    answer_idle_seconds: float = Field(default=30, gt=0)
    # Deciding how to read a question (app.rag.router). After that it is searched as it was asked.
    rewrite_seconds: float = Field(default=6, gt=0)
    # Documents up to this long are given whole to a question that needs all of them. Lower it for
    # a model on an own server that takes less text at once. 0: never.
    full_doc_chars: int = Field(default=45_000, ge=0)
    # Writing one query on a spreadsheet (app.rag.table_sql). After that it is read as text.
    table_sql_seconds: float = Field(default=10, gt=0)
    verification_mode: VerificationMode = VerificationMode.STANDARD
    # Strict mode only: one check of an answer by the judge, its second try included.
    check_seconds: float = Field(default=20, gt=0)

    speech_backend: SpeechBackend = SpeechBackend.SIMULATED
    # One transcript, one spoken sentence, and the longest wait for the sentence's next part.
    transcript_seconds: float = Field(default=20, gt=0)
    speech_seconds: float = Field(default=60, gt=0)
    speech_idle_seconds: float = Field(default=15, gt=0)

    # Who can speak. The settings below are for `supertonic` alone (app.voice.local_speech).
    tts_provider: TtsProvider = TtsProvider.WORKSPACE
    # The folder with its files (default: data_dir/models/supertonic-3). Never downloaded.
    supertonic_model_dir: Path | None = None
    supertonic_threads: int = Field(default=2, ge=1, le=64)
    # More steps sound cleaner and take longer.
    supertonic_steps: int = Field(default=8, ge=4, le=10)
    supertonic_speed: float = Field(default=1.0, ge=0.7, le=2.0)
    # The voice for sentences in each language.
    supertonic_voice_en: str = "F1"
    supertonic_voice_ar: str = "M1"

    # Where browsers and the voice worker reach LiveKit, and its key pair. The defaults are the
    # public ones of `livekit-server --dev`.
    livekit_url: str = "ws://127.0.0.1:7880"
    livekit_api_key: str = "devkey"
    livekit_api_secret: SecretStr = SecretStr("secret")
    # Lets the voice worker ask for waiting sessions. Created in data_dir on the laptop.
    voice_worker_secret: SecretStr = SecretStr("")
    # Open voice sessions at one time, on the whole instance, and the longest one.
    voice_sessions_max: int = Field(default=10, ge=0)
    voice_session_minutes: int = Field(default=30, gt=0)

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
    def local_speaker(self) -> bool:
        """This server speaks for every workspace, so none needs a speaking model of its own."""
        return self.tts_provider is not TtsProvider.WORKSPACE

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
            if not self.voice_worker_secret.get_secret_value():
                self.voice_worker_secret = SecretStr(local_worker_secret(self.data_dir))
        self._check_master_keys()
        return self

    def _check_master_keys(self) -> None:
        keys = [self.master_key, *self.previous_master_keys.values()]
        for key in keys:
            if len(base64.b64decode(key.get_secret_value(), validate=True)) != 32:
                raise ValueError("Master keys must be the base64 form of 32 bytes")
        if self.master_key_version in self.previous_master_keys:
            raise ValueError("VR_PREVIOUS_MASTER_KEYS must not include the current version")

    def _require_hosted_settings(self) -> None:
        problems = []
        if self.allow_private_endpoints:
            problems.append("VR_ALLOW_PRIVATE_ENDPOINTS is not allowed on the hosted service")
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
        if self.ocr_backend is not OcrBackend.VISION:
            problems.append("VR_OCR_BACKEND=vision is required: simulated OCR invents text")
        if self.answer_backend is not AnswerBackend.PROVIDER:
            problems.append("VR_ANSWER_BACKEND=provider is required: simulated answers only copy")
        if self.speech_backend is not SpeechBackend.PROVIDER:
            problems.append(
                "VR_SPEECH_BACKEND=provider is required: simulated speech hears nothing"
            )
        if self.tts_provider is not TtsProvider.WORKSPACE:
            problems.append(
                "VR_TTS_PROVIDER=workspace is required: the local speech model's licence is "
                "approved for local instances only"
            )
        if not self.livekit_url.startswith("wss://"):
            problems.append("VR_LIVEKIT_URL must be a wss address")
        if self.livekit_api_key == "devkey" or len(self.livekit_api_secret.get_secret_value()) < 32:
            problems.append("VR_LIVEKIT_API_KEY and a VR_LIVEKIT_API_SECRET of 32+ are required")
        if len(self.voice_worker_secret.get_secret_value()) < 32:
            problems.append("VR_VOICE_WORKER_SECRET must have at least 32 characters")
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
