"""Conversations are kept for the workspace's retention period (90 days unless an admin changes
it), then deleted with their citations and reports. Runs in the worker loop, one workspace at a
time so row-level security stays on. Usage events hold no text and are kept.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, exists, select

from app.db.models import ChatSettings, Conversation, Message
from app.db.session import Database, Scope

log = logging.getLogger(__name__)

DEFAULT_RETENTION_DAYS = 90


async def sweep(database: Database, workspace_id: uuid.UUID) -> int:
    """Removes messages past the retention period, then conversations left empty. Returns how
    many messages went."""
    async with database.session(Scope(workspace_id)) as session:
        days = await session.scalar(select(ChatSettings.retention_days))
        cutoff = datetime.now(UTC) - timedelta(days=days or DEFAULT_RETENTION_DAYS)
        removed = await session.execute(
            delete(Message)
            .where(Message.created_at < cutoff)
            .execution_options(synchronize_session=False)
        )
        await session.execute(
            delete(Conversation)
            .where(
                Conversation.updated_at < cutoff,
                ~exists(select(Message.id).where(Message.conversation_id == Conversation.id)),
            )
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    if removed.rowcount:
        log.info("Retention: %s, %d messages removed", workspace_id, removed.rowcount)
    return removed.rowcount or 0
