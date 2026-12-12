"""FFmpeg audio extraction, stream-copy optimization, and ffprobe validation."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Optional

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
from VLCBox.downloader.security import ensure_within_dir, sanitize_filename

logger = logging.getLogger(__name__)


class AudioExtractor:
    """Converts or remuxes downloaded audio streams and validates via ffprobe."""

    def __init__(self, config: DownloaderConfig) -> None:
        self.config = config

    async def probe_audio(self, file_path: Path, job: Optional[DownloadJob] = None) -> dict[str, int | str]:
        """Inspect an audio file with ffprobe and verify at least one valid audio stream."""
        if not file_path.exists() or file_path.stat().st_size <= 0:
            raise MediaLimitError("Downloaded audio file is empty.", category="empty_file")

        ffprobe_bin = resolve_ffprobe_binary()
        if not ffprobe_bin:
            # Fallback basic check if ffprobe is absent (e.g. partial local setup)
            return {
                "duration": 0,
                "codec_name": file_path.suffix.lstrip(".").lower() or "audio",
            }

        cmd = [
            ffprobe_bin,
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=codec_name:format=duration",
            "-of",
            "json",
            str(file_path),
        ]
        stdout_bytes = await run_managed_subprocess(
            cmd,
            job=job,
            timeout_seconds=20,
            tool_name="ffprobe",
            error_message="Failed to inspect audio stream.",
        )
        try:
            data = json.loads(stdout_bytes.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise ProcessingError("Failed to inspect audio stream.", category="ffprobe_failed") from exc

        streams = data.get("streams") or []
        if not streams:
            raise MediaLimitError("Downloaded file does not contain a valid audio stream.", category="corrupted_media")

        dur_raw = (data.get("format") or {}).get("duration")
        duration = 0
        if dur_raw is not None:
            try:
                duration = max(0, int(float(dur_raw)))
            except (TypeError, ValueError):
                duration = 0
        codec = str(streams[0].get("codec_name") or "").lower()
        return {"duration": duration, "codec_name": codec}

    async def extract(
        self,
        source_path: Path,
        job: DownloadJob,
        *,
        target_format: str = "mp3",
        title: str = "Audio",
        performer: str = "VLCBox",
        thumb_path: Optional[Path] = None,
    ) -> tuple[Path, int]:
        """
        Produce a validated audio file (MP3 192kbps by default, or stream-copied M4A/AAC).
        Always writes to a distinct output filename (never collides with source_path).
        Returns (output_path, duration_seconds).
        """
        ffmpeg_bin = resolve_ffmpeg_binary()
        if not ffmpeg_bin:
            raise ProcessingError(
                "Audio processing is temporarily unavailable because FFmpeg is not installed on the server.",
                category="ffmpeg_missing",
            )

        ensure_within_dir(source_path, job.temp_dir)
        if not source_path.exists() or source_path.stat().st_size <= 0:
            raise MediaLimitError("Downloaded audio source is empty.", category="empty_file")

        fmt = target_format.lower().strip(".")
        if fmt not in ("mp3", "m4a"):
            fmt = "mp3"

        stem = sanitize_filename(source_path.stem, default="audio", max_len=40).replace(" ", "_")
        out_path = ensure_within_dir(job.temp_dir / f"{stem}_out.{fmt}", job.temp_dir)
        if out_path == source_path:
            out_path = ensure_within_dir(job.temp_dir / f"{stem}_converted.{fmt}", job.temp_dir)

        source_probe = await self.probe_audio(source_path, job=job)
        source_codec = str(source_probe.get("codec_name") or "")

        cmd = [ffmpeg_bin, "-y", "-i", str(source_path)]
        has_cover = bool(thumb_path and thumb_path.exists() and thumb_path.stat().st_size > 0 and fmt == "mp3")
        if has_cover:
            cmd.extend(["-i", str(thumb_path)])

        cmd.extend(["-vn"] if not has_cover else ["-map", "0:a:0", "-map", "1:v:0"])

        if fmt == "m4a" and source_codec == "aac":
            cmd.extend(["-c:a", "copy", "-movflags", "+faststart"])
        elif fmt == "m4a":
            cmd.extend(["-c:a", "aac", "-b:a", f"{self.config.audio_bitrate}k", "-movflags", "+faststart"])
        else:
            if source_codec == "mp3" and not has_cover:
                cmd.extend(["-c:a", "copy"])
            else:
                cmd.extend(["-c:a", "libmp3lame", "-b:a", f"{self.config.audio_bitrate}k"])
            if has_cover:
                cmd.extend(["-c:v", "mjpeg", "-id3v2_version", "3", "-disposition:v:0", "attached_pic"])

        cmd.extend(
            [
                "-metadata",
                f"title={sanitize_filename(title, default='Audio', max_len=120)}",
                "-metadata",
                f"artist={sanitize_filename(performer, default='VLCBox', max_len=80)}",
                str(out_path),
            ]
        )

        try:
            await run_managed_subprocess(
                cmd,
                job=job,
                timeout_seconds=self.config.ffmpeg_timeout_seconds,
                tool_name="ffmpeg",
                error_message="Media processing failed while preparing your audio file.",
            )
        except ProcessingError:
            if has_cover:
                # Retry cleanly without embedded cover art if cover attachment failed
                fallback_cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-i",
                    str(source_path),
                    "-vn",
                    "-c:a",
                    "libmp3lame" if fmt == "mp3" else "aac",
                    "-b:a",
                    f"{self.config.audio_bitrate}k",
                    str(out_path),
                ]
                await run_managed_subprocess(
                    fallback_cmd,
                    job=job,
                    timeout_seconds=self.config.ffmpeg_timeout_seconds,
                    tool_name="ffmpeg",
                    error_message="Media processing failed while preparing your audio file.",
                )
            else:
                raise

        out_probe = await self.probe_audio(out_path, job=job)
        duration = int(out_probe.get("duration") or source_probe.get("duration") or 0)
        return out_path, duration
