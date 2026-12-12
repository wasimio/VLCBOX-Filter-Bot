# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

"""Access-control checks and existing VLCBOX file-delivery integration for Secretary Mode."""

from __future__ import annotations

import asyncio
import html
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import info
from Script import script

try:
    from pyrogram import enums
    from pyrogram.errors import FloodWait, InputUserDeactivated, PeerIdInvalid, UserIsBlocked
    from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup
except ImportError:  # pragma: no cover - lightweight fallback for unit-test environments without pyrofork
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

MAX_FLOOD_WAIT_SECONDS = 10
AUTO_DELETE_DELAY_SECONDS = 600


@dataclass
class AccessCheckResult:
    """Outcome of VLCBOX access-control validation."""

    allowed: bool
    reason: str = "ok"  # "ok" | "banned" | "fsub" | "group_fsub" | "verify" | "shortlink" | "error"
    is_premium: bool = False
    protect_content: bool = False
    context_chat_id: Optional[int] = None
    settings: Dict[str, Any] = field(default_factory=dict)


@dataclass
class DeliveryResult:
    """Outcome of delivering a catalogue file via VLCBOX's existing sender."""

    ok: bool
    reason: str = "ok"  # "ok" | "missing_file" | "deleted_from_db" | "blocked" | "rate_limited" | "permanent_error" | "shortlink_sent" | "access_denied"
    message_id: Optional[int] = None
    error_message: Optional[str] = None


def _is_exc_named(exc: Exception, *names: str) -> bool:
    return type(exc).__name__ in names


def _extract_flood_seconds(exc: Exception) -> int:
    raw = getattr(exc, "value", getattr(exc, "x", 1))
    try:
        return max(1, int(raw or 1))
    except (TypeError, ValueError):
        return 1


def _build_safe_caption(file_doc: Dict[str, Any]) -> str:
    from utils import get_size

    title = file_doc.get("file_name") or "No Name"
    size = get_size(int(file_doc.get("file_size") or 0))
    raw_caption = file_doc.get("caption") or ""
    f_caption: Optional[str] = raw_caption

    if info.CUSTOM_FILE_CAPTION:
        try:
            f_caption = info.CUSTOM_FILE_CAPTION.format(
                file_name=title,
                file_size=size,
                file_caption=raw_caption,
            )
        except Exception:
            f_caption = raw_caption or f"<b>{html.escape(str(title))}</b>"

    if not f_caption:
        cleaned_tokens = [
            tok for tok in str(title).split()
            if not tok.startswith("[") and not tok.startswith("@")
        ]
        f_caption = f"@vlcbox {' '.join(cleaned_tokens)}".strip()
    return f_caption


async def _ensure_user_registered(client: Any, user: Any) -> None:
    from database.users_chats_db import db

    if not user or getattr(user, "id", None) is None:
        return
    uid = int(user.id)
    if not await db.is_user_exist(uid):
        first_name = getattr(user, "first_name", None) or f"User {uid}"
        await db.add_user(uid, first_name)
        mention = getattr(user, "mention", None) or first_name
        try:
            await client.send_message(info.LOG_CHANNEL, script.LOG_TEXT_P.format(uid, mention))
        except Exception:
            pass


