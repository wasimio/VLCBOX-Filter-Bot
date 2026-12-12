"""Instagram Reels, public video posts, and accessible Stories extractor via yt-dlp."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from VLCBox.downloader.base import BaseDownloader, ProgressHook
from VLCBox.downloader.exceptions import ExtractionError, ValidationError
from VLCBox.downloader.models import DownloadJob, FormatOption, MediaInfo, Platform
from VLCBox.downloader.security import detect_platform_from_host, ensure_within_dir

_SUPPORTED_PATH_PREFIXES = ("/reel/", "/reels/", "/p/", "/tv/", "/stories/")


class InstagramDownloader(BaseDownloader):
    """Downloads public Instagram Reels, video posts, accessible Stories, and bounded video carousels."""

    platform = Platform.INSTAGRAM

    def matches_url(self, url: str) -> bool:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        return detect_platform_from_host(host) == Platform.INSTAGRAM

    def _ig_args(self) -> list[str]:
        args = self._base_ytdlp_args(cookies_file=self.config.instagram_cookies_file)
        args.extend(["--sleep-requests", "1"])
        return args

    def _validate_instagram_path(self, url: str) -> None:
        path = (urlparse(url).path or "").lower()
        if not any(path.startswith(prefix) for prefix in _SUPPORTED_PATH_PREFIXES):
            raise ValidationError(
                "Please provide a valid Instagram Reel, video post (/p/), or public Story URL.",
                category="invalid_url",
            )

    async def extract_info(self, url: str, job: DownloadJob) -> MediaInfo:
        """Extract Instagram video metadata; reject photo-only or login-locked items clearly."""
        self._validate_instagram_path(url)
        args = [
            *self._ig_args(),
            "--playlist-end",
            str(self.config.max_playlist_items),
            "--dump-single-json",
            url,
        ]
        data = await self._run_ytdlp_json(
            args,
            job,
            timeout_seconds=self.config.metadata_timeout_seconds,
        )

        entries = data.get("entries")
        if isinstance(entries, list):
            video_entries = [e for e in entries if isinstance(e, dict) and _entry_has_video(e)]
            if not video_entries:
                raise ExtractionError(
                    "This Instagram post contains only photos or unsupported media; only videos and Reels are supported.",
                    category="unsupported_media",
                )
            bounded = video_entries[: self.config.max_playlist_items]
            first = bounded[0]
            return MediaInfo(
                platform=Platform.INSTAGRAM,
                url=url,
                media_id=str(data.get("id") or first.get("id") or "ig_carousel"),
                title=str(data.get("title") or first.get("title") or "Instagram Video").strip(),
                uploader=str(data.get("uploader") or first.get("uploader") or "Instagram").strip(),
                duration=_safe_int(first.get("duration")),
                thumbnail_url=_pick_thumb(first) or _pick_thumb(data),
                formats=[FormatOption(key="best", format_selector="best[ext=mp4]/best", label="Best Available", ext="mp4")],
                is_playlist=len(bounded) > 1,
                item_count=len(bounded),
                filesize_approx=_estimate_size(first),
                media_type="video",
                supports_video=True,
                supports_audio=True,
                entries=bounded,
            )

        if not _entry_has_video(data):
            raise ExtractionError(
                "This Instagram post contains only photos or unsupported media; only videos and Reels are supported.",
                category="unsupported_media",
            )

        return MediaInfo(
            platform=Platform.INSTAGRAM,
            url=str(data.get("webpage_url") or url),
            media_id=str(data.get("id") or "ig_media"),
            title=str(data.get("title") or "Instagram Video").strip(),
            uploader=str(data.get("uploader") or data.get("channel") or "Instagram").strip(),
            duration=_safe_int(data.get("duration")),
            thumbnail_url=_pick_thumb(data),
            formats=[FormatOption(key="best", format_selector="best[ext=mp4]/best", label="Best Available", ext="mp4")],
            is_playlist=False,
            item_count=1,
            filesize_approx=_estimate_size(data),
            media_type="video",
            supports_video=True,
            supports_audio=True,
        )

    async def download(
        self,
        info: MediaInfo,
        job: DownloadJob,
        *,
        audio_only: bool = False,
        format_id: Optional[str] = None,
        progress_cb: ProgressHook = None,
    ) -> list[Path]:
        """Download Instagram video(s) bounded by max_playlist_items."""
        out_template = str(ensure_within_dir(job.temp_dir / "%(id)s_%(autonumber)s.%(ext)s", job.temp_dir))
        args = [
            *self._ig_args(),
            "--playlist-end",
            str(self.config.max_playlist_items),
            "-o",
            out_template,
        ]
        if audio_only:
            args.extend(["-f", "bestaudio/best"])
        else:
            args.extend(["-f", "best[ext=mp4]/bestvideo+bestaudio/best", "--merge-output-format", "mp4"])

        args.append(info.url)
        return await self._run_ytdlp_download(
            args,
            job,
            timeout_seconds=self.config.download_timeout_seconds,
            progress_cb=progress_cb,
        )


def _entry_has_video(entry: dict[str, Any]) -> bool:
    ext = str(entry.get("ext") or "").lower()
    vcodec = str(entry.get("vcodec") or "").lower()
    if ext in ("jpg", "jpeg", "png", "webp"):
        return False
    if vcodec and vcodec != "none":
        return True
    formats = entry.get("formats") or []
    for fmt in formats:
        if isinstance(fmt, dict):
            f_vcodec = str(fmt.get("vcodec") or "none").lower()
            f_ext = str(fmt.get("ext") or "").lower()
            if f_vcodec != "none" or f_ext in ("mp4", "webm", "mov"):
                return True
    return ext in ("mp4", "webm", "mov")


def _safe_int(val: Any) -> Optional[int]:
    if isinstance(val, (int, float)) and val >= 0:
        return int(val)
    return None


def _pick_thumb(data: dict[str, Any]) -> Optional[str]:
    thumb = data.get("thumbnail")
    if thumb:
        return str(thumb)
    thumbs = data.get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        last = thumbs[-1]
        if isinstance(last, dict) and last.get("url"):
            return str(last["url"])
    return None


def _estimate_size(data: dict[str, Any]) -> Optional[int]:
    val = data.get("filesize") or data.get("filesize_approx")
    if isinstance(val, (int, float)) and val > 0:
        return int(val)
    return None
