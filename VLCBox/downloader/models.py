"""Data models for media extraction, downloads, jobs, and diagnostics."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional


class Platform(str, Enum):
    YOUTUBE = "youtube"
    INSTAGRAM = "instagram"
    TWITTER = "twitter"

    @property
    def display_name(self) -> str:
        return {
            Platform.YOUTUBE: "YouTube",
            Platform.INSTAGRAM: "Instagram",
            Platform.TWITTER: "X (Twitter)",
        }[self]


class MediaAction(str, Enum):
    VIDEO = "video"
    AUDIO = "audio"
    M4A = "m4a"
    QUALITY = "quality"


@dataclass
class FormatOption:
    """Selectable video or audio quality option discovered from platform metadata."""

    key: str
    format_selector: str
    label: str
    ext: str = "mp4"
    height: Optional[int] = None
    width: Optional[int] = None
    filesize_approx: Optional[int] = None
    vcodec: Optional[str] = None
    acodec: Optional[str] = None
    has_video: bool = True
    has_audio: bool = True


@dataclass
class SearchResultItem:
    """Single YouTube search hit displayed to the user for selection."""

    video_id: str
    title: str
    channel: str
    duration: Optional[int]
    url: str
    thumbnail_url: Optional[str] = None


@dataclass
class MediaInfo:
    """Normalized metadata returned by platform extractors before downloading."""

    platform: Platform
    url: str
    media_id: str
    title: str
    uploader: str = "VLCBox"
    duration: Optional[int] = None
    thumbnail_url: Optional[str] = None
    formats: list[FormatOption] = field(default_factory=list)
    is_live: bool = False
    is_playlist: bool = False
    item_count: int = 1
    filesize_approx: Optional[int] = None
    media_type: str = "video"
    supports_video: bool = True
    supports_audio: bool = True
    entries: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class DownloadedAsset:
    """Validated local media artifact ready for Telegram upload."""

    file_path: Path
    media_kind: str  # "video" | "audio" | "document"
    title: str
    performer: str = "VLCBox"
    duration: int = 0
    width: int = 0
    height: int = 0
    file_size: int = 0
    thumb_path: Optional[Path] = None
    platform: Platform = Platform.YOUTUBE
    quality_label: str = "Best"
    source_url: str = ""
    file_name: str = ""


@dataclass
class DownloadJob:
    """Tracked download/selection session owned by a single Telegram user."""

    job_id: str
    user_id: int
    chat_id: int
    platform: Optional[Platform]
    operation: str
    query_or_url: str
    temp_dir: Path
    created_at: float
    status: str = "pending"
    selected_format_key: Optional[str] = None
    media_info: Optional[MediaInfo] = None
    search_results: list[SearchResultItem] = field(default_factory=list)
    task: Optional[asyncio.Task[Any]] = None
    active_processes: set[asyncio.subprocess.Process] = field(default_factory=set)
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    status_message_id: Optional[int] = None
    is_running: bool = False
    last_touched_at: float = 0.0
    upload_cancel_requested: bool = False


@dataclass
class DiagnosticFailure:
    """Sanitized failure record for admin diagnostics."""

    timestamp: float
    job_id: str
    user_id: int
    platform: str
    operation: str
    category: str
    summary: str
