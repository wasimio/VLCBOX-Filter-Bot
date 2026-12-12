"""UI card builders and namespaced Telegram callback handlers for the unified downloader."""

from __future__ import annotations

import html
import logging
import re
from typing import Any, Optional

from VLCBox.downloader.exceptions import AuthorizationError, DownloaderError, DownloadCancelledError
from VLCBox.downloader.manager import DownloadManager, get_download_manager
from VLCBox.downloader.models import DownloadJob, MediaAction, MediaInfo
from VLCBox.downloader.progress import format_bytes, format_duration
from VLCBox.downloader.security import authorize_request

logger = logging.getLogger(__name__)

_ACTION_CB_RE = re.compile(r"^dl_action#([a-f0-9]+)#(video|audio|m4a|quality)$")
_QUALITY_CB_RE = re.compile(r"^dl_quality#([a-f0-9]+)#([A-Za-z0-9_+-]+)$")
_PICK_CB_RE = re.compile(r"^dl_pick#([a-f0-9]+)#(\d+)$")
_CANCEL_CB_RE = re.compile(r"^dl_cancel#([a-f0-9]+)$")


def build_cancel_markup(job_id: str) -> Any:
    """Build single-button inline keyboard for cancelling an active download."""
    from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("✖️ Cancel Download", callback_data=f"dl_cancel#{job_id}")]]
    )


def build_media_card_text(info: MediaInfo, *, selected_quality: Optional[str] = None, status: str = "Ready") -> str:
    """Render the unified download response card text (HTML)."""
    est_size = format_bytes(info.filesize_approx) if info.filesize_approx else "Estimated at download"
    if selected_quality:
        q_display = selected_quality
        for opt in info.formats:
            if opt.key == selected_quality:
                q_display = opt.label
                if opt.filesize_approx:
                    est_size = format_bytes(opt.filesize_approx)
                break
    elif info.formats:
        q_display = info.formats[0].label
    else:
        q_display = "Best Available"

    lines = [
        f"<b>{html.escape(info.title)}</b>",
        "",
        f"<b>Platform:</b> <code>{html.escape(info.platform.display_name)}</code>",
        f"<b>Duration:</b> <code>{format_duration(info.duration)}</code>",
        f"<b>Estimated Size:</b> <code>{html.escape(est_size)}</code>",
        f"<b>Selected Quality:</b> <code>{html.escape(q_display)}</code>",
        f"<b>Status:</b> <code>{html.escape(status)}</code>",
    ]
    if info.is_playlist and info.item_count > 1:
        lines.append(f"<b>Media Items:</b> <code>{info.item_count}</code>")
    return "\n".join(lines)


def build_media_card_markup(job: DownloadJob) -> Any:
    """Build context-aware action buttons showing only actions supported by this media."""
    from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    info = job.media_info
    if not info:
        return build_cancel_markup(job.job_id)

    rows: list[list[InlineKeyboardButton]] = []
    primary_row: list[InlineKeyboardButton] = []
    if info.supports_video:
        primary_row.append(
            InlineKeyboardButton("🎬 Download Video", callback_data=f"dl_action#{job.job_id}#video")
        )
    if info.supports_audio:
        primary_row.append(
            InlineKeyboardButton("🎵 Download Audio", callback_data=f"dl_action#{job.job_id}#audio")
        )
    if primary_row:
        rows.append(primary_row)

    if info.supports_video and len(info.formats) > 1:
        rows.append(
            [InlineKeyboardButton("⚙️ Select Quality", callback_data=f"dl_action#{job.job_id}#quality")]
        )

    rows.append([InlineKeyboardButton("✖️ Cancel Download", callback_data=f"dl_cancel#{job.job_id}")])
    return InlineKeyboardMarkup(rows)


