"""Unified asynchronous media downloader subsystem for YouTube, Instagram, and X."""

from VLCBox.downloader.config import DownloaderConfig
from VLCBox.downloader.manager import DownloadManager, get_download_manager
from VLCBox.downloader.models import (
    DownloadedAsset,
    DownloadJob,
    FormatOption,
    MediaAction,
    MediaInfo,
    Platform,
    SearchResultItem,
)

__all__ = [
    "DownloaderConfig",
    "DownloadManager",
    "DownloadedAsset",
    "DownloadJob",
    "FormatOption",
    "MediaAction",
    "MediaInfo",
    "Platform",
    "SearchResultItem",
    "get_download_manager",
]
