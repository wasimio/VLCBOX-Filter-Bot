"""Central DownloadManager orchestrating validation, concurrency, execution, cancellation, and diagnostics."""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Optional

from VLCBox.downloader.audio import AudioExtractor
from VLCBox.downloader.base import BaseDownloader, terminate_process_tree
from VLCBox.downloader.config import (
    DownloaderConfig,
    resolve_ffmpeg_binary,
    resolve_ffprobe_binary,
    resolve_js_runtime,
)
from VLCBox.downloader.exceptions import (
    AuthorizationError,
    DownloadCancelledError,
    DownloaderError,
    MediaLimitError,
    ValidationError,
)
from VLCBox.downloader.instagram import InstagramDownloader
from VLCBox.downloader.models import (
    DiagnosticFailure,
    DownloadedAsset,
    DownloadJob,
    FormatOption,
    MediaAction,
    MediaInfo,
    Platform,
)
from VLCBox.downloader.processor import MediaProcessor
from VLCBox.downloader.progress import ProgressTracker, format_duration
from VLCBox.downloader.security import is_url_like, sanitize_filename, validate_media_url
from VLCBox.downloader.twitter import XDownloader
from VLCBox.downloader.uploader import TelegramMediaUploader
from VLCBox.downloader.youtube import YouTubeDownloader

logger = logging.getLogger(__name__)


