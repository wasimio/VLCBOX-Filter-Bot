# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

import logging

from pyrogram import Client, StopPropagation, filters
from pyrogram.types import CallbackQuery, Message

from VLCBox.request_manager import request_manager
from VLCBox.util.base_clients import MainBot

logger = logging.getLogger(__name__)


@MainBot.on_callback_query(filters.regex(r"^req_(?:app|rej|rep)#"), group=-1)
async def handle_request_action_callback(client: Client, query: CallbackQuery):
    """Handle Approve, Reject, and Custom Reply button callbacks before group=0 catch-alls."""
    handled = await request_manager.handle_action_callback(client, query)
    if handled:
        raise StopPropagation


@MainBot.on_message(filters.group & filters.incoming, group=-1)
async def handle_admin_reply_session_message(client: Client, message: Message):
    """Capture /cancel or custom reply text from an admin with an active reply session."""
    raw_text = (getattr(message, "text", None) or "").strip()
    lower = raw_text.lower()
    if lower == "/cancel" or lower.startswith("/cancel@") or lower.startswith("/cancel "):
        if await request_manager.handle_cancel_command(client, message):
            raise StopPropagation
        return

    if await request_manager.handle_custom_reply_message(client, message):
        raise StopPropagation
