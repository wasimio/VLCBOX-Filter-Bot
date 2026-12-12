"""FFprobe validation, MP4 container preparation, and Telegram thumbnail processing."""

from __future__ import annotations

import asyncio
import json
import logging
from io import BytesIO
from pathlib import Path
from typing import Optional

import aiohttp
from PIL import Image

from VLCBox.downloader.base import run_managed_subprocess
from VLCBox.downloader.config import (
    DownloaderConfig,
    resolve_ffmpeg_binary,
    resolve_ffprobe_binary,
)
from VLCBox.downloader.exceptions import (
    MediaLimitError,
    ProcessingError,
)
from VLCBox.downloader.models import DownloadJob
from VLCBox.downloader.security import ensure_within_dir, validate_external_fetch_url

logger = logging.getLogger(__name__)

_MAX_THUMB_BYTES = 200 * 1024
_MAX_THUMB_BYTES_DOWNLOAD = 5 * 1024 * 1024


class MediaProcessor:
    """Validates downloaded videos, ensures valid MP4 faststart containers, and prepares thumbnails."""

    def __init__(self, config: DownloaderConfig) -> None:
        self.config = config

    async def probe_video(self, file_path: Path, job: Optional[DownloadJob] = None) -> dict[str, int | str]:
        """Inspect video container via ffprobe, returning duration, width, height, and codecs."""
        if not file_path.exists() or file_path.stat().st_size <= 0:
            raise MediaLimitError("Downloaded video file is empty.", category="empty_file")

        ffprobe_bin = resolve_ffprobe_binary()
        if not ffprobe_bin:
            return {"duration": 0, "width": 0, "height": 0, "vcodec": "", "acodec": "", "format_name": ""}

        cmd = [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height:format=duration,format_name",
            "-of",
            "json",
            str(file_path),
        ]
        stdout_b = await run_managed_subprocess(
            cmd,
            job=job,
            timeout_seconds=20,
            tool_name="ffprobe",
            error_message="Failed to inspect downloaded video.",
        )
        try:
            data = json.loads(stdout_b.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise ProcessingError("Failed to inspect downloaded video.", category="ffprobe_failed") from exc

        streams = data.get("streams") or []
        vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
        astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
        if not vstream and not astream:
            raise MediaLimitError("Downloaded media file appears corrupted or empty.", category="corrupted_media")

        fmt = data.get("format") or {}
        dur_raw = fmt.get("duration")
        duration = 0
        if dur_raw is not None:
            try:
                duration = max(0, int(float(dur_raw)))
            except (TypeError, ValueError):
                duration = 0

        return {
            "duration": duration,
            "width": int(vstream.get("width") or 0) if vstream else 0,
            "height": int(vstream.get("height") or 0) if vstream else 0,
            "vcodec": str(vstream.get("codec_name") or "").lower() if vstream else "",
            "acodec": str(astream.get("codec_name") or "").lower() if astream else "",
            "format_name": str(fmt.get("format_name") or "").lower(),
        }

    async def prepare_video(
        self,
        source_path: Path,
        job: DownloadJob,
        *,
        fallback_duration: Optional[int] = None,
        max_size_bytes: Optional[int] = None,
    ) -> tuple[Path, dict[str, int | str]]:
        """
        Ensure the video is a valid, streamable MP4 container without unnecessary re-encoding
        and verify it falls within the allowed file size cap.
        """
        ensure_within_dir(source_path, job.temp_dir)
        if not source_path.exists() or source_path.stat().st_size <= 0:
            raise MediaLimitError("Downloaded video file is empty.", category="empty_file")

        limit_bytes = max_size_bytes or self.config.max_file_size_bytes
        if source_path.stat().st_size > limit_bytes:
            raise MediaLimitError(
                f"Downloaded file exceeds the current {limit_bytes // (1024 * 1024)} MB limit.",
                category="file_too_large",
            )

        meta = await self.probe_video(source_path, job=job)
        if not meta.get("duration") and fallback_duration:
            meta["duration"] = int(fallback_duration)

        ffmpeg_bin = resolve_ffmpeg_binary()
        vcodec = str(meta.get("vcodec") or "")
        acodec = str(meta.get("acodec") or "")
        fmt_name = str(meta.get("format_name") or "")
        is_mp4_container = "mp4" in fmt_name or "mov" in fmt_name
        mp4_compatible_codecs = vcodec in ("", "h264", "hevc", "av1", "mpeg4") and acodec in ("", "aac", "mp3", "alac")

        final_path = source_path
        if ffmpeg_bin and (source_path.suffix.lower() != ".mp4" or not is_mp4_container):
            out_path = ensure_within_dir(job.temp_dir / f"{source_path.stem}_ready.mp4", job.temp_dir)
            if mp4_compatible_codecs:
                cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-i",
                    str(source_path),
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    str(out_path),
                ]
            else:
                # Re-encode only when container codecs (e.g., VP9/Opus in WebM) cannot remux into MP4
                cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-i",
                    str(source_path),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "23",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "128k",
                    "-movflags",
                    "+faststart",
                    str(out_path),
                ]
            await run_managed_subprocess(
                cmd,
                job=job,
                timeout_seconds=self.config.ffmpeg_timeout_seconds,
                tool_name="ffmpeg",
                error_message="Media processing failed while preparing your video.",
            )
            final_path = out_path
            meta = await self.probe_video(final_path, job=job)
            if not meta.get("duration") and fallback_duration:
                meta["duration"] = int(fallback_duration)

        final_size = final_path.stat().st_size
        if final_size <= 0:
            raise MediaLimitError("Processed video file is empty.", category="empty_file")
        if final_size > limit_bytes:
            raise MediaLimitError(
                f"Processed video exceeds the current {limit_bytes // (1024 * 1024)} MB limit.",
                category="file_too_large",
            )
        return final_path, meta

    async def prepare_thumbnail(
        self,
        thumb_url: Optional[str],
        job: DownloadJob,
        *,
        video_fallback_path: Optional[Path] = None,
    ) -> Optional[Path]:
        """Download and normalize a Telegram-compliant JPEG thumbnail (<= 320px, < 200 KB)."""
        target = ensure_within_dir(job.temp_dir / "thumb.jpg", job.temp_dir)

        if thumb_url:
            try:
                raw_bytes = await self._fetch_image_bytes(thumb_url)
                if raw_bytes:
                    await asyncio.to_thread(self._normalize_jpeg_sync, raw_bytes, target)
                    if target.exists() and target.stat().st_size > 0:
                        return target
            except Exception as exc:
                logger.debug("Thumbnail download/normalization failed (%s)", type(exc).__name__)

        if video_fallback_path and video_fallback_path.exists():
            ffmpeg_bin = resolve_ffmpeg_binary()
            if ffmpeg_bin:
                raw_frame = ensure_within_dir(job.temp_dir / "frame_thumb.jpg", job.temp_dir)
                cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-ss",
                    "00:00:01",
                    "-i",
                    str(video_fallback_path),
                    "-vframes",
                    "1",
                    "-vf",
                    "scale='min(320,iw)':-2",
                    str(raw_frame),
                ]
                try:
                    await run_managed_subprocess(
                        cmd,
                        job=job,
                        timeout_seconds=15,
                        tool_name="ffmpeg",
                        error_message="Failed to capture video preview frame.",
                    )
                    if raw_frame.exists() and raw_frame.stat().st_size > 0:
                        await asyncio.to_thread(self._normalize_jpeg_sync, raw_frame.read_bytes(), target)
                        if target.exists() and target.stat().st_size > 0:
                            return target
                except Exception:
                    pass
        return None

    async def _fetch_image_bytes(self, thumb_url: str) -> Optional[bytes]:
        safe_url = await validate_external_fetch_url(thumb_url)
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            current_url = safe_url
            for _ in range(3):
                async with session.get(current_url, allow_redirects=False) as resp:
                    if resp.status in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("Location")
                        if not loc:
                            return None
                        current_url = await validate_external_fetch_url(loc)
                        continue
                    if resp.status != 200:
                        return None
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if ctype and not ctype.startswith("image/"):
                        return None
                    data = await resp.content.read(_MAX_THUMB_BYTES_DOWNLOAD + 1)
                    if len(data) > _MAX_THUMB_BYTES_DOWNLOAD:
                        return None
                    return data
        return None

    @staticmethod
    def _normalize_jpeg_sync(raw_bytes: bytes, dest: Path) -> None:
        with Image.open(BytesIO(raw_bytes)) as img:
            rgb = img.convert("RGB")
            rgb.thumbnail((320, 320))
            for quality in (88, 75, 60):
                buf = BytesIO()
                rgb.save(buf, format="JPEG", quality=quality, optimize=True)
                data = buf.getvalue()
                if len(data) <= _MAX_THUMB_BYTES or quality == 60:
                    dest.write_bytes(data)
                    break
