# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

import asyncio
import datetime
import hashlib
import html
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

from database.request_db import RequestDatabase, request_db as default_request_db
from info import ADMINS, CHNL_LNK, GRP_LNK, REQST_CHANNEL

try:
    from pyrogram import enums
    from pyrogram.errors import (
        ChatWriteForbidden,
        FloodWait,
        InputUserDeactivated,
        MessageNotModified,
        PeerIdInvalid,
        UserIsBlocked,
    )
    from pyrogram.types import ForceReply, InlineKeyboardButton, InlineKeyboardMarkup
except ImportError:  # pragma: no cover - lightweight fallback for test environments without pyrofork
    enums = None

    class FloodWait(Exception):
        def __init__(self, value: int = 1):
            self.value = value

    class UserIsBlocked(Exception):
        pass

    class InputUserDeactivated(Exception):
        pass

    class PeerIdInvalid(Exception):
        pass

    class ChatWriteForbidden(Exception):
        pass

    class MessageNotModified(Exception):
        pass

    class ForceReply:  # type: ignore[no-redef]
        def __init__(self, selective: bool = True):
            self.selective = selective

    class InlineKeyboardButton:  # type: ignore[no-redef]
        def __init__(self, text: str, callback_data: Optional[str] = None, url: Optional[str] = None):
            self.text = text
            self.callback_data = callback_data
            self.url = url

    class InlineKeyboardMarkup:  # type: ignore[no-redef]
        def __init__(self, inline_keyboard):
            self.inline_keyboard = inline_keyboard


logger = logging.getLogger(__name__)
if logger.level == logging.NOTSET:
    logger.setLevel(logging.INFO)

CB_APPROVE_PREFIX = "req_app"
CB_REJECT_PREFIX = "req_rej"
CB_REPLY_PREFIX = "req_rep"
CB_UPLOAD_DONE_PREFIX = "req_up"
CB_REQUEST_FILE_PREFIX = "request_file"

REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
REQUEST_CALLBACK_RE = re.compile(r"^(req_(?:app|rej|rep|up))#([A-Za-z0-9_-]{1,48})$")
GROUP_ANONYMOUS_BOT_ID = 1087968824

MAX_CALLBACK_BYTES = 64
MAX_TITLE_CHARS = 300
MAX_TELEGRAM_MESSAGE_CHARS = 4096
MAX_CUSTOM_REPLY_CHARS = 3500
DEFAULT_REPLY_SESSION_TTL = 300  # 5 minutes
_MAX_QUERY_CACHE = 2000

UNAUTHORIZED_ALERT = "⛔ You are not authorized to perform this action."

_REQUEST_QUERY_CACHE: "OrderedDict[str, str]" = OrderedDict()


@dataclass
class ReplySession:
    """Per-admin pending custom reply session scoped to a specific chat and request."""

    admin_id: int
    chat_id: int
    request_id: str
    target_user_id: int
    requested_title: str
    created_at: float
    expires_at: float
    prompt_message_id: Optional[int] = None
    request_admin_message_id: Optional[int] = None
    origin_chat_id: Optional[int] = None


class ReplySessionManager:
    """
    Bounded in-memory store for custom admin reply sessions.

    Limitation: Sessions live in process memory to avoid introducing a Redis dependency.
    If the Heroku dyno restarts mid-reply, the in-memory session is cleared and the admin
    simply clicks "Custom Reply" again (all requests and statuses remain safe in MongoDB).
    """

    def __init__(
        self,
        ttl_seconds: int = DEFAULT_REPLY_SESSION_TTL,
        clock: Callable[[], float] = time.monotonic,
        max_sessions: int = 1000,
    ):
        self.ttl_seconds = max(1, int(ttl_seconds))
        self._clock = clock
        self._max_sessions = max_sessions
        self._sessions: "OrderedDict[Tuple[int, int], ReplySession]" = OrderedDict()

    def _key(self, chat_id: int, admin_id: int) -> Tuple[int, int]:
        return (int(chat_id), int(admin_id))

    def purge_expired(self) -> int:
        now = self._clock()
        expired_keys = [k for k, sess in self._sessions.items() if now > sess.expires_at]
        for k in expired_keys:
            self._sessions.pop(k, None)
        return len(expired_keys)

    def start_session(
        self,
        *,
        admin_id: int,
        chat_id: int,
        request_id: str,
        target_user_id: int,
        requested_title: str,
        prompt_message_id: Optional[int] = None,
        request_admin_message_id: Optional[int] = None,
        origin_chat_id: Optional[int] = None,
    ) -> Tuple[ReplySession, Optional[ReplySession]]:
        self.purge_expired()
        key = self._key(chat_id, admin_id)
        previous = self._sessions.pop(key, None)
        now = self._clock()
        session = ReplySession(
            admin_id=int(admin_id),
            chat_id=int(chat_id),
            request_id=request_id,
            target_user_id=int(target_user_id),
            requested_title=requested_title,
            created_at=now,
            expires_at=now + self.ttl_seconds,
            prompt_message_id=prompt_message_id,
            request_admin_message_id=request_admin_message_id,
            origin_chat_id=int(origin_chat_id) if origin_chat_id is not None else int(chat_id),
        )
        self._sessions[key] = session
        while len(self._sessions) > self._max_sessions:
            self._sessions.popitem(last=False)
        return session, previous

    def get_session(self, chat_id: int, admin_id: int) -> Tuple[Optional[ReplySession], bool]:
        """Return (session, was_expired). Removes expired sessions automatically."""
        key = self._key(chat_id, admin_id)
        session = self._sessions.get(key)
        now = self._clock()
        # Clean other expired entries quietly
        other_expired = [
            k for k, s in self._sessions.items() if k != key and now > s.expires_at
        ]
        for k in other_expired:
            self._sessions.pop(k, None)

        if session is None:
            return None, False
        if now > session.expires_at:
            self._sessions.pop(key, None)
            return session, True
        return session, False

    def pop_session(self, chat_id: int, admin_id: int) -> Optional[ReplySession]:
        return self._sessions.pop(self._key(chat_id, admin_id), None)

    def find_session_by_prompt(
        self,
        chat_id: int,
        reply_to_message_id: Optional[int],
    ) -> Tuple[Optional[ReplySession], bool]:
        """Resolve a session when an anonymous admin replies directly to the bot's prompt."""
        if reply_to_message_id is None:
            return None, False
        cid = int(chat_id)
        rid = int(reply_to_message_id)
        now = self._clock()
        for key, sess in list(self._sessions.items()):
            if sess.chat_id == cid and sess.prompt_message_id == rid:
                if now > sess.expires_at:
                    self._sessions.pop(key, None)
                    return sess, True
                return sess, False
        return None, False

    def clear_sessions_for_request(self, request_id: str) -> int:
        keys = [k for k, s in self._sessions.items() if s.request_id == request_id]
        for k in keys:
            self._sessions.pop(k, None)
        return len(keys)

    def clear_all(self) -> None:
        self._sessions.clear()


