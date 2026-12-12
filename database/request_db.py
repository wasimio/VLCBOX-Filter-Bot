# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

import datetime
import logging
import uuid
from typing import Any, Dict, Optional, Tuple

from pymongo import ReturnDocument

logger = logging.getLogger(__name__)

VALID_REQUEST_STATUSES = ("pending", "approved", "rejected", "uploaded")


def normalize_request_doc(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return a backward-compatible copy of a request document with safe defaults."""
    if not doc:
        return None
    normalized = dict(doc)
    raw_status = normalized.get("status")
    status = str(raw_status).strip().lower() if raw_status else "pending"
    if status not in VALID_REQUEST_STATUSES:
        status = "pending"
    normalized["status"] = status

    if not normalized.get("requested_title"):
        normalized["requested_title"] = (
            normalized.get("title")
            or normalized.get("content")
            or "Untitled Request"
        )
    if not normalized.get("user_name"):
        uid = normalized.get("user_id")
        normalized["user_name"] = (
            normalized.get("username")
            or (f"User {uid}" if uid is not None else "Unknown User")
        )
    normalized.setdefault("processed_by", None)
    normalized.setdefault("processed_at", None)
    normalized.setdefault("uploaded_by", None)
    normalized.setdefault("uploaded_at", None)
    normalized.setdefault("last_admin_reply_at", None)
    normalized.setdefault("last_admin_reply_by", None)
    normalized.setdefault("admin_chat_id", None)
    normalized.setdefault("admin_message_id", None)
    normalized.setdefault("source_chat_id", None)
    normalized.setdefault("source_message_link", None)
    return normalized


class RequestDatabase:
    """MongoDB persistence layer for VLCBOX movie/series requests."""

    COUNTER_DOC_ID = "movie_request_id"
    ID_OFFSET = 1000

    def __init__(self, db_handle: Any = None):
        self._db = db_handle
        self._indexes_ensured = False

    def _get_db(self) -> Any:
        if self._db is None:
            from database.users_chats_db import db as users_db
            self._db = users_db.db
        return self._db

    @property
    def requests(self) -> Any:
        return self._get_db()["requests"]

    @property
    def counters(self) -> Any:
        return self._get_db()["counters"]

    async def ensure_indexes(self) -> None:
        """Create idempotent indexes on the requests collection (best-effort)."""
        if self._indexes_ensured:
            return
        try:
            await self.requests.create_index("request_id", unique=True)
            await self.requests.create_index([("admin_chat_id", 1), ("admin_message_id", 1)])
            await self.requests.create_index([("user_id", 1), ("status", 1)])
            self._indexes_ensured = True
        except Exception as exc:
            logger.warning("Could not ensure request indexes: %s", type(exc).__name__)

    async def next_request_id(self) -> str:
        """Atomically allocate the next human-readable request ID (e.g. REQ-1001)."""
        try:
            doc = await self.counters.find_one_and_update(
                {"_id": self.COUNTER_DOC_ID},
                {"$inc": {"seq": 1}},
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
            if doc and "seq" in doc:
                return f"REQ-{self.ID_OFFSET + int(doc['seq'])}"
        except Exception as exc:
            logger.warning("Counter increment fallback triggered: %s", type(exc).__name__)
        return f"REQ-{uuid.uuid4().hex[:8].upper()}"

    async def create_request(
        self,
        *,
        user_id: int,
        user_name: str,
        requested_title: str,
        username: Optional[str] = None,
        source: str = "command",
        source_chat_id: Optional[int] = None,
        source_message_link: Optional[str] = None,
        admin_chat_id: Optional[int] = None,
        created_at: Optional[datetime.datetime] = None,
    ) -> Dict[str, Any]:
        """Insert a new pending request document and return it."""
        await self.ensure_indexes()
        request_id = await self.next_request_id()
        now = created_at or datetime.datetime.now(datetime.timezone.utc)
        doc: Dict[str, Any] = {
            "request_id": request_id,
            "user_id": int(user_id),
            "user_name": (user_name or f"User {user_id}").strip(),
            "username": username.lstrip("@") if isinstance(username, str) and username else None,
            "requested_title": requested_title.strip(),
            "status": "pending",
            "source": source,
            "source_chat_id": int(source_chat_id) if source_chat_id is not None else None,
            "source_message_link": source_message_link,
            "admin_chat_id": int(admin_chat_id) if admin_chat_id is not None else None,
            "admin_message_id": None,
            "created_at": now,
            "processed_by": None,
            "processed_at": None,
            "uploaded_by": None,
            "uploaded_at": None,
            "last_admin_reply_at": None,
            "last_admin_reply_by": None,
        }
        await self.requests.insert_one(dict(doc))
        return normalize_request_doc(doc)  # type: ignore[return-value]

    async def get_request(self, request_id: str) -> Optional[Dict[str, Any]]:
        """Fetch a request by request_id with backward-compatible field defaults."""
        if not request_id:
            return None
        doc = await self.requests.find_one({"request_id": request_id})
        return normalize_request_doc(doc)

    async def get_request_by_admin_message(
        self,
        admin_chat_id: int,
        admin_message_id: int,
    ) -> Optional[Dict[str, Any]]:
        """Look up a request associated with a specific admin notification message."""
        if admin_chat_id is None or admin_message_id is None:
            return None
        doc = await self.requests.find_one(
            {
                "admin_chat_id": int(admin_chat_id),
                "admin_message_id": int(admin_message_id),
            }
        )
        return normalize_request_doc(doc)

    async def set_admin_message(
        self,
        request_id: str,
        admin_chat_id: int,
        admin_message_id: int,
    ) -> bool:
        """Store the admin group/channel message reference on a request document."""
        result = await self.requests.update_one(
            {"request_id": request_id},
            {
                "$set": {
                    "admin_chat_id": int(admin_chat_id),
                    "admin_message_id": int(admin_message_id),
                }
            },
        )
        return bool(getattr(result, "matched_count", 0))

    async def transition_status(
        self,
        request_id: str,
        new_status: str,
        admin_id: int,
        processed_at: Optional[datetime.datetime] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """
        Atomically transition a pending request to 'approved' or 'rejected'.

        Returns (updated_doc, None) if transition succeeded, or (None, existing_doc)
        if the request was missing or already processed.
        """
        if new_status not in ("approved", "rejected"):
            raise ValueError(f"Invalid target status: {new_status}")

        now = processed_at or datetime.datetime.now(datetime.timezone.utc)
        pending_filter = {
            "request_id": request_id,
            "$or": [
                {"status": "pending"},
                {"status": "PENDING"},
                {"status": {"$exists": False}},
                {"status": None},
            ],
        }
        updated = await self.requests.find_one_and_update(
            pending_filter,
            {
                "$set": {
                    "status": new_status,
                    "processed_by": int(admin_id),
                    "processed_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated is not None:
            return normalize_request_doc(updated), None

        existing = await self.get_request(request_id)
        return None, existing

    async def mark_uploaded(
        self,
        request_id: str,
        admin_id: int,
        uploaded_at: Optional[datetime.datetime] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """
        Atomically mark an approved (or pending) request as 'uploaded'.

        Returns (updated_doc, None) if succeeded, or (None, existing_doc) if missing/already uploaded/rejected.
        """
        now = uploaded_at or datetime.datetime.now(datetime.timezone.utc)
        eligible_filter = {
            "request_id": request_id,
            "$or": [
                {"status": "approved"},
                {"status": "APPROVED"},
                {"status": "pending"},
                {"status": "PENDING"},
                {"status": {"$exists": False}},
                {"status": None},
            ],
        }
        updated = await self.requests.find_one_and_update(
            eligible_filter,
            {
                "$set": {
                    "status": "uploaded",
                    "uploaded_by": int(admin_id),
                    "uploaded_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated is not None:
            return normalize_request_doc(updated), None

        existing = await self.get_request(request_id)
        return None, existing

    async def record_admin_reply(
        self,
        request_id: str,
        admin_id: int,
        replied_at: Optional[datetime.datetime] = None,
    ) -> bool:
        """Record custom admin reply metadata without altering the request's status."""
        now = replied_at or datetime.datetime.now(datetime.timezone.utc)
        result = await self.requests.update_one(
            {"request_id": request_id},
            {
                "$set": {
                    "last_admin_reply_at": now,
                    "last_admin_reply_by": int(admin_id),
                }
            },
        )
        return bool(getattr(result, "matched_count", 0))


request_db = RequestDatabase()