async def _send_fsub_prompt(
    client: Any,
    user_id: int,
    *,
    retry_callback: Optional[str] = None,
) -> None:
    from utils import temp
    from VLCBox.util.rich_message import send_rich_message
    from VLCBox.util.rich_templates import build_force_sub_rich_message

    btn: List[List[Any]] = []
    auth_channels = getattr(info, "AUTH_CHANNEL", ()) or ()
    req_to_join = bool(getattr(info, "REQUEST_TO_JOIN_MODE", False))
    try_again_btn = bool(getattr(info, "TRY_AGAIN_BTN", False))
    for channel_id in auth_channels:
        try:
            if req_to_join:
                invite = await client.create_chat_invite_link(
                    chat_id=int(channel_id),
                    creates_join_request=True,
                )
            else:
                invite = await client.create_chat_invite_link(int(channel_id))
            invite_url = invite.invite_link
        except Exception:
            logger.warning("Failed creating invite link for AUTH_CHANNEL=%s", channel_id)
            continue

        try:
            chat = await client.get_chat(int(channel_id))
            btn.append([InlineKeyboardButton(f"ᴊᴏɪɴ {chat.title}", url=invite_url)])
        except Exception:
            btn.append([InlineKeyboardButton("ʙᴀᴄᴋᴜᴘ ᴄʜᴀɴɴᴇʟ", url=invite_url)])

    show_try_again = not (req_to_join and not try_again_btn)
    if show_try_again and btn:
        if retry_callback:
            btn.append([InlineKeyboardButton("↻ ᴛʀʏ ᴀɢᴀɪɴ", callback_data=retry_callback)])
        elif getattr(temp, "U_NAME", None):
            btn.append([InlineKeyboardButton("↻ ᴛʀʏ ᴀɢᴀɪɴ", url=f"https://t.me/{temp.U_NAME}?start=subscribe")])

    if not btn:
        await client.send_message(
            chat_id=user_id,
            text="⚠️ Force Subscribe verification could not be completed right now. Please try again shortly.",
        )
        return

    rich_fsub = build_force_sub_rich_message(
        len(auth_channels),
        btn,
        show_try_again=show_try_again,
    )
    if await send_rich_message(client, user_id, rich_fsub):
        return

    noun = "ᴄʜᴀɴɴᴇʟs" if len(auth_channels) > 1 else "ᴄʜᴀɴɴᴇʟ"
    legacy_text = (
        f"**🕵️ ʏᴏᴜ ᴅᴏ ɴᴏᴛ ᴊᴏɪɴ ᴍʏ ʙᴀᴄᴋᴜᴘ {noun} ғɪʀsᴛ ᴊᴏɪɴ {noun}"
        + (" ᴛʜᴇɴ ᴛʀʏ ᴀɢᴀɪɴ**" if show_try_again else "**")
    )
    await client.send_message(
        chat_id=user_id,
        text=legacy_text,
        reply_markup=InlineKeyboardMarkup(btn),
    )


async def _send_group_fsub_prompt(
    client: Any,
    user: Any,
    btn: List[List[Any]],
    *,
    retry_callback: Optional[str] = None,
) -> None:
    from VLCBox.util.rich_message import send_rich_message
    from VLCBox.util.rich_templates import build_group_fsub_rich_message

    if retry_callback:
        btn.append([InlineKeyboardButton("↻ ᴛʀʏ ᴀɢᴀɪɴ", callback_data=retry_callback)])

    rich_msg = build_group_fsub_rich_message(user, btn)
    if await send_rich_message(client, int(user.id), rich_msg):
        return

    mention = getattr(user, "mention", None) or getattr(user, "first_name", "there")
    await client.send_message(
        chat_id=int(user.id),
        text=f"👋 Hello {mention},\n\nPlease join the required channel(s) and then click Try Again.",
        reply_markup=InlineKeyboardMarkup(btn),
    )


