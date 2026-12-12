# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

"""Bounded per-user conversation state and delivery deduplication for Secretary Mode."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from VLCBox.secretary.matcher import CatalogueFile, TitleGroup
from VLCBox.secretary.parser import MediaIntent

DEFAULT_SESSION_TTL = 300  # 5 minutes
DEFAULT_DELIVERY_DEDUP_TTL = 120  # 2 minutes
DEFAULT_REQUEST_DEDUP_TTL = 600  # 10 minutes
DEFAULT_MAX_SESSIONS = 1000
DEFAULT_MAX_DEDUP_ENTRIES = 2000


@dataclass
class SecretarySession:
    """Isolated per-user active selection state."""

    user_id: int
    chat_id: int
    session_id: str
    stage: str  # "awaiting_title_choice" | "awaiting_season" | "awaiting_episode" | "awaiting_quality" | "awaiting_clarification" | "not_found"
    intent: MediaIntent
    groups: List[TitleGroup] = field(default_factory=list)
    selected_group: Optional[TitleGroup] = None
    files: List[CatalogueFile] = field(default_factory=list)
    selected_season: Optional[int] = None
    selected_episode: Optional[int] = None
    available_seasons: List[int] = field(default_factory=list)
    available_episodes: List[int] = field(default_factory=list)
    requested_query: str = ""
    page: int = 0
    prompt_message_id: Optional[int] = None
    request_submitted: bool = False
    created_at: float = 0.0
    expires_at: float = 0.0


class SecretaryStateStore:
    """In-memory bounded session & deduplication store scoped strictly per user."""

    def __init__(
        self,
        *,
        ttl_seconds: int = DEFAULT_SESSION_TTL,
        delivery_dedup_ttl: int = DEFAULT_DELIVERY_DEDUP_TTL,
        request_dedup_ttl: int = DEFAULT_REQUEST_DEDUP_TTL,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        max_dedup_entries: int = DEFAULT_MAX_DEDUP_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.ttl_seconds = max(1, int(ttl_seconds))
        self.delivery_dedup_ttl = max(1, int(delivery_dedup_ttl))
        self.request_dedup_ttl = max(1, int(request_dedup_ttl))
        self.max_sessions = max(1, int(max_sessions))
        self.max_dedup_entries = max(1, int(max_dedup_entries))
        self._clock = clock

        self._sessions: "OrderedDict[int, SecretarySession]" = OrderedDict()
        self._recently_expired: "OrderedDict[int, float]" = OrderedDict()
        self._user_locks: "OrderedDict[int, asyncio.Lock]" = OrderedDict()
        self._delivered: "OrderedDict[Tuple[int, str, str], float]" = OrderedDict()
        self._recent_requests: "OrderedDict[Tuple[int, str], float]" = OrderedDict()

    def get_user_lock(self, user_id: int) -> asyncio.Lock:
        uid = int(user_id)
        lock = self._user_locks.get(uid)
        if lock is None:
            lock = asyncio.Lock()
            self._user_locks[uid] = lock
            while len(self._user_locks) > self.max_sessions * 2:
                oldest_uid, oldest_lock = next(iter(self._user_locks.items()))
                if oldest_lock.locked():
                    break
                self._user_locks.pop(oldest_uid, None)
        else:
            self._user_locks.move_to_end(uid)
        return lock

    def purge_expired(self) -> int:
        now = self._clock()
        expired_uids = [uid for uid, sess in self._sessions.items() if now > sess.expires_at]
        for uid in expired_uids:
            self._sessions.pop(uid, None)
            self._recently_expired[uid] = now + self.ttl_seconds
            while len(self._recently_expired) > self.max_sessions:
                self._recently_expired.popitem(last=False)

        stale_exp = [uid for uid, exp in self._recently_expired.items() if now > exp]
        for uid in stale_exp:
            self._recently_expired.pop(uid, None)

        expired_deliv = [k for k, exp in self._delivered.items() if now > exp]
        for k in expired_deliv:
            self._delivered.pop(k, None)

        expired_reqs = [k for k, exp in self._recent_requests.items() if now > exp]
        for k in expired_reqs:
            self._recent_requests.pop(k, None)

        return len(expired_uids)

    def create_session(
        self,
        *,
        user_id: int,
        chat_id: int,
        stage: str,
        intent: MediaIntent,
        groups: Optional[List[TitleGroup]] = None,
        selected_group: Optional[TitleGroup] = None,
        files: Optional[List[CatalogueFile]] = None,
        selected_season: Optional[int] = None,
        selected_episode: Optional[int] = None,
        available_seasons: Optional[List[int]] = None,
        available_episodes: Optional[List[int]] = None,
        requested_query: str = "",
        page: int = 0,
        prompt_message_id: Optional[int] = None,
    ) -> SecretarySession:
        self.purge_expired()
        uid = int(user_id)
        now = self._clock()
        session = SecretarySession(
            user_id=uid,
            chat_id=int(chat_id),
            session_id=uuid.uuid4().hex[:8],
            stage=stage,
            intent=intent,
            groups=list(groups or []),
            selected_group=selected_group,
            files=list(files or []),
            selected_season=selected_season,
            selected_episode=selected_episode,
            available_seasons=list(available_seasons or []),
            available_episodes=list(available_episodes or []),
            requested_query=requested_query or intent.title or intent.raw_text,
            page=page,
            prompt_message_id=prompt_message_id,
            created_at=now,
            expires_at=now + self.ttl_seconds,
        )
        self._sessions.pop(uid, None)
        self._recently_expired.pop(uid, None)
        self._sessions[uid] = session
        while len(self._sessions) > self.max_sessions:
            self._sessions.popitem(last=False)
        return session

    def get_session(
        self,
        user_id: int,
        session_id: Optional[str] = None,
    ) -> Tuple[Optional[SecretarySession], bool]:
        """Return (session, was_expired). Enforces strict user_id and optional session_id ownership."""
        self.purge_expired()
        uid = int(user_id)
        session = self._sessions.get(uid)
        if session is None:
            was_exp = uid in self._recently_expired
            return None, was_exp
        now = self._clock()
        if now > session.expires_at:
            self._sessions.pop(uid, None)
            self._recently_expired[uid] = now + self.ttl_seconds
            return None, True
        if session_id is not None and session.session_id != session_id:
            # Stale button from a superseded session for this user
            return None, True
        self._sessions.move_to_end(uid)
        return session, False

    def refresh_session(self, session: SecretarySession) -> None:
        now = self._clock()
        session.expires_at = now + self.ttl_seconds
        if int(session.user_id) in self._sessions:
            self._sessions.move_to_end(int(session.user_id))

    def clear_session(self, user_id: int, session_id: Optional[str] = None) -> bool:
        uid = int(user_id)
        self._recently_expired.pop(uid, None)
        session = self._sessions.get(uid)
        if session is None:
            return False
        if session_id is not None and session.session_id != session_id:
            return False
        self._sessions.pop(uid, None)
        return True

    def is_duplicate_delivery(self, user_id: int, session_id: str, file_id: str) -> bool:
        self.purge_expired()
        key = (int(user_id), str(session_id), str(file_id))
        exp = self._delivered.get(key)
        if exp is None:
            return False
        if self._clock() > exp:
            self._delivered.pop(key, None)
            return False
        return True

    def mark_delivered(self, user_id: int, session_id: str, file_id: str) -> None:
        self.purge_expired()
        key = (int(user_id), str(session_id), str(file_id))
        self._delivered.pop(key, None)
        self._delivered[key] = self._clock() + self.delivery_dedup_ttl
        while len(self._delivered) > self.max_dedup_entries:
            self._delivered.popitem(last=False)

    def is_recent_request(self, user_id: int, normalized_title: str) -> bool:
        self.purge_expired()
        key = (int(user_id), str(normalized_title).strip().lower())
        exp = self._recent_requests.get(key)
        if exp is None:
            return False
        if self._clock() > exp:
            self._recent_requests.pop(key, None)
            return False
        return True

    def mark_request_submitted(self, user_id: int, normalized_title: str) -> None:
        self.purge_expired()
        key = (int(user_id), str(normalized_title).strip().lower())
        self._recent_requests.pop(key, None)
        self._recent_requests[key] = self._clock() + self.request_dedup_ttl
        while len(self._recent_requests) > self.max_dedup_entries:
            self._recent_requests.popitem(last=False)

    def clear_all(self) -> None:
        self._sessions.clear()
        self._recently_expired.clear()
        self._delivered.clear()
        self._recent_requests.clear()


state_store = SecretaryStateStore()
