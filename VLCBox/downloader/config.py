"""Configuration and runtime binary discovery for the VLCBox downloader subsystem."""

from __future__ import annotations

import base64
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _env_float(name: str, default: float, minimum: float = 0.5) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def resolve_ffmpeg_binary() -> Optional[str]:
    """Locate the ffmpeg executable from env override, PATH, or optional imageio-ffmpeg."""
    override = os.environ.get("FFMPEG_PATH", "").strip()
    if override and Path(override).is_file():
        return override
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        pass
    return None


def resolve_ffprobe_binary() -> Optional[str]:
    """Locate the ffprobe executable from env override, PATH, or beside ffmpeg."""
    override = os.environ.get("FFPROBE_PATH", "").strip()
    if override and Path(override).is_file():
        return override
    found = shutil.which("ffprobe")
    if found:
        return found
    ffmpeg_bin = resolve_ffmpeg_binary()
    if ffmpeg_bin:
        ffmpeg_path = Path(ffmpeg_bin)
        candidate = ffmpeg_path.with_name(
            "ffprobe.exe" if ffmpeg_path.name.lower().endswith(".exe") else "ffprobe"
        )
        if candidate.is_file():
            return str(candidate)
    return None


def resolve_js_runtime() -> Optional[tuple[str, str]]:
    """
    Locate a yt-dlp supported external JavaScript runtime (preferring Deno, then Node).
    Returns (runtime_name, binary_path) or None.
    """
    preferred = os.environ.get("DL_JS_RUNTIME", "").strip().lower()
    candidates = ("deno", "node") if preferred != "node" else ("node", "deno")
    for name in candidates:
        found = shutil.which(name)
        if found:
            return name, found
    return None


@dataclass(frozen=True)
class DownloaderConfig:
    """Runtime settings for media downloading, processing, and Telegram delivery."""

    max_concurrent_downloads: int
    per_user_active_limit: int
    free_user_cooldown_seconds: int
    metadata_timeout_seconds: int
    download_timeout_seconds: int
    ffmpeg_timeout_seconds: int
    upload_timeout_seconds: int
    max_playlist_items: int
    max_duration_seconds: int
    max_file_size_mb: int
    progress_interval_seconds: float
    session_ttl_seconds: int
    audio_bitrate: str
    temp_root: Path
    stream_mirror_enabled: bool
    youtube_cookies_file: Optional[str]
    instagram_cookies_file: Optional[str]
    x_cookies_file: Optional[str]
    youtube_pot_provider_url: Optional[str]

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024

    @classmethod
    def from_env(cls) -> "DownloaderConfig":
        """Build configuration from environment variables with safe Heroku defaults."""
        temp_root_raw = os.environ.get("DL_TEMP_ROOT", "").strip()
        temp_root = (
            Path(temp_root_raw)
            if temp_root_raw
            else Path(tempfile.gettempdir()) / "vlcbox_dl"
        )
        return cls(
            max_concurrent_downloads=_env_int("DL_MAX_CONCURRENT", 2, minimum=1),
            per_user_active_limit=_env_int("DL_PER_USER_ACTIVE", 1, minimum=1),
            free_user_cooldown_seconds=_env_int("DL_COOLDOWN_SECONDS", 20, minimum=0),
            metadata_timeout_seconds=_env_int("DL_METADATA_TIMEOUT", 20, minimum=5),
            download_timeout_seconds=_env_int("DL_DOWNLOAD_TIMEOUT", 180, minimum=15),
            ffmpeg_timeout_seconds=_env_int("DL_FFMPEG_TIMEOUT", 90, minimum=10),
            upload_timeout_seconds=_env_int("DL_UPLOAD_TIMEOUT", 300, minimum=30),
            max_playlist_items=_env_int("DL_MAX_PLAYLIST_ITEMS", 3, minimum=1),
            max_duration_seconds=_env_int("DL_MAX_DURATION_SECONDS", 1200, minimum=0),
            max_file_size_mb=_env_int("DL_MAX_FILE_SIZE_MB", 50, minimum=1),
            progress_interval_seconds=_env_float("DL_PROGRESS_INTERVAL", 4.5, minimum=2.0),
            session_ttl_seconds=_env_int("DL_SESSION_TTL", 900, minimum=60),
            audio_bitrate=os.environ.get("DL_AUDIO_BITRATE", "192").strip() or "192",
            temp_root=temp_root,
            stream_mirror_enabled=_env_bool("DL_STREAM_MIRROR", True),
            youtube_cookies_file=_resolve_cookie_source(
                "DL_YT_COOKIES_FILE", "DL_YT_COOKIES_B64", temp_root, "yt"
            ),
            instagram_cookies_file=_resolve_cookie_source(
                "DL_IG_COOKIES_FILE", "DL_IG_COOKIES_B64", temp_root, "ig"
            ),
            x_cookies_file=_resolve_cookie_source(
                "DL_X_COOKIES_FILE", "DL_X_COOKIES_B64", temp_root, "x"
            ),
            youtube_pot_provider_url=os.environ.get("DL_YT_POT_URL", "").strip() or None,
        )


def _resolve_cookie_source(
    file_env: str,
    b64_env: str,
    temp_root: Path,
    tag: str,
) -> Optional[str]:
    """
    Resolve an optional operator-configured cookie file path or base64 cookie blob.
    Never logs cookie values; creates owner-only temp files when base64 is provided.
    """
    path_val = os.environ.get(file_env, "").strip()
    if path_val and Path(path_val).is_file():
        return path_val

    b64_val = os.environ.get(b64_env, "").strip()
    if not b64_val:
        return None
    try:
        decoded = base64.b64decode(b64_val, validate=True)
        cookies_dir = temp_root / ".cookies"
        cookies_dir.mkdir(parents=True, exist_ok=True)
        target = cookies_dir / f"{tag}_cookies.txt"
        target.write_bytes(decoded)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return str(target)
    except Exception:
        return None
