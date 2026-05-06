"""
In-memory draft store.

Keyed by a draft_id (uuid). Stores:
  - the original transcript text (for Regenerate)
  - the generated handout dict (for re-rendering after edits, future)
  - the original Slack channel + thread_ts (where the @mention came from,
    so we know where to post the final PDF when approved)
  - the file_id of the PDF DM'd to Dr. Smiley (so Approve can share it)

NOTE: Heroku dynos restart at least daily and have ephemeral memory.
A draft that lives long enough to span a restart will be lost. For a
solo-DVM use case where drafts are reviewed within minutes, that's fine.
If this ever scales to multi-dyno, swap this for a Redis-backed store
without changing the public API.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Draft:
    draft_id: str
    transcript: str
    handout: dict[str, Any]
    origin_channel: str
    origin_thread_ts: str | None
    requesting_user: str       # who @mentioned the bot
    review_user: str           # who got the DM (Dr. Smiley)
    pdf_file_id: str | None = None  # filled in after upload to DM
    created_at: float = field(default_factory=time.time)


class DraftStore:
    def __init__(self, max_age_seconds: int = 60 * 60 * 24 * 2):
        self._drafts: dict[str, Draft] = {}
        self._lock = threading.Lock()
        self._max_age = max_age_seconds

    def create(
        self,
        transcript: str,
        handout: dict[str, Any],
        origin_channel: str,
        origin_thread_ts: str | None,
        requesting_user: str,
        review_user: str,
    ) -> Draft:
        draft = Draft(
            draft_id=str(uuid.uuid4()),
            transcript=transcript,
            handout=handout,
            origin_channel=origin_channel,
            origin_thread_ts=origin_thread_ts,
            requesting_user=requesting_user,
            review_user=review_user,
        )
        with self._lock:
            self._gc()
            self._drafts[draft.draft_id] = draft
        return draft

    def get(self, draft_id: str) -> Draft | None:
        with self._lock:
            return self._drafts.get(draft_id)

    def update(self, draft_id: str, **fields) -> None:
        with self._lock:
            d = self._drafts.get(draft_id)
            if not d:
                return
            for k, v in fields.items():
                setattr(d, k, v)

    def delete(self, draft_id: str) -> None:
        with self._lock:
            self._drafts.pop(draft_id, None)

    def _gc(self) -> None:
        cutoff = time.time() - self._max_age
        stale = [k for k, v in self._drafts.items() if v.created_at < cutoff]
        for k in stale:
            self._drafts.pop(k, None)


# Module-level singleton — convenient for the Flask app
store = DraftStore()