async def _send_verify_prompt_for_user(
    client: Any,
    user: Any,
    *,
    reply_to_message_id: Optional[int] = None,
) -> None:
    from utils import get_token, temp
    from VLCBox.util.rich_message import bold, send_rich_message, user_mention
    from VLCBox.util.rich_templates import build_link_delivery_rich_message

    user_id = int(user.id)
    bot_username = getattr(temp, "U_NAME", None) or "VLCBoxBot"
    verify_url = await get_token(client, user_id, f"https://telegram.me/{bot_username}?start=")
    btn = [[InlineKeyboardButton("ᴠᴇʀɪғʏ", url=verify_url)]]
    verify_tutorial = getattr(info, "VERIFY_TUTORIAL", "")
    if verify_tutorial:
        btn.append([InlineKeyboardButton("ʜᴏᴡ ᴛᴏ ᴠᴇʀɪғʏ", url=verify_tutorial)])

    body_lines: List[Any] = [
        "ʜᴇʏ ", bold(user_mention(user)), " 👋,\n\n",
        "ʏᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴠᴇʀɪғɪᴇᴅ ᴛᴏᴅᴀʏ. ᴘʟᴇᴀꜱᴇ ᴄʟɪᴄᴋ ᴏɴ ", bold("ᴠᴇʀɪғʏ"), " & ɢᴇᴛ ᴜɴʟɪᴍɪᴛᴇᴅ ᴀᴄᴄᴇꜱꜱ ғᴏʀ 6 ʜᴏᴜʀꜱ.",
    ]
    mention = getattr(user, "mention", None) or getattr(user, "first_name", "there")
    legacy_text = (
        f"<b>ʜᴇʏ {mention} 👋,\n\n"
        "ʏᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴠᴇʀɪғɪᴇᴅ ᴛᴏᴅᴀʏ, ᴘʟᴇᴀꜱᴇ ᴄʟɪᴄᴋ ᴏɴ ᴠᴇʀɪғʏ & ɢᴇᴛ ᴜɴʟɪᴍɪᴛᴇᴅ ᴀᴄᴄᴇꜱꜱ ғᴏʀ 6 ʜᴏᴜʀꜱ</b>"
    )
    if getattr(info, "PREMIUM_AND_REFERAL_MODE", False):
        body_lines.append("\n\n💎 ᴡᴀɴᴛ ᴅɪʀᴇᴄᴛ ғɪʟᴇꜱ ᴡɪᴛʜᴏᴜᴛ ᴠᴇʀɪғɪᴄᴀᴛɪᴏɴ? ꜱᴇɴᴅ /plan ᴛᴏ ʙᴜʏ ꜱᴜʙꜱᴄʀɪᴘᴛɪᴏɴ.")
        legacy_text += (
            "<b>\n\nɪғ ʏᴏᴜ ᴡᴀɴᴛ ᴅɪʀᴇᴄᴛ ғɪʟᴇꜱ ᴡɪᴛʜᴏᴜᴛ ᴀɴʏ ᴠᴇʀɪғɪᴄᴀᴛɪᴏɴꜱ ᴛʜᴇɴ ʙᴜʏ ʙᴏᴛ ꜱᴜʙꜱᴄʀɪᴘᴛɪᴏɴ ☺️"
            "\n\n💶 ꜱᴇɴᴅ /plan ᴛᴏ ʙᴜʏ ꜱᴜʙꜱᴄʀɪᴘᴛɪᴏɴ</b>"
        )

    rich_msg = build_link_delivery_rich_message("🔐 Verification Required", body_lines, btn)
    if await send_rich_message(
        client,
        user_id,
        rich_msg,
        reply_to_message_id=reply_to_message_id,
        protect_content=True,
    ):
        return

    await client.send_message(
        chat_id=user_id,
        text=legacy_text,
        protect_content=True,
        reply_markup=InlineKeyboardMarkup(btn),
        reply_to_message_id=reply_to_message_id,
    )


