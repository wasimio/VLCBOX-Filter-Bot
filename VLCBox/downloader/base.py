"""Abstract base downloader and managed async yt-dlp subprocess runner."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from VLCBox.downloader.config import (
    DownloaderConfig,
    resolve_ffmpeg_binary,
    resolve_js_runtime,
)
from VLCBox.downloader.exceptions import (
    DownloadCancelledError,
    DownloadTimeoutError,
    ExtractionError,
)
from VLCBox.downloader.models import DownloadJob, MediaInfo, Platform
from VLCBox.downloader.security import ensure_within_dir

logger = logging.getLogger(__name__)

ProgressHook = Optional[Callable[[int, int, Optional[float]], Awaitable[None]]]
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def parse_ytdlp_progress_line(line: str) -> Optional[tuple[int, int, Optional[float]]]:
    """Parse a structured VLC_PROG line emitted by yt-dlp --progress-template."""
    if not line.startswith("VLC_PROG|"):
        return None
    parts = line.split("|")
    if len(parts) < 6:
        return None
    downloaded = _parse_int_field(parts[2]) or 0
    total = _parse_int_field(parts[3]) or _parse_int_field(parts[4]) or 0
    speed = _parse_float_field(parts[5])
    return downloaded, total, speed


def _parse_int_field(raw: str) -> Optional[int]:
    val = (raw or "").strip()
    if not val or val in ("NA", "None"):
        return None
    try:
        return int(float(val))
    except ValueError:
        return None


def _parse_float_field(raw: str) -> Optional[float]:
    val = (raw or "").strip()
    if not val or val in ("NA", "None"):
        return None
    try:
        return float(val)
    except ValueError:
        return None


async def terminate_process_tree(proc: asyncio.subprocess.Process) -> None:
    """Gracefully terminate a subprocess, escalating to kill if needed."""
    if proc.returncode is not None:
        return
    try:
        proc.terminate()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=3.0)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            pass


class BaseDownloader(ABC):
    """Common interface and subprocess execution helpers for platform extractors."""

    platform: Platform

    def __init__(self, config: DownloaderConfig) -> None:
        self.config = config

    @abstractmethod
    def matches_url(self, url: str) -> bool:
        """Return True if this extractor owns the validated URL."""

    @abstractmethod
    async def extract_info(self, url: str, job: DownloadJob) -> MediaInfo:
        """Extract normalized media metadata without downloading media bytes."""

    @abstractmethod
    async def download(
        self,
        info: MediaInfo,
        job: DownloadJob,
        *,
        audio_only: bool = False,
        format_id: Optional[str] = None,
        progress_cb: ProgressHook = None,
    ) -> list[Path]:
        """Download selected media into job.temp_dir and return resulting file paths."""

    def _base_ytdlp_args(self, *, cookies_file: Optional[str] = None) -> list[str]:
        args = [
            sys.executable,
            "-m",
            "yt_dlp",
            "--no-config",
            "--no-colors",
            "--no-warnings",
            "--socket-timeout",
            "20",
            "--retries",
            "2",
            "--fragment-retries",
            "2",
        ]
        ffmpeg_bin = resolve_ffmpeg_binary()
        if ffmpeg_bin:
            args.extend(["--ffmpeg-location", ffmpeg_bin])

        js_rt = resolve_js_runtime()
        if js_rt:
            rt_name, rt_path = js_rt
            args.extend(["--js-runtimes", f"{rt_name}:{rt_path}"])

        if cookies_file:
            args.extend(["--cookies", cookies_file])
        return args

    async def _run_ytdlp_json(
        self,
        args: list[str],
        job: DownloadJob,
        *,
        timeout_seconds: int,
    ) -> dict[str, Any]:
        """Execute yt-dlp metadata extraction in a cancellable subprocess and parse JSON."""
        stdout_text, stderr_text, rc = await self._exec_subprocess(
            args,
            job,
            timeout_seconds=timeout_seconds,
            on_stdout_line=None,
        )
        if rc != 0:
            raise self._classify_ytdlp_error(stderr_text or stdout_text)

        payload_line = ""
        for line in reversed(stdout_text.splitlines()):
            stripped = line.strip()
            if stripped.startswith("{") and stripped.endswith("}"):
                payload_line = stripped
                break
        if not payload_line:
            raise ExtractionError(
                f"Could not read media metadata from {self.platform.display_name}.",
                category="empty_metadata",
            )
        try:
            return json.loads(payload_line)
        except json.JSONDecodeError as exc:
            raise ExtractionError(
                f"Received malformed metadata from {self.platform.display_name}.",
                category="invalid_metadata",
            ) from exc

    async def _run_ytdlp_download(
        self,
        args: list[str],
        job: DownloadJob,
        *,
        timeout_seconds: int,
        progress_cb: ProgressHook = None,
    ) -> list[Path]:
        """Execute yt-dlp download in a cancellable subprocess with live progress lines."""
        before_files = set(job.temp_dir.iterdir()) if job.temp_dir.exists() else set()

        async def _on_line(line: str) -> None:
            parsed = parse_ytdlp_progress_line(line)
            if parsed and progress_cb:
                downloaded, total, speed = parsed
                await progress_cb(downloaded, total, speed)

        full_args = [
            *args,
            "--newline",
            "--progress-delta",
            "1.5",
            "--progress-template",
            "download:VLC_PROG|%(progress._percent_str)s|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s",
        ]
        stdout_text, stderr_text, rc = await self._exec_subprocess(
            full_args,
            job,
            timeout_seconds=timeout_seconds,
            on_stdout_line=_on_line,
        )
        if rc != 0:
            raise self._classify_ytdlp_error(stderr_text or stdout_text)

        if not job.temp_dir.exists():
            return []
        created = [
            ensure_within_dir(p, job.temp_dir)
            for p in sorted(job.temp_dir.iterdir())
            if p.is_file()
            and p not in before_files
            and not p.name.endswith((".part", ".ytdl", ".tmp"))
        ]
        return created

    async def _exec_subprocess(
        self,
        args: list[str],
        job: DownloadJob,
        *,
        timeout_seconds: int,
        on_stdout_line: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> tuple[str, str, int]:
        """Spawn a process with shell=False, cancel tracking, and timeout enforcement."""
        if job.cancel_event.is_set():
            raise DownloadCancelledError()

        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=8 * 1024 * 1024,
        )
        job.active_processes.add(proc)
        stdout_chunks: list[str] = []
        stderr_chunks: list[str] = []

        async def _read_stdout() -> None:
            assert proc.stdout is not None
            if on_stdout_line is None:
                raw_all = await proc.stdout.read()
                if raw_all:
                    stdout_chunks.append(_ANSI_RE.sub("", raw_all.decode("utf-8", errors="replace")))
                return
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                text = _ANSI_RE.sub("", raw.decode("utf-8", errors="replace")).rstrip("\r\n")
                stdout_chunks.append(text)
                await on_stdout_line(text)

        async def _read_stderr() -> None:
            assert proc.stderr is not None
            raw = await proc.stderr.read()
            if raw:
                stderr_chunks.append(_ANSI_RE.sub("", raw.decode("utf-8", errors="replace")))

        async def _watch_cancel() -> None:
            await job.cancel_event.wait()
            await terminate_process_tree(proc)

        cancel_watcher = asyncio.create_task(_watch_cancel())
        try:
            await asyncio.wait_for(
                asyncio.gather(_read_stdout(), _read_stderr(), proc.wait()),
                timeout=timeout_seconds,
            )
            if job.cancel_event.is_set():
                raise DownloadCancelledError()
            return "\n".join(stdout_chunks), "\n".join(stderr_chunks), int(proc.returncode or 0)
        except asyncio.TimeoutError as exc:
            await terminate_process_tree(proc)
            raise DownloadTimeoutError(
                f"{self.platform.display_name} operation timed out after {timeout_seconds}s."
            ) from exc
        except asyncio.CancelledError:
            await terminate_process_tree(proc)
            raise DownloadCancelledError()
        finally:
            cancel_watcher.cancel()
            try:
                await cancel_watcher
            except BaseException:
                pass
            job.active_processes.discard(proc)

    def _classify_ytdlp_error(self, raw_error: str) -> ExtractionError:
        """Map raw yt-dlp error strings to sanitized, user-friendly ExtractionError objects."""
        msg = (raw_error or "").lower()
        platform_name = self.platform.display_name

        if any(tok in msg for tok in ("login", "cookies", "authentication", "sign in to confirm you", "not a bot")):
            if self.platform == Platform.YOUTUBE:
                return ExtractionError(
                    "YouTube temporarily blocked automated extraction for this video. Please try again later.",
                    category="youtube_bot_check",
                )
            return ExtractionError(
                f"This {platform_name} content is private or requires login and cannot be downloaded.",
                category="private_or_login",
            )
        if any(tok in msg for tok in ("private video", "this video is private", "protected", "members-only")):
            return ExtractionError(
                f"This {platform_name} content is private or restricted and cannot be downloaded.",
                category="private_or_login",
            )
        if any(tok in msg for tok in ("age-restricted", "confirm your age", "sensitive")):
            return ExtractionError(
                f"This {platform_name} media is age-restricted or requires authentication.",
                category="age_restricted",
            )
        if "geo" in msg or "not available in your country" in msg:
            return ExtractionError(
                f"This {platform_name} media is region-blocked and unavailable from the server.",
                category="geo_blocked",
            )
        if "requested format is not available" in msg or "no video formats" in msg:
            return ExtractionError(
                f"No compatible downloadable format was found for this {platform_name} media.",
                category="format_unavailable",
            )
        if "http error 429" in msg or "rate-limit" in msg or "too many requests" in msg:
            return ExtractionError(
                f"{platform_name} is temporarily rate-limiting requests. Please try again shortly.",
                category="rate_limited",
            )
        if "http error 403" in msg or "403: forbidden" in msg:
            return ExtractionError(
                f"{platform_name} denied access (HTTP 403) to this media stream.",
                category="http_403",
            )
        if any(tok in msg for tok in ("video unavailable", "not found", "404", "deleted", "has been removed", "no video could be found")):
            return ExtractionError(
                f"This {platform_name} media is unavailable, deleted, or contains no downloadable video.",
                category="unavailable",
            )
        if "unsupported url" in msg:
            return ExtractionError(
                f"Unsupported {platform_name} URL format.",
                category="unsupported_media",
            )
        return ExtractionError(
            f"Unable to extract media from {platform_name}. Please verify the link and try again.",
            category="extractor_failed",
        )


async def run_managed_subprocess(
    cmd: list[str],
    *,
    job: Optional[DownloadJob],
    timeout_seconds: int,
    tool_name: str,
    error_message: str,
) -> bytes:
    """Run a non-yt-dlp CLI binary (ffmpeg/ffprobe) with shell=False, cancellation, and timeout."""
    from VLCBox.downloader.exceptions import ProcessingError

    if job and job.cancel_event.is_set():
        raise DownloadCancelledError()

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    if job:
        job.active_processes.add(proc)

    async def _watch_cancel() -> None:
        if job:
            await job.cancel_event.wait()
            await terminate_process_tree(proc)

    cancel_task = asyncio.create_task(_watch_cancel()) if job else None
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
        if job and job.cancel_event.is_set():
            raise DownloadCancelledError()
        if proc.returncode != 0:
            logger.warning(
                "%s failed (rc=%s): %s",
                tool_name,
                proc.returncode,
                stderr_b.decode("utf-8", errors="replace")[-400:],
            )
            raise ProcessingError(error_message, category=f"{tool_name}_failed")
        return stdout_b
    except asyncio.TimeoutError as exc:
        await terminate_process_tree(proc)
        raise DownloadTimeoutError(f"{tool_name} processing timed out.") from exc
    except asyncio.CancelledError:
        await terminate_process_tree(proc)
        raise DownloadCancelledError()
    finally:
        if cancel_task:
            cancel_task.cancel()
            try:
                await cancel_task
            except BaseException:
                pass
        if job:
            job.active_processes.discard(proc)
