# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

"""Pyrogram plugin wiring for VLCBOX Private-Chat Secretary Mode."""

from __future__ import annotations

import logging

from pyrogram import Client, StopPropagation, enums, filters
from pyrogram.types import CallbackQuery, Message

from database.review_db import review_db
from utils import temp
from VLCBox.request_manager import request_manager
from VLCBox.secretary.service import is_secretary_mode_enabled, secretary_service
from VLCBox.telegram.streaming import is_private_chat
from VLCBox.util.base_clients import MainBot

logger = logging.getLogger(__name__)


@MainBot.on_message(filters.command("secretary") & filters.incoming)
async def secretary_info_command(client: Client, message: Message):
    """Explain Secretary Mode in private chat; explicitly reject group/channel usage."""
    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None)
    chat_type = getattr(chat, "type", None)
    if not is_private_chat(chat_id, chat_type):
        await message.reply_text(
            "🤖 <b>Secretary Mode</b> only works in private chat with the bot. Please DM me directly."
        )
        return

    status = "Enabled ✅" if is_secretary_mode_enabled() else "Disabled ⚙️"
    await message.reply_text(
        f"🤖 <b>VLCBOX Secretary Mode</b> — <i>{status}</i>\n\n"
        "Send natural-language movie or TV-series requests in private chat:\n"
        "• <code>Give me Interstellar 2014</code>\n"
        "• <code>I want to watch Inception</code>\n"
        "• <code>Breaking Bad season 1</code>\n"
        "• <code>Give me The Office S02E05</code>\n"
        "• <code>Find Money Heist 1080p</code>\n\n"
        "You can also reply with short follow-ups like <code>720p</code>, <code>Season 1</code>, or <code>cancel</code>.",
        parse_mode=enums.ParseMode.HTML,
    )


@MainBot.on_callback_query(filters.regex(r"^sec#"), group=-1)
async def handle_secretary_callback(client: Client, query: CallbackQuery):
    """Route Secretary Mode inline button callbacks before group=0 catch-alls."""
    if not is_secretary_mode_enabled():
        await query.answer("Secretary Mode is currently disabled.", show_alert=True)
        raise StopPropagation

    handled = await secretary_service.handle_callback(client, query)
    if handled:
        raise StopPropagation


@MainBot.on_message(filters.private & filters.text & filters.incoming, group=-1)
async def handle_secretary_private_message(client: Client, message: Message):
    """Intercept private text requests when SECRETARY_MODE_ENABLED=true without affecting disabled mode."""
    if not is_secretary_mode_enabled():
        return

    text = getattr(message, "text", None) or ""
    stripped = text.strip()
    if not stripped or stripped.startswith("/") or stripped.startswith("#"):
        return

    user = getattr(message, "from_user", None)
    if not user or getattr(user, "is_bot", False):
        return

    # Preserve banned user handling in banned.py
    if int(user.id) in getattr(temp, "BANNED_USERS", ()):
        return

    # Preserve admin custom reply sessions and pending review flows
    if request_manager.has_pending_session_for_message(message):
        return

    try:
        if await review_db.get_pending(int(user.id)):
            return
    except Exception:
        pass

    handled = await secretary_service.handle_message(client, message)
    if handled:
        raise StopPropagation
