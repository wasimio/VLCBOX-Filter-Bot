"""Comprehensive automated tests for VLCBOX downloader, security, callbacks, and regressions."""

from __future__ import annotations

import ast
import asyncio
import importlib
import os
import re
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from VLCBox.downloader.audio import AudioExtractor
from VLCBox.downloader.callbacks import (
    build_media_card_markup,
    build_media_card_text,
    build_quality_picker_markup,
    build_song_search_markup,
    handle_downloader_callback,
)
from VLCBox.downloader.config import DownloaderConfig
from VLCBox.downloader.exceptions import (
    AuthorizationError,
    DownloadCancelledError,
    DownloadTimeoutError,
    ExtractionError,
    MediaLimitError,
    ProcessingError,
    UploadError,
    ValidationError,
)
from VLCBox.downloader.instagram import InstagramDownloader
from VLCBox.downloader.manager import DownloadManager
from VLCBox.downloader.models import (
    DownloadedAsset,
    FormatOption,
    MediaAction,
    MediaInfo,
    Platform,
    SearchResultItem,
)
from VLCBox.downloader.processor import MediaProcessor
from VLCBox.downloader.progress import ProgressTracker, format_bytes, format_duration
from VLCBox.downloader.security import authorize_request, sanitize_filename, validate_media_url
from VLCBox.downloader.twitter import XDownloader
from VLCBox.downloader.uploader import TelegramMediaUploader
from VLCBox.downloader.youtube import YouTubeDownloader


def _install_fake_pyrogram_if_missing() -> None:
    """Provide lightweight pyrogram stubs when running unit tests without pyrofork installed."""
    if "pyrogram" in sys.modules:
        return
    try:
        import pyrogram  # noqa: F401
        return
    except ImportError:
        pass

    pyrogram_mod = types.ModuleType("pyrogram")
    enums_mod = types.ModuleType("pyrogram.enums")
    types_mod = types.ModuleType("pyrogram.types")
    errors_mod = types.ModuleType("pyrogram.errors")

    class ChatType:
        PRIVATE = "private"
        GROUP = "group"
        SUPERGROUP = "supergroup"

    class InlineKeyboardButton:
        def __init__(self, text: str, callback_data: str | None = None, url: str | None = None, web_app=None):
            self.text = text
            self.callback_data = callback_data
            self.url = url
            self.web_app = web_app

    class InlineKeyboardMarkup:
        def __init__(self, inline_keyboard):
            self.inline_keyboard = inline_keyboard

    class WebAppInfo:
        def __init__(self, url: str):
            self.url = url

    class ChatPermissions:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class FloodWait(Exception):
        def __init__(self, value: int = 1):
            super().__init__(f"FloodWait {value}")
            self.value = value

    class UserIsBlocked(Exception):
        pass

    class ChatWriteForbidden(Exception):
        pass

    class UserNotParticipant(Exception):
        pass

    enums_mod.ChatType = ChatType
    types_mod.InlineKeyboardButton = InlineKeyboardButton
    types_mod.InlineKeyboardMarkup = InlineKeyboardMarkup
    types_mod.WebAppInfo = WebAppInfo
    types_mod.ChatPermissions = ChatPermissions
    types_mod.Message = object
    errors_mod.FloodWait = FloodWait
    errors_mod.UserIsBlocked = UserIsBlocked
    errors_mod.ChatWriteForbidden = ChatWriteForbidden
    errors_mod.UserNotParticipant = UserNotParticipant

    pyrogram_mod.enums = enums_mod
    pyrogram_mod.types = types_mod
    pyrogram_mod.errors = errors_mod
    pyrogram_mod.Client = object
    pyrogram_mod.filters = SimpleNamespace(
        command=lambda *a, **kw: None,
        regex=lambda *a, **kw: None,
        user=lambda *a, **kw: None,
    )
    file_id_mod = types.ModuleType("pyrogram.file_id")
    file_id_mod.FileId = object
    raw_mod = types.ModuleType("pyrogram.raw")
    raw_types_mod = types.ModuleType("pyrogram.raw.types")
    raw_messages_mod = types.ModuleType("pyrogram.raw.types.messages")
    raw_messages_mod.Messages = object

    sys.modules["pyrogram"] = pyrogram_mod
    sys.modules["pyrogram.enums"] = enums_mod
    sys.modules["pyrogram.types"] = types_mod
    sys.modules["pyrogram.errors"] = errors_mod
    sys.modules["pyrogram.file_id"] = file_id_mod
    sys.modules["pyrogram.raw"] = raw_mod
    sys.modules["pyrogram.raw.types"] = raw_types_mod
    sys.modules["pyrogram.raw.types.messages"] = raw_messages_mod


_install_fake_pyrogram_if_missing()