def build_quality_picker_markup(job: DownloadJob) -> Any:
    """Build inline buttons strictly from actually available extracted resolutions."""
    from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    info = job.media_info
    if not info:
        return build_cancel_markup(job.job_id)

    rows: list[list[InlineKeyboardButton]] = []
    current_row: list[InlineKeyboardButton] = []
    for opt in info.formats:
        sz_hint = f" (~{format_bytes(opt.filesize_approx)})" if opt.filesize_approx else ""
        btn = InlineKeyboardButton(
            f"📹 {opt.label}{sz_hint}",
            callback_data=f"dl_quality#{job.job_id}#{opt.key}",
        )
        current_row.append(btn)
        if len(current_row) == 2:
            rows.append(current_row)
            current_row = []
    if current_row:
        rows.append(current_row)

    if info.supports_audio:
        rows.append([InlineKeyboardButton("🎵 Download Audio (MP3)", callback_data=f"dl_action#{job.job_id}#audio")])
    rows.append([InlineKeyboardButton("✖️ Cancel Download", callback_data=f"dl_cancel#{job.job_id}")])
    return InlineKeyboardMarkup(rows)


def build_song_search_text(query: str, job: DownloadJob) -> str:
    """Render song search results list with title, artist/channel, and duration."""
    lines = [
        f"<b>🎶 Search Results for:</b> <code>{html.escape(query)}</code>",
        "",
    ]
    for idx, item in enumerate(job.search_results, start=1):
        lines.append(
            f"<b>{idx}.</b> {html.escape(item.title)}\n"
            f"   👤 {html.escape(item.channel)} • ⏱ <code>{format_duration(item.duration)}</code>"
        )
    lines.append("\n<i>Tap a song below to download its audio:</i>")
    return "\n".join(lines)


def build_song_search_markup(job: DownloadJob) -> Any:
    """Build numbered track selection buttons for YouTube search results."""
    from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    rows: list[list[InlineKeyboardButton]] = []
    for idx, item in enumerate(job.search_results):
        short_title = item.title[:32] + ("…" if len(item.title) > 32 else "")
        dur = format_duration(item.duration)
        rows.append(
            [
                InlineKeyboardButton(
                    f"🎵 {idx + 1}. {short_title} ({dur})",
                    callback_data=f"dl_pick#{job.job_id}#{idx}",
                )
            ]
        )
    rows.append([InlineKeyboardButton("✖️ Cancel", callback_data=f"dl_cancel#{job.job_id}")])
    return InlineKeyboardMarkup(rows)


async def _edit_card_message(message: Any, text: str, reply_markup: Any) -> None:
    has_media = bool(getattr(message, "photo", None) or getattr(message, "media", None))
    if has_media:
        await message.edit_caption(caption=text, reply_markup=reply_markup)
    else:
        await message.edit_text(text=text, reply_markup=reply_markup)