def is_valid_callback_bytes(data: Optional[str]) -> bool:
    if not isinstance(data, str) or not data:
        return False
    return 1 <= len(data.encode("utf-8")) <= MAX_CALLBACK_BYTES


def make_request_callback(prefix: str, request_id: str) -> str:
    if prefix not in (CB_APPROVE_PREFIX, CB_REJECT_PREFIX, CB_REPLY_PREFIX, CB_UPLOAD_DONE_PREFIX):
        raise ValueError(f"Unsupported request callback prefix: {prefix}")
    if not REQUEST_ID_RE.match(request_id or ""):
        raise ValueError(f"Invalid request_id: {request_id!r}")
    cb = f"{prefix}#{request_id}"
    if not is_valid_callback_bytes(cb):
        raise ValueError(f"Callback data exceeds {MAX_CALLBACK_BYTES} bytes")
    return cb


def parse_request_callback(data: Optional[str]) -> Optional[Tuple[str, str]]:
    if not isinstance(data, str) or not is_valid_callback_bytes(data):
        return None
    match = REQUEST_CALLBACK_RE.match(data)
    if not match:
        return None
    prefix, request_id = match.groups()
    action_map = {
        CB_APPROVE_PREFIX: "approve",
        CB_REJECT_PREFIX: "reject",
        CB_REPLY_PREFIX: "reply",
        CB_UPLOAD_DONE_PREFIX: "upload_done",
    }
    action = action_map.get(prefix)
    if not action:
        return None
    return action, request_id


def build_request_file_callback(title: str) -> str:
    """Build a callback_data for the search 'Request' button guaranteed <= 64 UTF-8 bytes."""
    clean = re.sub(r"\s+", " ", (title or "").strip())
    if not clean:
        clean = "Movie Request"
    direct = f"{CB_REQUEST_FILE_PREFIX}#{clean}"
    if len(direct.encode("utf-8")) <= MAX_CALLBACK_BYTES:
        return direct
    digest = hashlib.sha1(clean.encode("utf-8")).hexdigest()[:10]
    _REQUEST_QUERY_CACHE[digest] = clean[:MAX_TITLE_CHARS]
    _REQUEST_QUERY_CACHE.move_to_end(digest)
    while len(_REQUEST_QUERY_CACHE) > _MAX_QUERY_CACHE:
        _REQUEST_QUERY_CACHE.popitem(last=False)
    return f"{CB_REQUEST_FILE_PREFIX}#k:{digest}"


def resolve_request_file_query(payload: str) -> Optional[str]:
    """Resolve the requested title from a request_file#<payload> callback."""
    if not payload:
        return None
    if payload.startswith("k:"):
        token = payload[2:]
        return _REQUEST_QUERY_CACHE.get(token)
    return payload.strip() or None


def is_authorized_admin(user: Any, admins: Optional[Sequence[Any]] = None) -> bool:
    """Check whether the Telegram user is in the configured ADMINS list."""
    if user is None:
        return False
    user_id = getattr(user, "id", None)
    if user_id is None:
        return False
    admin_list = ADMINS if admins is None else admins
    try:
        uid_int = int(user_id)
    except (TypeError, ValueError):
        return False
    uid_str = str(uid_int)
    username = (getattr(user, "username", None) or "").lstrip("@").lower()
    for entry in admin_list:
        if isinstance(entry, int) and entry == uid_int:
            return True
        if isinstance(entry, str):
            clean = entry.strip().lstrip("@")
            if clean == uid_str or (username and clean.lower() == username):
                return True
    return False


def _display_name_from_user(user: Any, fallback: str = "User") -> str:
    if not user:
        return fallback
    first = getattr(user, "first_name", None) or ""
    last = getattr(user, "last_name", None) or ""
    full = f"{first} {last}".strip()
    if full:
        return full
    username = getattr(user, "username", None)
    if username:
        return f"@{username.lstrip('@')}"
    uid = getattr(user, "id", None)
    return f"User {uid}" if uid is not None else fallback


def _user_html_mention(user_id: Optional[int], user_name: Optional[str]) -> str:
    safe_name = html.escape(str(user_name or (f"User {user_id}" if user_id else "Unknown")))
    if user_id is None:
        return safe_name
    return f'<a href="tg://user?id={int(user_id)}">{safe_name}</a>'


