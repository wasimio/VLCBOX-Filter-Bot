# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

"""Isolated Telegram Bot API helpers for VLCBOX."""

from VLCBox.telegram.streaming import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_MIN_UPDATE_INTERVAL,
    DEFAULT_REQUEST_TIMEOUT,
    ELIGIBLE_OPERATIONS,
    MAX_DRAFT_ID,
    MAX_DRAFT_TEXT_LENGTH,
    SendMessageDraftResult,
    StreamingReplyManager,
    TelegramBotAPIStreamingAdapter,
    close_streaming_resources,
    escape_html,
    get_streaming_manager,
    is_private_chat,
    is_streaming_reply_enabled,
    sanitize_draft_text,
    scrub_bot_token,
)

__all__ = [
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_MIN_UPDATE_INTERVAL",
    "DEFAULT_REQUEST_TIMEOUT",
    "ELIGIBLE_OPERATIONS",
    "MAX_DRAFT_ID",
    "MAX_DRAFT_TEXT_LENGTH",
    "SendMessageDraftResult",
    "StreamingReplyManager",
    "TelegramBotAPIStreamingAdapter",
    "close_streaming_resources",
    "escape_html",
    "get_streaming_manager",
    "is_private_chat",
    "is_streaming_reply_enabled",
    "sanitize_draft_text",
    "scrub_bot_token",
]