async def _send_shortlink_for_file(
    client: Any,
    user_id: int,
    context_chat_id: int,
    file_id: str,
    settings: Dict[str, Any],
    protect_content: bool,
) -> None:
    from utils import get_shortlink, get_tutorial, temp
    from VLCBox.util.rich_message import bold, send_rich_message
    from VLCBox.util.rich_templates import build_link_delivery_rich_message

    bot_username = getattr(temp, "U_NAME", None) or "VLCBoxBot"
    pre = "filep" if protect_content else "file"
    short_url = await get_shortlink(
        context_chat_id,
        f"https://telegram.me/{bot_username}?start={pre}_{file_id}",
    )

    btn = [[InlineKeyboardButton("ᴅᴏᴡɴʟᴏᴀᴅ ɴᴏᴡ", url=short_url)]]
    if settings.get("tutorial"):
        tut_url = await get_tutorial(context_chat_id)
        if tut_url:
            btn.append([InlineKeyboardButton("ʜᴏᴡ ᴛᴏ ᴅᴏᴡɴʟᴏᴀᴅ", url=tut_url)])

    body_lines: List[Any] = [
        bold("✅ ʏᴏᴜʀ ғɪʟᴇ ɪs ʀᴇᴀᴅʏ!"),
        "\nᴄʟɪᴄᴋ ᴏɴ ", bold("ᴅᴏᴡɴʟᴏᴀᴅ ɴᴏᴡ"), " ᴛᴏ ᴏᴘᴇɴ ᴛʜᴇ ʟɪɴᴋ ᴀɴᴅ ɢᴇᴛ ʏᴏᴜʀ ғɪʟᴇ.",
    ]
    legacy_text = "<b>✅ ʏᴏᴜʀ ғɪʟᴇ ʀᴇᴀᴅʏ ᴄʟɪᴄᴋ ᴏɴ ᴅᴏᴡɴʟᴏᴀᴅ ɴᴏᴡ ʙᴜᴛᴛᴏɴ ᴛʜᴇɴ ᴏᴘᴇɴ ʟɪɴᴋ ᴛᴏ ɢᴇᴛ ғɪʟᴇ\n\n</b>"
    if getattr(info, "PREMIUM_AND_REFERAL_MODE", False):
        body_lines.append("\n\n💎 ᴡᴀɴᴛ ᴅɪʀᴇᴄᴛ ғɪʟᴇꜱ ᴡɪᴛʜᴏᴜᴛ ʟɪɴᴋs ᴏʀ ᴀᴅs? ꜱᴇɴᴅ /plan ᴛᴏ ʙᴜʏ ꜱᴜʙꜱᴄʀɪᴘᴛɪᴏɴ.")
        legacy_text += (
            "<b>ɪғ ʏᴏᴜ ᴡᴀɴᴛ ᴅɪʀᴇᴄᴛ ғɪʟᴇꜱ ᴡɪᴛʜᴏᴜᴛ ᴀɴʏ ᴏᴘᴇɴɪɴɢ ʟɪɴᴋ ᴀɴᴅ ᴡᴀᴛᴄʜɪɴɢ ᴀᴅs ᴛʜᴇɴ ʙᴜʏ ʙᴏᴛ ꜱᴜʙꜱᴄʀɪᴘᴛɪᴏɴ ☺️"
            "\n\n💶 ꜱᴇɴᴅ /plan ᴛᴏ ʙᴜʏ ꜱᴜʙꜱᴄʀɪᴘᴛɪᴏɴ</b>"
        )

    rich_msg = build_link_delivery_rich_message("📥 File Link Ready", body_lines, btn)
    if await send_rich_message(client, user_id, rich_msg):
        return
    await client.send_message(
        chat_id=user_id,
        text=legacy_text,
        reply_markup=InlineKeyboardMarkup(btn),
    )


