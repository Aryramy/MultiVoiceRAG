"""Tables. Anything using TenantMixin must also get a row-level security policy in its migration."""

import uuid
from datetime import date, datetime
from enum import StrEnum

from fastapi_users_db_sqlalchemy import SQLAlchemyBaseUserTableUUID
from fastapi_users_db_sqlalchemy.access_token import SQLAlchemyBaseAccessTokenTableUUID
from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware, now_utc
from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column


class Role(StrEnum):
    ADMIN = "admin"
    STAFF = "staff"
    CLIENT = "client"


ROLE_CHECK = "role IN ('admin', 'staff', 'client')"


class Provider(StrEnum):
    OPENAI = "openai"
    GEMINI = "gemini"
    OPENROUTER = "openrouter"
    COMPATIBLE = "compatible"


PROVIDER_CHECK = "provider IN ('openai', 'gemini', 'openrouter', 'compatible')"


class Visibility(StrEnum):
    PUBLIC = "public"
    INTERNAL = "internal"
    ADMIN_ONLY = "admin_only"


class FileKind(StrEnum):
    PDF = "pdf"
    DOCX = "docx"
    TXT = "txt"
    MD = "md"
    XLSX = "xlsx"
    CSV = "csv"


class VersionState(StrEnum):
    AWAITING_UPLOAD = "awaiting_upload"
    RECEIVING = "receiving"
    EXPIRED = "expired"
    REJECTED = "rejected"
    QUEUED = "queued"
    PROCESSING = "processing"
    AWAITING_OCR = "awaiting_ocr"
    FAILED = "failed"
    SEARCHABLE = "searchable"
    SUPERSEDED = "superseded"


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    DONE = "done"
    FAILED = "failed"


class OcrResult(StrEnum):
    """What OCR made of a page that needed it. Empty until OCR has looked at the page."""

    HIGH = "high"
    MEDIUM = "medium"
    # Searchable, but shown to the admin to check.
    LOW = "low"
    # Nothing usable came back. The page stays without passages.
    UNREADABLE = "unreadable"
    # The admin chose to publish without reading it.
    DECLINED = "declined"


def _one_of(column: str, values: type[StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class TenantMixin:
    @declared_attr
    def workspace_id(cls) -> Mapped[uuid.UUID]:
        return mapped_column(GUID, ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)


class User(SQLAlchemyBaseUserTableUUID, Base):
    """Global. `is_superuser` marks a platform operator."""

    __tablename__ = "users"


class AccessToken(SQLAlchemyBaseAccessTokenTableUUID, Base):
    """Sign-in session. `token` holds a hash, never the cookie value."""

    __tablename__ = "access_tokens"

    @declared_attr
    def user_id(cls) -> Mapped[uuid.UUID]:
        return mapped_column(GUID, ForeignKey("users.id", ondelete="CASCADE"), index=True)


class SignInAttempt(Base):
    __tablename__ = "sign_in_attempts"
    __table_args__ = (Index(None, "key_hash", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    key_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)
    # Providers the operator permits. NULL permits all of them.
    allowed_providers: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    # Privacy gate for the whole workspace: language, speech, embedding and OCR calls alike.
    strict_local_only: Mapped[bool] = mapped_column(default=False, server_default=false())
    ocr_pages_per_month: Mapped[int] = mapped_column(default=2000, server_default=text("2000"))
    # Checked in app.core.limits. Lowering one removes nothing.
    page_limit: Mapped[int] = mapped_column(default=10_000, server_default=text("10000"))
    member_limit: Mapped[int] = mapped_column(default=20, server_default=text("20"))


class ProviderKey(TenantMixin, Base):
    """A customer's key, encrypted. The plain key exists only while a provider is being called."""

    __tablename__ = "provider_keys"
    __table_args__ = (
        UniqueConstraint("workspace_id", "provider"),
        CheckConstraint(PROVIDER_CHECK, name="provider"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(20))
    endpoint: Mapped[str | None] = mapped_column(String(500))
    secret: Mapped[str] = mapped_column(Text)
    key_version: Mapped[int]
    hint: Mapped[str] = mapped_column(String(4))
    models: Mapped[list[dict]] = mapped_column(JSON, default=list)
    voices: Mapped[list[str]] = mapped_column(JSON, default=list)
    checked_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)
    check_error: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)


class Membership(TenantMixin, Base):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id"),
        CheckConstraint(ROLE_CHECK, name="role"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)
    # Questions a day for this member. Empty: the workspace's default in `chat_settings`.
    daily_question_quota: Mapped[int | None]


class Invitation(TenantMixin, Base):
    __tablename__ = "invitations"
    __table_args__ = (CheckConstraint(ROLE_CHECK, name="role"),)

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320))
    role: Mapped[str] = mapped_column(String(10))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(TIMESTAMPAware(timezone=True))


