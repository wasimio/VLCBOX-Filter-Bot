# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

import logging
from collections import deque
from typing import Any, Dict, List, Optional, Tuple
import aiohttp
from info import BOT_TOKEN, ENABLE_RICH_MESSAGES

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT = aiohttp.ClientTimeout(total=12)
_MAX_RICH_BLOCKS = 500
_MAX_CALLBACK_BYTES = 64
_RICH_CACHE_LIMIT = 5000

# Bounded cache tracking messages created/edited as Bot API Rich Messages
_RICH_MESSAGE_CACHE: deque = deque(maxlen=_RICH_CACHE_LIMIT)
_RICH_MESSAGE_SET: set = set()
_SESSION: Optional[aiohttp.ClientSession] = None


def is_rich_messages_enabled() -> bool:
    """Return whether Bot API Rich Messages are enabled via feature flag."""
    return bool(ENABLE_RICH_MESSAGES)


def mark_rich_message(chat_id: int, message_id: int) -> None:
    """Record a (chat_id, message_id) pair as a Rich Message for safe editing."""
    key = (int(chat_id), int(message_id))
    if key in _RICH_MESSAGE_SET:
        return
    if len(_RICH_MESSAGE_CACHE) == _RICH_CACHE_LIMIT:
        oldest = _RICH_MESSAGE_CACHE.popleft()
        _RICH_MESSAGE_SET.discard(oldest)
    _RICH_MESSAGE_CACHE.append(key)
    _RICH_MESSAGE_SET.add(key)


def unmark_rich_message(chat_id: int, message_id: int) -> None:
    """Remove a message from the Rich Message tracking cache (e.g. after legacy photo edit)."""
    _RICH_MESSAGE_SET.discard((int(chat_id), int(message_id)))


def is_tracked_rich_message(chat_id: int, message_id: int) -> bool:
    """Return True if the message is known to have been sent/edited as a Rich Message."""
    return (int(chat_id), int(message_id)) in _RICH_MESSAGE_SET


def is_valid_callback_data(data: Any) -> bool:
    """Verify callback_data complies with Telegram's 1-64 byte UTF-8 constraint."""
    if not isinstance(data, str) or not data:
        return False
    return 1 <= len(data.encode("utf-8")) <= _MAX_CALLBACK_BYTES


def bold(text: Any) -> Dict[str, Any]:
    return {"type": "bold", "text": text}


def italic(text: Any) -> Dict[str, Any]:
    return {"type": "italic", "text": text}


def code(text: str) -> Dict[str, Any]:
    return {"type": "code", "text": str(text)}


def url_text(text: Any, url: str) -> Dict[str, Any]:
    return {"type": "url", "text": text, "url": str(url)}


def user_mention(user: Any, fallback: str = "there") -> Any:
    """Build a RichText user mention without relying on HTML string parsing."""
    if not user:
        return fallback
    display_name = getattr(user, "first_name", None) or getattr(user, "username", None) or fallback
    user_id = getattr(user, "id", None)
    if user_id:
        return url_text(display_name, f"tg://user?id={user_id}")
    return display_name


def heading(text: Any, size: int = 3) -> Dict[str, Any]:
    return {"type": "heading", "text": text, "size": max(1, min(6, int(size)))}


def paragraph(text: Any) -> Dict[str, Any]:
    return {"type": "paragraph", "text": text}


def divider() -> Dict[str, Any]:
    return {"type": "divider"}


def photo_block(media_url_or_id: str, caption: Any = None) -> Dict[str, Any]:
    block: Dict[str, Any] = {
        "type": "photo",
        "photo": {"type": "photo", "media": str(media_url_or_id)},
    }
    if caption:
        block["caption"] = {"text": caption}
    return block


def button_url(text: str, url: str, style: Optional[str] = None) -> Dict[str, Any]:
    btn: Dict[str, Any] = {"text": str(text), "url": str(url)}
    if style in ("primary", "success", "danger"):
        btn["style"] = style
    return btn


def button_callback(text: str, callback_data: str, style: Optional[str] = None) -> Dict[str, Any]:
    if not is_valid_callback_data(callback_data):
        raise ValueError(f"Invalid callback_data length ({len(str(callback_data).encode('utf-8'))} bytes)")
    btn: Dict[str, Any] = {"text": str(text), "callback_data": str(callback_data)}
    if style in ("primary", "success", "danger", "link"):
        btn["style"] = style
    return btn


def button_webapp(text: str, url: str, style: Optional[str] = None) -> Dict[str, Any]:
    btn: Dict[str, Any] = {"text": str(text), "web_app": {"url": str(url)}}
    if style in ("primary", "success", "danger"):
        btn["style"] = style
    return btn


def button_row(buttons: List[Dict[str, Any]], align: str = "center") -> Dict[str, Any]:
    if not buttons or len(buttons) > 8:
        raise ValueError("InputRichBlockButtons requires 1-8 buttons per row")
    return {"type": "buttons", "align": align, "buttons": buttons}


def inline_buttons_to_rich_blocks(button_rows: List[List[Any]], align: str = "center") -> List[Dict[str, Any]]:
    """
    Convert Pyrogram InlineKeyboardButton 2D lists into InputRichBlockButtons blocks.
    Splits rows exceeding 8 buttons and validates callback_data byte limits.
    """
    blocks: List[Dict[str, Any]] = []
    for row in button_rows or []:
        rich_row: List[Dict[str, Any]] = []
        for btn in row:
            text = getattr(btn, "text", None)
            if not text:
                continue
            url = getattr(btn, "url", None)
            cb = getattr(btn, "callback_data", None)
            web_app = getattr(btn, "web_app", None)
            if url:
                rich_row.append(button_url(text, url))
            elif cb:
                rich_row.append(button_callback(text, cb))
            elif web_app and getattr(web_app, "url", None):
                rich_row.append(button_webapp(text, web_app.url))
        for idx in range(0, len(rich_row), 8):
            chunk = rich_row[idx:idx + 8]
            if chunk:
                blocks.append(button_row(chunk, align=align))
    return blocks


