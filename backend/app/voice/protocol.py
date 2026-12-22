"""What the voice worker and the API agree on. The worker imports this, so nothing here may import
the database, the settings or the providers.

Over the worker's one connection for a session, audio is sent as binary and the rest as JSON
objects with a `type`.

Worker to API:
  binary               the member's speech, as it comes
  ask                  the member stopped speaking: answer what was sent since the last `ask`
  played {number}      this sentence, and every one before it, was played in full
  interrupt            the member spoke over the answer
  discard              forget the speech sent since the last `ask`
  renew                keep the session open

API to worker, for each `ask`, in this order:
  not_heard | heard {conversation_id, text}
  say {number, text, citations}, binary audio, say_end {number}      for each sentence
  failed {code}
  done {message_id}
  end                  always last, also after an interruption
"""

# 16-bit little-endian mono PCM: 16 kHz from the member, 24 kHz to them.
HEARD_RATE = 16_000
SPOKEN_RATE = 24_000
SAMPLE_BYTES = 2

# The worker's token, and how often it renews it.
TOKEN_SECONDS = 300
RENEW_SECONDS = 20

CLAIM_PATH = "/api/voice-worker/claim"
# How long the API holds a claim open when no session is waiting.
CLAIM_WAIT_SECONDS = 20


def session_path(workspace_id: str, session_id: str) -> str:
    return f"/api/voice-worker/workspaces/{workspace_id}/sessions/{session_id}"