class AuditLog(TenantMixin, Base):
    """Append-only: the PostgreSQL app role may not update or delete rows."""

    __tablename__ = "audit_logs"
    __table_args__ = (Index(None, "workspace_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(GUID)
    action: Mapped[str] = mapped_column(String(60))
    target_id: Mapped[uuid.UUID | None] = mapped_column(GUID)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)


def _child_of(parent: str, column: str) -> ForeignKeyConstraint:
    """Includes the workspace, so a row cannot point at another workspace's parent."""
    return ForeignKeyConstraint(
        [column, "workspace_id"], [f"{parent}.id", f"{parent}.workspace_id"], ondelete="CASCADE"
    )


class EmbeddingSpace(Base):
    """Global. Vectors may only be compared inside one space; a space never changes."""

    __tablename__ = "embedding_spaces"
    __table_args__ = (
        UniqueConstraint(
            "embedding_provider",
            "embedding_model",
            "embedding_dim",
            "collection_version",
            name="uq_embedding_spaces_space",
        ),
        CheckConstraint("embedding_dim > 0", name="embedding_dim"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    embedding_provider: Mapped[str] = mapped_column(String(40))
    embedding_model: Mapped[str] = mapped_column(String(200))
    embedding_dim: Mapped[int]
    collection_version: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)


class Document(TenantMixin, Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("id", "workspace_id"),
        CheckConstraint(_one_of("visibility", Visibility), name="visibility"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(255))
    visibility: Mapped[str] = mapped_column(String(10))
    created_by: Mapped[uuid.UUID | None] = mapped_column(GUID)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)
    deleted_at: Mapped[datetime | None] = mapped_column(TIMESTAMPAware(timezone=True))


class DocumentVersion(TenantMixin, Base):
    """One uploaded file. Starts as a single-use upload reservation."""

    __tablename__ = "document_versions"
    __table_args__ = (
        _child_of("documents", "document_id"),
        UniqueConstraint("id", "workspace_id"),
        CheckConstraint(_one_of("state", VersionState), name="state"),
        CheckConstraint(_one_of("kind", FileKind), name="kind"),
        CheckConstraint(
            "state <> 'searchable' OR (embedding_space_id IS NOT NULL"
            " AND published_at IS NOT NULL)",
            name="searchable",
        ),
        Index(
            "uq_document_versions_searchable",
            "document_id",
            unique=True,
            sqlite_where=text("state = 'searchable'"),
            postgresql_where=text("state = 'searchable'"),
        ),
        Index(None, "document_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(GUID)
    kind: Mapped[str] = mapped_column(String(10))
    state: Mapped[str] = mapped_column(String(20))
    upload_expires_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True))
    file_sha256: Mapped[str | None] = mapped_column(String(64))
    size_bytes: Mapped[int | None]
    storage_key: Mapped[str | None] = mapped_column(String(80))
    page_count: Mapped[int | None]
    language: Mapped[str | None] = mapped_column(String(10))
    error_code: Mapped[str | None] = mapped_column(String(40))
    # Of a spreadsheet: each sheet with its columns, number of rows, sample rows and pages
    # (app.ingestion.tabular). Document text, like the pages.
    tables: Mapped[list[dict] | None] = mapped_column(JSON(none_as_null=True))
    embedding_space_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID, ForeignKey("embedding_spaces.id")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(GUID)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)
    published_at: Mapped[datetime | None] = mapped_column(TIMESTAMPAware(timezone=True))


class Page(TenantMixin, Base):
    __tablename__ = "pages"
    __table_args__ = (
        _child_of("document_versions", "version_id"),
        UniqueConstraint("version_id", "page_number"),
        CheckConstraint("source IN ('text', 'ocr', 'skipped')", name="source"),
        CheckConstraint(
            f"ocr_result IS NULL OR {_one_of('ocr_result', OcrResult)}", name="ocr_result"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    version_id: Mapped[uuid.UUID] = mapped_column(GUID)
    page_number: Mapped[int]
    source: Mapped[str] = mapped_column(String(10))
    text: Mapped[str] = mapped_column(Text)
    # Why the extracted text was unusable, or "good". Kept after OCR.
    quality: Mapped[str | None] = mapped_column(String(20))
    content_hash: Mapped[str] = mapped_column(String(64))
    ocr_result: Mapped[str | None] = mapped_column(String(10))


class Chunk(TenantMixin, Base):
    __tablename__ = "chunks"
    __table_args__ = (
        _child_of("document_versions", "version_id"),
        UniqueConstraint("version_id", "page_start", "ordinal"),
        UniqueConstraint("vector_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    version_id: Mapped[uuid.UUID] = mapped_column(GUID)
    page_start: Mapped[int]
    page_end: Mapped[int]
    ordinal: Mapped[int]
    text: Mapped[str] = mapped_column(Text)
    normalised_text: Mapped[str] = mapped_column(Text)
    vector_id: Mapped[uuid.UUID] = mapped_column(GUID)


class IngestionJob(TenantMixin, Base):
    """Change a running job only through app.ingestion.leases."""

    __tablename__ = "ingestion_jobs"
    __table_args__ = (
        _child_of("document_versions", "version_id"),
        UniqueConstraint("version_id"),
        CheckConstraint(_one_of("state", JobState), name="state"),
        CheckConstraint(
            "(state = 'running') = (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="lease",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    version_id: Mapped[uuid.UUID] = mapped_column(GUID)
    state: Mapped[str] = mapped_column(String(10), default=JobState.QUEUED.value)
    next_page: Mapped[int] = mapped_column(default=1)
    total_pages: Mapped[int | None]
    attempts: Mapped[int] = mapped_column(default=0)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(GUID)
    lease_expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMPAware(timezone=True))
    # Pages of this job's approval not used yet, counted in `ocr_usage` for `ocr_month`.
    ocr_pages_reserved: Mapped[int] = mapped_column(default=0)
    ocr_month: Mapped[date | None]
    # Set when an admin approves OCR; the next claim reads the waiting pages, not the file.
    ocr_approved_at: Mapped[datetime | None] = mapped_column(TIMESTAMPAware(timezone=True))
    # Claims before the approval, so the attempt limit counts the OCR pass on its own.
    attempts_at_approval: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    error_code: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)


class OcrCache(TenantMixin, Base):
    __tablename__ = "ocr_cache"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id",
            "file_sha256",
            "page_number",
            "ocr_provider",
            "ocr_model_version",
            "prompt_version",
            name="uq_ocr_cache_key",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    file_sha256: Mapped[str] = mapped_column(String(64))
    page_number: Mapped[int]
    ocr_provider: Mapped[str] = mapped_column(String(20))
    ocr_model_version: Mapped[str] = mapped_column(String(200))
    prompt_version: Mapped[str] = mapped_column(String(20))
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)


class OcrUsage(TenantMixin, Base):
    __tablename__ = "ocr_usage"
    __table_args__ = (
        UniqueConstraint("workspace_id", "month"),
        CheckConstraint("pages_reserved >= 0 AND pages_used >= 0", name="pages"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    month: Mapped[date]
    pages_reserved: Mapped[int] = mapped_column(default=0)
    pages_used: Mapped[int] = mapped_column(default=0)


class OcrSettings(TenantMixin, Base):
    """Which provider and model read scans. Privacy is set on the workspace, not here."""

    __tablename__ = "ocr_settings"
    __table_args__ = (
        UniqueConstraint("workspace_id"),
        CheckConstraint(PROVIDER_CHECK, name="provider"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(200))
    # Gemini only: Google may use free-tier content, so an admin must confirm a paid tier.
    paid_tier_confirmed: Mapped[bool] = mapped_column(default=False, server_default=false())


class ChatSettings(TenantMixin, Base):
    """The model that writes answers, how long conversations are kept and the default quota.
    No model is chosen by default: questions are refused until an admin picks one."""

    __tablename__ = "chat_settings"
    __table_args__ = (
        UniqueConstraint("workspace_id"),
        CheckConstraint(PROVIDER_CHECK, name="provider"),
        CheckConstraint("retention_days BETWEEN 1 AND 3650", name="retention_days"),
        CheckConstraint("daily_question_quota >= 0", name="daily_question_quota"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    provider: Mapped[str | None] = mapped_column(String(20))
    model: Mapped[str | None] = mapped_column(String(200))
    # Gemini only, as for OCR: Google may use free-tier content to improve its products.
    paid_tier_confirmed: Mapped[bool] = mapped_column(default=False, server_default=false())
    # The model that checks every answer, written or spoken. Empty: questions are refused.
    check_provider: Mapped[str | None] = mapped_column(String(20))
    check_model: Mapped[str | None] = mapped_column(String(200))
    check_paid_tier_confirmed: Mapped[bool] = mapped_column(default=False, server_default=false())
    retention_days: Mapped[int] = mapped_column(default=90, server_default=text("90"))
    daily_question_quota: Mapped[int] = mapped_column(default=200, server_default=text("200"))


class Preset(TenantMixin, Base):
    """What members see around the chat, in both languages, and strict grounding. The texts are
    shown and never sent to a model."""

    __tablename__ = "presets"
    __table_args__ = (UniqueConstraint("workspace_id"),)

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    name_en: Mapped[str | None] = mapped_column(String(60))
    name_ar: Mapped[str | None] = mapped_column(String(60))
    welcome_en: Mapped[str | None] = mapped_column(String(300))
    welcome_ar: Mapped[str | None] = mapped_column(String(300))
    disclaimer_en: Mapped[str | None] = mapped_column(String(500))
    disclaimer_ar: Mapped[str | None] = mapped_column(String(500))
    starters_en: Mapped[list[str]] = mapped_column(JSON, default=list)
    starters_ar: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Raises the grounding thresholds. It can never lower them.
    strict: Mapped[bool] = mapped_column(default=False, server_default=false())


class VoiceSettings(TenantMixin, Base):
    """The models that hear and speak. Voice stays off until an admin has chosen both."""

    __tablename__ = "voice_settings"
    __table_args__ = (
        UniqueConstraint("workspace_id"),
        CheckConstraint(f"stt_{PROVIDER_CHECK}", name="stt_provider"),
        CheckConstraint(f"tts_{PROVIDER_CHECK}", name="tts_provider"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    stt_provider: Mapped[str | None] = mapped_column(String(20))
    stt_model: Mapped[str | None] = mapped_column(String(200))
    tts_provider: Mapped[str | None] = mapped_column(String(20))
    tts_model: Mapped[str | None] = mapped_column(String(200))
    tts_voice: Mapped[str | None] = mapped_column(String(200))
    # Gemini only, as for OCR and answers.
    paid_tier_confirmed: Mapped[bool] = mapped_column(default=False, server_default=false())


class VoiceSession(TenantMixin, Base):
    """One member talking in one room with one worker. The row exists only while it is open, so
    deleting it ends the session. No audio and no words are kept here."""

    __tablename__ = "voice_sessions"
    __table_args__ = (UniqueConstraint("workspace_id", "user_id"),)

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(GUID, ForeignKey("users.id", ondelete="CASCADE"))
    # No foreign key: a conversation deleted meanwhile is found missing at the next question.
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(GUID)
    language: Mapped[str] = mapped_column(String(10))
    # Of the worker's token. Empty while no worker has taken the session.
    token_hash: Mapped[str | None] = mapped_column(String(64))
    # Moves on while the worker renews it, but never past `ends_at`.
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True))


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class ReportReason(StrEnum):
    WRONG = "wrong"
    NOT_SUPPORTED = "not_supported"
    HARMFUL = "harmful"
    OTHER = "other"


class Conversation(TenantMixin, Base):
    """One member's conversation. Only its owner sees it; admins see reported answers only."""

    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("id", "workspace_id"),
        Index(None, "user_id", "updated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(GUID, ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)


class Message(TenantMixin, Base):
    """A question, or the part of an answer that was sent. Never changed afterwards."""

    __tablename__ = "messages"
    __table_args__ = (
        _child_of("conversations", "conversation_id"),
        UniqueConstraint("id", "workspace_id"),
        CheckConstraint(_one_of("role", MessageRole), name="role"),
        CheckConstraint("source IN ('text', 'voice')", name="source"),
        Index(None, "conversation_id", "created_at"),
        Index(None, "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(GUID)
    role: Mapped[str] = mapped_column(String(10))
    text: Mapped[str] = mapped_column(Text)
    language: Mapped[str] = mapped_column(String(10))
    source: Mapped[str] = mapped_column(String(10), default="text")
    # Why the question was not answered, as one of our codes.
    refusal: Mapped[str | None] = mapped_column(String(40))
    # A sentence failed its check, so the answer stops after the sentences that passed.
    stopped: Mapped[bool] = mapped_column(default=False, server_default=false())
    # A spoken answer ended early, because the member spoke over it or speech failed: only the
    # sentences played in full are kept.
    interrupted: Mapped[bool] = mapped_column(default=False, server_default=false())
    # On an answer: the complete question a follow-up question was rewritten to (app.rag.followup).
    understood_as: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)


class Citation(TenantMixin, Base):
    """Where a sent answer's `[n]` points. No foreign key to the passage: a deleted document
    takes its passages away, and the citation then says the source was removed."""

    __tablename__ = "citations"
    __table_args__ = (
        _child_of("messages", "message_id"),
        UniqueConstraint("message_id", "marker"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    message_id: Mapped[uuid.UUID] = mapped_column(GUID)
    marker: Mapped[int]
    chunk_id: Mapped[uuid.UUID] = mapped_column(GUID)
    document_id: Mapped[uuid.UUID] = mapped_column(GUID)
    version_id: Mapped[uuid.UUID] = mapped_column(GUID)
    page_start: Mapped[int]
    page_end: Mapped[int]


class AnswerReport(TenantMixin, Base):
    """The PostgreSQL app role may change only the two review columns."""

    __tablename__ = "answer_reports"
    __table_args__ = (
        _child_of("messages", "message_id"),
        UniqueConstraint("message_id", "reporter_id"),
        CheckConstraint(_one_of("reason", ReportReason), name="reason"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    message_id: Mapped[uuid.UUID] = mapped_column(GUID)
    reporter_id: Mapped[uuid.UUID] = mapped_column(GUID)
    reason: Mapped[str] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)
    # Empty while the report waits for an admin.
    reviewed_at: Mapped[datetime | None] = mapped_column(TIMESTAMPAware(timezone=True))
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(GUID)


class UsageEvent(TenantMixin, Base):
    """Counts and timings only, never text. Append-only for the PostgreSQL app role."""

    __tablename__ = "usage_events"
    __table_args__ = (
        Index(None, "user_id", "kind", "created_at"),
        Index(None, "workspace_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(GUID)
    kind: Mapped[str] = mapped_column(String(20))
    quantity: Mapped[int] = mapped_column(default=1)
    latency_ms: Mapped[int | None]
    provider: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)


class DeletionLedger(TenantMixin, Base):
    """Replayed after a restore. The PostgreSQL app role may change only the progress columns."""

    __tablename__ = "deletion_ledger"
    __table_args__ = (
        CheckConstraint("target_type IN ('document', 'version')", name="target_type"),
        CheckConstraint("attempts >= 0", name="attempts"),
        Index("uq_deletion_ledger_target", "target_type", "target_id", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    # No foreign key: the entry must outlive what it deletes.
    target_type: Mapped[str] = mapped_column(String(10))
    target_id: Mapped[uuid.UUID] = mapped_column(GUID)
    storage_key: Mapped[str | None] = mapped_column(String(80))
    file_sha256: Mapped[str | None] = mapped_column(String(64))
    requested_by: Mapped[uuid.UUID | None] = mapped_column(GUID)
    requested_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=now_utc)
    attempts: Mapped[int] = mapped_column(default=0)
    last_error: Mapped[str | None] = mapped_column(String(40))
    next_retry_at: Mapped[datetime | None] = mapped_column(TIMESTAMPAware(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(TIMESTAMPAware(timezone=True))
