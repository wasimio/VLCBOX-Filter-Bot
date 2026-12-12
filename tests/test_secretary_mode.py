"""Automated unit, integration, and regression tests for VLCBOX Secretary Mode."""

from __future__ import annotations

import asyncio
import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from VLCBox.secretary.parser import MAX_INPUT_LENGTH, parse_intent
from VLCBox.secretary.matcher import (
    assess_matches,
    extract_file_metadata,
    filter_series_files,
    normalize_title,
    search_catalogue,
)
from VLCBox.secretary.state import SecretaryStateStore
from VLCBox.secretary.delivery import (
    AccessCheckResult,
    check_user_access,
    deliver_catalogue_file,
)
from VLCBox.secretary.service import SecretaryService, is_secretary_mode_enabled


def _install_runtime_stubs() -> dict[str, object | None]:
    """Install lightweight stubs for optional runtime deps so modules can be imported in unit tests."""
    saved: dict[str, object | None] = {}

    def _set_mod(name: str, mod: object) -> None:
        if name not in saved:
            saved[name] = sys.modules.get(name)
        sys.modules[name] = mod  # type: ignore[assignment]

    if "aiohttp" not in sys.modules:
        aiohttp_mod = types.ModuleType("aiohttp")

        class ClientTimeout:
            def __init__(self, total=None):
                self.total = total

        class ClientError(Exception):
            pass

        class ClientSession:
            def __init__(self, timeout=None):
                self.timeout = timeout

            async def close(self):
                pass

        aiohttp_mod.ClientTimeout = ClientTimeout
        aiohttp_mod.ClientError = ClientError
        aiohttp_mod.ClientSession = ClientSession
        _set_mod("aiohttp", aiohttp_mod)

    for pkg_name in ("pytz", "bs4", "shortzy", "motor", "motor.motor_asyncio"):
        if pkg_name not in sys.modules:
            m = types.ModuleType(pkg_name)
            if pkg_name == "pytz":
                m.timezone = lambda name: None
            elif pkg_name == "bs4":
                m.BeautifulSoup = object
            elif pkg_name == "shortzy":
                m.Shortzy = object
            elif pkg_name == "motor":
                _set_mod("motor", m)
                continue
            elif pkg_name == "motor.motor_asyncio":
                class FakeMotorClient:
                    def __init__(self, *a, **kw):
                        pass

                    def __getitem__(self, key):
                        return SimpleNamespace(
                            users=SimpleNamespace(),
                            groups=SimpleNamespace(),
                            uersz=SimpleNamespace(),
                            clone_bots=SimpleNamespace(),
                            verified_users=SimpleNamespace(),
                            requests=SimpleNamespace(),
                            counters=SimpleNamespace(),
                            review_ratings=SimpleNamespace(),
                            review_pending=SimpleNamespace(),
                        )

                m.AsyncIOMotorClient = FakeMotorClient
                if "motor" in sys.modules:
                    sys.modules["motor"].motor_asyncio = m
            _set_mod(pkg_name, m)

    # Pyrogram stubs
    pyrogram_mod = types.ModuleType("pyrogram")
    enums_mod = types.ModuleType("pyrogram.enums")
    types_mod = types.ModuleType("pyrogram.types")
    errors_mod = types.ModuleType("pyrogram.errors")
    file_id_mod = types.ModuleType("pyrogram.file_id")

    class ChatType:
        PRIVATE = "private"
        GROUP = "group"
        SUPERGROUP = "supergroup"
        CHANNEL = "channel"

    class ChatMemberStatus:
        ADMINISTRATOR = "administrator"
        OWNER = "owner"
        BANNED = "banned"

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

    class Message:
        pass

    class InputMediaPhoto:
        def __init__(self, media, caption=None, parse_mode=None):
            self.media = media
            self.caption = caption

    class ChatPermissions:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class WebAppInfo:
        def __init__(self, url: str):
            self.url = url

    class ForceReply:
        def __init__(self, selective=True):
            self.selective = selective

    types_mod.InlineKeyboardButton = InlineKeyboardButton
    types_mod.InlineKeyboardMarkup = InlineKeyboardMarkup
    types_mod.CallbackQuery = CallbackQuery
    types_mod.Message = Message
    types_mod.InputMediaPhoto = InputMediaPhoto
    types_mod.ChatPermissions = ChatPermissions
    types_mod.WebAppInfo = WebAppInfo
    types_mod.ForceReply = ForceReply

    class FloodWait(Exception):
        def __init__(self, value=1):
            self.value = value

    class UserIsBlocked(Exception):
        pass

    class InputUserDeactivated(Exception):
        pass

    class PeerIdInvalid(Exception):
        pass

    class ChatWriteForbidden(Exception):
        pass

    class MessageNotModified(Exception):
        pass

    class UserNotParticipant(Exception):
        pass

    class MediaEmpty(Exception):
        pass

    errors_mod.FloodWait = FloodWait
    errors_mod.UserIsBlocked = UserIsBlocked
    errors_mod.InputUserDeactivated = InputUserDeactivated
    errors_mod.PeerIdInvalid = PeerIdInvalid
    errors_mod.ChatWriteForbidden = ChatWriteForbidden
    errors_mod.MessageNotModified = MessageNotModified
    errors_mod.UserNotParticipant = UserNotParticipant
    errors_mod.MediaEmpty = MediaEmpty

    class _Filter:
        def __and__(self, other):
            return self

        def __or__(self, other):
            return self

        def __invert__(self):
            return self

    class _Filters:
        private = _Filter()
        group = _Filter()
        text = _Filter()
        incoming = _Filter()

        def command(self, *a, **kw):
            return _Filter()

        def regex(self, *a, **kw):
            return _Filter()

        def user(self, *a, **kw):
            return _Filter()

        def create(self, *a, **kw):
            return _Filter()

    class StopPropagation(Exception):
        pass

    class Client:
        def __init__(self, *a, **kw):
            pass

        @classmethod
        def on_message(cls, *a, **kw):
            return lambda fn: fn

        @classmethod
        def on_callback_query(cls, *a, **kw):
            return lambda fn: fn

    file_id_mod.FileId = SimpleNamespace(decode=lambda x: SimpleNamespace(file_type=4, dc_id=1, media_id=1, access_hash=1))

    pyrogram_mod.Client = Client
    pyrogram_mod.StopPropagation = StopPropagation
    pyrogram_mod.enums = enums_mod
    pyrogram_mod.filters = _Filters()
    pyrogram_mod.types = types_mod
    pyrogram_mod.errors = errors_mod

    _set_mod("pyrogram", pyrogram_mod)
    _set_mod("pyrogram.enums", enums_mod)
    _set_mod("pyrogram.types", types_mod)
    _set_mod("pyrogram.errors", errors_mod)
    _set_mod("pyrogram.file_id", file_id_mod)

    # Stub database modules to avoid real MongoDB Atlas connections during unit tests
    if "database.users_chats_db" not in sys.modules:
        uc_mod = types.ModuleType("database.users_chats_db")
        uc_mod.db = SimpleNamespace(
            get_ban_status=AsyncMock(return_value={"is_banned": False, "ban_reason": ""}),
            is_user_exist=AsyncMock(return_value=True),
            add_user=AsyncMock(),
            has_premium_access=AsyncMock(return_value=False),
        )
        _set_mod("database.users_chats_db", uc_mod)

    if "database.connections_mdb" not in sys.modules:
        conn_mod = types.ModuleType("database.connections_mdb")
        conn_mod.active_connection = AsyncMock(return_value=None)
        _set_mod("database.connections_mdb", conn_mod)

    if "database.review_db" not in sys.modules:
        rev_mod = types.ModuleType("database.review_db")
        rev_mod.review_db = SimpleNamespace(get_pending=AsyncMock(return_value=None))
        _set_mod("database.review_db", rev_mod)

    # Stub database.ia_filterdb & database.request_db if not already loaded
    if "database.ia_filterdb" not in sys.modules:
        ia_mod = types.ModuleType("database.ia_filterdb")
        ia_mod.col = SimpleNamespace(find=lambda *a, **kw: [])
        ia_mod.sec_col = SimpleNamespace(find=lambda *a, **kw: [])
        ia_mod.get_search_results = AsyncMock(return_value=([], "", 0))
        ia_mod.get_file_details = AsyncMock(return_value=None)
        _set_mod("database.ia_filterdb", ia_mod)

    if "plugins" not in sys.modules:
        plugins_pkg = types.ModuleType("plugins")
        plugins_pkg.__path__ = [str(ROOT / "plugins")]
        _set_mod("plugins", plugins_pkg)

    if "VLCBox.util.base_clients" not in sys.modules:
        base_mod = types.ModuleType("VLCBox.util.base_clients")

        class MainBot:
            @staticmethod
            def on_callback_query(filt=None, group=0):
                def _dec(fn):
                    fn.handlers = getattr(fn, "handlers", [])
                    fn.handlers.append((("callback", filt), group))
                    return fn
                return _dec

            @staticmethod
            def on_message(filt=None, group=0):
                def _dec(fn):
                    fn.handlers = getattr(fn, "handlers", [])
                    fn.handlers.append((("message", filt), group))
                    return fn
                return _dec

        base_mod.MainBot = MainBot
        _set_mod("VLCBox.util.base_clients", base_mod)

    return saved


