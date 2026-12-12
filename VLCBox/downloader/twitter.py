"""X (Twitter) public video post extractor with resolution discovery via yt-dlp."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from VLCBox.downloader.base import BaseDownloader, ProgressHook
from VLCBox.downloader.exceptions import ExtractionError, ValidationError
from VLCBox.downloader.models import DownloadJob, FormatOption, MediaInfo, Platform
from VLCBox.downloader.security import detect_platform_from_host, ensure_within_dir

_X_RESOLUTION_BUCKETS = (1080, 720, 480, 360)


class XDownloader(BaseDownloader):
    """Handles x.com and twitter.com public status video extraction and quality selection."""

    platform = Platform.TWITTER

    def matches_url(self, url: str) -> bool:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        return detect_platform_from_host(host) == Platform.TWITTER

    def _x_args(self) -> list[str]:
        return self._base_ytdlp_args(cookies_file=self.config.x_cookies_file)

    @staticmethod
    def _validate_status_url(url: str) -> None:
        path = (urlparse(url).path or "").lower()
        if "/status/" not in path:
            raise ValidationError(
                "Please provide a valid X (Twitter) post URL containing /status/.",
                category="invalid_url",
            )

    async def extract_info(self, url: str, job: DownloadJob) -> MediaInfo:
        """Extract tweet video metadata and build quality options strictly from available streams."""
        self._validate_status_url(url)
        args = [
            *self._x_args(),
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

        raw_entries = data.get("entries")
        if isinstance(raw_entries, list):
            entries = [e for e in raw_entries if isinstance(e, dict)]
            if not entries:
                raise ExtractionError("No downloadable videos found in this X post.", category="unavailable")
            entries = entries[: self.config.max_playlist_items]
            first = entries[0]
            formats_pool = first.get("formats") or []
            options = self._build_quality_options(formats_pool)
            return MediaInfo(
                platform=Platform.TWITTER,
                url=url,
                media_id=str(data.get("id") or first.get("id") or "x_post"),
                title=str(data.get("title") or first.get("title") or "X Video").strip(),
                uploader=str(data.get("uploader") or first.get("uploader") or "X").strip(),
                duration=_safe_int(first.get("duration")),
                thumbnail_url=_pick_thumb(first) or _pick_thumb(data),
                formats=options,
                is_playlist=len(entries) > 1,
                item_count=len(entries),
                filesize_approx=options[0].filesize_approx if options else None,
                media_type="video",
                supports_video=True,
                supports_audio=True,
                entries=entries,
            )

        raw_formats = [f for f in (data.get("formats") or []) if isinstance(f, dict)]
        options = self._build_quality_options(raw_formats)
        if not options and not data.get("url"):
            raise ExtractionError("This X post does not contain a downloadable video.", category="unsupported_media")

        return MediaInfo(
            platform=Platform.TWITTER,
            url=str(data.get("webpage_url") or url),
            media_id=str(data.get("id") or "x_post"),
            title=str(data.get("title") or "X Video").strip(),
            uploader=str(data.get("uploader") or data.get("uploader_id") or "X").strip(),
            duration=_safe_int(data.get("duration")),
            thumbnail_url=_pick_thumb(data),
            formats=options,
            is_playlist=False,
            item_count=1,
            filesize_approx=options[0].filesize_approx if options else None,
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
        """Download X video(s) in the selected resolution or fallback to best available."""
        out_template = str(ensure_within_dir(job.temp_dir / "%(id)s_%(autonumber)s.%(ext)s", job.temp_dir))
        args = [
            *self._x_args(),
            "--playlist-end",
            str(self.config.max_playlist_items),
            "-o",
            out_template,
        ]
        if audio_only:
            args.extend(["-f", "bestaudio/best"])
        else:
            selector = self._resolve_selector(info, format_id)
            args.extend(["-f", selector, "--merge-output-format", "mp4"])

        args.append(info.url)
        return await self._run_ytdlp_download(
            args,
            job,
            timeout_seconds=self.config.download_timeout_seconds,
            progress_cb=progress_cb,
        )

    @staticmethod
    def _resolve_selector(info: MediaInfo, format_key: Optional[str]) -> str:
        if format_key:
            for opt in info.formats:
                if opt.key == format_key:
                    return opt.format_selector
        if info.formats:
            return info.formats[0].format_selector
        return "best[ext=mp4]/bestvideo+bestaudio/best"

    @staticmethod
    def _build_quality_options(raw_formats: list[dict[str, Any]]) -> list[FormatOption]:
        video_streams = [
            f
            for f in raw_formats
            if isinstance(f.get("height"), (int, float))
            and int(f["height"]) > 0
            and str(f.get("vcodec") or "").lower() != "none"
        ]
        options: list[FormatOption] = []
        seen_heights: set[int] = set()

        for target_h in _X_RESOLUTION_BUCKETS:
            # Match exact height or within minor aspect-ratio rounding (e.g. 720x1280 or 718p)
            candidates = [
                f for f in video_streams if abs(int(f["height"]) - target_h) <= 16
            ]
            if not candidates:
                continue
            seen_heights.add(target_h)
            best_stream = max(
                candidates,
                key=lambda s: (
                    1 if str(s.get("ext") or "").lower() == "mp4" else 0,
                    int(s.get("tbr") or 0),
                ),
            )
            sz = best_stream.get("filesize") or best_stream.get("filesize_approx")
            options.append(
                FormatOption(
                    key=f"{target_h}p",
                    format_selector=f"best[height<={target_h + 16}][ext=mp4]/bestvideo[height<={target_h + 16}]+bestaudio/best[height<={target_h + 16}]/best",
                    label=f"{target_h}p",
                    ext="mp4",
                    height=int(best_stream["height"]),
                    width=_safe_int(best_stream.get("width")),
                    filesize_approx=int(sz) if isinstance(sz, (int, float)) and sz > 0 else None,
                    vcodec=str(best_stream.get("vcodec") or ""),
                    acodec=str(best_stream.get("acodec") or ""),
                )
            )

        # Include any non-standard resolution if no standard buckets matched
        if not options and video_streams:
            best_stream = max(video_streams, key=lambda s: (int(s.get("height") or 0), int(s.get("tbr") or 0)))
            h = int(best_stream["height"])
            sz = best_stream.get("filesize") or best_stream.get("filesize_approx")
            options.append(
                FormatOption(
                    key="best",
                    format_selector="best[ext=mp4]/bestvideo+bestaudio/best",
                    label=f"Best ({h}p)",
                    ext="mp4",
                    height=h,
                    width=_safe_int(best_stream.get("width")),
                    filesize_approx=int(sz) if isinstance(sz, (int, float)) and sz > 0 else None,
                )
            )
        elif options:
            options.append(
                FormatOption(
                    key="best",
                    format_selector="best[ext=mp4]/bestvideo+bestaudio/best",
                    label="Best Available",
                    ext="mp4",
                    height=options[0].height,
                    filesize_approx=options[0].filesize_approx,
                )
            )
        return options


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