class DownloadManager:
    """Singleton coordinator for YouTube, Instagram, and X downloads."""

    def __init__(self, config: Optional[DownloaderConfig] = None) -> None:
        self.config = config or DownloaderConfig.from_env()
        self.youtube = YouTubeDownloader(self.config)
        self.instagram = InstagramDownloader(self.config)
        self.twitter = XDownloader(self.config)
        self.audio_extractor = AudioExtractor(self.config)
        self.processor = MediaProcessor(self.config)
        self.uploader = TelegramMediaUploader(self.config)

        self._extractors: dict[Platform, BaseDownloader] = {
            Platform.YOUTUBE: self.youtube,
            Platform.INSTAGRAM: self.instagram,
            Platform.TWITTER: self.twitter,
        }
        self._semaphore = asyncio.Semaphore(self.config.max_concurrent_downloads)
        self._jobs: dict[str, DownloadJob] = {}
        self._user_active_jobs: dict[int, set[str]] = {}
        self._user_last_finished: dict[int, float] = {}
        self._recent_failures: deque[DiagnosticFailure] = deque(maxlen=20)
        self.config.temp_root.mkdir(parents=True, exist_ok=True)

    def get_extractor(self, platform: Platform) -> BaseDownloader:
        return self._extractors[platform]

    def cleanup_stale_temp_dirs(self) -> int:
        """Sweep orphaned temporary job directories left behind by prior dyno restarts."""
        if not self.config.temp_root.exists():
            return 0
        removed = 0
        for child in self.config.temp_root.iterdir():
            if child.name == ".cookies":
                continue
            if child.is_dir() and child.name not in self._jobs:
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
        return removed

    def create_job(
        self,
        *,
        user_id: int,
        chat_id: int,
        platform: Optional[Platform],
        operation: str,
        query_or_url: str,
    ) -> DownloadJob:
        self._purge_expired_sessions()
        job_id = uuid.uuid4().hex[:12]
        temp_dir = self.config.temp_root / job_id
        temp_dir.mkdir(parents=True, exist_ok=True)
        now = time.monotonic()
        job = DownloadJob(
            job_id=job_id,
            user_id=int(user_id),
            chat_id=int(chat_id),
            platform=platform,
            operation=operation,
            query_or_url=query_or_url,
            temp_dir=temp_dir,
            created_at=now,
            last_touched_at=now,
        )
        self._jobs[job_id] = job
        return job

    def get_job(self, job_id: str) -> Optional[DownloadJob]:
        self._purge_expired_sessions()
        job = self._jobs.get(job_id)
        if job:
            job.last_touched_at = time.monotonic()
        return job

    def _purge_expired_sessions(self) -> None:
        now = time.monotonic()
        expired = [
            jid
            for jid, j in self._jobs.items()
            if not j.is_running and (now - j.last_touched_at) > self.config.session_ttl_seconds
        ]
        for jid in expired:
            job = self._jobs.pop(jid, None)
            if job:
                self.cleanup_job_files(job)

    def cleanup_job_files(self, job: DownloadJob) -> None:
        """Delete the isolated temporary workspace for a job."""
        try:
            if job.temp_dir.exists():
                shutil.rmtree(job.temp_dir, ignore_errors=True)
        except Exception as exc:
            logger.debug("Temp cleanup error for job %s: %s", job.job_id, type(exc).__name__)

    def _check_user_limits(self, user_id: int, *, is_premium: bool, is_admin: bool) -> None:
        active = self._user_active_jobs.get(user_id)
        if active and len(active) >= self.config.per_user_active_limit:
            raise AuthorizationError(
                "You already have an active download in progress. Please wait for it to finish or cancel it first.",
                category="concurrency_limit",
            )
        if not is_premium and not is_admin and self.config.free_user_cooldown_seconds > 0:
            last_ts = self._user_last_finished.get(user_id)
            if last_ts is not None:
                elapsed = time.monotonic() - last_ts
                remaining = int(self.config.free_user_cooldown_seconds - elapsed)
                if remaining > 0:
                    raise AuthorizationError(
                        f"Please wait {remaining}s before starting another download.",
                        category="cooldown",
                    )

    async def prepare_song_search(
        self,
        query: str,
        *,
        user_id: int,
        chat_id: int,
        operation: str = "song_search",
    ) -> DownloadJob:
        """Search YouTube via yt-dlp ytsearch and return a job holding up to 5 choices."""
        cleaned = " ".join((query or "").split())
        if not cleaned or len(cleaned) < 2:
            raise ValidationError("Please provide a song name or YouTube URL.", category="invalid_query")
        if is_url_like(cleaned):
            raise ValidationError("Expected search terms rather than a URL.", category="url_in_search")

        job = self.create_job(
            user_id=user_id,
            chat_id=chat_id,
            platform=Platform.YOUTUBE,
            operation=operation,
            query_or_url=cleaned,
        )
        try:
            results = await self.youtube.search(cleaned, job, max_results=5)
            if not results:
                raise DownloaderError("No matching songs were found on YouTube.", category="no_results")
            job.search_results = results
            return job
        except Exception as exc:
            self._record_failure(job, exc)
            self._jobs.pop(job.job_id, None)
            self.cleanup_job_files(job)
            raise

    async def inspect_url(
        self,
        raw_url: str,
        *,
        user_id: int,
        chat_id: int,
        expected_platform: Optional[Platform] = None,
        operation: str = "inspect",
    ) -> DownloadJob:
        """Validate URL, resolve platform, extract metadata, and enforce pre-download limits."""
        url, platform = await validate_media_url(raw_url, expected_platform=expected_platform)
        job = self.create_job(
            user_id=user_id,
            chat_id=chat_id,
            platform=platform,
            operation=operation,
            query_or_url=url,
        )
        try:
            extractor = self.get_extractor(platform)
            info = await extractor.extract_info(url, job)
            self._enforce_metadata_limits(info)
            job.media_info = info
            return job
        except Exception as exc:
            self._record_failure(job, exc)
            self._jobs.pop(job.job_id, None)
            self.cleanup_job_files(job)
            raise

    def _enforce_metadata_limits(self, info: MediaInfo) -> None:
        if (
            self.config.max_duration_seconds > 0
            and info.duration is not None
            and info.duration > self.config.max_duration_seconds
        ):
            raise MediaLimitError(
                f"Media duration ({format_duration(info.duration)}) exceeds the {format_duration(self.config.max_duration_seconds)} limit.",
                category="duration_too_long",
            )

    def resolve_format_option(self, info: MediaInfo, format_key: Optional[str]) -> Optional[FormatOption]:
        """Validate a user-selected format key against stored metadata (never trust raw input)."""
        if not format_key or not info.formats:
            return info.formats[0] if info.formats else None
        for opt in info.formats:
            if opt.key == format_key:
                return opt
        return None

    async def execute_job(
        self,
        client: Any,
        job: DownloadJob,
        status_message: Any,
        *,
        action: MediaAction,
        format_key: Optional[str] = None,
        is_premium: bool = False,
        is_admin: bool = False,
        reply_to_message_id: Optional[int] = None,
        cancel_markup_factory: Any = None,
    ) -> list[Any]:
        """Execute download, processing, and Telegram upload under concurrency and cleanup guards."""
        self._check_user_limits(job.user_id, is_premium=is_premium, is_admin=is_admin)

        if job.is_running:
            raise AuthorizationError("This download is already running.", category="already_running")

        job.is_running = True
        job.status = "queued"
        job.status_message_id = getattr(status_message, "id", None)
        job.task = asyncio.current_task()
        self._user_active_jobs.setdefault(job.user_id, set()).add(job.job_id)

        tracker = ProgressTracker(
            client,
            status_message,
            job,
            interval_seconds=self.config.progress_interval_seconds,
            cancel_markup_factory=cancel_markup_factory,
        )

        sent_messages: list[Any] = []
        try:
            job.temp_dir.mkdir(parents=True, exist_ok=True)
            await tracker.set_stage("<b>Preparing your download...</b>", force=True, with_cancel=True)

            async with self._semaphore:
                if job.cancel_event.is_set():
                    raise DownloadCancelledError()

                if job.media_info is None:
                    if not job.platform:
                        raise ValidationError("Unsupported media platform.", category="unsupported_platform")
                    extractor = self.get_extractor(job.platform)
                    job.media_info = await extractor.extract_info(job.query_or_url, job)
                    self._enforce_metadata_limits(job.media_info)

                info = job.media_info
                assert job.platform is not None
                extractor = self.get_extractor(job.platform)

                chosen_opt: Optional[FormatOption] = None
                fallback_notice = ""
                if action == MediaAction.VIDEO:
                    if not info.supports_video:
                        raise MediaLimitError("This media does not have a downloadable video stream.", category="unsupported_media")
                    chosen_opt = self.resolve_format_option(info, format_key)
                    if format_key and chosen_opt is None and info.formats:
                        chosen_opt = info.formats[0]
                        fallback_notice = f"Requested quality ({format_key}) is unavailable; using {chosen_opt.label}.\n\n"
                    elif chosen_opt and chosen_opt.filesize_approx and chosen_opt.filesize_approx > self.config.max_file_size_bytes:
                        raise MediaLimitError(
                            f"Selected quality exceeds the {self.config.max_file_size_mb} MB server limit. Please choose a lower quality.",
                            category="file_too_large",
                        )

                job.status = "downloading"
                tracker.reset_stage_timer()
                if fallback_notice:
                    await tracker.set_stage(f"<b>{fallback_notice}Downloading media...</b>", force=True, with_cancel=True)

                async def _dl_progress(downloaded: int, total: int, speed: Optional[float]) -> None:
                    await tracker.update_transfer("Downloading...", downloaded, total, speed_bps=speed)

                audio_only = action in (MediaAction.AUDIO, MediaAction.M4A)
                downloaded_files = await extractor.download(
                    info,
                    job,
                    audio_only=audio_only,
                    format_id=chosen_opt.key if chosen_opt else None,
                    progress_cb=_dl_progress,
                )
                if not downloaded_files:
                    raise MediaLimitError("No media file was produced by the downloader.", category="empty_file")

                job.status = "processing"
                await tracker.set_stage("<b>Processing media...</b>", force=True, with_cancel=True)

                assets: list[DownloadedAsset] = []
                for idx, src_path in enumerate(downloaded_files[: self.config.max_playlist_items]):
                    if job.cancel_event.is_set():
                        raise DownloadCancelledError()
                    thumb_path = await self.processor.prepare_thumbnail(
                        info.thumbnail_url,
                        job,
                        video_fallback_path=None if audio_only else src_path,
                    )
                    if audio_only:
                        target_fmt = "m4a" if action == MediaAction.M4A else "mp3"
                        out_path, dur = await self.audio_extractor.extract(
                            src_path,
                            job,
                            target_format=target_fmt,
                            title=info.title,
                            performer=info.uploader,
                            thumb_path=thumb_path,
                        )
                        size = out_path.stat().st_size
                        if size > self.config.max_file_size_bytes:
                            raise MediaLimitError(
                                f"Audio file exceeds the {self.config.max_file_size_mb} MB limit.",
                                category="file_too_large",
                            )
                        assets.append(
                            DownloadedAsset(
                                file_path=out_path,
                                media_kind="audio",
                                title=info.title,
                                performer=info.uploader,
                                duration=dur or (info.duration or 0),
                                file_size=size,
                                thumb_path=thumb_path,
                                platform=info.platform,
                                quality_label=f"{self.config.audio_bitrate}kbps {target_fmt.upper()}" if target_fmt == "mp3" else "M4A",
                                source_url=info.url,
                                file_name=f"{sanitize_filename(info.title)}.{target_fmt}",
                            )
                        )
                    else:
                        ready_path, meta = await self.processor.prepare_video(
                            src_path,
                            job,
                            fallback_duration=info.duration,
                        )
                        if thumb_path is None:
                            thumb_path = await self.processor.prepare_thumbnail(
                                None,
                                job,
                                video_fallback_path=ready_path,
                            )
                        size = ready_path.stat().st_size
                        suffix_num = f" ({idx + 1}/{len(downloaded_files)})" if len(downloaded_files) > 1 else ""
                        q_label = chosen_opt.label if chosen_opt else (f"{meta.get('height')}p" if meta.get("height") else "Best")
                        assets.append(
                            DownloadedAsset(
                                file_path=ready_path,
                                media_kind="video",
                                title=f"{info.title}{suffix_num}",
                                performer=info.uploader,
                                duration=int(meta.get("duration") or info.duration or 0),
                                width=int(meta.get("width") or 0),
                                height=int(meta.get("height") or 0),
                                file_size=size,
                                thumb_path=thumb_path,
                                platform=info.platform,
                                quality_label=q_label,
                                source_url=info.url,
                                file_name=f"{sanitize_filename(info.title)}.mp4",
                            )
                        )

                job.status = "uploading"
                for asset in assets:
                    sent = await self.uploader.upload(
                        client,
                        job.chat_id,
                        asset,
                        job,
                        tracker=tracker,
                        reply_to_message_id=reply_to_message_id,
                    )
                    sent_messages.append(sent)

            job.status = "completed"
            await tracker.set_stage("<b>✅ Download completed successfully.</b>", force=True, with_cancel=False)
            self._log_job_event(job, "completed", assets)
            return sent_messages

        except DownloadCancelledError:
            job.status = "cancelled"
            await tracker.set_stage("<b>✖️ Download cancelled.</b>", force=True, with_cancel=False)
            raise
        except DownloaderError as exc:
            job.status = "failed"
            self._record_failure(job, exc)
            await tracker.set_stage(f"<b>⚠️ {exc.user_message}</b>", force=True, with_cancel=False)
            raise
        except Exception as exc:
            job.status = "failed"
            logger.exception("Unexpected downloader failure on job %s", job.job_id)
            self._record_failure(job, exc)
            await tracker.set_stage(
                "<b>⚠️ An unexpected error occurred while processing your download.</b>",
                force=True,
                with_cancel=False,
            )
            raise DownloaderError("An unexpected error occurred while processing your download.") from exc
        finally:
            job.is_running = False
            job.task = None
            active_set = self._user_active_jobs.get(job.user_id)
            if active_set is not None:
                active_set.discard(job.job_id)
                if not active_set:
                    self._user_active_jobs.pop(job.user_id, None)
            self._user_last_finished[job.user_id] = time.monotonic()
            for proc in list(job.active_processes):
                await terminate_process_tree(proc)
            self.cleanup_job_files(job)
            self._jobs.pop(job.job_id, None)

    async def cancel_job(self, job_id: str, requester_id: int, *, is_admin: bool = False) -> bool:
        """
        Validate ownership and cancel an active or pending download job,
        terminating subprocesses, cancelling tasks, and cleaning temp storage.
        """
        job = self._jobs.get(job_id)
        if not job:
            return False
        if job.user_id != int(requester_id) and not is_admin:
            raise AuthorizationError("This download does not belong to you.", category="not_owner")

        job.cancel_event.set()
        job.upload_cancel_requested = True
        for proc in list(job.active_processes):
            await terminate_process_tree(proc)

        if job.task and not job.task.done() and job.task is not asyncio.current_task():
            job.task.cancel()

        if not job.is_running:
            self.cleanup_job_files(job)
            self._jobs.pop(job_id, None)
        return True

    def _record_failure(self, job: DownloadJob, exc: BaseException) -> None:
        category = getattr(exc, "category", type(exc).__name__)
        summary = getattr(exc, "user_message", type(exc).__name__)
        self._recent_failures.appendleft(
            DiagnosticFailure(
                timestamp=time.time(),
                job_id=job.job_id,
                user_id=job.user_id,
                platform=job.platform.value if job.platform else "unknown",
                operation=job.operation,
                category=str(category),
                summary=str(summary)[:160],
            )
        )
        logger.info(
            "downloader_job_failed job_id=%s user_id=%s platform=%s op=%s category=%s",
            job.job_id,
            job.user_id,
            job.platform.value if job.platform else "unknown",
            job.operation,
            category,
        )

    @staticmethod
    def _log_job_event(job: DownloadJob, status: str, assets: list[DownloadedAsset]) -> None:
        total_size = sum(a.file_size for a in assets)
        dur = assets[0].duration if assets else 0
        fmt = assets[0].quality_label if assets else ""
        logger.info(
            "downloader_job_done job_id=%s user_id=%s platform=%s op=%s status=%s duration=%s format=%s size=%s",
            job.job_id,
            job.user_id,
            job.platform.value if job.platform else "unknown",
            job.operation,
            status,
            dur,
            fmt,
            total_size,
        )

    def get_diagnostics(self) -> dict[str, Any]:
        """Return sanitized runtime diagnostics for admin inspection."""
        ytdlp_version = "unavailable"
        try:
            import yt_dlp.version  # type: ignore

            ytdlp_version = str(getattr(yt_dlp.version, "__version__", "unknown"))
        except Exception:
            pass

        disk_bytes = 0
        if self.config.temp_root.exists():
            for p in self.config.temp_root.rglob("*"):
                if p.is_file() and ".cookies" not in p.parts:
                    try:
                        disk_bytes += p.stat().st_size
                    except OSError:
                        pass

        ffmpeg_bin = resolve_ffmpeg_binary()
        ffprobe_bin = resolve_ffprobe_binary()
        js_rt = resolve_js_runtime()
        active_downloads = sum(len(v) for v in self._user_active_jobs.values())
        pending_sessions = sum(1 for j in self._jobs.values() if not j.is_running)

        return {
            "ffmpeg_available": bool(ffmpeg_bin),
            "ffprobe_available": bool(ffprobe_bin),
            "yt_dlp_version": ytdlp_version,
            "js_runtime": js_rt[0] if js_rt else "none",
            "active_downloads": active_downloads,
            "max_concurrent": self.config.max_concurrent_downloads,
            "pending_sessions": pending_sessions,
            "temp_disk_bytes": disk_bytes,
            "recent_failures": list(self._recent_failures),
        }


_DEFAULT_MANAGER: Optional[DownloadManager] = None


def get_download_manager() -> DownloadManager:
    """Return the process-wide DownloadManager singleton."""
    global _DEFAULT_MANAGER
    if _DEFAULT_MANAGER is None:
        _DEFAULT_MANAGER = DownloadManager()
    return _DEFAULT_MANAGER