def _restore_modules(saved: dict[str, object | None]) -> None:
    sys.modules.pop("plugins.secretary", None)
    for name, orig in saved.items():
        if orig is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = orig  # type: ignore[assignment]


def _make_user(uid: int = 1001, first_name: str = "Alice", is_bot: bool = False):
    return SimpleNamespace(
        id=uid,
        first_name=first_name,
        username=f"user{uid}",
        mention=f"<a href='tg://user?id={uid}'>{first_name}</a>",
        is_bot=is_bot,
    )


def _make_message(
    text: str,
    *,
    uid: int = 1001,
    chat_id: int | None = None,
    chat_type: str = "private",
    msg_id: int = 10,
    is_bot: bool = False,
):
    cid = uid if chat_id is None else chat_id
    return SimpleNamespace(
        id=msg_id,
        text=text,
        chat=SimpleNamespace(id=cid, type=chat_type, title="Chat" if chat_type != "private" else None),
        from_user=_make_user(uid, is_bot=is_bot),
        reply_text=AsyncMock(),
    )


def _make_query(
    data: str,
    *,
    uid: int = 1001,
    chat_id: int | None = None,
    chat_type: str = "private",
    msg_id: int = 55,
):
    cid = uid if chat_id is None else chat_id
    msg = SimpleNamespace(
        id=msg_id,
        chat=SimpleNamespace(id=cid, type=chat_type),
        edit_text=AsyncMock(),
    )
    return SimpleNamespace(
        data=data,
        from_user=_make_user(uid),
        message=msg,
        answer=AsyncMock(),
    )


