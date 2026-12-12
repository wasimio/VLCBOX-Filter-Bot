"""URL validation, SSRF protection, filename sanitization, and shared authorization guard."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import socket
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from VLCBox.downloader.exceptions import AuthorizationError, ValidationError
from VLCBox.downloader.models import Platform

logger = logging.getLogger(__name__)

YOUTUBE_DOMAINS = frozenset({"youtube.com", "www.youtube.com", "youtu.be", "m.youtube.com"})
INSTAGRAM_DOMAINS = frozenset({"instagram.com", "www.instagram.com"})
TWITTER_DOMAINS = frozenset({"x.com", "www.x.com", "twitter.com", "www.twitter.com"})
ALLOWED_DOMAINS = YOUTUBE_DOMAINS | INSTAGRAM_DOMAINS | TWITTER_DOMAINS

_UNSAFE_CHARS_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f\r\n]+')
_WHITESPACE_RE = re.compile(r"\s+")
_DIRECT_URL_RE = re.compile(r"^https?://", re.IGNORECASE)


def is_url_like(text: str) -> bool:
    """Return True if the input looks like a URL or URI scheme."""
    stripped = (text or "").strip()
    if not stripped:
        return False
    return bool(_DIRECT_URL_RE.match(stripped)) or "://" in stripped


def detect_platform_from_host(host: str) -> Optional[Platform]:
    """Map an allowlisted hostname to its Platform enum."""
    normalized = (host or "").strip().lower().rstrip(".")
    if normalized in YOUTUBE_DOMAINS:
        return Platform.YOUTUBE
    if normalized in INSTAGRAM_DOMAINS:
        return Platform.INSTAGRAM
    if normalized in TWITTER_DOMAINS:
        return Platform.TWITTER
    return None


def _is_forbidden_ip(ip_obj: ipaddress._BaseAddress) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _validate_url_syntax(raw_url: str, expected_platform: Optional[Platform] = None) -> tuple[str, Platform]:
    """Synchronously validate URL syntax, HTTPS scheme, port, and domain allowlist."""
    candidate = (raw_url or "").strip()
    if not candidate or len(candidate) > 2048 or any(ch.isspace() for ch in candidate):
        raise ValidationError("Please provide a valid HTTPS media URL.", category="invalid_url")

    parsed = urlparse(candidate)
    if parsed.scheme.lower() != "https":
        raise ValidationError(
            "Only HTTPS URLs from supported platforms (YouTube, Instagram, X) are allowed.",
            category="unsupported_scheme",
        )

    if parsed.username or parsed.password:
        raise ValidationError("URLs containing embedded credentials are not allowed.", category="invalid_url")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(".local") or host.endswith(".internal"):
        raise ValidationError("Local or internal hostnames are not allowed.", category="ssrf_blocked")

    if parsed.port is not None and parsed.port != 443:
        raise ValidationError("Custom ports are not allowed in media URLs.", category="ssrf_blocked")

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        raise ValidationError("Direct IP URLs are not allowed.", category="ssrf_blocked")

    platform = detect_platform_from_host(host)
    if platform is None:
        raise ValidationError(
            "Unsupported URL domain. Supported platforms: YouTube, Instagram, and X (Twitter).",
            category="unsupported_domain",
        )

    if expected_platform is not None and platform != expected_platform:
        raise ValidationError(
            f"Please provide a valid {expected_platform.display_name} HTTPS URL.",
            category="wrong_platform",
        )

    if not parsed.path or parsed.path == "/":
        if platform != Platform.YOUTUBE or not parsed.query:
            raise ValidationError(
                f"Please provide a specific {platform.display_name} post, reel, or video URL.",
                category="incomplete_url",
            )

    return candidate, platform


async def _resolve_and_verify_host(host: str) -> None:
    """Resolve DNS in a worker thread and reject private/loopback/metadata IP targets."""
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, 443, type=socket.SOCK_STREAM)
    except OSError:
        # Allow platform extractors to report network/unavailable errors cleanly if offline/DNS flakes
        return

    for family, _, _, _, sockaddr in infos:
        if not sockaddr:
            continue
        ip_raw = sockaddr[0].split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(ip_raw)
        except ValueError:
            continue
        if _is_forbidden_ip(ip_obj):
            raise ValidationError("Target host resolves to a restricted network address.", category="ssrf_blocked")


async def validate_media_url(
    raw_url: str,
    expected_platform: Optional[Platform] = None,
    *,
    check_dns: bool = True,
) -> tuple[str, Platform]:
    """Validate and classify a user-provided media URL against SSRF and domain policies."""
    url, platform = _validate_url_syntax(raw_url, expected_platform=expected_platform)
    if check_dns:
        host = urlparse(url).hostname or ""
        await _resolve_and_verify_host(host)
    return url, platform


async def validate_external_fetch_url(raw_url: str) -> str:
    """Validate an HTTPS URL (e.g., thumbnail CDN URL) before downloading bytes."""
    candidate = (raw_url or "").strip()
    parsed = urlparse(candidate)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValidationError("Invalid thumbnail URL.", category="invalid_thumb_url")
    if parsed.username or parsed.password or (parsed.port is not None and parsed.port != 443):
        raise ValidationError("Invalid thumbnail URL.", category="ssrf_blocked")

    host = parsed.hostname.strip().lower().rstrip(".")
    if host == "localhost" or host.endswith(".local") or host.endswith(".internal"):
        raise ValidationError("Restricted thumbnail host.", category="ssrf_blocked")
    try:
        ip_obj = ipaddress.ip_address(host)
        if _is_forbidden_ip(ip_obj):
            raise ValidationError("Restricted thumbnail IP.", category="ssrf_blocked")
    except ValueError:
        await _resolve_and_verify_host(host)
    return candidate


def sanitize_filename(name: str, default: str = "media", max_len: int = 80) -> str:
    """Sanitize untrusted media titles for Telegram file_name metadata."""
    cleaned = _UNSAFE_CHARS_RE.sub(" ", (name or ""))
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip(" .")
    if not cleaned:
        cleaned = default
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    return cleaned or default


def ensure_within_dir(path: Path, root: Path) -> Path:
    """Ensure a resolved path remains strictly inside its isolated job directory."""
    resolved_root = root.resolve()
    resolved_path = path.resolve()
    if resolved_root != resolved_path and resolved_root not in resolved_path.parents:
        raise ValidationError("Invalid file path outside job workspace.", category="path_traversal")
    return resolved_path


async def authorize_request(client: Any, message_or_query: Any, *, check_verify: bool = True) -> dict[str, Any]:
    """
    Enforce VLCBOX production authorization rules for downloader commands and callbacks:
    - Banned users and banned/disabled chats
    - User database registration
    - Per-group Force Subscribe (`settings['fsub']`)
    - Global Force Subscribe (`AUTH_CHANNEL`)
    - Premium access and daily verification (`VERIFY`)

    Returns {"user_id": int, "chat_id": int, "is_premium": bool, "is_admin": bool}.
    Raises AuthorizationError (after sending the appropriate prompt when interactive) if denied.
    """
    from pyrogram import enums
    from pyrogram.types import ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup

    from database.users_chats_db import db
    from info import (
        ADMINS,
        AUTH_CHANNEL,
        LOG_CHANNEL,
        PICS,
        PREMIUM_AND_REFERAL_MODE,
        REQUEST_TO_JOIN_MODE,
        SUPPORT_CHAT,
        TRY_AGAIN_BTN,
        VERIFY,
        VERIFY_TUTORIAL,
    )
    from Script import script
    from utils import (
        check_verification,
        get_settings,
        get_token,
        is_subscribed,
        pub_is_subscribed,
        temp,
    )

    is_callback = hasattr(message_or_query, "data") and hasattr(message_or_query, "message")
    message = message_or_query.message if is_callback else message_or_query
    from_user = getattr(message_or_query, "from_user", None)

    if not from_user:
        raise AuthorizationError(
            "Anonymous admin accounts cannot use personal download commands here.",
            category="anonymous_user",
        )

    user_id = int(from_user.id)
    chat = getattr(message, "chat", None)
    chat_id = int(chat.id) if chat else user_id
    chat_type = getattr(chat, "type", enums.ChatType.PRIVATE) if chat else enums.ChatType.PRIVATE
    is_admin = user_id in ADMINS or str(user_id) in {str(a) for a in ADMINS}

    async def _notify(text: str, reply_markup: Optional[InlineKeyboardMarkup] = None, protect: bool = False) -> None:
        if is_callback:
            try:
                await message_or_query.answer(text[:190], show_alert=True)
            except Exception:
                pass
            if message:
                try:
                    await client.send_message(
                        chat_id=chat_id,
                        text=text,
                        reply_markup=reply_markup,
                        protect_content=protect,
                    )
                except Exception:
                    pass
        elif message:
            await message.reply_text(
                text=text,
                reply_markup=reply_markup,
                protect_content=protect,
                quote=True,
            )

    # 1. User ban check (explicit, independent of plugin load order)
    if user_id in temp.BANNED_USERS:
        ban = await db.get_ban_status(user_id)
        reason = ban.get("ban_reason", "") if isinstance(ban, dict) else ""
        await _notify(f"Sorry Dude, You are Banned to use Me.\nBan Reason: {reason}")
        raise AuthorizationError("User is banned.", category="banned")

    # 2. Disabled/banned group check
    if chat_type in (enums.ChatType.GROUP, enums.ChatType.SUPERGROUP) and chat_id in temp.BANNED_CHATS:
        buttons = [[InlineKeyboardButton("Support", url=f"https://t.me/{SUPPORT_CHAT.lstrip('@')}")]]
        vazha = await db.get_chat(chat_id)
        reason = vazha.get("reason", "") if isinstance(vazha, dict) else ""
        await _notify(
            f"CHAT NOT ALLOWED 🐞\n\nMy admins restricted me from working here.\nReason: <code>{reason}</code>",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        raise AuthorizationError("Chat is disabled.", category="disabled_chat")

    # 3. Ensure user exists in MongoDB users collection
    if not await db.is_user_exist(user_id):
        await db.add_user(user_id, from_user.first_name or "User")
        if LOG_CHANNEL:
            try:
                await client.send_message(
                    LOG_CHANNEL,
                    script.LOG_TEXT_P.format(user_id, from_user.mention),
                )
            except Exception:
                pass

    # 4. Group per-chat Force Subscribe
    if chat_type in (enums.ChatType.GROUP, enums.ChatType.SUPERGROUP):
        try:
            settings = await get_settings(chat_id)
            fsub_channels = settings.get("fsub") if isinstance(settings, dict) else None
            if fsub_channels:
                btn = await pub_is_subscribed(client, message_or_query, fsub_channels)
                if btn:
                    btn.append([InlineKeyboardButton("Unmute Me 🔕", callback_data=f"unmuteme#{user_id}")])
                    try:
                        await client.restrict_chat_member(
                            chat_id,
                            user_id,
                            ChatPermissions(can_send_messages=False),
                        )
                    except Exception:
                        pass
                    await _notify(
                        f"👋 Hello {from_user.mention},\n\nPlease join the required channel(s) to continue.",
                        reply_markup=InlineKeyboardMarkup(btn),
                    )
                    raise AuthorizationError("Group force subscribe required.", category="group_fsub")
        except AuthorizationError:
            raise
        except Exception as exc:
            logger.debug("Group fsub check skipped due to non-fatal error: %s", type(exc).__name__)

    # 5. Global Force Subscribe (AUTH_CHANNEL)
    if AUTH_CHANNEL and not await is_subscribed(client, message_or_query):
        btn = []
        for ch_id in AUTH_CHANNEL:
            try:
                if REQUEST_TO_JOIN_MODE:
                    invite = await client.create_chat_invite_link(chat_id=int(ch_id), creates_join_request=True)
                else:
                    invite = await client.create_chat_invite_link(int(ch_id))
                try:
                    ch_info = await client.get_chat(ch_id)
                    title = f"ᴊᴏɪɴ {ch_info.title}"
                except Exception:
                    title = "ʙᴀᴄᴋᴜᴘ ᴄʜᴀɴɴᴇʟ"
                btn.append([InlineKeyboardButton(title, url=invite.invite_link)])
            except Exception:
                await _notify("Make sure Bot is admin in Forcesub channel.")
                raise AuthorizationError("Force subscribe misconfigured.", category="fsub_error")

        if not (REQUEST_TO_JOIN_MODE and not TRY_AGAIN_BTN):
            btn.append([InlineKeyboardButton("↻ ᴛʀʏ ᴀɢᴀɪɴ", url=f"https://t.me/{temp.U_NAME}?start=subscribe")])

        noun = "ᴄʜᴀɴɴᴇʟs" if len(AUTH_CHANNEL) > 1 else "ᴄʜᴀɴɴᴇʟ"
        await _notify(
            f"<b>🕵️ ʏᴏᴜ ᴅᴏ ɴᴏᴛ ᴊᴏɪɴ ᴍʏ ʙᴀᴄᴋᴜᴘ {noun}. ғɪʀsᴛ ᴊᴏɪɴ {noun} ᴛʜᴇɴ ᴛʀʏ ᴀɢᴀɪɴ.</b>",
            reply_markup=InlineKeyboardMarkup(btn),
        )
        raise AuthorizationError("Force subscribe required.", category="fsub_required")

    # 6. Premium and Verification check
    is_premium = bool(is_admin or await db.has_premium_access(user_id))
    if check_verify and not is_premium and VERIFY:
        if not await check_verification(client, user_id):
            verify_url = await get_token(client, user_id, f"https://telegram.me/{temp.U_NAME}?start=")
            btn = [[InlineKeyboardButton("ᴠᴇʀɪғʏ", url=verify_url)]]
            if VERIFY_TUTORIAL:
                btn.append([InlineKeyboardButton("ʜᴏᴡ ᴛᴏ ᴠᴇʀɪғʏ", url=VERIFY_TUTORIAL)])
            legacy_text = (
                f"<b>ʜᴇʏ {from_user.mention} 👋,\n\n"
                "ʏᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴠᴇʀɪғɪᴇᴅ ᴛᴏᴅᴀʏ, ᴘʟᴇᴀꜱᴇ ᴄʟɪᴄᴋ ᴏɴ ᴠᴇʀɪғʏ & ɢᴇᴛ ᴜɴʟɪᴍɪᴛᴇᴅ ᴀᴄᴄᴇꜱꜱ ғᴏʀ 6 ʜᴏᴜʀꜱ</b>"
            )
            if PREMIUM_AND_REFERAL_MODE:
                legacy_text += (
                    "<b>\n\nɪғ ʏᴏᴜ ᴡᴀɴᴛ ᴅɪʀᴇᴄᴛ ғɪʟᴇꜱ ᴡɪᴛʜᴏᴜᴛ ᴀɴʏ ᴠᴇʀɪғɪᴄᴀᴛɪᴏɴꜱ ᴛʜᴇɴ ʙᴜʏ ʙᴏᴛ ꜱᴜʙꜱᴄʀɪᴘᴛɪᴏɴ ☺️"
                    "\n\n💶 ꜱᴇɴᴅ /plan ᴛᴏ ʙᴜʏ ꜱᴜʙꜱᴄʀɪᴘᴛɪᴏɴ</b>"
                )
            await _notify(legacy_text, reply_markup=InlineKeyboardMarkup(btn), protect=True)
            raise AuthorizationError("Verification required.", category="verification_required")

    return {
        "user_id": user_id,
        "chat_id": chat_id,
        "is_premium": is_premium,
        "is_admin": is_admin,
    }