def _format_dt(value: Any) -> str:
    if isinstance(value, datetime.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(datetime.timezone.utc)
        return value.strftime("%Y-%m-%d %H:%M UTC")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return "N/A"


def _html_parse_mode() -> Any:
    return getattr(getattr(enums, "ParseMode", None), "HTML", "HTML")


def format_admin_request_text(
    req_doc: Dict[str, Any],
    *,
    admin_name: Optional[str] = None,
) -> str:
    """Format the rich admin-group request notification for pending/approved/rejected states."""
    status = str(req_doc.get("status") or "pending").lower()
    request_id = html.escape(str(req_doc.get("request_id") or "N/A"))
    user_id = req_doc.get("user_id")
    user_mention = _user_html_mention(user_id, req_doc.get("user_name"))
    title = html.escape(str(req_doc.get("requested_title") or "Untitled Request"))
    submitted = html.escape(_format_dt(req_doc.get("created_at")))

    if status == "approved":
        header = "✅ <b>REQUEST APPROVED</b>"
        status_label = "APPROVED"
    elif status == "uploaded":
        header = "📦 <b>UPLOAD COMPLETED</b>"
        status_label = "UPLOADED"
    elif status == "rejected":
        header = "❌ <b>REQUEST REJECTED</b>"
        status_label = "REJECTED"
    else:
        header = "🎬 <b>NEW REQUEST</b>"
        status_label = "PENDING"

    lines = [
        header,
        "",
        f"👤 <b>User:</b> {user_mention}",
        f"🆔 <b>User ID:</b> <code>{html.escape(str(user_id))}</code>",
        f"🎞 <b>Title:</b> <code>{title}</code>",
        f"🔖 <b>Request ID:</b> <code>{request_id}</code>",
        f"📅 <b>Submitted:</b> <code>{submitted}</code>",
        "",
        f"📌 <b>Status:</b> <b>{status_label}</b>",
    ]

    if status in ("approved", "rejected", "uploaded"):
        processed_by = req_doc.get("processed_by")
        if processed_by is not None:
            role_label = "Approved By" if status in ("approved", "uploaded") else "Processed By"
            display_admin = admin_name if status == "approved" and admin_name else f"Admin {processed_by}"
            admin_mention = _user_html_mention(processed_by, display_admin)
            lines.append(
                f"👮 <b>{role_label}:</b> {admin_mention} (<code>{html.escape(str(processed_by))}</code>)"
            )
        if req_doc.get("processed_at") is not None:
            processed_at = html.escape(_format_dt(req_doc.get("processed_at")))
            time_label = "Approved At" if status in ("approved", "uploaded") else "Processed At"
            lines.append(f"🕒 <b>{time_label}:</b> <code>{processed_at}</code>")

    if status == "uploaded":
        uploaded_by = req_doc.get("uploaded_by")
        if uploaded_by is not None:
            up_mention = _user_html_mention(uploaded_by, admin_name or f"Admin {uploaded_by}")
            lines.append(
                f"📦 <b>Uploaded By:</b> {up_mention} (<code>{html.escape(str(uploaded_by))}</code>)"
            )
        uploaded_at = html.escape(_format_dt(req_doc.get("uploaded_at")))
        lines.append(f"🕒 <b>Uploaded At:</b> <code>{uploaded_at}</code>")

    return "\n".join(lines)


def _is_valid_tme_link(url: Optional[str]) -> bool:
    return isinstance(url, str) and url.startswith(("https://t.me/", "http://t.me/"))


def build_admin_request_keyboard(
    request_id: str,
    message_link: Optional[str] = None,
) -> InlineKeyboardMarkup:
    """Build the Approve / Reject / Custom Reply inline keyboard for pending requests."""
    rows = [
        [
            InlineKeyboardButton("✅ Approve", callback_data=make_request_callback(CB_APPROVE_PREFIX, request_id)),
            InlineKeyboardButton("❌ Reject", callback_data=make_request_callback(CB_REJECT_PREFIX, request_id)),
        ],
        [
            InlineKeyboardButton("💬 Custom Reply", callback_data=make_request_callback(CB_REPLY_PREFIX, request_id)),
        ],
    ]
    if _is_valid_tme_link(message_link):
        rows.append([InlineKeyboardButton("🔗 View Request", url=str(message_link))])
    return InlineKeyboardMarkup(rows)


def build_approved_request_keyboard(
    request_id: str,
    message_link: Optional[str] = None,
) -> InlineKeyboardMarkup:
    """Build the Upload Done / Custom Reply inline keyboard for approved requests."""
    rows = [
        [
            InlineKeyboardButton("📦 Upload Done", callback_data=make_request_callback(CB_UPLOAD_DONE_PREFIX, request_id)),
        ],
        [
            InlineKeyboardButton("💬 Custom Reply", callback_data=make_request_callback(CB_REPLY_PREFIX, request_id)),
        ],
    ]
    if _is_valid_tme_link(message_link):
        rows.append([InlineKeyboardButton("🔗 View Request", url=str(message_link))])
    return InlineKeyboardMarkup(rows)


def _build_uploaded_user_keyboard() -> Optional[InlineKeyboardMarkup]:
    row = []
    if CHNL_LNK:
        row.append(InlineKeyboardButton("📢 Updates Channel", url=str(CHNL_LNK)))
    if GRP_LNK:
        row.append(InlineKeyboardButton("🎬 Search in Group", url=str(GRP_LNK)))
    return InlineKeyboardMarkup([row]) if row else None


def format_user_status_message(req_doc: Dict[str, Any], status: str) -> str:
    """Build the private notification sent to the requester when approved, rejected, or uploaded."""
    request_id = html.escape(str(req_doc.get("request_id") or ""))
    title = html.escape(str(req_doc.get("requested_title") or ""))

    if status == "approved":
        return (
            "🎉 <b>Good news! Your request has been approved.</b>\n\n"
            f"🎞 <b>Title:</b> <code>{title}</code>\n"
            f"🔖 <b>Request ID:</b> <code>{request_id}</code>\n\n"
            "Our team has received your request and will process it.\n\n"
            "Thank you for using VLCBOX!"
        )
    if status == "uploaded":
        return (
            "✅ <b>Your Requested Content Has Been Uploaded!</b>\n\n"
            f"🎞 <b>Title:</b> <code>{title}</code>\n"
            f"🔖 <b>Request ID:</b> <code>{request_id}</code>\n\n"
            "Your requested movie/series is now available. Kindly search in our group to get your files!\n\n"
            "Thank you for using VLCBOX! 🎬"
        )
    return (
        "❌ <b>Request Update</b>\n\n"
        f"🎞 <b>Title:</b> <code>{title}</code>\n"
        f"🔖 <b>Request ID:</b> <code>{request_id}</code>\n\n"
        "Unfortunately, your request could not be accepted at this time.\n\n"
        "You can submit another request with the correct title or additional details.\n\n"
        "Thank you for using VLCBOX."
    )


def format_custom_reply_for_user(req_doc: Dict[str, Any], reply_html: str) -> str:
    """Build the private message delivered to the requester from a Custom Reply."""
    request_id = html.escape(str(req_doc.get("request_id") or ""))
    title = html.escape(str(req_doc.get("requested_title") or ""))
    return (
        "💬 <b>Message from VLCBOX Admin</b>\n"
        f"🔖 <b>Request ID:</b> <code>{request_id}</code>\n"
        f"🎞 <b>Title:</b> <code>{title}</code>\n\n"
        f"{reply_html}"
    )


def extract_safe_reply_html(message: Any) -> str:
    """Extract safe HTML from a Telegram message, preserving entity formatting while escaping raw HTML."""
    raw_text = getattr(message, "text", None)
    if raw_text is None:
        raw_text = getattr(message, "caption", None)
    if not raw_text:
        return ""
    entities = getattr(message, "entities", None) or getattr(message, "caption_entities", None)
    if entities and hasattr(raw_text, "html"):
        try:
            return str(raw_text.html).strip()
        except Exception:
            pass
    return html.escape(str(raw_text).strip())


def _is_exc_named(exc: Exception, *names: str) -> bool:
    return type(exc).__name__ in names


async def _answer_callback_safe(
    query: Any,
    text: Optional[str] = None,
    *,
    show_alert: bool = False,
) -> bool:
    try:
        kwargs: Dict[str, Any] = {}
        if text is not None:
            kwargs["text"] = text
        if show_alert:
            kwargs["show_alert"] = True
        await query.answer(**kwargs)
        return True
    except Exception:
        return False


async def _edit_message_safe(
    message: Any,
    text: str,
    *,
    reply_markup: Any = None,
) -> bool:
    if message is None:
        return False
    for attempt in range(2):
        try:
            await message.edit_text(
                text,
                reply_markup=reply_markup,
                parse_mode=_html_parse_mode(),
                disable_web_page_preview=True,
            )
            return True
        except Exception as exc:
            if isinstance(exc, MessageNotModified) or _is_exc_named(exc, "MessageNotModified"):
                return True
            if (isinstance(exc, FloodWait) or _is_exc_named(exc, "FloodWait")) and attempt == 0:
                wait_s = min(int(getattr(exc, "value", getattr(exc, "x", 1)) or 1), 10)
                await asyncio.sleep(max(1, wait_s))
                continue
            logger.warning("Failed to update admin request message: %s", type(exc).__name__)
            return False
    return False


async def _send_dm_safe(
    client: Any,
    user_id: int,
    text: str,
    *,
    reply_markup: Any = None,
    max_flood_sleep: int = 5,
) -> Tuple[bool, str]:
    """
    Send a private message to a Telegram user safely.

    Returns (delivered, reason_code), where reason_code is one of:
    'ok', 'blocked', 'deactivated', 'unreachable', 'rate_limited', 'error'.
    """
    for attempt in range(2):
        try:
            kwargs: Dict[str, Any] = {
                "chat_id": int(user_id),
                "text": text,
                "parse_mode": _html_parse_mode(),
                "disable_web_page_preview": True,
            }
            if reply_markup is not None:
                kwargs["reply_markup"] = reply_markup
            await client.send_message(**kwargs)
            return True, "ok"
        except Exception as exc:
            if isinstance(exc, UserIsBlocked) or _is_exc_named(exc, "UserIsBlocked"):
                return False, "blocked"
            if isinstance(exc, InputUserDeactivated) or _is_exc_named(exc, "InputUserDeactivated"):
                return False, "deactivated"
            if isinstance(exc, (PeerIdInvalid, ChatWriteForbidden)) or _is_exc_named(
                exc, "PeerIdInvalid", "ChatWriteForbidden"
            ):
                return False, "unreachable"
            if isinstance(exc, FloodWait) or _is_exc_named(exc, "FloodWait"):
                wait_s = int(getattr(exc, "value", getattr(exc, "x", 1)) or 1)
                if attempt == 0 and wait_s <= max_flood_sleep:
                    await asyncio.sleep(max(1, wait_s))
                    continue
                logger.warning("FloodWait (%ss) sending DM to user_id=%s", wait_s, user_id)
                return False, "rate_limited"
            logger.error("Failed sending DM to user_id=%s (%s)", user_id, type(exc).__name__)
            return False, "error"
    return False, "error"


def _delivery_failure_notice(reason: str) -> str:
    notices = {
        "blocked": "the requester has blocked the bot",
        "deactivated": "the requester's Telegram account is deactivated",
        "unreachable": "the requester has not started a private chat with the bot",
        "rate_limited": "Telegram rate limit (FloodWait) prevented immediate delivery",
        "error": "a Telegram/network error occurred",
    }
    return notices.get(reason, "delivery failed")


class RequestManager:
    """Coordinates request creation, atomic approve/reject callbacks, and custom admin replies."""

    def __init__(
        self,
        db: Optional[RequestDatabase] = None,
        session_manager: Optional[ReplySessionManager] = None,
        admins_provider: Optional[Callable[[], Sequence[Any]]] = None,
        reqst_channel_provider: Optional[Callable[[], Optional[int]]] = None,
    ):
        self.db = db or default_request_db
        self.sessions = session_manager or ReplySessionManager()
        self._admins_provider = admins_provider or (lambda: ADMINS)
        self._reqst_channel_provider = reqst_channel_provider or (lambda: REQST_CHANNEL)

    def _get_admins(self) -> Sequence[Any]:
        return self._admins_provider()

    def _get_reqst_channel(self) -> Optional[int]:
        return self._reqst_channel_provider()

    def _is_valid_admin_context(
        self,
        chat_id: Optional[int],
        req_doc: Optional[Dict[str, Any]],
        message_id: Optional[int] = None,
    ) -> bool:
        if chat_id is None:
            return False
        try:
            cid = int(chat_id)
        except (TypeError, ValueError):
            return False

        expected_channel = self._get_reqst_channel()
        if req_doc is not None:
            stored_chat = req_doc.get("admin_chat_id")
            if stored_chat is not None and cid != int(stored_chat):
                return False
            if stored_chat is None and expected_channel is not None and cid != int(expected_channel):
                return False
            stored_msg = req_doc.get("admin_message_id")
            if stored_msg is not None and message_id is not None and int(message_id) != int(stored_msg):
                return False
        elif expected_channel is not None and cid != int(expected_channel):
            return False

        return True

    async def submit_request(
        self,
        client: Any,
        *,
        user: Any,
        requested_title: str,
        source: str = "command",
        source_chat_id: Optional[int] = None,
        source_message_link: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Persist a new movie/series request and notify the admin group."""
        reqst_channel = self._get_reqst_channel()
        if reqst_channel is None:
            return None
        if user is None or getattr(user, "id", None) is None:
            return None

        clean_title = re.sub(r"\s+", " ", (requested_title or "").strip())
        if len(clean_title) < 3:
            return None
        clean_title = clean_title[:MAX_TITLE_CHARS]

        user_id = int(user.id)
        user_name = _display_name_from_user(user, fallback=f"User {user_id}")
        username = getattr(user, "username", None)

        req_doc = await self.db.create_request(
            user_id=user_id,
            user_name=user_name,
            username=username,
            requested_title=clean_title,
            source=source,
            source_chat_id=source_chat_id,
            source_message_link=source_message_link,
            admin_chat_id=reqst_channel,
        )

        text = format_admin_request_text(req_doc)
        markup = build_admin_request_keyboard(
            req_doc["request_id"],
            message_link=source_message_link,
        )

        sent = None
        for attempt in range(2):
            try:
                sent = await client.send_message(
                    chat_id=int(reqst_channel),
                    text=text,
                    reply_markup=markup,
                    parse_mode=_html_parse_mode(),
                    disable_web_page_preview=True,
                )
                break
            except Exception as exc:
                if (isinstance(exc, FloodWait) or _is_exc_named(exc, "FloodWait")) and attempt == 0:
                    wait_s = min(int(getattr(exc, "value", getattr(exc, "x", 1)) or 1), 10)
                    await asyncio.sleep(max(1, wait_s))
                    continue
                logger.error(
                    "Failed sending request notification request_id=%s (%s)",
                    req_doc["request_id"],
                    type(exc).__name__,
                )
                raise

        if sent is not None and getattr(sent, "id", None) is not None:
            await self.db.set_admin_message(req_doc["request_id"], int(reqst_channel), int(sent.id))
            req_doc["admin_message_id"] = int(sent.id)

        logger.info(
            "Request submitted request_id=%s user_id=%s source=%s",
            req_doc["request_id"],
            user_id,
            source,
        )
        return req_doc

    async def handle_action_callback(self, client: Any, query: Any) -> bool:
        """Handle req_app#, req_rej#, and req_rep# admin callback queries."""
        parsed = parse_request_callback(getattr(query, "data", None))
        if parsed is None:
            return False

        action, request_id = parsed
        from_user = getattr(query, "from_user", None)
        admin_id = getattr(from_user, "id", None)
        msg = getattr(query, "message", None)
        chat_id = getattr(getattr(msg, "chat", None), "id", None)
        msg_id = getattr(msg, "id", None)

        logger.info(
            "Request callback received action=%s request_id=%s user_id=%s chat_id=%s",
            action,
            request_id,
            admin_id,
            chat_id,
        )

        authorized = is_authorized_admin(from_user, self._get_admins())
        logger.info(
            "Admin authorization result action=%s request_id=%s user_id=%s authorized=%s",
            action,
            request_id,
            admin_id,
            authorized,
        )
        if not authorized:
            await _answer_callback_safe(query, UNAUTHORIZED_ALERT, show_alert=True)
            return True

        req_doc = await self.db.get_request(request_id)
        logger.info(
            "Request lookup result request_id=%s found=%s status=%s",
            request_id,
            req_doc is not None,
            req_doc.get("status") if req_doc else None,
        )
        if req_doc is None:
            await _answer_callback_safe(
                query,
                "❌ This request could not be found or has been deleted.",
                show_alert=True,
            )
            return True

        if not self._is_valid_admin_context(chat_id, req_doc, msg_id):
            logger.warning(
                "Invalid chat/message context for request_id=%s chat_id=%s msg_id=%s",
                request_id,
                chat_id,
                msg_id,
            )
            await _answer_callback_safe(
                query,
                "⚠️ This action is only valid inside the configured admin request group.",
                show_alert=True,
            )
            return True

        if action in ("approve", "reject"):
            target_status = "approved" if action == "approve" else "rejected"
            await self._process_decision(client, query, req_doc, target_status)
            return True

        if action == "upload_done":
            await self._process_upload_done(client, query, req_doc)
            return True

        if action == "reply":
            await self._start_custom_reply(client, query, req_doc)
            return True

        return False

    def _markup_for_status(self, req_doc: Dict[str, Any]) -> Optional[InlineKeyboardMarkup]:
        status = str(req_doc.get("status") or "pending").lower()
        link = req_doc.get("source_message_link")
        if status == "pending":
            return build_admin_request_keyboard(req_doc["request_id"], message_link=link)
        if status == "approved":
            return build_approved_request_keyboard(req_doc["request_id"], message_link=link)
        return None

    async def _process_decision(
        self,
        client: Any,
        query: Any,
        req_doc: Dict[str, Any],
        target_status: str,
    ) -> None:
        request_id = req_doc["request_id"]
        from_user = query.from_user
        admin_id = int(from_user.id)
        admin_name = _display_name_from_user(from_user, fallback=f"Admin {admin_id}")
        msg = getattr(query, "message", None)

        if req_doc["status"] != "pending":
            logger.info(
                "Duplicate action attempt ignored request_id=%s existing_status=%s attempted=%s admin_id=%s",
                request_id,
                req_doc["status"],
                target_status,
                admin_id,
            )
            await _edit_message_safe(
                msg,
                format_admin_request_text(req_doc),
                reply_markup=self._markup_for_status(req_doc),
            )
            await _answer_callback_safe(
                query,
                f"⚠️ Request {request_id} has already been {req_doc['status']}.",
                show_alert=True,
            )
            return

        updated, existing = await self.db.transition_status(
            request_id,
            target_status,
            admin_id=admin_id,
        )
        if updated is None:
            if existing is None:
                await _answer_callback_safe(
                    query,
                    "❌ This request no longer exists or was deleted.",
                    show_alert=True,
                )
            else:
                logger.info(
                    "Concurrent duplicate action prevented request_id=%s status=%s admin_id=%s",
                    request_id,
                    existing["status"],
                    admin_id,
                )
                await _edit_message_safe(
                    msg,
                    format_admin_request_text(existing),
                    reply_markup=self._markup_for_status(existing),
                )
                await _answer_callback_safe(
                    query,
                    f"⚠️ Request {request_id} has already been {existing['status']}.",
                    show_alert=True,
                )
            return

        logger.info(
            "Request status updated request_id=%s status=%s processed_by=%s",
            request_id,
            target_status,
            admin_id,
        )
        self.sessions.clear_sessions_for_request(request_id)

        updated_text = format_admin_request_text(updated, admin_name=admin_name)
        new_markup = (
            build_approved_request_keyboard(
                request_id,
                message_link=updated.get("source_message_link"),
            )
            if target_status == "approved"
            else None
        )
        await _edit_message_safe(msg, updated_text, reply_markup=new_markup)

        user_msg = format_user_status_message(updated, target_status)
        delivered, reason = await _send_dm_safe(client, updated["user_id"], user_msg)

        verb = "approved" if target_status == "approved" else "rejected"
        if delivered:
            logger.info("User notified of request %s request_id=%s user_id=%s", verb, request_id, updated["user_id"])
            await _answer_callback_safe(query, f"✅ Request {request_id} {verb} and user notified.")
        else:
            logger.warning(
                "Request %s but user DM failed request_id=%s user_id=%s reason=%s",
                verb,
                request_id,
                updated["user_id"],
                reason,
            )
            await _answer_callback_safe(
                query,
                f"✅ Request {request_id} {verb}, but user could not be messaged ({_delivery_failure_notice(reason)}).",
                show_alert=True,
            )

    async def _process_upload_done(
        self,
        client: Any,
        query: Any,
        req_doc: Dict[str, Any],
    ) -> None:
        request_id = req_doc["request_id"]
        from_user = query.from_user
        admin_id = int(from_user.id)
        admin_name = _display_name_from_user(from_user, fallback=f"Admin {admin_id}")
        msg = getattr(query, "message", None)

        if req_doc["status"] not in ("approved", "pending"):
            logger.info(
                "Upload done blocked on request_id=%s status=%s admin_id=%s",
                request_id,
                req_doc["status"],
                admin_id,
            )
            await _edit_message_safe(
                msg,
                format_admin_request_text(req_doc),
                reply_markup=self._markup_for_status(req_doc),
            )
            label = "marked as uploaded" if req_doc["status"] == "uploaded" else req_doc["status"]
            await _answer_callback_safe(
                query,
                f"⚠️ Request {request_id} has already been {label}.",
                show_alert=True,
            )
            return

        updated, existing = await self.db.mark_uploaded(request_id, admin_id=admin_id)
        if updated is None:
            if existing is None:
                await _answer_callback_safe(
                    query,
                    "❌ This request no longer exists or was deleted.",
                    show_alert=True,
                )
            else:
                await _edit_message_safe(
                    msg,
                    format_admin_request_text(existing),
                    reply_markup=self._markup_for_status(existing),
                )
                await _answer_callback_safe(
                    query,
                    f"⚠️ Request {request_id} has already been {existing['status']}.",
                    show_alert=True,
                )
            return

        logger.info("Request marked uploaded request_id=%s uploaded_by=%s", request_id, admin_id)
        self.sessions.clear_sessions_for_request(request_id)

        updated_text = format_admin_request_text(updated, admin_name=admin_name)
        await _edit_message_safe(msg, updated_text, reply_markup=None)

        user_msg = format_user_status_message(updated, "uploaded")
        delivered, reason = await _send_dm_safe(
            client,
            updated["user_id"],
            user_msg,
            reply_markup=_build_uploaded_user_keyboard(),
        )
        if delivered:
            logger.info("User notified of upload completion request_id=%s user_id=%s", request_id, updated["user_id"])
            await _answer_callback_safe(query, f"📦 Request {request_id} marked as uploaded and user notified.")
        else:
            logger.warning(
                "Request uploaded but user DM failed request_id=%s user_id=%s reason=%s",
                request_id,
                updated["user_id"],
                reason,
            )
            await _answer_callback_safe(
                query,
                f"📦 Request {request_id} marked as uploaded, but user could not be messaged ({_delivery_failure_notice(reason)}).",
                show_alert=True,
            )

    async def _start_custom_reply(
        self,
        client: Any,
        query: Any,
        req_doc: Dict[str, Any],
    ) -> None:
        request_id = req_doc["request_id"]
        if req_doc["status"] not in ("pending", "approved"):
            logger.info(
                "Custom reply blocked on processed request_id=%s status=%s",
                request_id,
                req_doc["status"],
            )
            await _edit_message_safe(
                getattr(query, "message", None),
                format_admin_request_text(req_doc),
                reply_markup=self._markup_for_status(req_doc),
            )
            await _answer_callback_safe(
                query,
                f"⚠️ Request {request_id} has already been {req_doc['status']}.",
                show_alert=True,
            )
            return

        msg = query.message
        origin_chat_id = int(msg.chat.id)
        admin_id = int(query.from_user.id)
        title = html.escape(str(req_doc.get("requested_title") or "Untitled Request"))

        chat_type_raw = getattr(getattr(msg, "chat", None), "type", None)
        chat_type_name = str(getattr(chat_type_raw, "name", chat_type_raw or "")).lower()
        is_channel = "channel" in chat_type_name
        session_chat_id = admin_id if is_channel else origin_chat_id

        _, previous = self.sessions.start_session(
            admin_id=admin_id,
            chat_id=session_chat_id,
            request_id=request_id,
            target_user_id=int(req_doc["user_id"]),
            requested_title=req_doc["requested_title"],
            request_admin_message_id=getattr(msg, "id", None),
            origin_chat_id=origin_chat_id,
        )

        replace_note = ""
        if previous is not None and previous.request_id != request_id:
            replace_note = f"\n<i>(Replaced your previous pending reply for {html.escape(previous.request_id)}.)</i>"

        prompt_text = (
            "✍️ <b>Send the message you want to deliver to this user.</b>\n\n"
            f"🔖 <b>Request ID:</b> <code>{html.escape(request_id)}</code>\n"
            f"🎞 <b>Title:</b> <code>{title}</code>\n\n"
            "Reply to this message with your text, or send /cancel to cancel."
            f"{replace_note}"
        )

        prompt_msg = None
        try:
            send_kwargs: Dict[str, Any] = {
                "chat_id": session_chat_id,
                "text": prompt_text,
                "reply_markup": ForceReply(selective=True),
                "parse_mode": _html_parse_mode(),
                "disable_web_page_preview": True,
            }
            if not is_channel and getattr(msg, "id", None) is not None:
                send_kwargs["reply_to_message_id"] = getattr(msg, "id", None)
            prompt_msg = await client.send_message(**send_kwargs)
        except Exception as exc:
            logger.error("Failed sending custom reply prompt request_id=%s (%s)", request_id, type(exc).__name__)
            self.sessions.pop_session(session_chat_id, admin_id)
            if is_channel:
                await _answer_callback_safe(
                    query,
                    "⚠️ Please start the bot in private chat first so I can receive your custom reply.",
                    show_alert=True,
                )
            else:
                await _answer_callback_safe(query, "❌ Could not start reply session. Please try again.", show_alert=True)
            return

        if prompt_msg is not None and getattr(prompt_msg, "id", None) is not None:
            active, expired = self.sessions.get_session(session_chat_id, admin_id)
            if active is not None and not expired and active.request_id == request_id:
                active.prompt_message_id = int(prompt_msg.id)

        logger.info(
            "Custom reply session started request_id=%s admin_id=%s session_chat_id=%s origin_chat_id=%s",
            request_id,
            admin_id,
            session_chat_id,
            origin_chat_id,
        )
        if is_channel:
            await _answer_callback_safe(query, "✍️ Check your private chat with the bot to send your reply!", show_alert=True)
        else:
            await _answer_callback_safe(query, "✍️ Reply to the prompt in this chat to send your message.")

    def _resolve_session_for_message(
        self,
        message: Any,
    ) -> Tuple[Optional[ReplySession], bool, bool]:
        """
        Look up a pending ReplySession for an incoming message.

        Returns (session, was_expired, is_anonymous_admin).
        """
        chat = getattr(message, "chat", None)
        if not chat or getattr(chat, "id", None) is None:
            return None, False, False
        chat_id = int(chat.id)
        from_user = getattr(message, "from_user", None)
        uid = getattr(from_user, "id", None)

        if uid is not None and int(uid) != GROUP_ANONYMOUS_BOT_ID:
            sess, expired = self.sessions.get_session(chat_id, int(uid))
            return sess, expired, False

        sender_chat = getattr(message, "sender_chat", None)
        reply_to = getattr(message, "reply_to_message", None)
        if (
            sender_chat is not None
            and getattr(sender_chat, "id", None) is not None
            and int(sender_chat.id) == chat_id
            and reply_to is not None
        ):
            sess, expired = self.sessions.find_session_by_prompt(
                chat_id,
                getattr(reply_to, "id", None),
            )
            return sess, expired, sess is not None

        return None, False, False

    def has_pending_session_for_message(self, message: Any) -> bool:
        """Non-destructive check used by Pyrogram filters to intercept only active/expired reply sessions."""
        chat = getattr(message, "chat", None)
        if not chat or getattr(chat, "id", None) is None:
            return False
        chat_id = int(chat.id)
        from_user = getattr(message, "from_user", None)
        uid = getattr(from_user, "id", None)

        if uid is not None and int(uid) != GROUP_ANONYMOUS_BOT_ID:
            return self.sessions._key(chat_id, int(uid)) in self.sessions._sessions

        sender_chat = getattr(message, "sender_chat", None)
        reply_to = getattr(message, "reply_to_message", None)
        if (
            sender_chat is not None
            and getattr(sender_chat, "id", None) is not None
            and int(sender_chat.id) == chat_id
            and reply_to is not None
            and getattr(reply_to, "id", None) is not None
        ):
            rid = int(reply_to.id)
            return any(
                s.chat_id == chat_id and s.prompt_message_id == rid
                for s in self.sessions._sessions.values()
            )
        return False

    async def handle_cancel_command(self, client: Any, message: Any) -> bool:
        """Handle /cancel for an active or expired admin custom reply session."""
        session, expired, _ = self._resolve_session_for_message(message)
        if session is None:
            return False

        chat_id = session.chat_id
        admin_id = session.admin_id

        if expired:
            logger.info(
                "Expired custom reply session cleared on /cancel request_id=%s admin_id=%s",
                session.request_id,
                admin_id,
            )
            await message.reply_text(
                f"⌛ Your custom reply session for Request ID: <code>{html.escape(session.request_id)}</code> had already expired.",
                parse_mode=_html_parse_mode(),
            )
            return True

        self.sessions.pop_session(chat_id, admin_id)
        logger.info(
            "Custom reply session cancelled request_id=%s admin_id=%s",
            session.request_id,
            admin_id,
        )
        await message.reply_text(
            f"❌ Custom reply cancelled for Request ID: <code>{html.escape(session.request_id)}</code>.",
            parse_mode=_html_parse_mode(),
        )
        return True

    async def handle_custom_reply_message(self, client: Any, message: Any) -> bool:
        """
        Capture and deliver an admin's custom reply text if they have a pending session.

        Returns True if the message belonged to a reply session (handled or warned) and
        should stop propagation; False if the user has no reply session in this chat.
        """
        session, expired, is_anonymous_admin = self._resolve_session_for_message(message)
        if session is None:
            return False

        chat_id = session.chat_id
        admin_id = session.admin_id
        from_user = getattr(message, "from_user", None)

        raw_text = getattr(message, "text", None) or ""
        # Let unrelated slash commands pass through without hijacking them (except /cancel handled separately)
        if raw_text.strip().startswith("/"):
            return False

        if expired:
            logger.info(
                "Expired custom reply session rejected request_id=%s admin_id=%s",
                session.request_id,
                admin_id,
            )
            await message.reply_text(
                f"⌛ Your custom reply session for Request ID: <code>{html.escape(session.request_id)}</code> has expired.\n"
                "Please click <b>💬 Custom Reply</b> again if you want to send a message.",
                parse_mode=_html_parse_mode(),
            )
            return True

        if not is_anonymous_admin and not is_authorized_admin(from_user, self._get_admins()):
            self.sessions.pop_session(chat_id, admin_id)
            logger.warning("Unauthorized user attempted custom reply user_id=%s request_id=%s", admin_id, session.request_id)
            await message.reply_text(UNAUTHORIZED_ALERT, parse_mode=_html_parse_mode())
            return True

        req_doc = await self.db.get_request(session.request_id)
        if req_doc is None:
            self.sessions.pop_session(chat_id, admin_id)
            logger.warning("Custom reply target request missing request_id=%s admin_id=%s", session.request_id, admin_id)
            await message.reply_text(
                f"❌ Request ID: <code>{html.escape(session.request_id)}</code> no longer exists in the database.",
                parse_mode=_html_parse_mode(),
            )
            return True

        origin_chat_id = session.origin_chat_id if session.origin_chat_id is not None else chat_id
        if not self._is_valid_admin_context(origin_chat_id, req_doc):
            self.sessions.pop_session(chat_id, admin_id)
            await message.reply_text(
                "⚠️ Custom reply is only allowed inside the configured admin request group.",
                parse_mode=_html_parse_mode(),
            )
            return True

        # Guard against replying directly to a different request notification card
        reply_to = getattr(message, "reply_to_message", None)
        if reply_to is not None and getattr(reply_to, "id", None) is not None:
            replied_id = int(reply_to.id)
            if (
                replied_id != session.prompt_message_id
                and replied_id != session.request_admin_message_id
            ):
                other_req = await self.db.get_request_by_admin_message(chat_id, replied_id)
                if other_req is not None and other_req["request_id"] != session.request_id:
                    logger.warning(
                        "Admin replied to mismatched request card active=%s replied_to=%s admin_id=%s",
                        session.request_id,
                        other_req["request_id"],
                        admin_id,
                    )
                    await message.reply_text(
                        f"⚠️ You replied to Request ID <code>{html.escape(other_req['request_id'])}</code>, "
                        f"but your active reply session is for <code>{html.escape(session.request_id)}</code>.\n"
                        "Send your message directly (or reply to the prompt), or send /cancel to cancel.",
                        parse_mode=_html_parse_mode(),
                    )
                    return True

        stripped = raw_text.strip()
        if not stripped:
            await message.reply_text(
                "⚠️ Empty or non-text messages cannot be sent. Please type a text message or send /cancel.",
                parse_mode=_html_parse_mode(),
            )
            return True

        if len(stripped) > MAX_CUSTOM_REPLY_CHARS:
            await message.reply_text(
                f"⚠️ Your message is too long ({len(stripped)} characters). "
                f"Please keep it under {MAX_CUSTOM_REPLY_CHARS} characters, or send /cancel.",
                parse_mode=_html_parse_mode(),
            )
            return True

        reply_html = extract_safe_reply_html(message)
        if not reply_html:
            await message.reply_text(
                "⚠️ Empty messages cannot be sent. Please type a valid text message or send /cancel.",
                parse_mode=_html_parse_mode(),
            )
            return True

        outgoing_text = format_custom_reply_for_user(req_doc, reply_html)
        if len(outgoing_text) > MAX_TELEGRAM_MESSAGE_CHARS:
            await message.reply_text(
                "⚠️ Formatted message exceeds Telegram's 4096-character limit. "
                "Please shorten your message or send /cancel.",
                parse_mode=_html_parse_mode(),
            )
            return True

        target_user_id = int(req_doc["user_id"])
        delivered, reason = await _send_dm_safe(client, target_user_id, outgoing_text)
        self.sessions.pop_session(chat_id, admin_id)

        if delivered:
            await self.db.record_admin_reply(session.request_id, admin_id)
            logger.info(
                "Custom reply delivered request_id=%s admin_id=%s target_user_id=%s status=%s",
                session.request_id,
                admin_id,
                target_user_id,
                req_doc["status"],
            )
            await message.reply_text(
                "✅ Your custom message was successfully delivered to the requester.",
                parse_mode=_html_parse_mode(),
            )
        else:
            logger.warning(
                "Custom reply delivery failed request_id=%s admin_id=%s target_user_id=%s reason=%s",
                session.request_id,
                admin_id,
                target_user_id,
                reason,
            )
            await message.reply_text(
                f"⚠️ Could not deliver your message because {_delivery_failure_notice(reason)}.",
                parse_mode=_html_parse_mode(),
            )

        return True


request_manager = RequestManager()
