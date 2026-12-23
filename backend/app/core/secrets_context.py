"""What each encrypted value is tied to. Changing a string here makes stored values unreadable."""

import uuid


def provider_key_context(workspace_id: uuid.UUID, key_id: uuid.UUID) -> str:
    return f"provider_keys.secret:{workspace_id}:{key_id}"
