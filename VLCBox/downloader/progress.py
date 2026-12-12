"""Throttled Telegram progress tracking for downloads, FFmpeg processing, and uploads."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Optional

from VLCBox.downloader.exceptions import DownloadCancelledError
from VLCBox.downloader.models import DownloadJob

logger = logging.getLogger(__name__)


def format_bytes(size: Optional[float]) -> str:
    """Format byte counts safely, returning '0 B' for empty or zero sizes."""
    if not size or size <= 0:
        return "0 B"
    val = float(size)
    units = ("B", "KB", "MB", "GB", "TB")
    idx = 0
    while val >= 1024.0 and idx < len(units) - 1:
        val /= 1024.0
        idx += 1
    return f"{val:.2f} {units[idx]}" if idx > 0 else f"{int(val)} B"


def format_duration(seconds: Optional[int]) -> str:
    """Format duration in seconds into MM:SS or HH:MM:SS."""
    if seconds is None or seconds < 0:
        return "Unknown"
    secs = int(seconds)
    hours, rem = divmod(secs, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def build_progress_bar(percent: float, width: int = 12) -> str:
    """Render a compact unicode progress bar clamped to [0, 100]."""
    clamped = max(0.0, min(100.0, percent))
    filled = int((clamped / 100.0) * width)
    return "█" * filled + "░" * (width - filled)


class ProgressTracker:
    """
    Coordinates throttled status message edits across download, processing, and upload stages.
    Guards against ZeroDivisionError, zero-byte totals, and Telegram FloodWait.
    """

    def __init__(
        self,
        client: Any,
        status_message: Any,
        job: DownloadJob,
        *,
        interval_seconds: float = 4.5,
        cancel_markup_factory: Optional[Callable[[str], Any]] = None,
    ) -> None:
        self.client = client
        self.status_message = status_message
        self.job = job
        self.interval_seconds = max(2.0, float(interval_seconds))
        self.cancel_markup_factory = cancel_markup_factory
        self._last_edit_ts: float = 0.0
        self._blocked_until_ts: float = 0.0
        self._last_text: str = ""
        self._stage_start_ts: float = time.monotonic()
        self._edit_lock = asyncio.Lock()

    def reset_stage_timer(self) -> None:
        self._stage_start_ts = time.monotonic()

    async def set_stage(self, text: str, *, force: bool = True, with_cancel: bool = True) -> None:
        """Update the status message for a major phase change."""
        await self._edit_safe(text, force=force, with_cancel=with_cancel)

    async def update_transfer(
        self,
        stage_label: str,
        current: int,
        total: int,
        *,
        speed_bps: Optional[float] = None,
    ) -> None:
        """Update download or upload progress if throttle interval has elapsed."""
        if self.job.cancel_event.is_set():
            raise DownloadCancelledError()

        now = time.monotonic()
        is_complete = total > 0 and current >= total
        if not is_complete and (now - self._last_edit_ts) < self.interval_seconds:
            return

        elapsed = max(now - self._stage_start_ts, 0.001)
        computed_speed = speed_bps if (speed_bps is not None and speed_bps > 0) else (current / elapsed if current > 0 else 0.0)

        if total > 0:
            pct = max(0.0, min(100.0, (current * 100.0) / total))
            bar = build_progress_bar(pct)
            text = (
                f"<b>{stage_label}</b>\n\n"
                f"[{bar}] <code>{pct:.1f}%</code>\n"
                f"<b>Transferred:</b> <code>{format_bytes(current)} / {format_bytes(total)}</code>\n"
                f"<b>Speed:</b> <code>{format_bytes(computed_speed)}/s</code>"
            )
        else:
            text = (
                f"<b>{stage_label}</b>\n\n"
                f"<b>Transferred:</b> <code>{format_bytes(current)}</code>\n"
                f"<b>Speed:</b> <code>{format_bytes(computed_speed)}/s</code>"
            )

        await self._edit_safe(text, force=is_complete, with_cancel=True)

    async def pyrogram_upload_hook(self, current: int, total: int) -> None:
        """Progress callback passed directly to Pyrogram send_audio / send_video / send_document."""
        if self.job.cancel_event.is_set() or self.job.upload_cancel_requested:
            try:
                self.client.stop_transmission()
            except Exception:
                pass
            raise DownloadCancelledError()
        await self.update_transfer("Uploading to Telegram...", int(current or 0), int(total or 0))

    async def _edit_safe(self, text: str, *, force: bool, with_cancel: bool) -> None:
        if not self.status_message:
            return
        now = time.monotonic()
        if now < self._blocked_until_ts:
            return
        if not force and (now - self._last_edit_ts) < self.interval_seconds:
            return
        if text == self._last_text:
            return

        markup = self.cancel_markup_factory(self.job.job_id) if (with_cancel and self.cancel_markup_factory) else None

        async with self._edit_lock:
            now = time.monotonic()
            if now < self._blocked_until_ts:
                return
            if not force and (now - self._last_edit_ts) < self.interval_seconds:
                return
            if text == self._last_text:
                return
            try:
                has_media = bool(getattr(self.status_message, "photo", None) or getattr(self.status_message, "media", None))
                if has_media:
                    await self.status_message.edit_caption(caption=text, reply_markup=markup)
                else:
                    await self.status_message.edit_text(text=text, reply_markup=markup)
                self._last_text = text
                self._last_edit_ts = time.monotonic()
            except Exception as exc:
                err_name = type(exc).__name__
                wait_val = getattr(exc, "value", None)
                if err_name == "FloodWait" and isinstance(wait_val, (int, float)):
                    self._blocked_until_ts = time.monotonic() + float(wait_val) + 1.0
                    logger.warning("Progress edit FloodWait (%ss) for job %s", wait_val, self.job.job_id)
                elif err_name in ("MessageNotModified",):
                    self._last_text = text
                else:
                    logger.debug("Progress edit ignored (%s) for job %s", err_name, self.job.job_id)