def build_rich_message(blocks: Optional[List[Dict[str, Any]]] = None, *, html: Optional[str] = None) -> Dict[str, Any]:
    """Construct a valid InputRichMessage dictionary."""
    if html is not None:
        return {"html": html}
    safe_blocks = list(blocks or [])
    if len(safe_blocks) > _MAX_RICH_BLOCKS:
        safe_blocks = safe_blocks[:_MAX_RICH_BLOCKS]
    return {"blocks": safe_blocks}


def _get_bot_token(client: Any) -> Optional[str]:
    return getattr(client, "bot_token", None) or BOT_TOKEN


async def _get_session() -> aiohttp.ClientSession:
    global _SESSION
    if _SESSION is None or _SESSION.closed:
        _SESSION = aiohttp.ClientSession(timeout=_HTTP_TIMEOUT)
    return _SESSION


async def close_rich_session() -> None:
    """Close shared aiohttp session cleanly on shutdown if needed."""
    global _SESSION
    if _SESSION is not None and not _SESSION.closed:
        await _SESSION.close()
        _SESSION = None


async def _call_bot_api(client: Any, method: str, payload: Dict[str, Any]) -> Tuple[bool, Optional[Dict[str, Any]], str]:
    """
    Execute a Telegram Bot API JSON POST request using aiohttp.
    Returns (ok, result_dict, error_description). Never logs bot tokens.
    """
    token = _get_bot_token(client)
    if not token:
        return False, None, "missing bot token"

    url = f"https://api.telegram.org/bot{token}/{method}"
    try:
        session = await _get_session()
        async with session.post(url, json=payload) as resp:
            try:
                body = await resp.json(content_type=None)
            except Exception:
                body = None
            if resp.status == 200 and isinstance(body, dict) and body.get("ok") is True:
                return True, body.get("result"), ""
            desc = (
                body.get("description")
                if isinstance(body, dict) and body.get("description")
                else f"HTTP {resp.status}"
            )
            return False, None, str(desc)
    except Exception as exc:
        return False, None, f"{type(exc).__name__}"


async def send_rich_message(
    client: Any,
    chat_id: Any,
    rich_message: Dict[str, Any],
    *,
    reply_to_message_id: Optional[int] = None,
    protect_content: bool = False,
    disable_notification: bool = False,
) -> Optional[Dict[str, Any]]:
    """
    Send a Rich Message via Bot API 10.3 sendRichMessage.
    Returns the Telegram Message dict on success, or None on failure.
    """
    if not is_rich_messages_enabled():
        return None

    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "rich_message": rich_message,
    }
    if protect_content:
        payload["protect_content"] = True
    if disable_notification:
        payload["disable_notification"] = True
    if reply_to_message_id:
        payload["reply_parameters"] = {
            "message_id": int(reply_to_message_id),
            "allow_sending_without_reply": True,
        }

    ok, result, err = await _call_bot_api(client, "sendRichMessage", payload)
    if ok and isinstance(result, dict):
        msg_id = result.get("message_id")
        if msg_id:
            mark_rich_message(int(chat_id), int(msg_id))
        return result

    logger.warning("sendRichMessage failed for chat_id=%s: %s", chat_id, err)
    return None


async def edit_rich_message(
    client: Any,
    chat_id: Any,
    message_id: int,
    rich_message: Dict[str, Any],
) -> bool:
    """
    Edit an existing message using Bot API editMessageText with rich_message.
    Treats 'message is not modified' as a benign success.
    """
    if not is_rich_messages_enabled():
        return False

    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "message_id": int(message_id),
        "rich_message": rich_message,
    }
    ok, result, err = await _call_bot_api(client, "editMessageText", payload)
    if ok:
        mark_rich_message(int(chat_id), int(message_id))
        return True
    if "message is not modified" in err.lower():
        return True

    logger.warning("editMessageText(rich_message) failed for chat_id=%s msg_id=%s: %s", chat_id, message_id, err)
    return False


async def delete_message_safe(client: Any, chat_id: Any, message_id: int) -> bool:
    """Delete a message via Pyrogram first, falling back to Bot API deleteMessage."""
    try:
        await client.delete_messages(chat_id, int(message_id))
        unmark_rich_message(int(chat_id), int(message_id))
        return True
    except Exception:
        ok, _, _ = await _call_bot_api(
            client,
            "deleteMessage",
            {"chat_id": chat_id, "message_id": int(message_id)},
        )
        if ok:
            unmark_rich_message(int(chat_id), int(message_id))
        return ok


async def answer_callback_safe(
    query: Any,
    text: Optional[str] = None,
    *,
    show_alert: bool = False,
    url: Optional[str] = None,
) -> bool:
    """Safely acknowledge a Pyrogram CallbackQuery without letting QueryIdInvalid crash handlers."""
    try:
        kwargs: Dict[str, Any] = {}
        if text is not None:
            kwargs["text"] = text
        if show_alert:
            kwargs["show_alert"] = True
        if url is not None:
            kwargs["url"] = url
        await query.answer(**kwargs)
        return True
    except Exception:
        return False
