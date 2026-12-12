"""YouTube extractor and search implementation powered by yt-dlp."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from VLCBox.downloader.base import BaseDownloader, ProgressHook
from VLCBox.downloader.exceptions import ExtractionError
from VLCBox.downloader.models import (
    DownloadJob,
    FormatOption,
    MediaInfo,
    Platform,
    SearchResultItem,
)
from VLCBox.downloader.security import detect_platform_from_host, ensure_within_dir

_STANDARD_HEIGHTS = (1080, 720, 480, 360)


class YouTubeDownloader(BaseDownloader):
    """Handles direct YouTube URL extraction, ytsearch song/video search, and downloads."""

    platform = Platform.YOUTUBE

    def matches_url(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower().rstrip(".")
        return detect_platform_from_host(host) == Platform.YOUTUBE

    def _yt_args(self) -> list[str]:
        args = self._base_ytdlp_args(cookies_file=self.config.youtube_cookies_file)
        if self.config.youtube_pot_provider_url:
            args.extend(
                [
                    "--extractor-args",
                    f"youtubepot-bgutilhttp:base_url={self.config.youtube_pot_provider_url}",
                ]
            )
        return args

    async def search(
        self,
        query: str,
        job: DownloadJob,
        *,
        max_results: int = 5,
    ) -> list[SearchResultItem]:
        """Search YouTube via yt-dlp ytsearch without blocking the event loop."""
        cleaned = " ".join((query or "").split())
        if not cleaned:
            return []

        args = [
            *self._yt_args(),
            "--flat-playlist",
            "--dump-single-json",
            f"ytsearch{max(1, min(max_results, 10))}:{cleaned}",
        ]
        data = await self._run_ytdlp_json(
            args,
            job,
            timeout_seconds=self.config.metadata_timeout_seconds,
        )
        entries = data.get("entries") or []
        results: list[SearchResultItem] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            vid = str(entry.get("id") or "").strip()
            if not vid:
                continue
            title = str(entry.get("title") or "Untitled").strip()
            channel = str(entry.get("uploader") or entry.get("channel") or "YouTube").strip()
            dur_raw = entry.get("duration")
            duration = int(float(dur_raw)) if isinstance(dur_raw, (int, float)) else None
            thumb = entry.get("thumbnail")
            if not thumb and isinstance(entry.get("thumbnails"), list) and entry["thumbnails"]:
                thumb = entry["thumbnails"][-1].get("url")
            if not thumb:
                thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            results.append(
                SearchResultItem(
                    video_id=vid,
                    title=title,
                    channel=channel,
                    duration=duration,
                    url=f"https://www.youtube.com/watch?v={vid}",
                    thumbnail_url=str(thumb) if thumb else None,
                )
            )
        return results

    async def extract_info(self, url: str, job: DownloadJob) -> MediaInfo:
        """Extract single-video metadata and available H.264/MP4 quality options."""
        args = [
            *self._yt_args(),
            "--no-playlist",
            "--dump-single-json",
            url,
        ]
        data = await self._run_ytdlp_json(
            args,
            job,
            timeout_seconds=self.config.metadata_timeout_seconds,
        )
        if data.get("is_live") or data.get("live_status") == "is_live":
            raise ExtractionError("Live streams cannot be downloaded.", category="live_stream")

        media_id = str(data.get("id") or "video")
        title = str(data.get("title") or "YouTube Media").strip()
        uploader = str(data.get("uploader") or data.get("channel") or "YouTube").strip()
        dur_raw = data.get("duration")
        duration = int(float(dur_raw)) if isinstance(dur_raw, (int, float)) else None
        thumb = data.get("thumbnail") or (f"https://i.ytimg.com/vi/{media_id}/hqdefault.jpg" if media_id else None)

        raw_formats = [f for f in (data.get("formats") or []) if isinstance(f, dict)]
        options = self._build_format_options(raw_formats)
        best_size = options[0].filesize_approx if options else _estimate_entry_size(data)

        return MediaInfo(
            platform=Platform.YOUTUBE,
            url=str(data.get("webpage_url") or url),
            media_id=media_id,
            title=title,
            uploader=uploader,
            duration=duration,
            thumbnail_url=str(thumb) if thumb else None,
            formats=options,
            is_live=False,
            is_playlist=False,
            item_count=1,
            filesize_approx=best_size,
            media_type="video",
            supports_video=bool(options) or any((f.get("vcodec") or "none") != "none" for f in raw_formats),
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
        """Download selected YouTube video or source audio stream into job.temp_dir."""
        out_template = str(ensure_within_dir(job.temp_dir / "%(id)s.%(ext)s", job.temp_dir))
        args = [*self._yt_args(), "--no-playlist", "-o", out_template]

        if audio_only:
            args.extend(["-f", "bestaudio[ext=m4a]/bestaudio/best"])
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
        return (
            "bestvideo[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
            "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/"
            "best[ext=mp4]/best"
        )

    @staticmethod
    def _build_format_options(raw_formats: list[dict[str, Any]]) -> list[FormatOption]:
        best_audio_size = 0
        for fmt in raw_formats:
            vcodec = str(fmt.get("vcodec") or "none")
            acodec = str(fmt.get("acodec") or "none")
            if vcodec == "none" and acodec != "none":
                sz = int(fmt.get("filesize") or fmt.get("filesize_approx") or 0)
                if fmt.get("ext") == "m4a":
                    best_audio_size = max(best_audio_size, sz)
                elif best_audio_size == 0:
                    best_audio_size = sz

        video_formats = [
            f for f in raw_formats
            if str(f.get("vcodec") or "none") != "none" and isinstance(f.get("height"), (int, float))
        ]
        available_heights = {int(f["height"]) for f in video_formats}

        options: list[FormatOption] = []
        for h in _STANDARD_HEIGHTS:
            matching = [f for f in video_formats if int(f["height"]) == h]
            if not matching:
                continue
            # Estimate total muxed size from best matching stream + audio
            best_v = _pick_preferred_video_stream(matching)
            v_size = int(best_v.get("filesize") or best_v.get("filesize_approx") or 0)
            has_audio = str(best_v.get("acodec") or "none") != "none"
            est_size = (v_size + (0 if has_audio else best_audio_size)) if v_size > 0 else None

            selector = (
                f"bestvideo[height<={h}][ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={h}][ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={h}]+bestaudio/"
                f"best[height<={h}][ext=mp4]/best[height<={h}]/best"
            )
            options.append(
                FormatOption(
                    key=f"{h}p",
                    format_selector=selector,
                    label=f"{h}p MP4",
                    ext="mp4",
                    height=h,
                    width=int(best_v.get("width") or 0) or None,
                    filesize_approx=est_size,
                    vcodec=str(best_v.get("vcodec") or ""),
                    acodec="aac",
                )
            )

        if not options and available_heights:
            max_h = max(available_heights)
            options.append(
                FormatOption(
                    key="best",
                    format_selector=(
                        "bestvideo[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
                        "bestvideo+bestaudio/best[ext=mp4]/best"
                    ),
                    label=f"Best ({max_h}p)" if max_h else "Best Available",
                    ext="mp4",
                    height=max_h or None,
                )
            )
        elif options:
            options.append(
                FormatOption(
                    key="best",
                    format_selector=(
                        "bestvideo[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
                        "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
                        "bestvideo+bestaudio/best[ext=mp4]/best"
                    ),
                    label="Best Available",
                    ext="mp4",
                    height=options[0].height,
                    filesize_approx=options[0].filesize_approx,
                )
            )
        return options


def _pick_preferred_video_stream(streams: list[dict[str, Any]]) -> dict[str, Any]:
    def _rank(fmt: dict[str, Any]) -> tuple[int, int, int]:
        vcodec = str(fmt.get("vcodec") or "").lower()
        ext = str(fmt.get("ext") or "").lower()
        is_h264 = 1 if vcodec.startswith("avc1") else 0
        is_mp4 = 1 if ext == "mp4" else 0
        tbr = int(fmt.get("tbr") or 0)
        return (is_h264, is_mp4, tbr)

    return max(streams, key=_rank)


def _estimate_entry_size(data: dict[str, Any]) -> Optional[int]:
    val = data.get("filesize") or data.get("filesize_approx")
    if isinstance(val, (int, float)) and val > 0:
        return int(val)
    return None
