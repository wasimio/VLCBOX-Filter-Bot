"""Unified Telegram media uploader with FloodWait retry, cancellation, and STREAM_MODE mirroring."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote_plus

from VLCBox.downloader.config import DownloaderConfig
from VLCBox.downloader.exceptions import (
    DownloadCancelledError,
    DownloadTimeoutError,
    MediaLimitError,
    UploadError,
)
from VLCBox.downloader.models import DownloadedAsset, DownloadJob
from VLCBox.downloader.progress import ProgressTracker, format_bytes, format_duration
from VLCBox.downloader.security import sanitize_filename

logger = logging.getLogger(__name__)


class TelegramMediaUploader:
    """Uploads validated audio/video/documents to Telegram and integrates with VLCBOX streaming."""

    def __init__(self, config: DownloaderConfig) -> None:
        self.config = config

    async def upload(
        self,
        client: Any,
        chat_id: int,
        asset: DownloadedAsset,
        job: DownloadJob,
        tracker: Optional[ProgressTracker] = None,
        *,
        reply_to_message_id: Optional[int] = None,
    ) -> Any:
        """Send audio, video, or document using Pyrofork-compatible parameters with retries."""
        if not asset.file_path.exists() or asset.file_path.stat().st_size <= 0:
            raise MediaLimitError("Cannot upload an empty media file.", category="empty_file")

        if asset.file_size > self.config.max_file_size_bytes:
            raise MediaLimitError(
                f"Media size ({format_bytes(asset.file_size)}) exceeds the {self.config.max_file_size_mb} MB limit.",
                category="file_too_large",
            )

        if job.cancel_event.is_set():
            raise DownloadCancelledError()

        if tracker:
            tracker.reset_stage_timer()
            await tracker.set_stage("<b>Uploading to Telegram...</b>", force=True, with_cancel=True)

        caption = self._build_caption(asset)
        thumb_arg = str(asset.thumb_path) if (asset.thumb_path and asset.thumb_path.exists()) else None
        progress_fn = tracker.pyrogram_upload_hook if tracker else None

        last_exc: Optional[Exception] = None
        for attempt in range(3):
            if job.cancel_event.is_set():
                raise DownloadCancelledError()
            try:
                sent_msg = await asyncio.wait_for(
                    self._send_once(
                        client,
                        chat_id,
                        asset,
                        caption=caption,
                        thumb=thumb_arg,
                        reply_to_message_id=reply_to_message_id,
                        progress=progress_fn,
                    ),
                    timeout=self.config.upload_timeout_seconds,
                )
                await self._attach_stream_buttons_if_enabled(client, sent_msg)
                return sent_msg
            except DownloadCancelledError:
                raise
            except asyncio.TimeoutError as exc:
                raise DownloadTimeoutError("Telegram upload timed out.") from exc
            except Exception as exc:
                if job.cancel_event.is_set():
                    raise DownloadCancelledError() from exc

                err_name = type(exc).__name__
                if err_name in ("UserIsBlocked", "InputUserDeactivated"):
                    raise UploadError(
                        "Cannot deliver media because you have blocked the bot.",
                        category="user_blocked",
                    ) from exc
                if err_name in ("ChatWriteForbidden", "PeerIdInvalid", "ChannelPrivate"):
                    raise UploadError(
                        "I do not have permission to send media in this chat.",
                        category="chat_forbidden",
                    ) from exc

                wait_val = getattr(exc, "value", None)
                if err_name == "FloodWait" and isinstance(wait_val, (int, float)) and attempt < 2:
                    if wait_val <= 30:
                        await asyncio.sleep(float(wait_val) + 1.0)
                        last_exc = exc
                        continue
                    raise UploadError(
                        "Telegram rate limit reached. Please wait a minute and try again.",
                        category="flood_wait",
                    ) from exc

                last_exc = exc
                if attempt < 1:
                    await asyncio.sleep(1.5)
                    continue
                break

        logger.warning("Telegram upload failed for job %s (%s)", job.job_id, type(last_exc).__name__ if last_exc else "unknown")
        raise UploadError(
            "Failed to upload media to Telegram. Please try again shortly.",
            category="upload_failed",
        )

    async def _send_once(
        self,
        client: Any,
        chat_id: int,
        asset: DownloadedAsset,
        *,
        caption: str,
        thumb: Optional[str],
        reply_to_message_id: Optional[int],
        progress: Any,
    ) -> Any:
        ext = asset.file_path.suffix or (".mp3" if asset.media_kind == "audio" else ".mp4")
        safe_name = asset.file_name or f"{sanitize_filename(asset.title, default='media')}{ext}"
        if not safe_name.lower().endswith(ext.lower()):
            safe_name = f"{safe_name}{ext}"

        if asset.media_kind == "audio":
            return await client.send_audio(
                chat_id=chat_id,
                audio=str(asset.file_path),
                caption=caption,
                title=sanitize_filename(asset.title, default="Audio", max_len=64),
                performer=sanitize_filename(asset.performer, default="VLCBox", max_len=64),
                duration=int(asset.duration or 0),
                file_name=safe_name,
                thumb=thumb,
                reply_to_message_id=reply_to_message_id,
                progress=progress,
            )

        if asset.media_kind == "video":
            kwargs: dict[str, Any] = {
                "chat_id": chat_id,
                "video": str(asset.file_path),
                "caption": caption,
                "duration": int(asset.duration or 0),
                "file_name": safe_name,
                "supports_streaming": True,
                "thumb": thumb,
                "reply_to_message_id": reply_to_message_id,
                "progress": progress,
            }
            if asset.width > 0 and asset.height > 0:
                kwargs["width"] = int(asset.width)
                kwargs["height"] = int(asset.height)
            return await client.send_video(**kwargs)

        return await client.send_document(
            chat_id=chat_id,
            document=str(asset.file_path),
            caption=caption,
            file_name=safe_name,
            thumb=thumb,
            reply_to_message_id=reply_to_message_id,
            progress=progress,
        )

    @staticmethod
    def _build_caption(asset: DownloadedAsset) -> str:
        lines = [f"<b>{sanitize_filename(asset.title, default='Media', max_len=120)}</b>"]
        meta_parts = [asset.platform.display_name]
        if asset.quality_label:
            meta_parts.append(asset.quality_label)
        if asset.duration > 0:
            meta_parts.append(format_duration(asset.duration))
        if asset.file_size > 0:
            meta_parts.append(format_bytes(asset.file_size))
        lines.append(f"<code>{' • '.join(meta_parts)}</code>")
        return "\n".join(lines)

    async def _attach_stream_buttons_if_enabled(self, client: Any, sent_msg: Any) -> None:
        """
        Optionally mirror delivered media to LOG_CHANNEL using VLCBOX's existing
        stream/download pipeline without altering plugins/route.py or ByteStreamer.
        """
        if not self.config.stream_mirror_enabled or sent_msg is None:
            return
        try:
            from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

            from info import LOG_CHANNEL, STREAM_MODE, URL
            from VLCBox.util.file_properties import get_hash, get_media_from_message, get_name
        except Exception:
            return

        if not STREAM_MODE or not LOG_CHANNEL or not URL:
            return
        media_obj = get_media_from_message(sent_msg)
        file_id = getattr(media_obj, "file_id", None) if media_obj else None
        if not file_id:
            return

        try:
            log_msg = await client.send_cached_media(chat_id=LOG_CHANNEL, file_id=file_id)
            name = quote_plus(get_name(log_msg) or "media")
            h = get_hash(log_msg)
            stream = f"{URL}watch/{log_msg.id}/{name}?hash={h}"
            download = f"{URL}{log_msg.id}/{name}?hash={h}"
            markup = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("• ᴅᴏᴡɴʟᴏᴀᴅ •", url=download),
                        InlineKeyboardButton("• ᴡᴀᴛᴄʜ •", url=stream),
                    ],
                    [
                        InlineKeyboardButton("• ᴡᴀᴛᴄʜ ɪɴ ᴡᴇʙ ᴀᴘᴘ •", web_app=WebAppInfo(url=stream)),
                    ],
                ]
            )
            await sent_msg.edit_reply_markup(markup)
        except Exception as exc:
            logger.debug("Optional stream mirroring skipped (%s)", type(exc).__name__)