async def check_user_access(
    client: Any,
    user: Any,
    context_obj: Any,
    *,
    retry_callback: Optional[str] = None,
    notify_on_deny: bool = True,
    reply_to_message_id: Optional[int] = None,
) -> AccessCheckResult:
    """
    Validate all existing VLCBOX access-control gates before exposing or delivering files.

    Checks:
    1. Banned user status.
    2. Global Force Subscribe (AUTH_CHANNEL).
    3. Per-group Force Subscribe if user has an active connected group with fsub.
    4. Premium status (db.has_premium_access).
    5. Verification (VERIFY + check_verification) when not premium.
    """
    from database.connections_mdb import active_connection
    from database.users_chats_db import db
    from utils import check_verification, get_settings, is_subscribed, pub_is_subscribed, temp

    user_id = int(user.id)

    # 1. Ban check
    if user_id in getattr(temp, "BANNED_USERS", ()):
        if notify_on_deny:
            ban = await db.get_ban_status(user_id)
            await client.send_message(
                chat_id=user_id,
                text=f"Sorry Dude, You are Banned to use Me.\nBan Reason: {ban.get('ban_reason', '')}",
            )
        return AccessCheckResult(allowed=False, reason="banned")

    ban_status = await db.get_ban_status(user_id)
    if ban_status and ban_status.get("is_banned"):
        if notify_on_deny:
            await client.send_message(
                chat_id=user_id,
                text=f"Sorry Dude, You are Banned to use Me.\nBan Reason: {ban_status.get('ban_reason', '')}",
            )
        return AccessCheckResult(allowed=False, reason="banned")

    await _ensure_user_registered(client, user)

    # 2. Global Force Subscribe
    if getattr(info, "AUTH_CHANNEL", None) and not await is_subscribed(client, context_obj):
        if notify_on_deny:
            await _send_fsub_prompt(client, user_id, retry_callback=retry_callback)
        return AccessCheckResult(allowed=False, reason="fsub")

    # 3. Context settings & optional per-group Force Subscribe (from user's active connection)
    context_chat_id = user_id
    try:
        active_conn = await active_connection(str(user_id))
        if active_conn:
            context_chat_id = int(active_conn)
    except Exception:
        active_conn = None

    settings = await get_settings(context_chat_id)
    group_fsub = settings.get("fsub") if active_conn else None
    if group_fsub:
        try:
            fsub_btn = await pub_is_subscribed(client, context_obj, group_fsub)
            if fsub_btn:
                if notify_on_deny:
                    await _send_group_fsub_prompt(
                        client, user, fsub_btn, retry_callback=retry_callback
                    )
                return AccessCheckResult(allowed=False, reason="group_fsub")
        except Exception as exc:
            logger.warning("Group fsub check skipped: %s", type(exc).__name__)

    # 4. Premium & Verification
    is_premium = bool(await db.has_premium_access(user_id))
    if not is_premium and getattr(info, "VERIFY", False):
        if not await check_verification(client, user_id):
            if notify_on_deny:
                await _send_verify_prompt_for_user(
                    client, user, reply_to_message_id=reply_to_message_id
                )
            return AccessCheckResult(
                allowed=False,
                reason="verify",
                is_premium=False,
                context_chat_id=context_chat_id,
                settings=settings,
            )

    protect = bool(settings.get("file_secure", getattr(info, "PROTECT_CONTENT", False)))
    return AccessCheckResult(
        allowed=True,
        reason="ok",
        is_premium=is_premium,
        protect_content=protect,
        context_chat_id=context_chat_id,
        settings=settings,
    )


