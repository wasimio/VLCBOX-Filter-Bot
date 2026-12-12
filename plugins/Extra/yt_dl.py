from VLCBox.util.base_clients import MainBot
# Don't Remove Credit @vlcbox
# Subscribe YouTube Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

import html
import logging
from typing import Any, Optional

from pyrogram import filters
from pyrogram.types import Message

from info import ADMINS
from VLCBox.downloader.callbacks import (
    build_cancel_markup,
    build_media_card_markup,
    build_media_card_text,
    build_song_search_markup,
    build_song_search_text,
    handle_downloader_callback,
)
from VLCBox.downloader.exceptions import AuthorizationError, DownloadCancelledError, DownloaderError
from VLCBox.downloader.manager import get_download_manager
from VLCBox.downloader.models import MediaAction, Platform
from VLCBox.downloader.progress import format_bytes
from VLCBox.downloader.security import authorize_request, is_url_like

logger = logging.getLogger(__name__)


def _extract_command_arg(message: Message) -> str:
    text = message.text or message.caption or ""
    if " " not in text:
        return ""
    parts = text.split(None, 1)
    return parts[1].strip() if len(parts) > 1 else ""


async def _send_media_card(message: Message, text: str, reply_markup: Any, thumb_url: Optional[str]) -> Message:
    if thumb_url:
        try:
            return await message.reply_photo(
                photo=thumb_url,
                caption=text,
                reply_markup=reply_markup,
                quote=True,
            )
        except Exception:
            pass
    return await message.reply_text(
        text=text,
        reply_markup=reply_markup,
        quote=True,
        disable_web_page_preview=True,
    )


async def _handle_url_inspection(
    client: Any,
    message: Message,
    url: str,
    *,
    expected_platform: Optional[Platform],
    operation: str,
) -> None:
    mgr = get_download_manager()
    try:
        auth = await authorize_request(client, message)
    except AuthorizationError:
        return

    status = await message.reply_text("<b>Preparing your download...</b>", quote=True)
    try:
        job = await mgr.inspect_url(
            url,
            user_id=auth["user_id"],
            chat_id=auth["chat_id"],
            expected_platform=expected_platform,
            operation=operation,
        )
    except DownloaderError as exc:
        await status.edit_text(f"<b>⚠️ {html.escape(exc.user_message)}</b>")
        return
    except Exception:
        logger.exception("Unexpected error during URL inspection")
        await status.edit_text("<b>⚠️ Could not process this link right now. Please try again.</b>")
        return

    assert job.media_info is not None
    card_text = build_media_card_text(job.media_info, status="Ready")
    markup = build_media_card_markup(job)
    await status.delete()
    await _send_media_card(message, card_text, markup, job.media_info.thumbnail_url)


@MainBot.on_message(filters.command(["song", "mp3"]))
async def song_command(client: Any, message: Message) -> None:
    """Search YouTube songs or download audio directly from a YouTube URL."""
    mgr = get_download_manager()
    try:
        auth = await authorize_request(client, message)
    except AuthorizationError:
        return

    query_or_url = _extract_command_arg(message)
    if not query_or_url:
        await message.reply_text(
            "<b>🎵 Song / Audio Downloader</b>\n\n"
            "<b>Usage:</b>\n"
            "• <code>/song Believer Imagine Dragons</code>\n"
            "• <code>/mp3 https://youtube.com/watch?v=VIDEO_ID</code>",
            quote=True,
        )
        return

    if is_url_like(query_or_url):
        status = await message.reply_text("<b>Preparing your download...</b>", quote=True)
        try:
            job = await mgr.inspect_url(
                query_or_url,
                user_id=auth["user_id"],
                chat_id=auth["chat_id"],
                expected_platform=Platform.YOUTUBE,
                operation="song_url",
            )
            await mgr.execute_job(
                client,
                job,
                status,
                action=MediaAction.AUDIO,
                is_premium=auth["is_premium"],
                is_admin=auth["is_admin"],
                reply_to_message_id=message.id,
                cancel_markup_factory=build_cancel_markup,
            )
        except (DownloadCancelledError, DownloaderError) as exc:
            if not status.text or "Preparing" in status.text:
                await status.edit_text(f"<b>⚠️ {html.escape(exc.user_message)}</b>")
        except Exception:
            logger.exception("Unexpected error in /song direct URL")
            await status.edit_text("<b>⚠️ Failed to process audio download.</b>")
        return

    status = await message.reply_text(
        f"<b>🔍 Searching YouTube for:</b> <code>{html.escape(query_or_url)}</code>",
        quote=True,
    )
    try:
        job = await mgr.prepare_song_search(
            query_or_url,
            user_id=auth["user_id"],
            chat_id=auth["chat_id"],
            operation="song_search",
        )
    except DownloaderError as exc:
        await status.edit_text(f"<b>⚠️ {html.escape(exc.user_message)}</b>")
        return
    except Exception:
        logger.exception("Unexpected error during YouTube search")
        await status.edit_text("<b>⚠️ Song search failed temporarily. Please try again.</b>")
        return

    text = build_song_search_text(query_or_url, job)
    markup = build_song_search_markup(job)
    first_thumb = job.search_results[0].thumbnail_url if job.search_results else None
    await status.delete()
    await _send_media_card(message, text, markup, first_thumb)