def _make_config(tmp_path: Path, **overrides) -> DownloaderConfig:
    base = DownloaderConfig(
        max_concurrent_downloads=2,
        per_user_active_limit=1,
        free_user_cooldown_seconds=20,
        metadata_timeout_seconds=10,
        download_timeout_seconds=30,
        ffmpeg_timeout_seconds=30,
        upload_timeout_seconds=30,
        max_playlist_items=3,
        max_duration_seconds=1200,
        max_file_size_mb=50,
        progress_interval_seconds=2.0,
        session_ttl_seconds=600,
        audio_bitrate="192",
        temp_root=tmp_path / "dl_root",
        stream_mirror_enabled=False,
        youtube_cookies_file=None,
        instagram_cookies_file=None,
        x_cookies_file=None,
        youtube_pot_provider_url=None,
    )
    for k, v in overrides.items():
        object.__setattr__(base, k, v) if False else None
    data = {**base.__dict__, **overrides}
    return DownloaderConfig(**data)


def _fake_status_msg(chat_id: int = 100, msg_id: int = 200, has_photo: bool = False):
    msg = MagicMock()
    msg.id = msg_id
    msg.chat = SimpleNamespace(id=chat_id, type="private")
    msg.photo = object() if has_photo else None
    msg.media = object() if has_photo else None
    msg.reply_to_message = SimpleNamespace(id=10)
    msg.edit_text = AsyncMock()
    msg.edit_caption = AsyncMock()
    msg.delete = AsyncMock()
    return msg


# ─── 1. URL Security & Validation Tests ───────────────────────────────────────

@pytest.mark.asyncio
async def test_url_security_allows_expected_platforms():
    for raw, expected in [
        ("https://youtube.com/watch?v=dQw4w9WgXcQ", Platform.YOUTUBE),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", Platform.YOUTUBE),
        ("https://youtu.be/dQw4w9WgXcQ", Platform.YOUTUBE),
        ("https://m.youtube.com/watch?v=dQw4w9WgXcQ", Platform.YOUTUBE),
        ("https://www.instagram.com/reel/ABC123/", Platform.INSTAGRAM),
        ("https://instagram.com/p/XYZ789/", Platform.INSTAGRAM),
        ("https://x.com/user/status/1234567890", Platform.TWITTER),
        ("https://twitter.com/user/status/1234567890", Platform.TWITTER),
    ]:
        url, platform = await validate_media_url(raw, check_dns=False)
        assert url == raw
        assert platform == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "http://youtube.com/watch?v=abc",
        "https://localhost/watch?v=abc",
        "https://127.0.0.1/watch?v=abc",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/video",
        "https://evil.example.com/watch?v=abc",
        "https://user:pass@youtube.com/watch?v=abc",
        "https://youtube.com:8443/watch?v=abc",
        "not a url",
        "",
    ],
)
async def test_url_security_rejects_dangerous_and_unsupported_urls(bad_url: str):
    with pytest.raises(ValidationError):
        await validate_media_url(bad_url, check_dns=False)


