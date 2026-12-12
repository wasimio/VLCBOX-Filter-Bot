"""Typed exceptions for the VLCBox downloader subsystem with user-safe messages."""

from __future__ import annotations


class DownloaderError(Exception):
    """Base downloader error carrying a sanitized user-facing explanation."""

    def __init__(self, user_message: str, category: str = "downloader_error") -> None:
        super().__init__(user_message)
        self.user_message = user_message
        self.category = category


class ValidationError(DownloaderError):
    """Raised when a URL, query, or callback payload fails validation."""

    def __init__(self, user_message: str, category: str = "validation_error") -> None:
        super().__init__(user_message, category=category)


class AuthorizationError(DownloaderError):
    """Raised when authorization, cooldown, or concurrency checks fail."""

    def __init__(self, user_message: str, category: str = "authorization_error") -> None:
        super().__init__(user_message, category=category)


class ExtractionError(DownloaderError):
    """Raised when platform metadata or media extraction fails."""

    def __init__(self, user_message: str, category: str = "extraction_error") -> None:
        super().__init__(user_message, category=category)


class MediaLimitError(DownloaderError):
    """Raised when media exceeds size/duration limits or is empty/corrupted."""

    def __init__(self, user_message: str, category: str = "media_limit_error") -> None:
        super().__init__(user_message, category=category)


class ProcessingError(DownloaderError):
    """Raised when FFmpeg or ffprobe processing fails."""

    def __init__(self, user_message: str, category: str = "processing_error") -> None:
        super().__init__(user_message, category=category)


class DownloadTimeoutError(DownloaderError):
    """Raised when metadata, download, processing, or upload exceeds timeout."""

    def __init__(
        self,
        user_message: str = "The operation timed out. Please try a shorter or smaller media file.",
        category: str = "timeout",
    ) -> None:
        super().__init__(user_message, category=category)


class DownloadCancelledError(DownloaderError):
    """Raised when the requesting user cancels an active download or upload."""

    def __init__(
        self,
        user_message: str = "Download cancelled.",
        category: str = "cancelled",
    ) -> None:
        super().__init__(user_message, category=category)


class UploadError(DownloaderError):
    """Raised when Telegram upload fails after allowed retries."""

    def __init__(self, user_message: str, category: str = "upload_error") -> None:
        super().__init__(user_message, category=category)