@MainBot.on_message(filters.command(["video", "mp4"]))
async def video_command(client: Any, message: Message) -> None:
    """Download YouTube videos from a direct URL or search query with format selection."""
    mgr = get_download_manager()
    arg = _extract_command_arg(message)
    if not arg:
        await message.reply_text(
            "<b>🎬 YouTube Video Downloader</b>\n\n"
            "<b>Usage:</b>\n"
            "• <code>/video https://youtube.com/watch?v=VIDEO_ID</code>\n"
            "• <code>/mp4 https://youtu.be/VIDEO_ID</code>\n"
            "• <code>/video song or trailer name</code>",
            quote=True,
        )
        return

    if is_url_like(arg):
        await _handle_url_inspection(
            client,
            message,
            arg,
            expected_platform=Platform.YOUTUBE,
            operation="video_url",
        )
        return

    try:
        auth = await authorize_request(client, message)
    except AuthorizationError:
        return

    status = await message.reply_text(
        f"<b>🔍 Searching YouTube for:</b> <code>{html.escape(arg)}</code>",
        quote=True,
    )
    try:
        job = await mgr.prepare_song_search(
            arg,
            user_id=auth["user_id"],
            chat_id=auth["chat_id"],
            operation="video_search",
        )
    except DownloaderError as exc:
        await status.edit_text(f"<b>⚠️ {html.escape(exc.user_message)}</b>")
        return
    except Exception:
        logger.exception("Unexpected error during /video search")
        await status.edit_text("<b>⚠️ Video search failed temporarily. Please try again.</b>")
        return

    text = build_song_search_text(arg, job)
    markup = build_song_search_markup(job)
    first_thumb = job.search_results[0].thumbnail_url if job.search_results else None
    await status.delete()
    await _send_media_card(message, text, markup, first_thumb)


@MainBot.on_message(filters.command(["ig", "instagram"]))
async def instagram_command(client: Any, message: Message) -> None:
    """Download public Instagram Reels, video posts, and accessible public Stories."""
    arg = _extract_command_arg(message)
    if not arg:
        await message.reply_text(
            "<b>📸 Instagram Media Downloader</b>\n\n"
            "<b>Usage:</b>\n"
            "• <code>/ig https://www.instagram.com/reel/REEL_ID/</code>\n"
            "• <code>/instagram https://www.instagram.com/p/POST_ID/</code>",
            quote=True,
        )
        return
    await _handle_url_inspection(
        client,
        message,
        arg,
        expected_platform=Platform.INSTAGRAM,
        operation="instagram",
    )


@MainBot.on_message(filters.command(["x", "twitter"]))
async def twitter_command(client: Any, message: Message) -> None:
    """Download public X (Twitter) videos with available resolution selection."""
    arg = _extract_command_arg(message)
    if not arg:
        await message.reply_text(
            "<b>🐦 X (Twitter) Video Downloader</b>\n\n"
            "<b>Usage:</b>\n"
            "• <code>/x https://x.com/username/status/POST_ID</code>\n"
            "• <code>/twitter https://twitter.com/username/status/POST_ID</code>",
            quote=True,
        )
        return
    await _handle_url_inspection(
        client,
        message,
        arg,
        expected_platform=Platform.TWITTER,
        operation="twitter",
    )


@MainBot.on_message(filters.command(["dl"]))
async def unified_download_command(client: Any, message: Message) -> None:
    """Automatically detect platform (YouTube, Instagram, X) and present media options."""
    arg = _extract_command_arg(message)
    if not arg:
        await message.reply_text(
            "<b>📥 Unified Media Downloader</b>\n\n"
            "<b>Supported platforms:</b> YouTube, Instagram, X (Twitter)\n"
            "<b>Usage:</b> <code>/dl &lt;https://...&gt;</code>",
            quote=True,
        )
        return
    await _handle_url_inspection(
        client,
        message,
        arg,
        expected_platform=None,
        operation="auto_dl",
    )


@MainBot.on_message(filters.command(["dlstats", "dldiag"]) & filters.user(ADMINS))
async def downloader_diagnostics(client: Any, message: Message) -> None:
    """Admin-only diagnostic report for downloader binaries, queue state, and failures."""
    diag = get_download_manager().get_diagnostics()
    failures_lines = []
    for f in diag["recent_failures"][:5]:
        failures_lines.append(
            f"• <code>{f.job_id}</code> [{html.escape(f.platform)}/{html.escape(f.operation)}] "
            f"<code>{html.escape(f.category)}</code>"
        )
    failures_block = "\n".join(failures_lines) if failures_lines else "<i>None recorded</i>"
    text = (
        "<b>🛠️ Downloader Diagnostics</b>\n\n"
        f"• <b>FFmpeg:</b> <code>{'OK' if diag['ffmpeg_available'] else 'MISSING'}</code>\n"
        f"• <b>ffprobe:</b> <code>{'OK' if diag['ffprobe_available'] else 'MISSING'}</code>\n"
        f"• <b>yt-dlp:</b> <code>{html.escape(str(diag['yt_dlp_version']))}</code>\n"
        f"• <b>JS Runtime:</b> <code>{html.escape(str(diag['js_runtime']))}</code>\n"
        f"• <b>Active Downloads:</b> <code>{diag['active_downloads']} / {diag['max_concurrent']}</code>\n"
        f"• <b>Pending Sessions:</b> <code>{diag['pending_sessions']}</code>\n"
        f"• <b>Temp Disk Usage:</b> <code>{format_bytes(diag['temp_disk_bytes'])}</code>\n\n"
        f"<b>Recent Failures:</b>\n{failures_block}"
    )
    await message.reply_text(text, quote=True)


@MainBot.on_callback_query(filters.regex(r"^dl_(?:action|quality|pick|cancel)#"))
async def downloader_callback_router(client: Any, query: Any) -> None:
    """Route namespaced downloader callbacks without colliding with filter/rename callbacks."""
    await handle_downloader_callback(client, query)