def _make_fake_client():
    client = SimpleNamespace()
    sent_counter = [100]

    async def _send_message(**kwargs):
        sent_counter[0] += 1
        return SimpleNamespace(id=sent_counter[0], **kwargs)

    async def _send_cached_media(**kwargs):
        sent_counter[0] += 1
        return SimpleNamespace(id=sent_counter[0], **kwargs)

    client.send_message = AsyncMock(side_effect=_send_message)
    client.send_cached_media = AsyncMock(side_effect=_send_cached_media)
    client.create_chat_invite_link = AsyncMock(return_value=SimpleNamespace(invite_link="https://t.me/+invite"))
    client.get_chat = AsyncMock(return_value=SimpleNamespace(title="Backup Channel"))
    client.get_users = AsyncMock(side_effect=lambda uid: _make_user(int(uid)))
    return client


def _sample_catalogue():
    return [
        {
            "file_id": "fid_inter_1080",
            "file_ref": "ref_inter_1080",
            "file_name": "@vlcbox Interstellar 2014 1080p BluRay x264 mkv",
            "file_size": 2254857830,
            "caption": "Interstellar 2014 1080p",
        },
        {
            "file_id": "fid_inter_720",
            "file_ref": "ref_inter_720",
            "file_name": "@vlcbox Interstellar 2014 720p BluRay x264 mkv",
            "file_size": 1288490188,
            "caption": "Interstellar 2014 720p",
        },
        {
            "file_id": "fid_inter_480",
            "file_ref": "ref_inter_480",
            "file_name": "@vlcbox Interstellar 2014 480p HDRip mkv",
            "file_size": 681574400,
            "caption": None,
        },
        {
            "file_id": "fid_inception",
            "file_ref": "ref_inception",
            "file_name": "@vlcbox Inception 2010 1080p Dual Audio Hindi English mkv",
            "file_size": 1950000000,
            "caption": "Inception 2010",
        },
        {
            "file_id": "fid_avatar_2009",
            "file_ref": "ref_avatar_2009",
            "file_name": "@vlcbox Avatar 2009 1080p BluRay mkv",
            "file_size": 2100000000,
            "caption": None,
        },
        {
            "file_id": "fid_avatar_2022",
            "file_ref": "ref_avatar_2022",
            "file_name": "@vlcbox Avatar The Way of Water 2022 1080p WEB DL mkv",
            "file_size": 2500000000,
            "caption": None,
        },
        {
            "file_id": "fid_dune_1984",
            "file_ref": "ref_dune_1984",
            "file_name": "@vlcbox Dune 1984 1080p BluRay mkv",
            "file_size": 1800000000,
            "caption": None,
        },
        {
            "file_id": "fid_dune_2021",
            "file_ref": "ref_dune_2021",
            "file_name": "@vlcbox Dune 2021 1080p BluRay mkv",
            "file_size": 2400000000,
            "caption": None,
        },
        {
            "file_id": "fid_bb_s01e01_720",
            "file_ref": "ref_bb_s01e01_720",
            "file_name": "@vlcbox Breaking Bad S01E01 720p WEB DL mkv",
            "file_size": 450000000,
            "caption": None,
        },
        {
            "file_id": "fid_bb_s01e01_1080",
            "file_ref": "ref_bb_s01e01_1080",
            "file_name": "@vlcbox Breaking Bad S01E01 1080p WEB DL mkv",
            "file_size": 900000000,
            "caption": None,
        },
        {
            "file_id": "fid_bb_s01e02",
            "file_ref": "ref_bb_s01e02",
            "file_name": "@vlcbox Breaking Bad S01E02 720p WEB DL mkv",
            "file_size": 430000000,
            "caption": None,
        },
        {
            "file_id": "fid_bb_s02e01",
            "file_ref": "ref_bb_s02e01",
            "file_name": "@vlcbox Breaking Bad S02E01 720p WEB DL mkv",
            "file_size": 460000000,
            "caption": None,
        },
        {
            "file_id": "fid_bb_s01_pack",
            "file_ref": "ref_bb_s01_pack",
            "file_name": "@vlcbox Breaking Bad Season 1 Complete 720p zip",
            "file_size": 3100000000,
            "caption": None,
        },
        {
            "file_id": "fid_office_s02e05",
            "file_ref": "ref_office_s02e05",
            "file_name": "@vlcbox The Office S02E05 720p mkv",
            "file_size": 320000000,
            "caption": None,
        },
        {
            "file_id": "fid_heist_1080",
            "file_ref": "ref_heist_1080",
            "file_name": "@vlcbox Money Heist S01E01 1080p Hindi English mkv",
            "file_size": 850000000,
            "caption": None,
        },
        {
            "file_id": "fid_minimal",
            "file_ref": None,
            "file_name": "@vlcbox Some Minimal Title",
            "file_size": 1024,
            "caption": None,
        },
    ]


class FakeCollection:
    def __init__(self, docs):
        self.docs = list(docs)

    def find(self, filt):
        rx = filt.get("file_name")
        matched = [d for d in self.docs if rx and rx.search(d.get("file_name", ""))]
        return _FakeCursor(matched)


class _FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, *a, **kw):
        return self

    def limit(self, n):
        return self._docs[:n]