async def handle_downloader_callback(
    client: Any,
    query: Any,
    *,
    manager: Optional[DownloadManager] = None,
) -> None:
    """Handle namespaced dl_action#, dl_quality#, dl_pick#, and dl_cancel# callbacks."""
    mgr = manager or get_download_manager()
    data = getattr(query, "data", "") or ""
    user = getattr(query, "from_user", None)
    user_id = int(user.id) if user else 0

    # 1. Cancellation callback
    m_cancel = _CANCEL_CB_RE.match(data)
    if m_cancel:
        job_id = m_cancel.group(1)
        job = mgr.get_job(job_id)
        if not job:
            await _safe_answer(query, "This download session has expired.", show_alert=True)
            return
        try:
            from info import ADMINS

            is_admin = user_id in ADMINS or str(user_id) in {str(a) for a in ADMINS}
        except Exception:
            is_admin = False

        try:
            was_running = job.is_running
            await mgr.cancel_job(job_id, user_id, is_admin=is_admin)
            await _safe_answer(query, "Download cancelled.")
            if not was_running and getattr(query, "message", None):
                try:
                    await _edit_card_message(query.message, "<b>✖️ Download cancelled.</b>", None)
                except Exception:
                    pass
        except AuthorizationError as exc:
            await _safe_answer(query, exc.user_message, show_alert=True)
        return

    # 2. Validate authorization for active actions
    try:
        auth = await authorize_request(client, query)
    except AuthorizationError:
        return

    # 3. Quality selection callback
    m_qual = _QUALITY_CB_RE.match(data)
    if m_qual:
        job_id, fmt_key = m_qual.group(1), m_qual.group(2)
        job = mgr.get_job(job_id)
        if not job or not job.media_info:
            await _safe_answer(query, "This selection has expired. Please send the command again.", show_alert=True)
            return
        if job.user_id != user_id and not auth["is_admin"]:
            await _safe_answer(query, "This request belongs to another user.", show_alert=True)
            return
        if mgr.resolve_format_option(job.media_info, fmt_key) is None:
            await _safe_answer(query, "Invalid or unavailable quality selection.", show_alert=True)
            return
        await _safe_answer(query, f"Starting {fmt_key} download...")
        await _run_job_with_error_handling(
            client,
            mgr,
            job,
            query.message,
            action=MediaAction.VIDEO,
            format_key=fmt_key,
            auth=auth,
        )
        return

    # 4. Song search pick callback
    m_pick = _PICK_CB_RE.match(data)
    if m_pick:
        job_id, idx_str = m_pick.group(1), m_pick.group(2)
        job = mgr.get_job(job_id)
        if not job or not job.search_results:
            await _safe_answer(query, "This search session has expired. Please search again.", show_alert=True)
            return
        if job.user_id != user_id and not auth["is_admin"]:
            await _safe_answer(query, "This search belongs to another user.", show_alert=True)
            return
        idx = int(idx_str)
        if idx < 0 or idx >= len(job.search_results):
            await _safe_answer(query, "Invalid song selection.", show_alert=True)
            return
        chosen = job.search_results[idx]
        job.query_or_url = chosen.url
        job.media_info = None
        if job.operation == "video_search":
            await _safe_answer(query, f"Loading options: {chosen.title[:40]}")
            try:
                job.media_info = await mgr.youtube.extract_info(chosen.url, job)
                mgr._enforce_metadata_limits(job.media_info)
                await _edit_card_message(
                    query.message,
                    build_media_card_text(job.media_info, status="Ready"),
                    build_media_card_markup(job),
                )
            except DownloaderError as exc:
                await _edit_card_message(query.message, f"<b>⚠️ {exc.user_message}</b>", None)
                mgr.cleanup_job_files(job)
                mgr._jobs.pop(job.job_id, None)
            return

        await _safe_answer(query, f"Downloading: {chosen.title[:40]}")
        await _run_job_with_error_handling(
            client,
            mgr,
            job,
            query.message,
            action=MediaAction.AUDIO,
            format_key=None,
            auth=auth,
        )
        return

    # 5. Unified card action callback
    m_act = _ACTION_CB_RE.match(data)
    if m_act:
        job_id, action_str = m_act.group(1), m_act.group(2)
        job = mgr.get_job(job_id)
        if not job or not job.media_info:
            await _safe_answer(query, "This session has expired. Please send the link again.", show_alert=True)
            return
        if job.user_id != user_id and not auth["is_admin"]:
            await _safe_answer(query, "This request belongs to another user.", show_alert=True)
            return

        if action_str == MediaAction.QUALITY.value:
            await _safe_answer(query)
            await _edit_card_message(
                query.message,
                build_media_card_text(job.media_info, status="Choose Quality"),
                build_quality_picker_markup(job),
            )
            return

        action = MediaAction(action_str)
        await _safe_answer(query, "Starting download...")
        await _run_job_with_error_handling(
            client,
            mgr,
            job,
            query.message,
            action=action,
            format_key=job.selected_format_key,
            auth=auth,
        )


async def _run_job_with_error_handling(
    client: Any,
    mgr: DownloadManager,
    job: DownloadJob,
    status_message: Any,
    *,
    action: MediaAction,
    format_key: Optional[str],
    auth: dict[str, Any],
) -> None:
    reply_id = getattr(getattr(status_message, "reply_to_message", None), "id", None)
    try:
        await mgr.execute_job(
            client,
            job,
            status_message,
            action=action,
            format_key=format_key,
            is_premium=auth["is_premium"],
            is_admin=auth["is_admin"],
            reply_to_message_id=reply_id,
            cancel_markup_factory=build_cancel_markup,
        )
    except (DownloadCancelledError, DownloaderError):
        # Status message already updated safely inside execute_job
        return


async def _safe_answer(query: Any, text: Optional[str] = None, *, show_alert: bool = False) -> None:
    try:
        if text is not None:
            await query.answer(text, show_alert=show_alert)
        else:
            await query.answer()
    except Exception:
        pass
