"""Automated unit, integration, and regression tests for VLCBOX Streaming Replies."""

from __future__ import annotations

import ast
import asyncio
import importlib
import logging
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from VLCBox.telegram.streaming import (
    MAX_DRAFT_ID,
    MAX_DRAFT_TEXT_LENGTH,
    SendMessageDraftResult,
    StreamingReplyManager,
    TelegramBotAPIStreamingAdapter,
    escape_html,
    is_private_chat,
    sanitize_draft_text,
    scrub_bot_token,
)


class _FakeResponse:
    def __init__(self, status: int, body: dict | None):
        self.status = status
        self._body = body

    async def json(self, content_type=None):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeSession:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[dict] = []
        self.closed = False

    def post(self, url: str, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return self._handler(url, kwargs)

    async def close(self):
        self.closed = True


def _install_fake_aiohttp_module() -> types.ModuleType:
    mod = types.ModuleType("aiohttp")

    class ClientTimeout:
        def __init__(self, total=None):
            self.total = total

    class ClientError(Exception):
        pass

    class ClientSession:
        def __init__(self, timeout=None):
            self.timeout = timeout
            self.closed = False

        async def close(self):
            self.closed = True

    mod.ClientTimeout = ClientTimeout
    mod.ClientError = ClientError
    mod.ClientSession = ClientSession
    return mod


def _install_plugin_test_stubs() -> dict[str, object | None]:
    """Install lightweight stubs for optional runtime deps (pyrogram/motor/db) and return restore map."""
    saved: dict[str, object | None] = {}

    def _set_mod(name: str, module: object) -> None:
        if name not in saved:
            saved[name] = sys.modules.get(name)
        sys.modules[name] = module  # type: ignore[assignment]

    if "aiohttp" not in sys.modules:
        _set_mod("aiohttp", _install_fake_aiohttp_module())

    if "pytz" not in sys.modules:
        try:
            import pytz  # noqa: F401
        except ImportError:
            pytz_mod = types.ModuleType("pytz")
            pytz_mod.timezone = lambda name: None
            _set_mod("pytz", pytz_mod)

    # Pyrogram stubs
    pyrogram_mod = types.ModuleType("pyrogram")
    enums_mod = types.ModuleType("pyrogram.enums")
    types_mod = types.ModuleType("pyrogram.types")
    errors_mod = types.ModuleType("pyrogram.errors")
    bad_req_mod = types.ModuleType("pyrogram.errors.exceptions.bad_request_400")
    exc_pkg = types.ModuleType("pyrogram.errors.exceptions")

    class ChatType:
        PRIVATE = "private"
        GROUP = "group"
        SUPERGROUP = "supergroup"
        CHANNEL = "channel"

    class ChatMemberStatus:
        ADMINISTRATOR = "administrator"
        OWNER = "owner"

    class ParseMode:
        HTML = "HTML"
        MARKDOWN = "Markdown"

    enums_mod.ChatType = ChatType
    enums_mod.ChatMemberStatus = ChatMemberStatus
    enums_mod.ParseMode = ParseMode

    class InlineKeyboardButton:
        def __init__(self, text: str, callback_data=None, url=None, web_app=None):
            self.text = text
            self.callback_data = callback_data
            self.url = url
            self.web_app = web_app

    class InlineKeyboardMarkup:
        def __init__(self, inline_keyboard):
            self.inline_keyboard = inline_keyboard

    class CallbackQuery:
        pass

    class InputMediaPhoto:
        def __init__(self, media, caption=None, parse_mode=None):
            self.media = media
            self.caption = caption
            self.parse_mode = parse_mode

    class ChatPermissions:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class WebAppInfo:
        def __init__(self, url: str):
            self.url = url

    types_mod.InlineKeyboardButton = InlineKeyboardButton
    types_mod.InlineKeyboardMarkup = InlineKeyboardMarkup
    types_mod.CallbackQuery = CallbackQuery
    types_mod.InputMediaPhoto = InputMediaPhoto
    types_mod.ChatPermissions = ChatPermissions
    types_mod.WebAppInfo = WebAppInfo

    class FloodWait(Exception):
        def __init__(self, value=1):
            self.value = value

    class UserIsBlocked(Exception):
        pass

    class MessageNotModified(Exception):
        pass

    class PeerIdInvalid(Exception):
        pass

    class UserNotParticipant(Exception):
        pass

    class MediaEmpty(Exception):
        pass

    class PhotoInvalidDimensions(Exception):
        pass

    class WebpageMediaEmpty(Exception):
        pass

    errors_mod.FloodWait = FloodWait
    errors_mod.UserIsBlocked = UserIsBlocked
    errors_mod.MessageNotModified = MessageNotModified
    errors_mod.PeerIdInvalid = PeerIdInvalid
    errors_mod.exceptions = exc_pkg
    bad_req_mod.UserNotParticipant = UserNotParticipant
    bad_req_mod.MediaEmpty = MediaEmpty
    bad_req_mod.PhotoInvalidDimensions = PhotoInvalidDimensions
    bad_req_mod.WebpageMediaEmpty = WebpageMediaEmpty

    class _Filter:
        def __and__(self, other):
            return self

        def __or__(self, other):
            return self

        def __invert__(self):
            return self

    filters_obj = SimpleNamespace(
        group=_Filter(),
        private=_Filter(),
        text=_Filter(),
        incoming=_Filter(),
        command=lambda *a, **kw: _Filter(),
        regex=lambda *a, **kw: _Filter(),
        user=lambda *a, **kw: _Filter(),
    )

    class StopPropagation(Exception):
        pass

    pyrogram_mod.Client = object
    pyrogram_mod.StopPropagation = StopPropagation
    pyrogram_mod.filters = filters_obj
    pyrogram_mod.enums = enums_mod
    pyrogram_mod.types = types_mod
    pyrogram_mod.errors = errors_mod

    _set_mod("pyrogram", pyrogram_mod)
    _set_mod("pyrogram.enums", enums_mod)
    _set_mod("pyrogram.types", types_mod)
    _set_mod("pyrogram.errors", errors_mod)
    _set_mod("pyrogram.errors.exceptions", exc_pkg)
    _set_mod("pyrogram.errors.exceptions.bad_request_400", bad_req_mod)

    # Base client stub
    base_mod = types.ModuleType("VLCBox.util.base_clients")

    class MainBot:
        @staticmethod
        def on_message(*args, **kwargs):
            return lambda fn: fn

        @staticmethod
        def on_callback_query(*args, **kwargs):
            return lambda fn: fn

    base_mod.MainBot = MainBot
    base_mod.CloneBot = MainBot
    _set_mod("VLCBox.util.base_clients", base_mod)

    # Script stub
    script_mod = types.ModuleType("Script")
    script_mod.script = SimpleNamespace(
        TMDB_TEMPLATE_TXT="<b>{title}</b> ({year}) ⭐ {rating}",
        I_CUDNT="Could not find {0}",
        CUDNT_FND="Did you mean {0}?",
        NORSLTS="No results: {0} {1} {2}",
        OLD_ALRT_TXT="Expired {0}",
        TOP_ALRT_MSG="Checking...",
        MVE_NT_FND="Not found",
        ALRT_TXT="Not yours {0}",
        CLONE_TXT="Clone",
        ALL_FILTERS="Filters {0}",
        GFILTER_TXT="GFilter",
        SUBSCRIPTION_TXT="Sub {0} {1} {2} {3}",
        MANUELFILTER_TXT="Manual",
        BUTTON_TXT="Btn",
        AUTOFILTER_TXT="Auto",
        CONNECTION_TXT="Conn",
        ADMIN_TXT="Admin",
        FILE_STORE_TXT="Store",
        RENAME_TXT="Rename",
        STREAM_TXT="Stream",
        EXTRAMOD_TXT="Extra {0} {1}",
        TELE_TXT="Tele",
        SHARE_TXT="Share",
        SONG_TXT="Song",
        SOCIAL_DL_TXT="Social",
        STICKER_TXT="Sticker",
        TAMIL_INFO="ta",
        ENGLISH_INFO="en",
        HINDI_INFO="hi",
        TELUGU_INFO="te",
        MALAYALAM_INFO="ml",
        URDU_INFO="ur",
        BANGLADESH_INFO="bn",
        KANNADA_INFO="kn",
        GUJARATI_INFO="gu",
        START_TXT="Start {0} {1} {2}",
        REQINFO="req",
        SELECT="sel",
        SINFO="sinfo",
    )
    _set_mod("Script", script_mod)

    # Database stubs (prevent live MongoClient / motor usage)
    db_pkg = types.ModuleType("database")
    db_pkg.__path__ = [str(ROOT / "database")]
    _set_mod("database", db_pkg)

    users_db = types.ModuleType("database.users_chats_db")
    users_db.db = SimpleNamespace()
    _set_mod("database.users_chats_db", users_db)

    ia_db = types.ModuleType("database.ia_filterdb")
    ia_db.col = MagicMock()
    ia_db.sec_col = MagicMock()
    ia_db.db = MagicMock()
    ia_db.sec_db = MagicMock()
    ia_db.get_file_details = AsyncMock(return_value=None)
    ia_db.get_search_results = AsyncMock(return_value=([], "", 0))
    ia_db.get_bad_files = AsyncMock(return_value=([], 0))
    _set_mod("database.ia_filterdb", ia_db)

    filters_db = types.ModuleType("database.filters_mdb")
    filters_db.del_all = AsyncMock()
    filters_db.find_filter = AsyncMock(return_value=(None, None, None, None))
    filters_db.get_filters = AsyncMock(return_value=[])
    _set_mod("database.filters_mdb", filters_db)

    conn_db = types.ModuleType("database.connections_mdb")
    conn_db.mydb = MagicMock()
    conn_db.active_connection = AsyncMock(return_value=None)
    conn_db.all_connections = AsyncMock(return_value=[])
    conn_db.delete_connection = AsyncMock()
    conn_db.if_active = AsyncMock()
    conn_db.make_active = AsyncMock()
    conn_db.make_inactive = AsyncMock()
    _set_mod("database.connections_mdb", conn_db)

    gfilters_db = types.ModuleType("database.gfilters_mdb")
    gfilters_db.find_gfilter = AsyncMock(return_value=(None, None, None, None))
    gfilters_db.get_gfilters = AsyncMock(return_value=[])
    gfilters_db.del_allg = AsyncMock()
    _set_mod("database.gfilters_mdb", gfilters_db)

    # Utils stub
    utils_mod = types.ModuleType("utils")
    utils_mod.get_size = lambda s: f"{int(s) // (1024 * 1024)}MB"
    utils_mod.is_subscribed = AsyncMock(return_value=True)
    utils_mod.pub_is_subscribed = AsyncMock(return_value=[])
    utils_mod.get_poster = AsyncMock(return_value=None)
    utils_mod.search_gagala = AsyncMock(return_value=[])
    utils_mod.temp = SimpleNamespace(
        U_NAME="VLCBoxTestBot",
        B_NAME="VLCBox",
        GETALL={},
        SHORT={},
        IMDB_CAP={},
    )
    utils_mod.get_settings = AsyncMock(
        return_value={
            "button": True,
            "file_secure": False,
            "tmdb": True,
            "spell_check": True,
            "welcome": True,
            "auto_delete": False,
            "auto_ffilter": True,
            "max_btn": True,
            "is_shortlink": False,
            "fsub": None,
        }
    )
    utils_mod.save_group_settings = AsyncMock()
    utils_mod.get_shortlink = AsyncMock(return_value="https://short.test/1")
    utils_mod.get_tutorial = AsyncMock(return_value="https://t.me/tut")
    utils_mod.send_all = AsyncMock()
    utils_mod.get_cap = AsyncMock(return_value="caption")
    utils_mod.extract_user = lambda m: (getattr(m.from_user, "id", 1), "user")
    utils_mod.get_file_id = lambda m: None
    utils_mod.last_online = lambda u: "recently"
    _set_mod("utils", utils_mod)

    # Request manager & file_properties stubs
    req_mod = types.ModuleType("VLCBox.request_manager")
    req_mod.UNAUTHORIZED_ALERT = "Unauthorized"
    req_mod.build_request_file_callback = lambda q: f"request_file#{q[:20]}"
    req_mod.is_authorized_admin = lambda u: False
    req_mod.request_manager = SimpleNamespace(submit_request=AsyncMock())
    req_mod.resolve_request_file_query = lambda p: p
    _set_mod("VLCBox.request_manager", req_mod)

    fp_mod = types.ModuleType("VLCBox.util.file_properties")
    fp_mod.get_name = lambda m: "file.mkv"
    fp_mod.get_hash = lambda m: "abcdef"
    fp_mod.get_media_file_size = lambda m: 1024
    _set_mod("VLCBox.util.file_properties", fp_mod)

    # plugins package namespace
    plugins_pkg = types.ModuleType("plugins")
    plugins_pkg.__path__ = [str(ROOT / "plugins")]
    _set_mod("plugins", plugins_pkg)

    return saved


def _restore_modules(saved: dict[str, object | None]) -> None:
    for name, orig in saved.items():
        if orig is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = orig  # type: ignore[assignment]


class StreamingAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_message_draft_success_endpoint_and_payload(self):
        fake_session = _FakeSession(lambda url, kw: _FakeResponse(200, {"ok": True, "result": True}))
        adapter = TelegramBotAPIStreamingAdapter(
            bot_token="123456:ABCDEF_fake_token_value_12345",
            session=fake_session,
        )

        res = await adapter.send_message_draft(
            chat_id=99887766,
            draft_id=42,
            text="Searching the VLCBOX catalogue...",
        )

        self.assertTrue(res.ok)
        self.assertEqual(res.attempts, 1)
        self.assertEqual(len(fake_session.calls), 1)
        call = fake_session.calls[0]
        self.assertEqual(
            call["url"],
            "https://api.telegram.org/bot123456:ABCDEF_fake_token_value_12345/sendMessageDraft",
        )
        self.assertEqual(
            call["json"],
            {
                "chat_id": 99887766,
                "draft_id": 42,
                "text": "Searching the VLCBOX catalogue...",
            },
        )
        self.assertNotIn("can_stop", call["json"])
        self.assertNotIn("keep_on_stop", call["json"])

    async def test_session_reused_across_multiple_updates(self):
        fake_session = _FakeSession(lambda url, kw: _FakeResponse(200, {"ok": True, "result": True}))
        provider = AsyncMock(return_value=fake_session)
        adapter = TelegramBotAPIStreamingAdapter(
            bot_token="123456:ABCDEF_fake_token_value_12345",
            session_provider=provider,
        )

        r1 = await adapter.send_message_draft(chat_id=555, draft_id=7, text="Step 1")
        r2 = await adapter.send_message_draft(chat_id=555, draft_id=7, text="Step 2")

        self.assertTrue(r1.ok and r2.ok)
        self.assertEqual(len(fake_session.calls), 2)
        self.assertEqual(fake_session.calls[0]["json"]["draft_id"], 7)
        self.assertEqual(fake_session.calls[1]["json"]["draft_id"], 7)

    async def test_validation_rejects_zero_draft_id_and_group_chat_id(self):
        fake_session = _FakeSession(lambda url, kw: _FakeResponse(200, {"ok": True, "result": True}))
        adapter = TelegramBotAPIStreamingAdapter(
            bot_token="123456:ABCDEF_fake_token_value_12345",
            session=fake_session,
        )

        r_zero = await adapter.send_message_draft(chat_id=123, draft_id=0, text="Hello")
        r_huge = await adapter.send_message_draft(chat_id=123, draft_id=MAX_DRAFT_ID + 1, text="Hello")
        r_grp = await adapter.send_message_draft(chat_id=-100123456, draft_id=1, text="Hello")
        r_tok = await TelegramBotAPIStreamingAdapter(bot_token="", session=fake_session).send_message_draft(
            chat_id=123, draft_id=1, text="Hello"
        )

        self.assertFalse(r_zero.ok)
        self.assertFalse(r_huge.ok)
        self.assertFalse(r_grp.ok)
        self.assertFalse(r_tok.ok)
        self.assertEqual(len(fake_session.calls), 0)

    async def test_token_redacted_and_permanent_4xx_does_not_retry(self):
        token = "123456:ABCDEF_secret_token_xyz123"
        fake_session = _FakeSession(
            lambda url, kw: _FakeResponse(
                401,
                {"ok": False, "error_code": 401, "description": f"Unauthorized bot{token}"},
            )
        )
        adapter = TelegramBotAPIStreamingAdapter(
            bot_token=token,
            max_retries=2,
            session=fake_session,
        )

        with self.assertLogs("VLCBox.telegram.streaming", level=logging.WARNING) as cm:
            res = await adapter.send_message_draft(chat_id=123, draft_id=9, text="Test")

        self.assertFalse(res.ok)
        self.assertEqual(res.error_code, 401)
        self.assertEqual(len(fake_session.calls), 1)
        self.assertNotIn(token, res.description)
        self.assertNotIn(token, repr(adapter))
        self.assertTrue(all(token not in line for line in cm.output))
        self.assertIn("[REDACTED_TOKEN]", scrub_bot_token(f"https://api.telegram.org/bot{token}/sendMessageDraft", token))

    async def test_transient_5xx_and_429_retry_with_bounded_retries(self):
        responses = [
            _FakeResponse(429, {"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 0.01}}),
            _FakeResponse(503, {"ok": False, "error_code": 503, "description": "Service Unavailable"}),
            _FakeResponse(200, {"ok": True, "result": True}),
        ]
        fake_session = _FakeSession(lambda url, kw: responses.pop(0))
        adapter = TelegramBotAPIStreamingAdapter(
            bot_token="123456:ABCDEF_fake_token_value_12345",
            max_retries=2,
            session=fake_session,
        )

        with patch("VLCBox.telegram.streaming.asyncio.sleep", new=AsyncMock()) as sleep_mock:
            res = await adapter.send_message_draft(chat_id=777, draft_id=11, text="Working...")

        self.assertTrue(res.ok)
        self.assertEqual(res.attempts, 3)
        self.assertEqual(len(fake_session.calls), 3)
        self.assertGreaterEqual(sleep_mock.await_count, 2)

    async def test_timeout_handling_returns_failure_safely(self):
        class _SlowResponse:
            async def __aenter__(self):
                await asyncio.sleep(1.0)
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

        fake_session = _FakeSession(lambda url, kw: _SlowResponse())
        adapter = TelegramBotAPIStreamingAdapter(
            bot_token="123456:ABCDEF_fake_token_value_12345",
            request_timeout=0.05,
            max_retries=1,
            session=fake_session,
        )

        res = await adapter.send_message_draft(chat_id=777, draft_id=12, text="Slow...")
        self.assertFalse(res.ok)
        self.assertEqual(res.description, "request timeout")
        self.assertEqual(len(fake_session.calls), 2)

    def test_text_sanitization_and_html_safety(self):
        self.assertEqual(sanitize_draft_text(None, allow_empty=True), ("", None))
        self.assertEqual(sanitize_draft_text("", allow_empty=True), ("", None))
        self.assertEqual(sanitize_draft_text("   ", allow_empty=False), (None, None))

        oversized = "A" * (MAX_DRAFT_TEXT_LENGTH + 200)
        norm, mode = sanitize_draft_text(oversized, allow_empty=False)
        self.assertIsNotNone(norm)
        self.assertLessEqual(len(norm), MAX_DRAFT_TEXT_LENGTH)
        self.assertIsNone(mode)

        broken_html = "<b>Unclosed bold " + escape_html("<script>")
        norm_html, mode_html = sanitize_draft_text(broken_html, parse_mode="HTML", allow_empty=False)
        self.assertIsNone(mode_html)
        self.assertNotIn("<b>", norm_html)

        self.assertFalse(is_private_chat(-10012345))
        self.assertFalse(is_private_chat(0))
        self.assertFalse(is_private_chat(123, "group"))
        self.assertTrue(is_private_chat(123, "private"))


class StreamingManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_operations_have_unique_nonzero_draft_ids_and_cleanup(self):
        sent_calls = []

        async def _send_draft(**kwargs):
            sent_calls.append(kwargs)
            return SendMessageDraftResult(ok=True, status_code=200, attempts=1)

        adapter = SimpleNamespace(send_message_draft=_send_draft, close=AsyncMock())
        manager = StreamingReplyManager(
            adapter=adapter,
            min_update_interval=0.0,
            enabled_fn=lambda: True,
        )

        d1 = await manager.start(1001, "op-a", "Search A", chat_type="private")
        d2 = await manager.start(1001, "op-b", "Search B", chat_type="private")
        d3 = await manager.start(2002, "op-c", "Search C", chat_type="private")

        self.assertTrue(d1 and d2 and d3)
        self.assertNotEqual(d1, 0)
        self.assertNotEqual(d1, d2)
        self.assertEqual(manager.active_operation_count, 3)

        await manager.update(1001, "op-a", "Step A2")
        await asyncio.sleep(0.01)

        drafts_for_a = [c["draft_id"] for c in sent_calls if c["text"] in ("Search A", "Step A2")]
        self.assertEqual(drafts_for_a, [d1, d1])

        await manager.finish(1001, "op-a", send_final_fn=AsyncMock(return_value="done-a"))
        await manager.cancel(1001, "op-b")
        await manager.finish(2002, "op-c", send_final_fn=AsyncMock(return_value="done-c"))

        self.assertEqual(manager.active_operation_count, 0)
        self.assertEqual(manager._active_draft_ids, {})

    async def test_throttling_coalescing_duplicate_suppression_and_no_post_finish_updates(self):
        sent_texts: list[str] = []
        now_val = [100.0]

        async def _send_draft(**kwargs):
            sent_texts.append(kwargs["text"])
            return SendMessageDraftResult(ok=True, status_code=200, attempts=1)

        adapter = SimpleNamespace(send_message_draft=_send_draft, close=AsyncMock())
        manager = StreamingReplyManager(
            adapter=adapter,
            min_update_interval=0.1,
            enabled_fn=lambda: True,
            time_fn=lambda: now_val[0],
        )

        await manager.start(500, "op1", "Initial", chat_type="private")
        # Duplicate update suppressed
        dup_ok = await manager.update(500, "op1", "Initial")
        self.assertFalse(dup_ok)

        # Rapid updates coalesced while throttled
        await manager.update(500, "op1", "Intermediate (dropped)")
        await manager.update(500, "op1", "Coalesced latest")

        now_val[0] = 100.2
        await asyncio.sleep(0.15)
        self.assertEqual(sent_texts, ["Initial", "Coalesced latest"])

        final_fn = AsyncMock(return_value="FINAL")
        res = await manager.finish(500, "op1", send_final_fn=final_fn)
        self.assertEqual(res, "FINAL")
        final_fn.assert_awaited_once()

        # No draft updates allowed after finish
        after_ok = await manager.update(500, "op1", "Too late")
        self.assertFalse(after_ok)
        await asyncio.sleep(0.05)
        self.assertEqual(sent_texts, ["Initial", "Coalesced latest"])

    async def test_slow_bot_api_request_does_not_block_final_response(self):
        cancelled = asyncio.Event()

        async def _very_slow_draft(**kwargs):
            try:
                await asyncio.sleep(10.0)
                return SendMessageDraftResult(ok=True, status_code=200, attempts=1)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        adapter = SimpleNamespace(send_message_draft=_very_slow_draft, close=AsyncMock())
        manager = StreamingReplyManager(
            adapter=adapter,
            min_update_interval=0.0,
            enabled_fn=lambda: True,
        )

        await manager.start(901, "slow-op", "Searching...", chat_type="private")
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        final_result = await manager.finish(901, "slow-op", send_final_fn=AsyncMock(return_value="PERMANENT"))
        elapsed = loop.time() - t0

        self.assertEqual(final_result, "PERMANENT")
        self.assertLess(elapsed, 0.5)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(manager.active_operation_count, 0)

    async def test_bounded_registry_and_aclose(self):
        adapter = SimpleNamespace(
            send_message_draft=AsyncMock(return_value=SendMessageDraftResult(ok=True)),
            close=AsyncMock(),
        )
        manager = StreamingReplyManager(
            adapter=adapter,
            min_update_interval=1.0,
            max_active_operations=3,
            enabled_fn=lambda: True,
        )

        for idx in range(5):
            await manager.start(100 + idx, f"op-{idx}", f"Text {idx}", chat_type="private")

        self.assertLessEqual(manager.active_operation_count, 3)
        await manager.aclose()
        self.assertEqual(manager.active_operation_count, 0)
        adapter.close.assert_awaited_once()


class SearchAndMetadataIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.saved_modules = _install_plugin_test_stubs()
        self.addCleanup(_restore_modules, self.saved_modules)
        import info
        self.info = info
        self._orig_stream_flag = getattr(info, "STREAMING_REPLY_ENABLED", False)
        self._orig_rich_flag = getattr(info, "ENABLE_RICH_MESSAGES", True)
        self._orig_pm_search = getattr(info, "PM_SEARCH", True)
        self._orig_tmdb = getattr(info, "TMDB", True)

        import plugins.pm_filter as pm_filter
        import plugins.misc as misc
        self.pm_filter = importlib.reload(pm_filter)
        self.misc = importlib.reload(misc)

    def tearDown(self):
        self.info.STREAMING_REPLY_ENABLED = self._orig_stream_flag
        self.info.ENABLE_RICH_MESSAGES = self._orig_rich_flag
        self.info.PM_SEARCH = self._orig_pm_search
        self.info.TMDB = self._orig_tmdb

    def _make_message(self, *, chat_id: int, chat_type: str, text: str, msg_id: int = 10):
        msg = MagicMock()
        msg.id = msg_id
        msg.text = text
        msg.chat = SimpleNamespace(id=chat_id, type=chat_type, title="Test Group" if chat_id < 0 else None)
        msg.from_user = SimpleNamespace(id=abs(chat_id), first_name="Tester", mention="<a href='tg://user?id=1'>Tester</a>")
        msg.reply_text = AsyncMock(return_value=SimpleNamespace(id=701, edit_text=AsyncMock(), delete=AsyncMock()))
        msg.reply = AsyncMock(return_value=SimpleNamespace(id=702, edit=AsyncMock(), delete=AsyncMock()))
        msg.reply_photo = AsyncMock(return_value=SimpleNamespace(id=703))
        return msg

    async def test_private_movie_search_uses_streaming_when_enabled_and_preserves_keyboard(self):
        self.info.STREAMING_REPLY_ENABLED = True
        self.info.ENABLE_RICH_MESSAGES = False
        self.info.PM_SEARCH = True

        draft_calls = []
        async def _send_draft(**kwargs):
            draft_calls.append(kwargs)
            return SendMessageDraftResult(ok=True, status_code=200, attempts=1)

        manager = StreamingReplyManager(
            adapter=SimpleNamespace(send_message_draft=_send_draft, close=AsyncMock()),
            min_update_interval=0.0,
            enabled_fn=lambda: self.info.STREAMING_REPLY_ENABLED,
        )

        fake_files = [
            {"file_id": "FILE_1", "file_name": "@vlcbox Inception 2010 1080p.mkv", "file_size": 2_000_000_000},
            {"file_id": "FILE_2", "file_name": "@vlcbox Inception 2010 720p.mkv", "file_size": 1_000_000_000},
        ]
        bot = SimpleNamespace(
            send_message=AsyncMock(),
            get_users=AsyncMock(),
        )
        msg = self._make_message(chat_id=123456, chat_type="private", text="Inception", msg_id=44)

        with (
            patch.object(self.pm_filter, "get_streaming_manager", return_value=manager),
            patch.object(self.pm_filter, "is_rich_messages_enabled", return_value=False),
            patch.object(self.pm_filter, "get_search_results", AsyncMock(return_value=(fake_files, "", 2))),
            patch.object(self.pm_filter, "get_poster", AsyncMock(return_value=None)),
        ):
            await self.pm_filter.pm_text(bot, msg)

        # Legacy temporary "Searching For..." message was NOT sent; sendMessageDraft was used instead
        bot.send_message.assert_not_called()
        self.assertGreaterEqual(len(draft_calls), 1)
        self.assertEqual(draft_calls[0]["chat_id"], 123456)
        self.assertNotEqual(draft_calls[0]["draft_id"], 0)
        self.assertEqual(len({c["draft_id"] for c in draft_calls}), 1)
        self.assertIn("VLCBOX catalogue", draft_calls[0]["text"])

        # Permanent final message delivered with existing inline keyboard (Send All, Seasons, Episodes, Files)
        msg.reply_text.assert_awaited_once()
        markup = msg.reply_text.await_args.kwargs["reply_markup"]
        callbacks = [btn.callback_data for row in markup.inline_keyboard for btn in row]
        self.assertTrue(any(cb.startswith("sendfiles#") for cb in callbacks))
        self.assertTrue(any(cb.startswith("seasons#") for cb in callbacks))
        self.assertTrue(any(cb.startswith("episodes#") for cb in callbacks))
        self.assertTrue(any(cb == "file#FILE_1" for cb in callbacks))
        self.assertEqual(manager.active_operation_count, 0)

    async def test_private_series_search_uses_series_streaming_and_preserves_season_episode_buttons(self):
        self.info.STREAMING_REPLY_ENABLED = True
        self.info.ENABLE_RICH_MESSAGES = False
        self.info.PM_SEARCH = True

        draft_calls = []
        async def _send_draft(**kwargs):
            draft_calls.append(kwargs)
            return SendMessageDraftResult(ok=True, status_code=200, attempts=1)

        manager = StreamingReplyManager(
            adapter=SimpleNamespace(send_message_draft=_send_draft, close=AsyncMock()),
            min_update_interval=0.0,
            enabled_fn=lambda: self.info.STREAMING_REPLY_ENABLED,
        )

        fake_files = [
            {"file_id": "SER_1", "file_name": "@vlcbox Stranger Things S01E01 1080p.mkv", "file_size": 900_000_000},
        ]
        bot = SimpleNamespace(send_message=AsyncMock())
        msg = self._make_message(chat_id=654321, chat_type="private", text="Stranger Things Season 1", msg_id=88)

        with (
            patch.object(self.pm_filter, "get_streaming_manager", return_value=manager),
            patch.object(self.pm_filter, "is_rich_messages_enabled", return_value=False),
            patch.object(self.pm_filter, "get_search_results", AsyncMock(return_value=(fake_files, "", 1))),
            patch.object(self.pm_filter, "get_poster", AsyncMock(return_value=None)),
        ):
            await self.pm_filter.pm_text(bot, msg)

        self.assertGreaterEqual(len(draft_calls), 1)
        self.assertTrue(any("series" in c["text"].lower() for c in draft_calls))
        msg.reply_text.assert_awaited_once()
        markup = msg.reply_text.await_args.kwargs["reply_markup"]
        callbacks = [btn.callback_data for row in markup.inline_keyboard for btn in row]
        self.assertTrue(any(cb.startswith("seasons#") for cb in callbacks))
        self.assertTrue(any(cb.startswith("episodes#") for cb in callbacks))
        self.assertEqual(manager.active_operation_count, 0)

    async def test_group_search_never_calls_send_message_draft(self):
        self.info.STREAMING_REPLY_ENABLED = True
        self.info.ENABLE_RICH_MESSAGES = False

        draft_calls = []
        manager = StreamingReplyManager(
            adapter=SimpleNamespace(
                send_message_draft=AsyncMock(side_effect=lambda **kw: draft_calls.append(kw)),
                close=AsyncMock(),
            ),
            enabled_fn=lambda: True,
        )
        fake_files = [{"file_id": "GRP_1", "file_name": "@vlcbox Avatar 2009.mkv", "file_size": 1_500_000_000}]
        client = SimpleNamespace(send_message=AsyncMock())
        msg = self._make_message(chat_id=-100999888777, chat_type="supergroup", text="Avatar", msg_id=55)

        with (
            patch.object(self.pm_filter, "get_streaming_manager", return_value=manager),
            patch.object(self.pm_filter, "is_rich_messages_enabled", return_value=False),
            patch.object(self.pm_filter, "manual_filters", AsyncMock(return_value=False)),
            patch.object(self.pm_filter, "get_search_results", AsyncMock(return_value=(fake_files, "", 1))),
            patch.object(self.pm_filter, "get_poster", AsyncMock(return_value=None)),
        ):
            await self.pm_filter.give_filter(client, msg)

        self.assertEqual(draft_calls, [])
        msg.reply_text.assert_awaited_once()
        msg.reply_text.return_value.edit_text.assert_awaited_once()

    async def test_feature_disabled_preserves_legacy_private_search_flow(self):
        self.info.STREAMING_REPLY_ENABLED = False
        self.info.ENABLE_RICH_MESSAGES = False
        self.info.PM_SEARCH = True

        draft_calls = []
        manager = StreamingReplyManager(
            adapter=SimpleNamespace(
                send_message_draft=AsyncMock(side_effect=lambda **kw: draft_calls.append(kw)),
                close=AsyncMock(),
            ),
            enabled_fn=lambda: self.info.STREAMING_REPLY_ENABLED,
        )

        fake_files = [{"file_id": "LEG_1", "file_name": "@vlcbox Interstellar 2014.mkv", "file_size": 1_200_000_000}]
        legacy_reply_msg = SimpleNamespace(id=321, edit_text=AsyncMock(), delete=AsyncMock())
        bot = SimpleNamespace(send_message=AsyncMock(return_value=legacy_reply_msg))
        msg = self._make_message(chat_id=444555, chat_type="private", text="Interstellar", msg_id=77)

        with (
            patch.object(self.pm_filter, "get_streaming_manager", return_value=manager),
            patch.object(self.pm_filter, "is_rich_messages_enabled", return_value=False),
            patch.object(self.pm_filter, "get_search_results", AsyncMock(return_value=(fake_files, "", 1))),
            patch.object(self.pm_filter, "get_poster", AsyncMock(return_value=None)),
        ):
            await self.pm_filter.pm_text(bot, msg)

        self.assertEqual(draft_calls, [])
        bot.send_message.assert_awaited_once()
        legacy_reply_msg.edit_text.assert_awaited_once()

    async def test_streaming_api_failure_falls_back_safely_without_breaking_search(self):
        self.info.STREAMING_REPLY_ENABLED = True
        self.info.ENABLE_RICH_MESSAGES = False
        self.info.PM_SEARCH = True

        failing_adapter = SimpleNamespace(
            send_message_draft=AsyncMock(return_value=SendMessageDraftResult(ok=False, error_code=500, description="boom")),
            close=AsyncMock(),
        )
        manager = StreamingReplyManager(
            adapter=failing_adapter,
            min_update_interval=0.0,
            enabled_fn=lambda: True,
        )

        fake_files = [{"file_id": "OK_1", "file_name": "@vlcbox Dune 2021.mkv", "file_size": 1_800_000_000}]
        bot = SimpleNamespace(send_message=AsyncMock())
        msg = self._make_message(chat_id=888999, chat_type="private", text="Dune", msg_id=91)

        with (
            patch.object(self.pm_filter, "get_streaming_manager", return_value=manager),
            patch.object(self.pm_filter, "is_rich_messages_enabled", return_value=False),
            patch.object(self.pm_filter, "get_search_results", AsyncMock(return_value=(fake_files, "", 1))),
            patch.object(self.pm_filter, "get_poster", AsyncMock(return_value=None)),
        ):
            await self.pm_filter.pm_text(bot, msg)

        msg.reply_text.assert_awaited_once()
        self.assertEqual(manager.active_operation_count, 0)

    async def test_private_metadata_lookup_imdb_streams_when_enabled(self):
        self.info.STREAMING_REPLY_ENABLED = True

        draft_calls = []
        async def _send_draft(**kwargs):
            draft_calls.append(kwargs)
            return SendMessageDraftResult(ok=True, status_code=200, attempts=1)

        manager = StreamingReplyManager(
            adapter=SimpleNamespace(send_message_draft=_send_draft, close=AsyncMock()),
            min_update_interval=0.0,
            enabled_fn=lambda: self.info.STREAMING_REPLY_ENABLED,
        )
        client = SimpleNamespace()
        msg = self._make_message(chat_id=112233, chat_type="private", text="/imdb Matrix", msg_id=12)

        with (
            patch.object(self.misc, "get_streaming_manager", return_value=manager),
            patch.object(
                self.misc,
                "get_poster",
                AsyncMock(return_value=[{"id": 603, "title": "The Matrix", "release_date": "1999-03-30"}]),
            ),
        ):
            await self.misc.imdb_search(client, msg)

        self.assertGreaterEqual(len(draft_calls), 1)
        self.assertIn("TMDB metadata", draft_calls[0]["text"])
        msg.reply.assert_awaited_once()
        self.assertEqual(msg.reply.await_args.args[0], "Here is what i found on TMDB")
        self.assertEqual(manager.active_operation_count, 0)

    async def test_private_search_with_rich_messages_enabled_and_concurrent_users(self):
        self.info.STREAMING_REPLY_ENABLED = True
        self.info.ENABLE_RICH_MESSAGES = True
        self.info.PM_SEARCH = True

        draft_calls = []
        async def _send_draft(**kwargs):
            draft_calls.append(kwargs)
            return SendMessageDraftResult(ok=True, status_code=200, attempts=1)

        manager = StreamingReplyManager(
            adapter=SimpleNamespace(send_message_draft=_send_draft, close=AsyncMock()),
            min_update_interval=0.0,
            enabled_fn=lambda: self.info.STREAMING_REPLY_ENABLED,
        )

        fake_files = [{"file_id": "R_1", "file_name": "@vlcbox Tenet 2020.mkv", "file_size": 1_500_000_000}]
        bot = SimpleNamespace(send_message=AsyncMock())
        msg1 = self._make_message(chat_id=101010, chat_type="private", text="Tenet", msg_id=1)
        msg2 = self._make_message(chat_id=202020, chat_type="private", text="Tenet S01", msg_id=2)

        with (
            patch.object(self.pm_filter, "get_streaming_manager", return_value=manager),
            patch.object(self.pm_filter, "get_search_results", AsyncMock(return_value=(fake_files, "", 1))),
            patch.object(self.pm_filter, "get_poster", AsyncMock(return_value=None)),
            patch.object(self.pm_filter, "send_rich_message", AsyncMock(return_value={"message_id": 999})) as rich_mock,
            patch.object(self.pm_filter, "delete_message_safe", AsyncMock()) as del_mock,
        ):
            await asyncio.gather(
                self.pm_filter.pm_text(bot, msg1),
                self.pm_filter.pm_text(bot, msg2),
            )

        self.assertEqual(rich_mock.await_count, 2)
        del_mock.assert_not_awaited()
        chat_drafts = {c["chat_id"]: c["draft_id"] for c in draft_calls}
        self.assertEqual(set(chat_drafts.keys()), {101010, 202020})
        self.assertTrue(all(did > 0 for did in chat_drafts.values()))
        self.assertEqual(manager.active_operation_count, 0)

    async def test_final_message_failure_cleans_up_streaming_state(self):
        self.info.STREAMING_REPLY_ENABLED = True
        self.info.ENABLE_RICH_MESSAGES = False
        self.info.PM_SEARCH = True

        manager = StreamingReplyManager(
            adapter=SimpleNamespace(
                send_message_draft=AsyncMock(return_value=SendMessageDraftResult(ok=True)),
                close=AsyncMock(),
            ),
            min_update_interval=0.0,
            enabled_fn=lambda: True,
        )
        fake_files = [{"file_id": "F_ERR", "file_name": "@vlcbox FailTest.mkv", "file_size": 500_000_000}]
        bot = SimpleNamespace(send_message=AsyncMock())
        msg = self._make_message(chat_id=313131, chat_type="private", text="FailTest", msg_id=5)
        msg.reply_text = AsyncMock(side_effect=RuntimeError("Telegram delivery failed"))

        with (
            patch.object(self.pm_filter, "get_streaming_manager", return_value=manager),
            patch.object(self.pm_filter, "is_rich_messages_enabled", return_value=False),
            patch.object(self.pm_filter, "get_search_results", AsyncMock(return_value=(fake_files, "", 1))),
            patch.object(self.pm_filter, "get_poster", AsyncMock(return_value=None)),
        ):
            with self.assertRaises(RuntimeError):
                await self.pm_filter.pm_text(bot, msg)

        self.assertEqual(manager.active_operation_count, 0)
        self.assertEqual(manager._active_draft_ids, {})


class RegressionWiringTests(unittest.TestCase):
    def test_production_modules_syntax_valid(self):
        files_to_check = [
            ROOT / "info.py",
            ROOT / "bot.py",
            ROOT / "VLCBox" / "telegram" / "__init__.py",
            ROOT / "VLCBox" / "telegram" / "streaming.py",
            ROOT / "plugins" / "pm_filter.py",
            ROOT / "plugins" / "misc.py",
            ROOT / "plugins" / "commands.py",
            ROOT / "plugins" / "route.py",
            ROOT / "CloneVLCBox" / "pm_filter.py",
        ]
        for path in files_to_check:
            ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    def test_rich_messages_and_downloader_modules_functional(self):
        saved = _install_plugin_test_stubs()
        try:
            from VLCBox.downloader.progress import format_bytes, format_duration
            from VLCBox.util.rich_message import build_rich_message, bold, paragraph
            from VLCBox.util.rich_templates import build_start_rich_message

            self.assertEqual(format_bytes(1024), "1.00 KB")
            self.assertEqual(format_duration(65), "1:05")
            rm = build_rich_message([paragraph([bold("Test")])])
            self.assertIn("blocks", rm)
            start_rm = build_start_rich_message(
                SimpleNamespace(id=1, first_name="User"),
                None,
                "VLCBoxBot",
                chnl_lnk="https://t.me/vlcbox",
                grp_lnk="https://t.me/group",
                support_chat="support",
            )
            self.assertIn("blocks", start_rm)
        finally:
            _restore_modules(saved)

    def test_protected_systems_and_feature_flags_preserved(self):
        info_src = (ROOT / "info.py").read_text(encoding="utf-8")
        self.assertIn("STREAMING_REPLY_ENABLED", info_src)
        self.assertIn("ENABLE_RICH_MESSAGES", info_src)
        self.assertIn("STREAM_MODE", info_src)

        import info
        self.assertFalse(info.STREAMING_REPLY_ENABLED)

        pm_src = (ROOT / "plugins" / "pm_filter.py").read_text(encoding="utf-8")
        for expected in (
            "pub_is_subscribed",
            "is_subscribed",
            "get_shortlink",
            "seasons_cb_handler",
            "filter_seasons_cb_handler",
            "episodes_cb_handler",
            "filter_episodes_cb_handler",
            "generate_stream_link",
            "request_file",
            "send_rich_message",
        ):
            self.assertIn(expected, pm_src)

        cmd_src = (ROOT / "plugins" / "commands.py").read_text(encoding="utf-8")
        for expected in (
            "_send_verify_prompt",
            "_send_shortlink_delivery",
            "give_premium_cmd_handler",
            "fsub",
            "requests",
        ):
            self.assertIn(expected, cmd_src)

        # Ensure CloneVLCBox, downloader progress, and /watch route were not altered to call sendMessageDraft
        for untouched in (
            ROOT / "CloneVLCBox" / "pm_filter.py",
            ROOT / "VLCBox" / "downloader" / "progress.py",
            ROOT / "VLCBox" / "downloader" / "manager.py",
            ROOT / "plugins" / "Extra" / "yt_dl.py",
            ROOT / "plugins" / "route.py",
            ROOT / "VLCBox" / "util" / "custom_dl.py",
            ROOT / "VLCBox" / "util" / "rich_message.py",
        ):
            self.assertNotIn("sendMessageDraft", untouched.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