async def _schedule_auto_delete(
    client: Any,
    user_id: int,
    sent_msg: Any,
    file_id: str,
    delay_seconds: int = AUTO_DELETE_DELAY_SECONDS,
) -> None:
    from VLCBox.util.rich_message import bold, delete_message_safe, edit_rich_message, send_rich_message
    from VLCBox.util.rich_templates import build_link_delivery_rich_message

    btn = [[InlineKeyboardButton("✅ ɢᴇᴛ ғɪʟᴇ ᴀɢᴀɪɴ ✅", callback_data=f"del#{file_id}")]]
    warn_rich = build_link_delivery_rich_message(
        "❗️❗️❗️ IMPORTANT ❗️❗️❗️",
        [
            bold("ᴛʜɪs ᴍᴇssᴀɢᴇ ᴡɪʟʟ ʙᴇ ᴅᴇʟᴇᴛᴇᴅ ɪɴ 10 ᴍɪɴs"),
            " (ᴅᴜᴇ ᴛᴏ ᴄᴏᴘʏʀɪɢʜᴛ ɪssᴜᴇs).\n\nᴘʟᴇᴀsᴇ ғᴏʀᴡᴀʀᴅ ᴛʜɪs ᴍᴇssᴀɢᴇ ᴛᴏ ʏᴏᴜʀ sᴀᴠᴇᴅ ᴍᴇssᴀɢᴇs ᴏʀ ᴀɴʏ ᴘʀɪᴠᴀᴛᴇ ᴄʜᴀᴛ.",
        ],
        [],
    )
    sent_warn = await send_rich_message(
        client,
        user_id,
        warn_rich,
        reply_to_message_id=getattr(sent_msg, "id", None),
    )
    legacy_warn = None
    if not sent_warn and hasattr(sent_msg, "reply"):
        try:
            legacy_warn = await sent_msg.reply(
                "<blockquote><b><u>❗️❗️❗️IMPORTANT❗️️❗️❗️</u></b>\n\n"
                "ᴛʜɪs ᴍᴇssᴀɢᴇ ᴡɪʟʟ ʙᴇ ᴅᴇʟᴇᴛᴇᴅ ɪɴ <b><u>10 mins</u> 🫥 "
                "<i></b>(ᴅᴜᴇ ᴛᴏ ᴄᴏᴘʏʀɪɢʜᴛ ɪssᴜᴇs)</i>.\n\n"
                "<b><i>ᴘʟᴇᴀsᴇ ғᴏʀᴡᴀʀᴅ ᴛʜɪs ᴍᴇssᴀɢᴇ ᴛᴏ ʏᴏᴜʀ sᴀᴠᴇᴅ ᴍᴇssᴀɢᴇs ᴏʀ ᴀɴʏ ᴘʀɪᴠᴀᴛᴇ ᴄʜᴀᴛ.</i></b></blockquote>"
            )
        except Exception:
            legacy_warn = None

    async def _delete_later() -> None:
        try:
            await asyncio.sleep(delay_seconds)
            if getattr(sent_msg, "id", None):
                await delete_message_safe(client, user_id, sent_msg.id)
            if sent_warn:
                deleted_rich = build_link_delivery_rich_message(
                    "✅ File Auto-Deleted",
                    ["✅ ʏᴏᴜʀ ᴍᴇssᴀɢᴇ ɪs sᴜᴄᴄᴇssғᴜʟʟʏ ᴅᴇʟᴇᴛᴇᴅ. ɪғ ʏᴏᴜ ᴡᴀɴᴛ ɪᴛ ᴀɢᴀɪɴ, ᴄʟɪᴄᴋ ᴛʜᴇ ʙᴜᴛᴛᴏɴ ʙᴇʟᴏᴡ."],
                    btn,
                )
                await edit_rich_message(client, user_id, sent_warn["message_id"], deleted_rich)
            elif legacy_warn and hasattr(legacy_warn, "edit_text"):
                await legacy_warn.edit_text(
                    "<b>✅ ʏᴏᴜʀ ᴍᴇssᴀɢᴇ ɪs sᴜᴄᴄᴇssғᴜʟʟʏ ᴅᴇʟᴇᴛᴇᴅ.. ɪғ ʏᴏᴜ ᴡᴀɴᴛ ᴀɢᴀɪɴ ᴛʜᴇɴ ᴄʟɪᴄᴋ ᴏɴ ʙᴇʟᴏᴡ ʙᴜᴛᴛᴏɴ</b>",
                    reply_markup=InlineKeyboardMarkup(btn),
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    asyncio.create_task(_delete_later())


async def deliver_catalogue_file(
    client: Any,
    user: Any,
    file_id: str,
    access: AccessCheckResult,
    *,
    get_file_details_fn: Optional[Callable[[str], Any]] = None,
    schedule_auto_delete: bool = True,
) -> DeliveryResult:
    """
    Deliver a catalogue file using VLCBOX's existing delivery pipeline.

    Re-fetches the DB entry to catch deleted records, respects shortlink mode for non-premium
    users, attaches the existing STREAM_MODE button, and handles FloodWait / permanent errors safely.
    """
    if not file_id or not isinstance(file_id, str):
        return DeliveryResult(ok=False, reason="missing_file", error_message="Invalid file reference.")

    if not access.allowed:
        return DeliveryResult(ok=False, reason="access_denied", error_message="Access check failed.")

    if get_file_details_fn is None:
        from database.ia_filterdb import get_file_details as default_get_details
        get_file_details_fn = default_get_details

    fresh_doc = await get_file_details_fn(file_id)
    if not fresh_doc:
        return DeliveryResult(
            ok=False,
            reason="deleted_from_db",
            error_message="This file is no longer available in the catalogue.",
        )

    user_id = int(user.id)

    # Respect shortlink gate for non-premium users when VERIFY is off
    verify_on = bool(getattr(info, "VERIFY", False))
    shortlink_on = bool(access.settings.get("is_shortlink") or getattr(info, "SHORTLINK_MODE", False))
    use_shortlink = bool(shortlink_on and not access.is_premium and not verify_on)
    if use_shortlink:
        try:
            await _send_shortlink_for_file(
                client,
                user_id,
                access.context_chat_id or user_id,
                str(fresh_doc["file_id"]),
                access.settings,
                access.protect_content,
            )
            return DeliveryResult(ok=True, reason="shortlink_sent")
        except Exception as exc:
            logger.warning("Shortlink generation failed for user_id=%s (%s)", user_id, type(exc).__name__)
            return DeliveryResult(
                ok=False,
                reason="permanent_error",
                error_message="Unable to prepare download link right now. Please try again later.",
            )

    caption = _build_safe_caption(fresh_doc)
    reply_markup = None
    if getattr(info, "STREAM_MODE", False):
        reply_markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("sᴛʀᴇᴀᴍ ᴀɴᴅ ᴅᴏᴡɴʟᴏᴀᴅ", callback_data=f"generate_stream_link:{fresh_doc['file_id']}")]]
        )

    primary_id = fresh_doc.get("file_ref") or fresh_doc.get("file_id")
    fallback_id = fresh_doc.get("file_id")
    if not primary_id:
        return DeliveryResult(
            ok=False,
            reason="missing_file",
            error_message="This catalogue entry does not have a valid Telegram file ID.",
        )

    candidates = [primary_id]
    if fallback_id and fallback_id != primary_id:
        candidates.append(fallback_id)

    last_exc: Optional[Exception] = None
    for candidate_id in candidates:
        for attempt in range(2):
            try:
                sent_msg = await client.send_cached_media(
                    chat_id=user_id,
                    file_id=candidate_id,
                    caption=caption,
                    protect_content=access.protect_content,
                    reply_markup=reply_markup,
                )
                if schedule_auto_delete and sent_msg is not None:
                    await _schedule_auto_delete(client, user_id, sent_msg, str(fresh_doc["file_id"]))
                return DeliveryResult(
                    ok=True,
                    reason="ok",
                    message_id=getattr(sent_msg, "id", None),
                )
            except Exception as exc:
                last_exc = exc
                if isinstance(exc, (UserIsBlocked, InputUserDeactivated, PeerIdInvalid)) or _is_exc_named(
                    exc, "UserIsBlocked", "InputUserDeactivated", "PeerIdInvalid"
                ):
                    return DeliveryResult(
                        ok=False,
                        reason="blocked",
                        error_message="Unable to message you in private chat.",
                    )
                if isinstance(exc, FloodWait) or _is_exc_named(exc, "FloodWait"):
                    wait_s = _extract_flood_seconds(exc)
                    if attempt == 0 and wait_s <= MAX_FLOOD_WAIT_SECONDS:
                        await asyncio.sleep(wait_s)
                        continue
                    logger.warning("FloodWait (%ss) delivering file to user_id=%s", wait_s, user_id)
                    return DeliveryResult(
                        ok=False,
                        reason="rate_limited",
                        error_message="Telegram rate limit reached. Please wait a few seconds and try again.",
                    )
                # Non-retryable error on candidate_id -> break inner loop and try fallback_id if available
                logger.warning(
                    "Delivery attempt failed for user_id=%s (%s)",
                    user_id,
                    type(exc).__name__,
                )
                break

    return DeliveryResult(
        ok=False,
        reason="permanent_error",
        error_message="Could not deliver this file. It may have been removed from the source channel.",
    )