@pytest.mark.asyncio
async def test_url_security_rejects_private_dns_resolution(monkeypatch):
    def fake_getaddrinfo(*args, **kwargs):
        return [(2, 1, 6, "", ("127.0.0.1", 443))]

    monkeypatch.setattr("socket.getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValidationError) as exc:
        await validate_media_url("https://youtube.com/watch?v=abc", check_dns=True)
    assert exc.value.category == "ssrf_blocked"


def test_sanitize_filename():
    assert sanitize_filename("../../etc/passwd") == "etc passwd"
    assert sanitize_filename("Song: Name *?<>|") == "Song Name"
    assert sanitize_filename("   ") == "media"


# ─── 2. YouTube Tests ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_youtube_search_and_user_selection_required(tmp_path: Path):
    cfg = _make_config(tmp_path)
    mgr = DownloadManager(cfg)

    fake_json = {
        "entries": [
            {"id": "vid1", "title": "Believer", "uploader": "ImagineDragons", "duration": 204},
            {"id": "vid2", "title": "Believer Remix", "uploader": "DJ", "duration": 180},
        ]
    }
    with patch.object(mgr.youtube, "_run_ytdlp_json", AsyncMock(return_value=fake_json)):
        job = await mgr.prepare_song_search("Believer Imagine Dragons", user_id=11, chat_id=11)

    assert len(job.search_results) == 2
    assert job.search_results[0].url == "https://www.youtube.com/watch?v=vid1"
    markup = build_song_search_markup(job)
    assert len(markup.inline_keyboard) == 3  # 2 tracks + Cancel
    assert markup.inline_keyboard[0][0].callback_data == f"dl_pick#{job.job_id}#0"
    mgr.cleanup_job_files(job)


@pytest.mark.asyncio
async def test_youtube_direct_url_extraction_formats_and_missing_metadata(tmp_path: Path):
    cfg = _make_config(tmp_path)
    mgr = DownloadManager(cfg)
    yt = mgr.youtube
    job = mgr.create_job(user_id=1, chat_id=1, platform=Platform.YOUTUBE, operation="yt", query_or_url="https://youtu.be/abc")

    fake_meta = {
        "id": "abc",
        "title": "Test Video",
        "uploader": "Channel",
        "duration": None,  # missing duration
        "thumbnail": None,  # missing thumbnail
        "formats": [
            {"format_id": "140", "vcodec": "none", "acodec": "mp4a.40.2", "ext": "m4a", "filesize": 1_000_000},
            {"format_id": "136", "vcodec": "avc1.4d401f", "acodec": "none", "ext": "mp4", "height": 720, "width": 1280, "filesize": 5_000_000},
            {"format_id": "134", "vcodec": "avc1.4d401e", "acodec": "none", "ext": "mp4", "height": 360, "width": 640, "filesize": 2_000_000},
        ],
    }
    with patch.object(yt, "_run_ytdlp_json", AsyncMock(return_value=fake_meta)):
        info = await yt.extract_info("https://youtu.be/abc", job)

    assert info.duration is None
    assert info.thumbnail_url == "https://i.ytimg.com/vi/abc/hqdefault.jpg"
    keys = [f.key for f in info.formats]
    assert "720p" in keys
    assert "360p" in keys
    assert "1080p" not in keys
    card = build_media_card_text(info)
    assert "Unknown" in card  # graceful missing duration
    mgr.cleanup_job_files(job)


@pytest.mark.asyncio
async def test_youtube_live_and_failure_classification(tmp_path: Path):
    cfg = _make_config(tmp_path)
    yt = YouTubeDownloader(cfg)
    mgr = DownloadManager(cfg)
    job = mgr.create_job(user_id=1, chat_id=1, platform=Platform.YOUTUBE, operation="yt", query_or_url="https://youtu.be/live")

    with patch.object(yt, "_run_ytdlp_json", AsyncMock(return_value={"id": "live", "is_live": True})):
        with pytest.raises(ExtractionError) as exc:
            await yt.extract_info("https://youtu.be/live", job)
        assert exc.value.category == "live_stream"

    err_403 = yt._classify_ytdlp_error("ERROR: HTTP Error 403: Forbidden")
    assert err_403.category == "http_403"
    err_fmt = yt._classify_ytdlp_error("ERROR: Requested format is not available")
    assert err_fmt.category == "format_unavailable"
    mgr.cleanup_job_files(job)


# ─── 3. Instagram Tests ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_instagram_reel_post_story_carousel_and_errors(tmp_path: Path):
    cfg = _make_config(tmp_path, max_playlist_items=3)
    ig = InstagramDownloader(cfg)
    mgr = DownloadManager(cfg)

    # Reel
    job = mgr.create_job(user_id=2, chat_id=2, platform=Platform.INSTAGRAM, operation="ig", query_or_url="https://www.instagram.com/reel/R1/")
    with patch.object(ig, "_run_ytdlp_json", AsyncMock(return_value={"id": "R1", "title": "Reel", "vcodec": "h264", "ext": "mp4", "duration": 15})):
        info = await ig.extract_info("https://www.instagram.com/reel/R1/", job)
    assert info.platform == Platform.INSTAGRAM
    assert info.supports_video is True

    # Photo-only post rejected
    with patch.object(ig, "_run_ytdlp_json", AsyncMock(return_value={"id": "P1", "ext": "jpg", "vcodec": "none"})):
        with pytest.raises(ExtractionError) as exc:
            await ig.extract_info("https://www.instagram.com/p/P1/", job)
        assert exc.value.category == "unsupported_media"

    # Carousel bounded to max_playlist_items (3)
    carousel = {
        "id": "C1",
        "entries": [
            {"id": "img1", "ext": "jpg", "vcodec": "none"},
            {"id": "v1", "ext": "mp4", "vcodec": "h264", "duration": 10},
            {"id": "v2", "ext": "mp4", "vcodec": "h264", "duration": 12},
            {"id": "v3", "ext": "mp4", "vcodec": "h264", "duration": 14},
            {"id": "v4", "ext": "mp4", "vcodec": "h264", "duration": 16},
        ],
    }
    with patch.object(ig, "_run_ytdlp_json", AsyncMock(return_value=carousel)):
        c_info = await ig.extract_info("https://www.instagram.com/p/C1/", job)
    assert c_info.is_playlist is True
    assert c_info.item_count == 3

    # Accessible story supported; login-gated mapped cleanly
    with patch.object(ig, "_run_ytdlp_json", AsyncMock(return_value={"id": "S1", "ext": "mp4", "vcodec": "h264"})):
        s_info = await ig.extract_info("https://www.instagram.com/stories/user/123/", job)
    assert s_info.media_id == "S1"

    login_err = ig._classify_ytdlp_error("ERROR: Main webpage is locked behind the login page")
    assert login_err.category == "private_or_login"
    priv_err = ig._classify_ytdlp_error("ERROR: This video is private")
    assert priv_err.category == "private_or_login"
    mgr.cleanup_job_files(job)


# ─── 4. X (Twitter) Tests ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_x_quality_discovery_multi_video_and_invalid(tmp_path: Path):
    cfg = _make_config(tmp_path, max_playlist_items=3)
    tw = XDownloader(cfg)
    mgr = DownloadManager(cfg)
    job = mgr.create_job(user_id=3, chat_id=3, platform=Platform.TWITTER, operation="x", query_or_url="https://x.com/u/status/123")

    fake_tweet = {
        "id": "123",
        "title": "Cool clip",
        "uploader": "alice",
        "duration": 22,
        "formats": [
            {"format_id": "http-360", "height": 360, "width": 640, "ext": "mp4", "vcodec": "h264", "tbr": 500},
            {"format_id": "http-720", "height": 720, "width": 1280, "ext": "mp4", "vcodec": "h264", "tbr": 1500},
        ],
    }
    with patch.object(tw, "_run_ytdlp_json", AsyncMock(return_value=fake_tweet)):
        info = await tw.extract_info("https://x.com/u/status/123", job)
    job.media_info = info

    keys = [o.key for o in info.formats]
    assert keys == ["720p", "360p", "best"]
    assert "1080p" not in keys  # Only actually available qualities shown!

    q_markup = build_quality_picker_markup(job)
    cb_values = [b.callback_data for row in q_markup.inline_keyboard for b in row]
    assert f"dl_quality#{job.job_id}#720p" in cb_values
    assert f"dl_quality#{job.job_id}#1080p" not in cb_values

    # Missing resolution fallback
    assert mgr.resolve_format_option(info, "1080p") is None
    assert mgr.resolve_format_option(info, "720p").key == "720p"

    # Multi-video tweet bounded
    multi_tweet = {
        "id": "999",
        "entries": [
            {"id": "m1", "formats": [{"height": 480, "ext": "mp4", "vcodec": "h264"}]},
            {"id": "m2", "formats": [{"height": 480, "ext": "mp4", "vcodec": "h264"}]},
            {"id": "m3", "formats": [{"height": 480, "ext": "mp4", "vcodec": "h264"}]},
            {"id": "m4", "formats": [{"height": 480, "ext": "mp4", "vcodec": "h264"}]},
        ],
    }
    with patch.object(tw, "_run_ytdlp_json", AsyncMock(return_value=multi_tweet)):
        m_info = await tw.extract_info("https://twitter.com/u/status/999", job)
    assert m_info.is_playlist is True
    assert m_info.item_count == 3

    with pytest.raises(ValidationError):
        await tw.extract_info("https://x.com/explore", job)

    prot_err = tw._classify_ytdlp_error("ERROR: This tweet is from a protected account")
    assert prot_err.category == "private_or_login"
    mgr.cleanup_job_files(job)


# ─── 5. Audio / Media Processing / Uploader Tests ────────────────────────────

@pytest.mark.asyncio
async def test_audio_extractor_distinct_output_and_ffprobe(tmp_path: Path):
    cfg = _make_config(tmp_path)
    mgr = DownloadManager(cfg)
    ext = mgr.audio_extractor
    job = mgr.create_job(user_id=4, chat_id=4, platform=Platform.YOUTUBE, operation="mp3", query_or_url="https://youtu.be/x")

    src = job.temp_dir / "vid1.webm"
    src.write_bytes(b"fake-webm-bytes")

    async def fake_subproc(cmd, *, job, timeout_seconds, tool_name, error_message):
        if tool_name == "ffprobe":
            return b'{"streams":[{"codec_name":"opus"}],"format":{"duration":"123.4"}}'
        out = Path(cmd[-1])
        assert out != src  # Never collide input and output path
        out.write_bytes(b"ID3fake-mp3-data")
        return b""

    with patch("VLCBox.downloader.audio.resolve_ffmpeg_binary", return_value="/usr/bin/ffmpeg"), \
         patch("VLCBox.downloader.audio.resolve_ffprobe_binary", return_value="/usr/bin/ffprobe"), \
         patch("VLCBox.downloader.audio.run_managed_subprocess", side_effect=fake_subproc):
        out_path, dur = await ext.extract(src, job, target_format="mp3", title="Song", performer="Artist")

    assert out_path.name == "vid1_out.mp3"
    assert out_path.exists()
    assert dur == 123
    mgr.cleanup_job_files(job)


@pytest.mark.asyncio
async def test_media_processor_empty_oversized_and_ffmpeg_failure(tmp_path: Path):
    cfg = _make_config(tmp_path, max_file_size_mb=1)
    proc = MediaProcessor(cfg)
    mgr = DownloadManager(cfg)
    job = mgr.create_job(user_id=5, chat_id=5, platform=Platform.YOUTUBE, operation="v", query_or_url="https://youtu.be/x")

    empty_file = job.temp_dir / "empty.mp4"
    empty_file.write_bytes(b"")
    with pytest.raises(MediaLimitError) as e1:
        await proc.prepare_video(empty_file, job)
    assert e1.value.category == "empty_file"

    big_file = job.temp_dir / "big.mp4"
    big_file.write_bytes(b"x" * (2 * 1024 * 1024))
    with pytest.raises(MediaLimitError) as e2:
        await proc.prepare_video(big_file, job)
    assert e2.value.category == "file_too_large"

    webm = job.temp_dir / "clip.webm"
    webm.write_bytes(b"x" * 1000)
    with patch("VLCBox.downloader.processor.resolve_ffmpeg_binary", return_value="/usr/bin/ffmpeg"), \
         patch("VLCBox.downloader.processor.resolve_ffprobe_binary", return_value="/usr/bin/ffprobe"), \
         patch("VLCBox.downloader.processor.run_managed_subprocess", side_effect=[
             b'{"streams":[{"codec_type":"video","codec_name":"vp9","width":640,"height":360}],"format":{"duration":"10","format_name":"matroska,webm"}}',
             ProcessingError("ffmpeg boom", category="ffmpeg_failed"),
         ]):
        with pytest.raises(ProcessingError):
            await proc.prepare_video(webm, job)

    mgr.cleanup_job_files(job)


@pytest.mark.asyncio
async def test_uploader_floodwait_retry_blocked_and_cancel(tmp_path: Path):
    from pyrogram.errors import FloodWait, UserIsBlocked

    cfg = _make_config(tmp_path)
    uploader = TelegramMediaUploader(cfg)
    mgr = DownloadManager(cfg)
    job = mgr.create_job(user_id=6, chat_id=6, platform=Platform.YOUTUBE, operation="v", query_or_url="https://youtu.be/x")

    media = job.temp_dir / "song.mp3"
    media.write_bytes(b"mp3-bytes")
    asset = DownloadedAsset(file_path=media, media_kind="audio", title="Test", performer="Artist", duration=10, file_size=9)

    client = MagicMock()
    client.send_audio = AsyncMock(side_effect=[FloodWait(0), SimpleNamespace(id=55)])
    msg = await uploader.upload(client, 6, asset, job)
    assert msg.id == 55
    assert client.send_audio.call_count == 2
    assert "thumb" in client.send_audio.call_args.kwargs

    # Blocked user
    client.send_audio = AsyncMock(side_effect=UserIsBlocked())
    with pytest.raises(UploadError) as exc:
        await uploader.upload(client, 6, asset, job)
    assert exc.value.category == "user_blocked"

    # Cancellation during upload
    job.cancel_event.set()
    with pytest.raises(DownloadCancelledError):
        await uploader.upload(client, 6, asset, job)

    mgr.cleanup_job_files(job)


# ─── 6. Reliability: Concurrency, Cooldown, Cancel, Timeout, Cleanup ─────────

@pytest.mark.asyncio
async def test_concurrency_cooldown_cancel_timeout_and_cleanup(tmp_path: Path):
    cfg = _make_config(tmp_path, max_concurrent_downloads=2, per_user_active_limit=1, free_user_cooldown_seconds=20)
    mgr = DownloadManager(cfg)

    info1 = MediaInfo(platform=Platform.YOUTUBE, url="https://youtu.be/1", media_id="1", title="V1", duration=10)
    info2 = MediaInfo(platform=Platform.YOUTUBE, url="https://youtu.be/2", media_id="2", title="V2", duration=10)

    j1 = mgr.create_job(user_id=101, chat_id=101, platform=Platform.YOUTUBE, operation="v", query_or_url=info1.url)
    j1.media_info = info1
    j2 = mgr.create_job(user_id=102, chat_id=102, platform=Platform.YOUTUBE, operation="v", query_or_url=info2.url)
    j2.media_info = info2

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_download(info, job, **kwargs):
        started.set()
        await release.wait()
        p = job.temp_dir / f"{info.media_id}.mp4"
        p.write_bytes(b"mp4-bytes")
        return [p]

    async def fake_prepare_video(src, job, **kwargs):
        return src, {"duration": 10, "width": 640, "height": 360}

    with patch.object(mgr.youtube, "download", side_effect=slow_download), \
         patch.object(mgr.processor, "prepare_video", side_effect=fake_prepare_video), \
         patch.object(mgr.processor, "prepare_thumbnail", AsyncMock(return_value=None)), \
         patch.object(mgr.uploader, "upload", AsyncMock(return_value=SimpleNamespace(id=1))):

        t1 = asyncio.create_task(mgr.execute_job(MagicMock(), j1, _fake_status_msg(), action=MediaAction.VIDEO, is_premium=True))
        await started.wait()

        # Same user (101) cannot run two active downloads simultaneously
        j1_dup = mgr.create_job(user_id=101, chat_id=101, platform=Platform.YOUTUBE, operation="v", query_or_url=info1.url)
        j1_dup.media_info = info1
        with pytest.raises(AuthorizationError) as dup_exc:
            await mgr.execute_job(MagicMock(), j1_dup, _fake_status_msg(), action=MediaAction.VIDEO, is_premium=True)
        assert dup_exc.value.category == "concurrency_limit"
        mgr.cleanup_job_files(j1_dup)

        # Different user (102) CAN run simultaneously
        t2 = asyncio.create_task(mgr.execute_job(MagicMock(), j2, _fake_status_msg(), action=MediaAction.VIDEO, is_premium=True))
        release.set()
        await asyncio.gather(t1, t2)

    assert not j1.temp_dir.exists()
    assert not j2.temp_dir.exists()

    # Free user cooldown enforced after completion
    j3 = mgr.create_job(user_id=200, chat_id=200, platform=Platform.YOUTUBE, operation="v", query_or_url=info1.url)
    j3.media_info = info1
    mgr._user_last_finished[200] = asyncio.get_running_loop().time() if False else __import__("time").monotonic()
    with pytest.raises(AuthorizationError) as cd_exc:
        await mgr.execute_job(MagicMock(), j3, _fake_status_msg(), action=MediaAction.VIDEO, is_premium=False)
    assert cd_exc.value.category == "cooldown"
    mgr.cleanup_job_files(j3)

    # Stale temp cleanup (dyno restart simulation)
    orphan = cfg.temp_root / "orphan123"
    orphan.mkdir(parents=True)
    (orphan / "partial.part").write_bytes(b"123")
    cookies_dir = cfg.temp_root / ".cookies"
    cookies_dir.mkdir(parents=True)
    (cookies_dir / "yt_cookies.txt").write_bytes(b"keep")
    removed = mgr.cleanup_stale_temp_dirs()
    assert removed >= 1
    assert not orphan.exists()
    assert (cookies_dir / "yt_cookies.txt").exists()


@pytest.mark.asyncio
async def test_cancellation_during_download_and_timeout(tmp_path: Path):
    cfg = _make_config(tmp_path)
    mgr = DownloadManager(cfg)
    info = MediaInfo(platform=Platform.YOUTUBE, url="https://youtu.be/c", media_id="c", title="CancelTest", duration=10)
    job = mgr.create_job(user_id=77, chat_id=77, platform=Platform.YOUTUBE, operation="v", query_or_url=info.url)
    job.media_info = info

    async def blocking_dl(*args, **kwargs):
        await asyncio.sleep(5)
        return []

    with patch.object(mgr.youtube, "download", side_effect=blocking_dl):
        task = asyncio.create_task(mgr.execute_job(MagicMock(), job, _fake_status_msg(), action=MediaAction.VIDEO, is_premium=True))
        await asyncio.sleep(0.05)
        ok = await mgr.cancel_job(job.job_id, requester_id=77)
        assert ok is True
        with pytest.raises((DownloadCancelledError, asyncio.CancelledError)):
            await task
    assert not job.temp_dir.exists()

    # Timeout test
    job_to = mgr.create_job(user_id=78, chat_id=78, platform=Platform.YOUTUBE, operation="v", query_or_url=info.url)
    job_to.media_info = info
    with patch.object(mgr.youtube, "download", side_effect=DownloadTimeoutError("Timed out")):
        with pytest.raises(DownloadTimeoutError):
            await mgr.execute_job(MagicMock(), job_to, _fake_status_msg(), action=MediaAction.VIDEO, is_premium=True)
    assert not job_to.temp_dir.exists()


@pytest.mark.asyncio
async def test_disk_enospc_handled_safely(tmp_path: Path):
    cfg = _make_config(tmp_path)
    mgr = DownloadManager(cfg)
    info = MediaInfo(platform=Platform.YOUTUBE, url="https://youtu.be/d", media_id="d", title="DiskFull", duration=10)
    job = mgr.create_job(user_id=88, chat_id=88, platform=Platform.YOUTUBE, operation="v", query_or_url=info.url)
    job.media_info = info
    status = _fake_status_msg()

    with patch.object(mgr.youtube, "download", side_effect=OSError(28, "No space left on device")):
        with pytest.raises(Exception):
            await mgr.execute_job(MagicMock(), job, status, action=MediaAction.VIDEO, is_premium=True)

    # Ensure raw OS path or errno wasn't leaked to user
    last_text = status.edit_text.call_args.kwargs["text"]
    assert "No space left" not in last_text
    assert str(tmp_path) not in last_text
    assert not job.temp_dir.exists()


# ─── 7. Progress Tracker & Callback Security Tests ───────────────────────────

@pytest.mark.asyncio
async def test_progress_tracker_zero_safe_and_throttled(tmp_path: Path):
    cfg = _make_config(tmp_path, progress_interval_seconds=4.5)
    mgr = DownloadManager(cfg)
    job = mgr.create_job(user_id=9, chat_id=9, platform=Platform.YOUTUBE, operation="v", query_or_url="https://youtu.be/9")
    status = _fake_status_msg(has_photo=True)
    tracker = ProgressTracker(MagicMock(), status, job, interval_seconds=4.5)

    # Zero bytes / zero total must not raise ZeroDivisionError
    await tracker.update_transfer("Downloading...", 0, 0)
    await tracker.update_transfer("Downloading...", 1024, 0)
    # Throttled: second immediate call does not edit again
    assert status.edit_caption.call_count == 1
    # Completion always forces final update
    await tracker.update_transfer("Downloading...", 1024, 1024)
    assert status.edit_caption.call_count == 2
    mgr.cleanup_job_files(job)


@pytest.mark.asyncio
async def test_callback_ownership_and_expired_handling(tmp_path: Path):
    cfg = _make_config(tmp_path)
    mgr = DownloadManager(cfg)
    job = mgr.create_job(user_id=500, chat_id=500, platform=Platform.TWITTER, operation="x", query_or_url="https://x.com/a/status/1")
    job.media_info = MediaInfo(
        platform=Platform.TWITTER,
        url="https://x.com/a/status/1",
        media_id="1",
        title="Tweet",
        formats=[FormatOption(key="720p", format_selector="best", label="720p")],
    )

    # Other user cannot cancel
    other_q = SimpleNamespace(
        data=f"dl_cancel#{job.job_id}",
        from_user=SimpleNamespace(id=999),
        message=_fake_status_msg(),
        answer=AsyncMock(),
    )
    with patch.dict(sys.modules, {"info": SimpleNamespace(ADMINS=[])}):
        await handle_downloader_callback(MagicMock(), other_q, manager=mgr)
    assert "does not belong" in other_q.answer.call_args.args[0]

    # Expired callback
    expired_q = SimpleNamespace(
        data="dl_cancel#deadbeef1234",
        from_user=SimpleNamespace(id=500),
        message=_fake_status_msg(),
        answer=AsyncMock(),
    )
    await handle_downloader_callback(MagicMock(), expired_q, manager=mgr)
    assert "expired" in expired_q.answer.call_args.args[0].lower()
    mgr.cleanup_job_files(job)


# ─── 8. Authorization Guard & VLCBOX Regression Tests ────────────────────────

@pytest.mark.asyncio
async def test_authorize_request_preserves_bans_fsub_verify_and_premium():
    fake_db = SimpleNamespace(
        get_ban_status=AsyncMock(return_value={"is_banned": True, "ban_reason": "Spam"}),
        get_chat=AsyncMock(return_value={"is_disabled": True, "reason": "Disabled"}),
        is_user_exist=AsyncMock(return_value=True),
        add_user=AsyncMock(),
        has_premium_access=AsyncMock(return_value=False),
    )
    fake_temp = SimpleNamespace(BANNED_USERS=[10], BANNED_CHATS=[-100], U_NAME="testbot")
    fake_info = SimpleNamespace(
        ADMINS=[1],
        AUTH_CHANNEL=[-200],
        LOG_CHANNEL=-300,
        PICS=[],
        PREMIUM_AND_REFERAL_MODE=True,
        REQUEST_TO_JOIN_MODE=False,
        SUPPORT_CHAT="vlcboxsupport",
        TRY_AGAIN_BTN=False,
        VERIFY=True,
        VERIFY_TUTORIAL="",
    )
    fake_utils = SimpleNamespace(
        check_verification=AsyncMock(return_value=False),
        get_settings=AsyncMock(return_value={}),
        get_token=AsyncMock(return_value="https://short.link/verify"),
        is_subscribed=AsyncMock(return_value=False),
        pub_is_subscribed=AsyncMock(return_value=[]),
        temp=fake_temp,
    )
    fake_script = SimpleNamespace(LOG_TEXT_P="{}{}")

    modules = {
        "database": types.ModuleType("database"),
        "database.users_chats_db": SimpleNamespace(db=fake_db),
        "info": fake_info,
        "utils": fake_utils,
        "Script": SimpleNamespace(script=fake_script),
    }

    with patch.dict(sys.modules, modules):
        client = MagicMock()
        client.create_chat_invite_link = AsyncMock(return_value=SimpleNamespace(invite_link="https://t.me/+abc"))
        client.get_chat = AsyncMock(return_value=SimpleNamespace(title="Backup"))

        # 1) Banned user blocked
        msg_ban = SimpleNamespace(
            from_user=SimpleNamespace(id=10, first_name="Ban", mention="Ban"),
            chat=SimpleNamespace(id=10, type="private"),
            reply_text=AsyncMock(),
        )
        with pytest.raises(AuthorizationError) as e_ban:
            await authorize_request(client, msg_ban)
        assert e_ban.value.category == "banned"

        # 2) Force subscribe enforced
        msg_fsub = SimpleNamespace(
            from_user=SimpleNamespace(id=20, first_name="U", mention="U"),
            chat=SimpleNamespace(id=20, type="private"),
            reply_text=AsyncMock(),
        )
        with pytest.raises(AuthorizationError) as e_fsub:
            await authorize_request(client, msg_fsub)
        assert e_fsub.value.category == "fsub_required"

        # 3) Verification enforced when VERIFY=True for non-premium
        fake_utils.is_subscribed = AsyncMock(return_value=True)
        with pytest.raises(AuthorizationError) as e_ver:
            await authorize_request(client, msg_fsub)
        assert e_ver.value.category == "verification_required"

        # 4) Premium bypasses verification
        fake_db.has_premium_access = AsyncMock(return_value=True)
        auth = await authorize_request(client, msg_fsub)
        assert auth["is_premium"] is True


def test_callback_regex_isolation_and_repo_syntax():
    # Verify cb_data.py uses anchored ^cancel$ so delallcancel/gfiltersdeleteallcancel/dl_cancel# are NOT hijacked
    cb_src = (ROOT / "plugins" / "Extra" / "rename" / "cb_data.py").read_text(encoding="utf-8")
    assert "filters.regex(r'^cancel$')" in cb_src

    cancel_re = re.compile(r"^cancel$")
    assert cancel_re.match("cancel")
    assert not cancel_re.match("delallcancel")
    assert not cancel_re.match("gfiltersdeleteallcancel")
    assert not cancel_re.match("dl_cancel#abcdef123456")

    dl_re = re.compile(r"^dl_(?:action|quality|pick|cancel)#")
    assert dl_re.match("dl_cancel#abcdef123456")
    assert dl_re.match("dl_quality#abcdef123456#720p")
    assert not dl_re.match("cancel")
    assert not dl_re.match("delallcancel")
    assert not dl_re.match("generate_stream_link:123")

    # Verify VLCBox/bot/clients.py updates info.MULTI_CLIENT properly
    clients_src = (ROOT / "VLCBox" / "bot" / "clients.py").read_text(encoding="utf-8")
    assert "info.MULTI_CLIENT = True" in clients_src

    # Verify all modified Python files parse cleanly as valid Python syntax
    for rel in [
        "bot.py",
        "Script.py",
        "plugins/pm_filter.py",
        "plugins/Extra/yt_dl.py",
        "plugins/Extra/utils.py",
        "plugins/Extra/rename/cb_data.py",
        "VLCBox/bot/clients.py",
        "VLCBox/downloader/__init__.py",
        "VLCBox/downloader/config.py",
        "VLCBox/downloader/exceptions.py",
        "VLCBox/downloader/models.py",
        "VLCBox/downloader/security.py",
        "VLCBox/downloader/progress.py",
        "VLCBox/downloader/base.py",
        "VLCBox/downloader/youtube.py",
        "VLCBox/downloader/instagram.py",
        "VLCBox/downloader/twitter.py",
        "VLCBox/downloader/audio.py",
        "VLCBox/downloader/processor.py",
        "VLCBox/downloader/uploader.py",
        "VLCBox/downloader/manager.py",
        "VLCBox/downloader/callbacks.py",
    ]:
        ast.parse((ROOT / rel).read_text(encoding="utf-8"), filename=rel)


@pytest.mark.asyncio
async def test_legacy_progress_for_pyrogram_and_stream_mirror(tmp_path: Path):
    # Verify fixed plugins/Extra/utils.py progress_for_pyrogram doesn't ZeroDivisionError on diff=0 or total=0
    import importlib.util

    fake_script = SimpleNamespace(PROGRESS_BAR=" {0}% {1}/{2} {3}/s ETA {4}")
    with patch.dict(sys.modules, {"Script": SimpleNamespace(script=fake_script)}):
        spec = importlib.util.spec_from_file_location("test_extra_utils", ROOT / "plugins" / "Extra" / "utils.py")
        extra_utils = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(extra_utils)
        msg = _fake_status_msg()
        msg.edit = AsyncMock()
        await extra_utils.progress_for_pyrogram(0, 0, "Uploading", msg, __import__("time").time())
        assert msg.edit.call_count == 1

    # Verify STREAM_MODE mirroring attaches Download/Watch buttons using existing LOG_CHANNEL & URL
    cfg = _make_config(tmp_path, stream_mirror_enabled=True)
    uploader = TelegramMediaUploader(cfg)
    mgr = DownloadManager(cfg)
    job = mgr.create_job(user_id=7, chat_id=7, platform=Platform.YOUTUBE, operation="v", query_or_url="https://youtu.be/7")
    vid = job.temp_dir / "v.mp4"
    vid.write_bytes(b"mp4")
    asset = DownloadedAsset(file_path=vid, media_kind="video", title="Demo", duration=5, width=640, height=360, file_size=3)

    sent_msg = SimpleNamespace(
        id=900,
        video=SimpleNamespace(file_id="FILE123"),
        audio=None,
        document=None,
        photo=None,
        sticker=None,
        animation=None,
        voice=None,
        video_note=None,
        edit_reply_markup=AsyncMock(),
    )
    log_msg = SimpleNamespace(
        id=42,
        video=SimpleNamespace(file_id="FILE123", file_name="Demo.mp4", file_unique_id="abcdef123456"),
        audio=None,
        document=None,
        photo=None,
        sticker=None,
        animation=None,
        voice=None,
        video_note=None,
    )
    client = MagicMock()
    client.send_video = AsyncMock(return_value=sent_msg)
    client.send_cached_media = AsyncMock(return_value=log_msg)

    fake_info = SimpleNamespace(STREAM_MODE=True, LOG_CHANNEL=-100999, URL="https://example.herokuapp.com/")
    with patch.dict(sys.modules, {"info": fake_info}):
        out = await uploader.upload(client, 7, asset, job)
    assert out.id == 900
    assert client.send_cached_media.called
    assert sent_msg.edit_reply_markup.called
    diag = mgr.get_diagnostics()
    assert "yt_dlp_version" in diag
    mgr.cleanup_job_files(job)


@pytest.mark.asyncio
async def test_base_run_ytdlp_json_handles_large_output_over_64kb(tmp_path: Path):
    cfg = _make_config(tmp_path)
    yt = YouTubeDownloader(cfg)
    mgr = DownloadManager(cfg)
    job = mgr.create_job(user_id=91, chat_id=91, platform=Platform.YOUTUBE, operation="yt", query_or_url="https://youtu.be/abc")

    # Spawn real python subprocess emitting >128KB single-line JSON to verify StreamReader limit fix
    args = [sys.executable, "-c", "import json; print(json.dumps({'id': 'big', 'title': 'BigMeta', 'pad': 'x' * 130000}))"]
    data = await yt._run_ytdlp_json(args, job, timeout_seconds=10)
    assert data["id"] == "big"
    assert len(data["pad"]) == 130_000
    mgr.cleanup_job_files(job)