def _make_search_fn(docs):
    async def _search(chat_id, query, max_results=50, offset=0, filter=True):
        tokens = [t for t in normalize_title(query).split() if t]
        out = []
        for d in docs:
            norm_name = normalize_title(d.get("file_name", ""))
            if all(tok in norm_name for tok in tokens):
                out.append(d)
        return out[offset:offset + max_results], "", len(out)

    return _search


def _make_details_fn(docs):
    by_id = {d["file_id"]: d for d in docs}

    async def _details(fid):
        return by_id.get(fid)

    return _details


class IntentParserTests(unittest.TestCase):
    def test_movie_with_and_without_year(self):
        p1 = parse_intent("Give me Interstellar 2014")
        self.assertEqual(p1.content_type, "movie")
        self.assertEqual(p1.title, "Interstellar")
        self.assertEqual(p1.year, 2014)
        self.assertEqual(p1.intent, "deliver")

        p2 = parse_intent("Interstellar")
        self.assertEqual(p2.title, "Interstellar")
        self.assertIsNone(p2.year)

        p3 = parse_intent("I want to watch Inception")
        self.assertEqual(p3.title, "Inception")
        self.assertEqual(p3.intent, "deliver")

        p4 = parse_intent("Send Avatar 2009")
        self.assertEqual(p4.title, "Avatar")
        self.assertEqual(p4.year, 2009)

    def test_year_titled_movies_preserved(self):
        self.assertEqual(parse_intent("1917").title, "1917")
        self.assertIsNone(parse_intent("1917").year)
        self.assertEqual(parse_intent("Send 2012").title, "2012")
        self.assertEqual(parse_intent("Blade Runner 2049").title, "Blade Runner 2049")

    def test_series_season_episode_and_quality(self):
        s1 = parse_intent("Breaking Bad season 1")
        self.assertEqual(s1.content_type, "series")
        self.assertEqual(s1.title, "Breaking Bad")
        self.assertEqual(s1.season, 1)
        self.assertIsNone(s1.episode)

        s2 = parse_intent("Breaking Bad S01E01")
        self.assertEqual(s2.content_type, "series")
        self.assertEqual(s2.title, "Breaking Bad")
        self.assertEqual(s2.season, 1)
        self.assertEqual(s2.episode, 1)

        s3 = parse_intent("The Office season 2 episode 5")
        self.assertEqual(s3.content_type, "series")
        self.assertEqual(s3.title, "The Office")
        self.assertEqual(s3.season, 2)
        self.assertEqual(s3.episode, 5)

        s4 = parse_intent("Find Money Heist 1080p")
        self.assertEqual(s4.title, "Money Heist")
        self.assertEqual(s4.quality, "1080p")

        s5 = parse_intent("Can I get the latest episode of Breaking Bad?")
        self.assertEqual(s5.intent, "latest_episode")
        self.assertEqual(s5.title, "Breaking Bad")
        self.assertEqual(s5.content_type, "series")

        s6 = parse_intent("Can I get the latest episode of a series?")
        self.assertEqual(s6.intent, "latest_episode")
        self.assertEqual(s6.title, "")

    def test_misspelled_empty_unrelated_and_length_bounds(self):
        m = parse_intent("Give me Interstelar 2014")
        self.assertEqual(m.title, "Interstelar")
        self.assertEqual(m.year, 2014)

        self.assertEqual(parse_intent("").intent, "empty")
        self.assertEqual(parse_intent("   ").intent, "empty")
        self.assertEqual(parse_intent("hello").intent, "non_media")
        self.assertEqual(parse_intent("How are you?").intent, "non_media")
        self.assertEqual(parse_intent("/start").intent, "non_media")
        self.assertEqual(parse_intent("cancel").intent, "cancel")

        long_txt = "A" * 500
        res = parse_intent(long_txt)
        self.assertLessEqual(len(res.raw_text), MAX_INPUT_LENGTH)


class SearchAndMatcherTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_movie_series_and_year_safety(self):
        docs = _sample_catalogue()

        # Exact movie with year
        intent = parse_intent("Give me Interstellar 2014")
        assess = assess_matches(intent, docs)
        self.assertEqual(assess.confidence, "high")
        self.assertEqual(assess.best_group.display_title, "Interstellar")
        self.assertEqual(len(assess.best_group.files), 3)

        # Incorrect year MUST NOT auto-deliver Interstellar 2014
        wrong_yr = parse_intent("Interstellar 2010")
        assess_wrong = assess_matches(wrong_yr, docs)
        self.assertNotEqual(assess_wrong.confidence, "high")
        self.assertTrue(assess_wrong.year_mismatch)

        # Ambiguous title ("Dune" matches 1984 and 2021 -> medium disambiguation; "Dune 2021" -> high)
        ambig = parse_intent("Dune")
        assess_ambig = assess_matches(ambig, docs)
        self.assertEqual(assess_ambig.confidence, "medium")
        self.assertEqual(len(assess_ambig.suggestions), 2)

        specific_dune = parse_intent("Dune 2021")
        assess_dune_2021 = assess_matches(specific_dune, docs)
        self.assertEqual(assess_dune_2021.confidence, "high")
        self.assertEqual(assess_dune_2021.best_group.year, 2021)

        # Missing metadata tolerance
        minimal = parse_intent("Some Minimal Title")
        assess_min = assess_matches(minimal, docs)
        self.assertEqual(assess_min.confidence, "high")
        self.assertIsNone(assess_min.best_group.files[0].year)

    async def test_fuzzy_search_and_episode_filtering(self):
        docs = _sample_catalogue()
        fake_col = FakeCollection(docs)
        search_fn = _make_search_fn(docs)

        # Misspelled title triggers bounded regex fallback & fuzzy match
        typo_intent = parse_intent("Interstelar 2014")
        found = await search_catalogue(typo_intent, 1001, search_fn=search_fn, collections=[fake_col])
        assess = assess_matches(typo_intent, found)
        self.assertEqual(assess.confidence, "high")
        self.assertEqual(assess.best_group.display_title, "Interstellar")

        # Series & Episode filtering never returns season pack when 1 episode is requested
        bb_group = assess_matches(parse_intent("Breaking Bad"), docs).best_group
        ep_res = filter_series_files(bb_group, season=1, episode=1)
        self.assertEqual(ep_res["status"], "episode_found")
        self.assertTrue(all(f.episode == 1 and not f.is_season_pack for f in ep_res["files"]))

        missing_ep = filter_series_files(bb_group, season=1, episode=99)
        self.assertEqual(missing_ep["status"], "missing_episode")
        self.assertEqual(missing_ep["files"], [])

        missing_season = filter_series_files(bb_group, season=9)
        self.assertEqual(missing_season["status"], "missing_season")

        latest_res = filter_series_files(bb_group, latest=True)
        self.assertEqual(latest_res["status"], "episode_found")
        self.assertEqual((latest_res["season"], latest_res["episode"]), (2, 1))


class DeliveryAndAccessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.saved_mods = _install_runtime_stubs()
        import info
        self.info = info
        self._orig_info = {
            "AUTH_CHANNEL": info.AUTH_CHANNEL,
            "VERIFY": info.VERIFY,
            "SHORTLINK_MODE": info.SHORTLINK_MODE,
            "STREAM_MODE": info.STREAM_MODE,
            "PROTECT_CONTENT": info.PROTECT_CONTENT,
            "SECRETARY_MODE_ENABLED": info.SECRETARY_MODE_ENABLED,
        }

    def tearDown(self):
        for k, v in self._orig_info.items():
            setattr(self.info, k, v)
        _restore_modules(self.saved_mods)

    async def test_deliver_valid_deleted_floodwait_and_blocked(self):
        docs = _sample_catalogue()
        details_fn = _make_details_fn(docs)
        user = _make_user(1001)
        access = AccessCheckResult(allowed=True, is_premium=True)

        # Valid delivery
        client = _make_fake_client()
        self.info.STREAM_MODE = True
        self.info.SHORTLINK_MODE = False
        self.info.VERIFY = False
        res = await deliver_catalogue_file(
            client, user, "fid_inception", access, get_file_details_fn=details_fn, schedule_auto_delete=False
        )
        self.assertTrue(res.ok)
        client.send_cached_media.assert_awaited_once()
        kw = client.send_cached_media.call_args.kwargs
        self.assertEqual(kw["reply_markup"].inline_keyboard[0][0].callback_data, "generate_stream_link:fid_inception")

        # Deleted catalogue entry
        res_del = await deliver_catalogue_file(
            client, user, "fid_nonexistent", access, get_file_details_fn=details_fn, schedule_auto_delete=False
        )
        self.assertFalse(res_del.ok)
        self.assertEqual(res_del.reason, "deleted_from_db")

        # Invalid/empty file_id
        res_inv = await deliver_catalogue_file(
            client, user, "", access, get_file_details_fn=details_fn, schedule_auto_delete=False
        )
        self.assertFalse(res_inv.ok)
        self.assertEqual(res_inv.reason, "missing_file")

        # FloodWait single retry succeeds
        from pyrogram.errors import FloodWait, UserIsBlocked

        client_fw = _make_fake_client()
        client_fw.send_cached_media = AsyncMock(side_effect=[FloodWait(1), SimpleNamespace(id=777)])
        with patch("VLCBox.secretary.delivery.asyncio.sleep", new=AsyncMock()):
            res_fw = await deliver_catalogue_file(
                client_fw, user, "fid_inception", access, get_file_details_fn=details_fn, schedule_auto_delete=False
            )
        self.assertTrue(res_fw.ok)
        self.assertEqual(client_fw.send_cached_media.await_count, 2)

        # UserIsBlocked fails cleanly without retry loop
        client_blk = _make_fake_client()
        client_blk.send_cached_media = AsyncMock(side_effect=UserIsBlocked())
        res_blk = await deliver_catalogue_file(
            client_blk, user, "fid_inception", access, get_file_details_fn=details_fn, schedule_auto_delete=False
        )
        self.assertFalse(res_blk.ok)
        self.assertEqual(res_blk.reason, "blocked")

    async def test_access_control_fsub_verify_premium_and_shortlink(self):
        from database.users_chats_db import db
        import utils

        client = _make_fake_client()
        user = _make_user(2002)
        msg = _make_message("Inception", uid=2002)

        # Force Subscribe denied
        self.info.AUTH_CHANNEL = [-100123456]
        with patch.object(db, "get_ban_status", new=AsyncMock(return_value={"is_banned": False})), \
             patch.object(db, "is_user_exist", new=AsyncMock(return_value=True)), \
             patch.object(utils, "is_subscribed", new=AsyncMock(return_value=False)), \
             patch("VLCBox.util.rich_message.send_rich_message", new=AsyncMock(return_value=None)):
            res = await check_user_access(client, user, msg, retry_callback="sec#retry#abcd1234#0")
        self.assertFalse(res.allowed)
        self.assertEqual(res.reason, "fsub")
        client.send_message.assert_awaited()

        # Per-group Force Subscribe denied (active_connection has fsub)
        self.info.AUTH_CHANNEL = []
        client_gf = _make_fake_client()
        with patch.object(db, "get_ban_status", new=AsyncMock(return_value={"is_banned": False})), \
             patch.object(db, "is_user_exist", new=AsyncMock(return_value=True)), \
             patch("database.connections_mdb.active_connection", new=AsyncMock(return_value="-100777888")), \
             patch.object(utils, "get_settings", new=AsyncMock(return_value={"fsub": [-100555], "is_shortlink": False, "file_secure": False})), \
             patch.object(utils, "pub_is_subscribed", new=AsyncMock(return_value=[[SimpleNamespace(text="Join", url="https://t.me/+x")]])), \
             patch("VLCBox.util.rich_message.send_rich_message", new=AsyncMock(return_value=None)):
            res_gf = await check_user_access(client_gf, user, msg, retry_callback="sec#retry#abcd1234#0")
        self.assertFalse(res_gf.allowed)
        self.assertEqual(res_gf.reason, "group_fsub")

        # Verification denied for non-premium
        self.info.AUTH_CHANNEL = []
        self.info.VERIFY = True
        with patch.object(db, "get_ban_status", new=AsyncMock(return_value={"is_banned": False})), \
             patch.object(db, "is_user_exist", new=AsyncMock(return_value=True)), \
             patch("database.connections_mdb.active_connection", new=AsyncMock(return_value=None)), \
             patch.object(utils, "get_settings", new=AsyncMock(return_value={"is_shortlink": False, "file_secure": False})), \
             patch.object(db, "has_premium_access", new=AsyncMock(return_value=False)), \
             patch.object(utils, "check_verification", new=AsyncMock(return_value=False)), \
             patch.object(utils, "get_token", new=AsyncMock(return_value="https://short.url/verify")), \
             patch("VLCBox.util.rich_message.send_rich_message", new=AsyncMock(return_value=None)):
            res_ver = await check_user_access(client, user, msg)
        self.assertFalse(res_ver.allowed)
        self.assertEqual(res_ver.reason, "verify")

        # Premium user bypasses verification
        with patch.object(db, "get_ban_status", new=AsyncMock(return_value={"is_banned": False})), \
             patch.object(db, "is_user_exist", new=AsyncMock(return_value=True)), \
             patch("database.connections_mdb.active_connection", new=AsyncMock(return_value=None)), \
             patch.object(utils, "get_settings", new=AsyncMock(return_value={"is_shortlink": True, "file_secure": False})), \
             patch.object(db, "has_premium_access", new=AsyncMock(return_value=True)):
            res_prem = await check_user_access(client, user, msg)
        self.assertTrue(res_prem.allowed)
        self.assertTrue(res_prem.is_premium)

        # Shortlink sent instead of direct file for non-premium when SHORTLINK_MODE=True and VERIFY=False
        self.info.VERIFY = False
        self.info.SHORTLINK_MODE = True
        client_sl = _make_fake_client()
        non_prem_access = AccessCheckResult(
            allowed=True, is_premium=False, settings={"is_shortlink": True}
        )
        docs = _sample_catalogue()
        with patch.object(utils, "get_shortlink", new=AsyncMock(return_value="https://short.link/xyz")), \
             patch("VLCBox.util.rich_message.send_rich_message", new=AsyncMock(return_value=None)):
            sl_res = await deliver_catalogue_file(
                client_sl, user, "fid_inception", non_prem_access,
                get_file_details_fn=_make_details_fn(docs), schedule_auto_delete=False
            )
        self.assertTrue(sl_res.ok)
        self.assertEqual(sl_res.reason, "shortlink_sent")
        client_sl.send_cached_media.assert_not_awaited()
        client_sl.send_message.assert_awaited_once()


class SecretaryConversationAndWorkflowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.saved_mods = _install_runtime_stubs()
        self.docs = _sample_catalogue()
        self.now = [1000.0]
        self.store = SecretaryStateStore(ttl_seconds=60, clock=lambda: self.now[0])
        self.fake_req_col = SimpleNamespace(find_one=AsyncMock(return_value=None))
        self.req_mgr = SimpleNamespace(
            db=SimpleNamespace(requests=self.fake_req_col),
            submit_request=AsyncMock(return_value={"request_id": "REQ-1001", "requested_title": "Unknown Movie 2025"}),
        )
        self.service = SecretaryService(
            state=self.store,
            search_fn=_make_search_fn(self.docs),
            collections=[FakeCollection(self.docs)],
            get_file_details_fn=_make_details_fn(self.docs),
            access_checker=AsyncMock(return_value=AccessCheckResult(allowed=True, is_premium=True)),
            request_manager_obj=self.req_mgr,
            reqst_channel_provider=lambda: -1003700508326,
            schedule_auto_delete=False,
        )

    def tearDown(self):
        _restore_modules(self.saved_mods)

    async def test_private_only_rejects_groups_and_channels(self):
        client = _make_fake_client()
        grp_msg = _make_message("Give me Inception", uid=1001, chat_id=-100999, chat_type="supergroup")
        ch_msg = _make_message("Give me Inception", uid=1001, chat_id=-100888, chat_type="channel")

        with patch("VLCBox.util.rich_message.is_rich_messages_enabled", return_value=False):
            self.assertFalse(await self.service.handle_message(client, grp_msg))
            self.assertFalse(await self.service.handle_message(client, ch_msg))
        client.send_cached_media.assert_not_awaited()
        client.send_message.assert_not_awaited()

    async def test_movie_quality_followup_dedup_and_user_isolation(self):
        client = _make_fake_client()
        with patch("VLCBox.util.rich_message.is_rich_messages_enabled", return_value=False):
            # Step 1: User 1001 asks for Interstellar (has 3 versions -> quality picker)
            await self.service.handle_message(client, _make_message("Interstellar", uid=1001))
            sess, _ = self.store.get_session(1001)
            self.assertIsNotNone(sess)
            self.assertEqual(sess.stage, "awaiting_quality")
            self.assertEqual(len(sess.files), 3)

            # User 2002 tries to click User 1001's callback -> rejected!
            other_q = _make_query(f"sec#file#{sess.session_id}#0", uid=2002)
            await self.service.handle_callback(client, other_q)
            client.send_cached_media.assert_not_awaited()
            other_q.answer.assert_awaited()

            # Step 2: User 1001 replies "720p" -> delivers 720p file
            await self.service.handle_message(client, _make_message("720p", uid=1001))
            self.assertEqual(client.send_cached_media.await_count, 1)
            self.assertEqual(
                client.send_cached_media.call_args.kwargs["file_id"],
                "ref_inter_720",
            )

            # Duplicate callback click for same 720p file is blocked
            idx_720 = next(i for i, f in enumerate(sess.files) if f.file_id == "fid_inter_720")
            dup_q = _make_query(f"sec#file#{sess.session_id}#{idx_720}", uid=1001)
            await self.service.handle_callback(client, dup_q)
            self.assertEqual(client.send_cached_media.await_count, 1)

    async def test_series_season_episode_and_missing_episode_request(self):
        client = _make_fake_client()
        with patch("VLCBox.util.rich_message.is_rich_messages_enabled", return_value=False):
            # Specific episode request delivers only that episode (never season pack)
            await self.service.handle_message(client, _make_message("Give me The Office S02E05", uid=3003))
            self.assertEqual(client.send_cached_media.await_count, 1)
            self.assertEqual(client.send_cached_media.call_args.kwargs["file_id"], "ref_office_s02e05")

            # Series title only -> asks season -> follow-up "Season 1" -> shows episodes
            await self.service.handle_message(client, _make_message("Breaking Bad", uid=3003))
            sess, _ = self.store.get_session(3003)
            self.assertEqual(sess.stage, "awaiting_season")

            await self.service.handle_message(client, _make_message("Season 1", uid=3003))
            sess, _ = self.store.get_session(3003)
            self.assertEqual(sess.stage, "awaiting_episode")
            self.assertEqual(sess.available_episodes, [1, 2])

            # Missing episode -> explains unavailable & offers request, NEVER sends full season
            await self.service.handle_message(client, _make_message("Breaking Bad S01E99", uid=3003))
            self.assertEqual(client.send_cached_media.await_count, 1)  # unchanged
            sess, _ = self.store.get_session(3003)
            self.assertEqual(sess.stage, "not_found")

    async def test_unavailable_title_request_and_duplicate_prevention(self):
        client = _make_fake_client()
        with patch("VLCBox.util.rich_message.is_rich_messages_enabled", return_value=False):
            await self.service.handle_message(client, _make_message("Unknown Movie 2025", uid=4004))
            sess, _ = self.store.get_session(4004)
            self.assertEqual(sess.stage, "not_found")

            req_q1 = _make_query(f"sec#req#{sess.session_id}", uid=4004)
            await self.service.handle_callback(client, req_q1)
            self.req_mgr.submit_request.assert_awaited_once()

            # Second click is blocked as duplicate
            req_q2 = _make_query(f"sec#req#{sess.session_id}", uid=4004)
            await self.service.handle_callback(client, req_q2)
            self.assertEqual(self.req_mgr.submit_request.await_count, 1)

    async def test_expiry_topic_change_and_cancellation(self):
        client = _make_fake_client()
        with patch("VLCBox.util.rich_message.is_rich_messages_enabled", return_value=False):
            # Expiry
            await self.service.handle_message(client, _make_message("Interstellar", uid=5005))
            sess, _ = self.store.get_session(5005)
            sid = sess.session_id
            self.now[0] += 120.0  # past 60s TTL
            exp_q = _make_query(f"sec#file#{sid}#0", uid=5005)
            await self.service.handle_callback(client, exp_q)
            client.send_cached_media.assert_not_awaited()

            # Follow-up after expiry tells user it expired
            await self.service.handle_message(client, _make_message("720p", uid=5005))
            self.assertIn("expired", client.send_message.call_args.kwargs["text"].lower())

            # Topic change replaces previous session safely
            await self.service.handle_message(client, _make_message("Breaking Bad", uid=5005))
            sess_bb, _ = self.store.get_session(5005)
            self.assertEqual(sess_bb.selected_group.display_title, "Breaking Bad")
            await self.service.handle_message(client, _make_message("Interstellar", uid=5005))
            sess_int, _ = self.store.get_session(5005)
            self.assertEqual(sess_int.selected_group.display_title, "Interstellar")

            # Cancellation
            await self.service.handle_message(client, _make_message("cancel", uid=5005))
            sess_after, _ = self.store.get_session(5005)
            self.assertIsNone(sess_after)


class FeatureFlagAndPluginRegressionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.saved_mods = _install_runtime_stubs()
        import info
        self.info = info
        self._orig_flag = info.SECRETARY_MODE_ENABLED

    def tearDown(self):
        self.info.SECRETARY_MODE_ENABLED = self._orig_flag
        _restore_modules(self.saved_mods)

    def test_feature_flag_defaults_false(self):
        self.assertFalse(self.info.SECRETARY_MODE_ENABLED)
        self.assertFalse(is_secretary_mode_enabled())

    async def test_plugin_handler_noop_when_disabled_and_intercepts_when_enabled(self):
        import os
        with self.assertLogs("plugins.secretary", level="INFO") as startup_logs:
            import plugins.secretary as sec_plugin
        from pyrogram import StopPropagation

        joined_startup = "\n".join(startup_logs.output)
        self.assertIn("[SECRETARY] Module loaded", joined_startup)
        self.assertIn("[SECRETARY] Feature enabled: false", joined_startup)
        self.assertIn("[SECRETARY] Private message handler registered", joined_startup)

        # Verify handler registration counts and group priorities
        self.assertEqual(len(sec_plugin.handle_secretary_private_message.handlers), 1)
        self.assertEqual(sec_plugin.handle_secretary_private_message.handlers[0][1], -1)
        self.assertEqual(len(sec_plugin.handle_secretary_callback.handlers), 1)
        self.assertEqual(sec_plugin.handle_secretary_callback.handlers[0][1], -1)
        self.assertEqual(len(sec_plugin.secretary_info_command.handlers), 1)

        client = _make_fake_client()
        msg = _make_message("Interstellar", uid=6006)

        # Disabled by default -> returns without StopPropagation so pm_filter runs normally
        self.info.SECRETARY_MODE_ENABLED = False
        await sec_plugin.handle_secretary_private_message(client, msg)

        # Runtime env override ("true") enables Secretary Mode dynamically
        with patch.dict(os.environ, {"SECRETARY_MODE_ENABLED": "true"}):
            self.assertTrue(is_secretary_mode_enabled())
        with patch.dict(os.environ, {"SECRETARY_MODE_ENABLED": "false"}):
            self.assertFalse(is_secretary_mode_enabled())

        # Enabled -> delegates to secretary_service and stops propagation
        self.info.SECRETARY_MODE_ENABLED = True
        with patch.object(sec_plugin.review_db, "get_pending", new=AsyncMock(return_value=None)), \
             patch.object(sec_plugin.secretary_service, "handle_message", new=AsyncMock(return_value=True)) as mock_handle:
            with self.assertRaises(StopPropagation):
                await sec_plugin.handle_secretary_private_message(client, msg)
            mock_handle.assert_awaited_once()

        # Command /secretary rejects group chats and works in private chat
        grp_cmd = _make_message("/secretary", uid=6006, chat_id=-100111, chat_type="supergroup")
        await sec_plugin.secretary_info_command(client, grp_cmd)
        grp_cmd.reply_text.assert_awaited_once()
        self.assertIn("private chat", grp_cmd.reply_text.call_args.args[0].lower())

        pm_cmd = _make_message("/secretary", uid=6006)
        await sec_plugin.secretary_info_command(client, pm_cmd)
        pm_cmd.reply_text.assert_awaited_once()
        self.assertIn("enabled", pm_cmd.reply_text.call_args.args[0].lower())

    async def test_step6_all_message_types_and_trace_logs(self):
        import plugins.secretary as sec_plugin
        from pyrogram import StopPropagation

        docs = _sample_catalogue()
        store = SecretaryStateStore(ttl_seconds=60)
        svc = SecretaryService(
            state=store,
            search_fn=_make_search_fn(docs),
            collections=[FakeCollection(docs)],
            get_file_details_fn=_make_details_fn(docs),
            access_checker=AsyncMock(return_value=AccessCheckResult(allowed=True, is_premium=True)),
            schedule_auto_delete=False,
        )
        client = _make_fake_client()
        self.info.SECRETARY_MODE_ENABLED = True

        with patch.object(sec_plugin, "secretary_service", svc), \
             patch.object(sec_plugin.review_db, "get_pending", new=AsyncMock(return_value=None)), \
             patch("VLCBox.util.rich_message.is_rich_messages_enabled", return_value=False):

            for sample in ("Interstellar", "Give me Interstellar 2014", "Breaking Bad", "Breaking Bad S01E01", "Hello"):
                msg = _make_message(sample, uid=7007)
                with self.assertLogs("VLCBox.secretary.service", level="INFO") as svc_logs:
                    with self.assertRaises(StopPropagation):
                        await sec_plugin.handle_secretary_private_message(client, msg)
                joined = "\n".join(svc_logs.output)
                self.assertIn("4. Chat type validated", joined)
                self.assertIn("6. Intent parser called", joined)
                self.assertIn("7. Intent detected", joined)
                self.assertIn("9. Response generated", joined)

            # /secretary is skipped by private text handler so command handler serves it
            cmd_msg = _make_message("/secretary", uid=7007)
            await sec_plugin.handle_secretary_private_message(client, cmd_msg)
            await sec_plugin.secretary_info_command(client, cmd_msg)
            cmd_msg.reply_text.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
