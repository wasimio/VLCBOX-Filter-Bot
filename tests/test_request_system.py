"""Automated tests for VLCBOX request system repair and custom admin reply."""

from __future__ import annotations

import asyncio
import datetime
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

from database.request_db import RequestDatabase, normalize_request_doc
from VLCBox.request_manager import (
    CB_APPROVE_PREFIX,
    CB_REJECT_PREFIX,
    CB_REPLY_PREFIX,
    CB_UPLOAD_DONE_PREFIX,
    GROUP_ANONYMOUS_BOT_ID,
    MAX_CALLBACK_BYTES,
    MAX_CUSTOM_REPLY_CHARS,
    ReplySessionManager,
    RequestManager,
    UNAUTHORIZED_ALERT,
    build_admin_request_keyboard,
    build_request_file_callback,
    format_admin_request_text,
    is_authorized_admin,
    make_request_callback,
    parse_request_callback,
    resolve_request_file_query,
)


def _matches_filter(doc: dict, filt: dict) -> bool:
    for key, expected in filt.items():
        if key == "$or":
            if not any(_matches_filter(doc, branch) for branch in expected):
                return False
            continue
        if isinstance(expected, dict) and "$exists" in expected:
            exists = key in doc
            if bool(expected["$exists"]) != exists:
                return False
            continue
        if doc.get(key) != expected:
            return False
    return True


class FakeMongoCollection:
    """Async in-memory MongoDB collection supporting atomic find_one_and_update."""

    def __init__(self):
        self.docs: list[dict] = []
        self._lock = asyncio.Lock()

    async def create_index(self, *args, **kwargs):
        return "idx"

    async def insert_one(self, doc: dict):
        async with self._lock:
            self.docs.append(dict(doc))
        return SimpleNamespace(inserted_id=doc.get("_id", doc.get("request_id")))

    async def find_one(self, filt: dict):
        async with self._lock:
            for doc in self.docs:
                if _matches_filter(doc, filt):
                    return dict(doc)
        return None

    async def update_one(self, filt: dict, update: dict, upsert: bool = False):
        async with self._lock:
            for doc in self.docs:
                if _matches_filter(doc, filt):
                    for k, v in update.get("$set", {}).items():
                        doc[k] = v
                    return SimpleNamespace(matched_count=1, modified_count=1)
            if upsert:
                new_doc = dict(filt)
                for k, v in update.get("$set", {}).items():
                    new_doc[k] = v
                self.docs.append(new_doc)
                return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)

    async def find_one_and_update(self, filt: dict, update: dict, upsert: bool = False, return_document=None):
        async with self._lock:
            for doc in self.docs:
                if _matches_filter(doc, filt):
                    for k, v in update.get("$inc", {}).items():
                        doc[k] = doc.get(k, 0) + v
                    for k, v in update.get("$set", {}).items():
                        doc[k] = v
                    return dict(doc)
            if upsert:
                new_doc = {k: v for k, v in filt.items() if not k.startswith("$")}
                for k, v in update.get("$inc", {}).items():
                    new_doc[k] = v
                for k, v in update.get("$set", {}).items():
                    new_doc[k] = v
                self.docs.append(new_doc)
                return dict(new_doc)
        return None


class FakeMongoDB:
    def __init__(self):
        self._collections: dict[str, FakeMongoCollection] = {}

    def __getitem__(self, name: str) -> FakeMongoCollection:
        if name not in self._collections:
            self._collections[name] = FakeMongoCollection()
        return self._collections[name]


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeUserIsBlocked(Exception):
    pass


class UserIsBlocked(FakeUserIsBlocked):
    pass


class InputUserDeactivated(Exception):
    pass


class PeerIdInvalid(Exception):
    pass


class FloodWait(Exception):
    def __init__(self, value: int = 1):
        self.value = value


def _make_user(uid: int, first_name: str = "User", username: str | None = None):
    return SimpleNamespace(id=uid, first_name=first_name, last_name="", username=username)


def _make_client():
    client = SimpleNamespace()
    sent_id_counter = {"val": 500}

    async def send_message(chat_id, text, **kwargs):
        sent_id_counter["val"] += 1
        return SimpleNamespace(id=sent_id_counter["val"], chat=SimpleNamespace(id=chat_id), text=text)

    client.send_message = AsyncMock(side_effect=send_message)
    return client


def _make_query(
    *,
    data: str,
    user: SimpleNamespace | None,
    chat_id: int = -1003700508326,
    message_id: int = 501,
    chat_type: str = "supergroup",
):
    msg = SimpleNamespace(
        id=message_id,
        chat=SimpleNamespace(id=chat_id, type=chat_type),
        text="original",
        edit_text=AsyncMock(),
    )
    return SimpleNamespace(
        data=data,
        from_user=user,
        message=msg,
        answer=AsyncMock(),
    )


def _make_group_message(
    *,
    text: str | None,
    user: SimpleNamespace | None,
    chat_id: int = -1003700508326,
    message_id: int = 700,
    reply_to_message: SimpleNamespace | None = None,
    entities=None,
    sender_chat: SimpleNamespace | None = None,
    chat_type: str = "supergroup",
):
    msg = SimpleNamespace(
        id=message_id,
        chat=SimpleNamespace(id=chat_id, type=chat_type),
        from_user=user,
        sender_chat=sender_chat,
        text=text,
        entities=entities,
        reply_to_message=reply_to_message,
        reply_text=AsyncMock(),
    )
    return msg


class RequestSystemTests(unittest.IsolatedAsyncioTestCase):
    ADMIN_CHAT = -1003700508326
    ADMIN_1 = 1315069250
    ADMIN_2 = 999000111
    USER_1 = 444555666
    USER_2 = 777888999

    def setUp(self):
        self.fake_db = FakeMongoDB()
        self.req_db = RequestDatabase(db_handle=self.fake_db)
        self.clock = FakeClock()
        self.sessions = ReplySessionManager(ttl_seconds=300, clock=self.clock)
        self.manager = RequestManager(
            db=self.req_db,
            session_manager=self.sessions,
            admins_provider=lambda: [self.ADMIN_1, self.ADMIN_2],
            reqst_channel_provider=lambda: self.ADMIN_CHAT,
        )
        self.client = _make_client()

    async def _submit(self, user_id: int = USER_1, name: str = "Wasim", title: str = "Avengers Endgame"):
        user = _make_user(user_id, first_name=name)
        return await self.manager.submit_request(
            self.client,
            user=user,
            requested_title=title,
            source="command",
            source_chat_id=-1001234567890,
            source_message_link="https://t.me/c/1234567890/42",
        )

    # ─── Submission & Callback Format ────────────────────────────────────────

    async def test_submit_request_persists_and_notifies_admin_group(self):
        doc = await self._submit(title="Avengers <Endgame> & More")
        self.assertIsNotNone(doc)
        self.assertEqual(doc["request_id"], "REQ-1001")
        self.assertEqual(doc["status"], "pending")
        self.assertEqual(doc["user_id"], self.USER_1)
        self.assertEqual(doc["admin_chat_id"], self.ADMIN_CHAT)
        self.assertEqual(doc["admin_message_id"], 501)

        # Verify stored in MongoDB
        stored = await self.req_db.get_request("REQ-1001")
        self.assertIsNotNone(stored)
        self.assertEqual(stored["requested_title"], "Avengers <Endgame> & More")

        # Verify admin notification sent with escaped HTML and 3 action buttons
        call_kwargs = self.client.send_message.call_args.kwargs
        self.assertEqual(call_kwargs["chat_id"], self.ADMIN_CHAT)
        self.assertIn("REQ-1001", call_kwargs["text"])
        self.assertIn("Avengers &lt;Endgame&gt; &amp; More", call_kwargs["text"])
        markup = call_kwargs["reply_markup"]
        callbacks = [
            btn.callback_data
            for row in markup.inline_keyboard
            for btn in row
            if getattr(btn, "callback_data", None)
        ]
        self.assertEqual(callbacks, ["req_app#REQ-1001", "req_rej#REQ-1001", "req_rep#REQ-1001"])

    def test_callback_data_within_64_byte_limit(self):
        for prefix in (CB_APPROVE_PREFIX, CB_REJECT_PREFIX, CB_REPLY_PREFIX, CB_UPLOAD_DONE_PREFIX):
            cb = make_request_callback(prefix, "REQ-99999999")
            self.assertLessEqual(len(cb.encode("utf-8")), MAX_CALLBACK_BYTES)
            self.assertIsNotNone(parse_request_callback(cb))

        long_title = "A Very Long Movie Title " * 10
        cb_req = build_request_file_callback(long_title)
        self.assertLessEqual(len(cb_req.encode("utf-8")), MAX_CALLBACK_BYTES)
        payload = cb_req.split("#", 1)[1]
        self.assertEqual(resolve_request_file_query(payload), long_title.strip()[:300])

    # ─── Approval Tests ──────────────────────────────────────────────────────

    async def test_authorized_admin_can_approve_pending_request(self):
        doc = await self._submit()
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        query = _make_query(data=f"req_app#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])

        self.client.send_message.reset_mock()
        handled = await self.manager.handle_action_callback(self.client, query)
        self.assertTrue(handled)

        updated = await self.req_db.get_request(doc["request_id"])
        self.assertEqual(updated["status"], "approved")
        self.assertEqual(updated["processed_by"], self.ADMIN_1)
        self.assertIsNotNone(updated["processed_at"])

        # User notified privately
        self.client.send_message.assert_awaited_once()
        dm_kwargs = self.client.send_message.call_args.kwargs
        self.assertEqual(dm_kwargs["chat_id"], self.USER_1)
        self.assertIn("Good news! Your request has been approved.", dm_kwargs["text"])
        self.assertIn("REQ-1001", dm_kwargs["text"])

        # Admin message updated with Upload Done + Custom Reply buttons
        query.message.edit_text.assert_awaited_once()
        edit_args, edit_kwargs = query.message.edit_text.call_args
        self.assertIn("REQUEST APPROVED", edit_args[0])
        approved_markup = edit_kwargs["reply_markup"]
        self.assertIsNotNone(approved_markup)
        approved_cbs = [
            btn.callback_data
            for row in approved_markup.inline_keyboard
            for btn in row
            if getattr(btn, "callback_data", None)
        ]
        self.assertEqual(approved_cbs, ["req_up#REQ-1001", "req_rep#REQ-1001"])

    async def test_upload_done_after_approve_updates_message_and_notifies_user(self):
        doc = await self._submit()
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        q_app = _make_query(data=f"req_app#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        await self.manager.handle_action_callback(self.client, q_app)

        # Non-admin cannot click Upload Done
        non_admin = _make_user(self.USER_2, first_name="Other")
        q_unauth = _make_query(data=f"req_up#{doc['request_id']}", user=non_admin, message_id=doc["admin_message_id"])
        await self.manager.handle_action_callback(self.client, q_unauth)
        self.assertEqual(q_unauth.answer.call_args.kwargs["text"], UNAUTHORIZED_ALERT)
        self.assertEqual((await self.req_db.get_request(doc["request_id"]))["status"], "approved")

        # Authorized admin clicks Upload Done
        self.client.send_message.reset_mock()
        q_up = _make_query(data=f"req_up#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        await self.manager.handle_action_callback(self.client, q_up)

        stored = await self.req_db.get_request(doc["request_id"])
        self.assertEqual(stored["status"], "uploaded")
        self.assertEqual(stored["uploaded_by"], self.ADMIN_1)
        self.assertIsNotNone(stored["uploaded_at"])

        dm_kwargs = self.client.send_message.call_args.kwargs
        self.assertEqual(dm_kwargs["chat_id"], self.USER_1)
        self.assertIn("Uploaded", dm_kwargs["text"])

        edit_args, edit_kwargs = q_up.message.edit_text.call_args
        self.assertIn("UPLOAD COMPLETED", edit_args[0])
        self.assertIsNone(edit_kwargs["reply_markup"])

        # Duplicate Upload Done prevented
        self.client.send_message.reset_mock()
        q_up2 = _make_query(data=f"req_up#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        await self.manager.handle_action_callback(self.client, q_up2)
        self.assertIn("already been marked as uploaded", q_up2.answer.call_args.kwargs["text"])
        self.client.send_message.assert_not_awaited()

    async def test_custom_reply_works_after_approve_and_keeps_approved_status(self):
        doc = await self._submit()
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        await self.manager.handle_action_callback(
            self.client,
            _make_query(data=f"req_app#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"]),
        )

        # Start Custom Reply on the approved request
        self.client.send_message.reset_mock()
        q_rep = _make_query(data=f"req_rep#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        await self.manager.handle_action_callback(self.client, q_rep)
        prompt_kwargs = self.client.send_message.call_args.kwargs
        self.assertIsNotNone(prompt_kwargs.get("reply_markup"))

        self.client.send_message.reset_mock()
        reply_msg = _make_group_message(text="Uploading 1080p now, 10 mins!", user=admin, chat_id=self.ADMIN_CHAT)
        self.assertTrue(await self.manager.handle_custom_reply_message(self.client, reply_msg))
        self.assertEqual(self.client.send_message.call_args.kwargs["chat_id"], self.USER_1)
        self.assertIn("Uploading 1080p now", self.client.send_message.call_args.kwargs["text"])
        self.assertEqual((await self.req_db.get_request(doc["request_id"]))["status"], "approved")

    async def test_custom_reply_supports_anonymous_admin_and_channel_pm_routing(self):
        doc = await self._submit()
        admin = _make_user(self.ADMIN_1, first_name="Boss")

        # 1) Anonymous admin replying directly to the bot's ForceReply prompt in group
        self.client.send_message.reset_mock()
        q_rep = _make_query(data=f"req_rep#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        await self.manager.handle_action_callback(self.client, q_rep)
        active_sess, _ = self.sessions.get_session(self.ADMIN_CHAT, self.ADMIN_1)
        prompt_id = active_sess.prompt_message_id

        anon_user = _make_user(GROUP_ANONYMOUS_BOT_ID, first_name="Group")
        anon_reply = _make_group_message(
            text="Sent by anonymous admin",
            user=anon_user,
            chat_id=self.ADMIN_CHAT,
            sender_chat=SimpleNamespace(id=self.ADMIN_CHAT),
            reply_to_message=SimpleNamespace(id=prompt_id),
        )
        self.assertTrue(self.manager.has_pending_session_for_message(anon_reply))
        self.client.send_message.reset_mock()
        self.assertTrue(await self.manager.handle_custom_reply_message(self.client, anon_reply))
        self.assertEqual(self.client.send_message.call_args.kwargs["chat_id"], self.USER_1)
        self.assertIn("Sent by anonymous admin", self.client.send_message.call_args.kwargs["text"])

        # 2) Broadcast channel routes prompt to admin PM and delivers reply
        doc2 = await self._submit(title="Channel Test Movie")
        self.client.send_message.reset_mock()
        q_chan = _make_query(
            data=f"req_rep#{doc2['request_id']}",
            user=admin,
            message_id=doc2["admin_message_id"],
            chat_type="channel",
        )
        await self.manager.handle_action_callback(self.client, q_chan)
        self.assertEqual(self.client.send_message.call_args.kwargs["chat_id"], self.ADMIN_1)

        # Unrelated PM from another user does not match filter
        other_pm = _make_group_message(
            text="search movie",
            user=_make_user(self.USER_2),
            chat_id=self.USER_2,
            chat_type="private",
        )
        self.assertFalse(self.manager.has_pending_session_for_message(other_pm))

        admin_pm = _make_group_message(
            text="Reply from PM for channel request",
            user=admin,
            chat_id=self.ADMIN_1,
            chat_type="private",
        )
        self.assertTrue(self.manager.has_pending_session_for_message(admin_pm))
        self.client.send_message.reset_mock()
        self.assertTrue(await self.manager.handle_custom_reply_message(self.client, admin_pm))
        self.assertEqual(self.client.send_message.call_args.kwargs["chat_id"], self.USER_1)
        self.assertIn("Reply from PM for channel request", self.client.send_message.call_args.kwargs["text"])

    async def test_non_admin_cannot_approve(self):
        doc = await self._submit()
        non_admin = _make_user(self.USER_2, first_name="Hacker")
        query = _make_query(data=f"req_app#{doc['request_id']}", user=non_admin, message_id=doc["admin_message_id"])

        self.client.send_message.reset_mock()
        await self.manager.handle_action_callback(self.client, query)

        query.answer.assert_awaited_once()
        self.assertEqual(query.answer.call_args.kwargs["text"], UNAUTHORIZED_ALERT)
        self.assertTrue(query.answer.call_args.kwargs["show_alert"])
        self.client.send_message.assert_not_awaited()
        stored = await self.req_db.get_request(doc["request_id"])
        self.assertEqual(stored["status"], "pending")

    async def test_invalid_request_id_handled_on_approve(self):
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        query = _make_query(data="req_app#REQ-9999", user=admin)
        await self.manager.handle_action_callback(self.client, query)
        query.answer.assert_awaited_once()
        self.assertTrue(query.answer.call_args.kwargs["show_alert"])
        self.assertIn("not be found", query.answer.call_args.kwargs["text"])

    async def test_already_approved_cannot_be_approved_again(self):
        doc = await self._submit()
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        q1 = _make_query(data=f"req_app#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        await self.manager.handle_action_callback(self.client, q1)

        self.client.send_message.reset_mock()
        q2 = _make_query(data=f"req_app#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        await self.manager.handle_action_callback(self.client, q2)

        q2.answer.assert_awaited_once()
        self.assertTrue(q2.answer.call_args.kwargs["show_alert"])
        self.assertIn("already been approved", q2.answer.call_args.kwargs["text"])
        self.client.send_message.assert_not_awaited()

    async def test_rejected_request_cannot_subsequently_be_approved(self):
        doc = await self._submit()
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        q1 = _make_query(data=f"req_rej#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        await self.manager.handle_action_callback(self.client, q1)

        self.client.send_message.reset_mock()
        q2 = _make_query(data=f"req_app#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        await self.manager.handle_action_callback(self.client, q2)

        self.assertIn("already been rejected", q2.answer.call_args.kwargs["text"])
        self.client.send_message.assert_not_awaited()
        stored = await self.req_db.get_request(doc["request_id"])
        self.assertEqual(stored["status"], "rejected")

    async def test_concurrent_approve_and_reject_only_one_wins(self):
        doc = await self._submit()
        a1 = _make_user(self.ADMIN_1, first_name="A1")
        a2 = _make_user(self.ADMIN_2, first_name="A2")
        q_app = _make_query(data=f"req_app#{doc['request_id']}", user=a1, message_id=doc["admin_message_id"])
        q_rej = _make_query(data=f"req_rej#{doc['request_id']}", user=a2, message_id=doc["admin_message_id"])

        self.client.send_message.reset_mock()
        await asyncio.gather(
            self.manager.handle_action_callback(self.client, q_app),
            self.manager.handle_action_callback(self.client, q_rej),
        )

        # Exactly one DM sent to requester
        self.assertEqual(self.client.send_message.await_count, 1)
        stored = await self.req_db.get_request(doc["request_id"])
        self.assertIn(stored["status"], ("approved", "rejected"))

    # ─── Rejection Tests ─────────────────────────────────────────────────────

    async def test_authorized_admin_can_reject_pending_request(self):
        doc = await self._submit()
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        query = _make_query(data=f"req_rej#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])

        self.client.send_message.reset_mock()
        await self.manager.handle_action_callback(self.client, query)

        updated = await self.req_db.get_request(doc["request_id"])
        self.assertEqual(updated["status"], "rejected")
        self.assertEqual(updated["processed_by"], self.ADMIN_1)

        dm_kwargs = self.client.send_message.call_args.kwargs
        self.assertEqual(dm_kwargs["chat_id"], self.USER_1)
        self.assertIn("Unfortunately, your request could not be accepted at this time.", dm_kwargs["text"])

        edit_args, edit_kwargs = query.message.edit_text.call_args
        self.assertIn("REQUEST REJECTED", edit_args[0])
        self.assertIsNone(edit_kwargs["reply_markup"])

    async def test_non_admin_cannot_reject(self):
        doc = await self._submit()
        non_admin = _make_user(self.USER_2, first_name="User")
        query = _make_query(data=f"req_rej#{doc['request_id']}", user=non_admin, message_id=doc["admin_message_id"])

        await self.manager.handle_action_callback(self.client, query)
        self.assertEqual(query.answer.call_args.kwargs["text"], UNAUTHORIZED_ALERT)
        self.assertEqual((await self.req_db.get_request(doc["request_id"]))["status"], "pending")

    async def test_invalid_request_id_handled_on_reject(self):
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        query = _make_query(data="req_rej#REQ-0000", user=admin)
        await self.manager.handle_action_callback(self.client, query)
        self.assertIn("not be found", query.answer.call_args.kwargs["text"])

    async def test_already_rejected_cannot_be_rejected_again(self):
        doc = await self._submit()
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        await self.manager.handle_action_callback(
            self.client, _make_query(data=f"req_rej#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        )
        self.client.send_message.reset_mock()
        q2 = _make_query(data=f"req_rej#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        await self.manager.handle_action_callback(self.client, q2)
        self.assertIn("already been rejected", q2.answer.call_args.kwargs["text"])
        self.client.send_message.assert_not_awaited()

    async def test_approved_request_cannot_subsequently_be_rejected(self):
        doc = await self._submit()
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        await self.manager.handle_action_callback(
            self.client, _make_query(data=f"req_app#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        )
        self.client.send_message.reset_mock()
        q2 = _make_query(data=f"req_rej#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        await self.manager.handle_action_callback(self.client, q2)
        self.assertIn("already been approved", q2.answer.call_args.kwargs["text"])
        self.client.send_message.assert_not_awaited()
        self.assertEqual((await self.req_db.get_request(doc["request_id"]))["status"], "approved")

    # ─── Custom Reply Tests ──────────────────────────────────────────────────

    async def test_custom_reply_delivers_to_requester_and_keeps_status_pending(self):
        doc = await self._submit(user_id=self.USER_1, title="Avngers Endgame")
        admin = _make_user(self.ADMIN_1, first_name="Boss")

        # Step 1: Admin clicks Custom Reply
        q_rep = _make_query(data=f"req_rep#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        self.client.send_message.reset_mock()
        await self.manager.handle_action_callback(self.client, q_rep)

        prompt_kwargs = self.client.send_message.call_args.kwargs
        self.assertEqual(prompt_kwargs["chat_id"], self.ADMIN_CHAT)
        self.assertIn("REQ-1001", prompt_kwargs["text"])
        self.assertIn("/cancel", prompt_kwargs["text"])

        # Step 2: Admin sends custom text in admin group
        self.client.send_message.reset_mock()
        reply_text = "Hello! Could you please verify the spelling & resend?"
        msg = _make_group_message(text=reply_text, user=admin, chat_id=self.ADMIN_CHAT)
        consumed = await self.manager.handle_custom_reply_message(self.client, msg)
        self.assertTrue(consumed)

        # Delivered to requester privately
        self.client.send_message.assert_awaited_once()
        dm_kwargs = self.client.send_message.call_args.kwargs
        self.assertEqual(dm_kwargs["chat_id"], self.USER_1)
        self.assertIn("verify the spelling &amp; resend?", dm_kwargs["text"])
        self.assertIn("REQ-1001", dm_kwargs["text"])

        # Admin confirmed
        msg.reply_text.assert_awaited_once()
        self.assertIn("successfully delivered", msg.reply_text.call_args.args[0])

        # Request status MUST remain pending
        stored = await self.req_db.get_request(doc["request_id"])
        self.assertEqual(stored["status"], "pending")
        self.assertIsNotNone(stored["last_admin_reply_at"])
        self.assertEqual(stored["last_admin_reply_by"], self.ADMIN_1)

    async def test_non_admin_cannot_start_custom_reply(self):
        doc = await self._submit()
        non_admin = _make_user(self.USER_2, first_name="Other")
        q_rep = _make_query(data=f"req_rep#{doc['request_id']}", user=non_admin, message_id=doc["admin_message_id"])

        self.client.send_message.reset_mock()
        await self.manager.handle_action_callback(self.client, q_rep)

        self.assertEqual(q_rep.answer.call_args.kwargs["text"], UNAUTHORIZED_ALERT)
        self.client.send_message.assert_not_awaited()
        sess, _ = self.sessions.get_session(self.ADMIN_CHAT, self.USER_2)
        self.assertIsNone(sess)

    async def test_custom_reply_rejects_empty_and_too_long_messages(self):
        doc = await self._submit()
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        await self.manager.handle_action_callback(
            self.client, _make_query(data=f"req_rep#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        )

        # Empty message rejected, session stays active
        empty_msg = _make_group_message(text="   ", user=admin, chat_id=self.ADMIN_CHAT)
        self.client.send_message.reset_mock()
        self.assertTrue(await self.manager.handle_custom_reply_message(self.client, empty_msg))
        self.client.send_message.assert_not_awaited()
        self.assertIn("Empty", empty_msg.reply_text.call_args.args[0])
        sess, expired = self.sessions.get_session(self.ADMIN_CHAT, self.ADMIN_1)
        self.assertIsNotNone(sess)
        self.assertFalse(expired)

        # Over-limit message rejected, session stays active
        long_msg = _make_group_message(
            text="X" * (MAX_CUSTOM_REPLY_CHARS + 50),
            user=admin,
            chat_id=self.ADMIN_CHAT,
        )
        self.assertTrue(await self.manager.handle_custom_reply_message(self.client, long_msg))
        self.client.send_message.assert_not_awaited()
        self.assertIn("too long", long_msg.reply_text.call_args.args[0])
        sess, _ = self.sessions.get_session(self.ADMIN_CHAT, self.ADMIN_1)
        self.assertIsNotNone(sess)

    async def test_cancel_command_cancels_active_session(self):
        doc = await self._submit()
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        await self.manager.handle_action_callback(
            self.client, _make_query(data=f"req_rep#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        )

        cancel_msg = _make_group_message(text="/cancel", user=admin, chat_id=self.ADMIN_CHAT)
        self.assertTrue(await self.manager.handle_cancel_command(self.client, cancel_msg))
        self.assertIn("cancelled", cancel_msg.reply_text.call_args.args[0])

        # Subsequent message is not consumed or delivered
        self.client.send_message.reset_mock()
        follow_up = _make_group_message(text="normal chat", user=admin, chat_id=self.ADMIN_CHAT)
        self.assertFalse(await self.manager.handle_custom_reply_message(self.client, follow_up))
        self.client.send_message.assert_not_awaited()

    async def test_expired_reply_session_is_rejected_and_cleared(self):
        doc = await self._submit()
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        await self.manager.handle_action_callback(
            self.client, _make_query(data=f"req_rep#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        )

        self.clock.advance(301)
        self.client.send_message.reset_mock()
        late_msg = _make_group_message(text="Sorry I'm late", user=admin, chat_id=self.ADMIN_CHAT)
        self.assertTrue(await self.manager.handle_custom_reply_message(self.client, late_msg))
        self.client.send_message.assert_not_awaited()
        self.assertIn("expired", late_msg.reply_text.call_args.args[0])

        # Session was cleared
        sess, _ = self.sessions.get_session(self.ADMIN_CHAT, self.ADMIN_1)
        self.assertIsNone(sess)

    async def test_multiple_admins_maintain_independent_sessions(self):
        doc1 = await self._submit(user_id=self.USER_1, name="Alice", title="Movie One")
        doc2 = await self._submit(user_id=self.USER_2, name="Bob", title="Movie Two")

        admin1 = _make_user(self.ADMIN_1, first_name="AdminOne")
        admin2 = _make_user(self.ADMIN_2, first_name="AdminTwo")

        await self.manager.handle_action_callback(
            self.client, _make_query(data=f"req_rep#{doc1['request_id']}", user=admin1, message_id=doc1["admin_message_id"])
        )
        await self.manager.handle_action_callback(
            self.client, _make_query(data=f"req_rep#{doc2['request_id']}", user=admin2, message_id=doc2["admin_message_id"])
        )

        self.client.send_message.reset_mock()
        msg2 = _make_group_message(text="Reply for Bob", user=admin2, chat_id=self.ADMIN_CHAT)
        msg1 = _make_group_message(text="Reply for Alice", user=admin1, chat_id=self.ADMIN_CHAT)

        await self.manager.handle_custom_reply_message(self.client, msg2)
        await self.manager.handle_custom_reply_message(self.client, msg1)

        calls = self.client.send_message.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].kwargs["chat_id"], self.USER_2)
        self.assertIn("Reply for Bob", calls[0].kwargs["text"])
        self.assertEqual(calls[1].kwargs["chat_id"], self.USER_1)
        self.assertIn("Reply for Alice", calls[1].kwargs["text"])

    async def test_admin_cannot_reply_to_mismatched_request_card(self):
        doc1 = await self._submit(user_id=self.USER_1, name="Alice", title="Movie One")
        doc2 = await self._submit(user_id=self.USER_2, name="Bob", title="Movie Two")
        admin1 = _make_user(self.ADMIN_1, first_name="AdminOne")

        await self.manager.handle_action_callback(
            self.client, _make_query(data=f"req_rep#{doc1['request_id']}", user=admin1, message_id=doc1["admin_message_id"])
        )

        self.client.send_message.reset_mock()
        # Admin accidentally swipes/replies to doc2's notification message while session is for doc1
        wrong_reply_target = SimpleNamespace(id=doc2["admin_message_id"])
        msg = _make_group_message(
            text="Wrong card reply",
            user=admin1,
            chat_id=self.ADMIN_CHAT,
            reply_to_message=wrong_reply_target,
        )
        consumed = await self.manager.handle_custom_reply_message(self.client, msg)
        self.assertTrue(consumed)
        self.client.send_message.assert_not_awaited()
        self.assertIn(doc2["request_id"], msg.reply_text.call_args.args[0])
        self.assertIn(doc1["request_id"], msg.reply_text.call_args.args[0])

    async def test_blocked_user_and_unreachable_delivery_failures_handled(self):
        doc = await self._submit(user_id=self.USER_1)
        admin = _make_user(self.ADMIN_1, first_name="Boss")

        await self.manager.handle_action_callback(
            self.client, _make_query(data=f"req_rep#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        )

        self.client.send_message = AsyncMock(side_effect=UserIsBlocked("blocked"))
        msg = _make_group_message(text="Checking in", user=admin, chat_id=self.ADMIN_CHAT)
        self.assertTrue(await self.manager.handle_custom_reply_message(self.client, msg))
        self.assertIn("blocked the bot", msg.reply_text.call_args.args[0])
        self.assertEqual((await self.req_db.get_request(doc["request_id"]))["status"], "pending")

        # Also verify PeerIdInvalid on approve still updates status safely without crashing
        self.client.send_message = AsyncMock(side_effect=PeerIdInvalid("no pm"))
        q_app = _make_query(data=f"req_app#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        await self.manager.handle_action_callback(self.client, q_app)
        self.assertEqual((await self.req_db.get_request(doc["request_id"]))["status"], "approved")
        self.assertTrue(q_app.answer.call_args.kwargs["show_alert"])
        self.assertIn("not started a private chat", q_app.answer.call_args.kwargs["text"])

    async def test_floodwait_retry_recovers_delivery(self):
        doc = await self._submit(user_id=self.USER_1)
        admin = _make_user(self.ADMIN_1, first_name="Boss")

        await self.manager.handle_action_callback(
            self.client, _make_query(data=f"req_rep#{doc['request_id']}", user=admin, message_id=doc["admin_message_id"])
        )

        attempts = {"n": 0}

        async def flaky_send(chat_id, text, **kwargs):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise FloodWait(0)
            return SimpleNamespace(id=900)

        self.client.send_message = AsyncMock(side_effect=flaky_send)
        msg = _make_group_message(text="Hello after FloodWait", user=admin, chat_id=self.ADMIN_CHAT)
        self.assertTrue(await self.manager.handle_custom_reply_message(self.client, msg))
        self.assertEqual(attempts["n"], 2)
        self.assertIn("successfully delivered", msg.reply_text.call_args.args[0])

    # ─── Backward Compatibility & Chat Context Security ──────────────────────

    async def test_legacy_record_missing_optional_fields_is_compatible(self):
        await self.fake_db["requests"].insert_one(
            {
                "request_id": "REQ-LEGACY-1",
                "user_id": self.USER_1,
                "content": "Inception 2010",
                "created_at": datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc),
            }
        )
        doc = await self.req_db.get_request("REQ-LEGACY-1")
        self.assertEqual(doc["status"], "pending")
        self.assertEqual(doc["requested_title"], "Inception 2010")
        self.assertIsNone(doc["processed_by"])

        admin = _make_user(self.ADMIN_1, first_name="Boss")
        query = _make_query(data="req_app#REQ-LEGACY-1", user=admin, chat_id=self.ADMIN_CHAT, message_id=888)
        await self.manager.handle_action_callback(self.client, query)
        updated = await self.req_db.get_request("REQ-LEGACY-1")
        self.assertEqual(updated["status"], "approved")

    async def test_callback_from_wrong_chat_is_rejected(self):
        doc = await self._submit()
        admin = _make_user(self.ADMIN_1, first_name="Boss")
        wrong_chat_query = _make_query(
            data=f"req_app#{doc['request_id']}",
            user=admin,
            chat_id=-1009999999999,
            message_id=doc["admin_message_id"],
        )
        await self.manager.handle_action_callback(self.client, wrong_chat_query)
        self.assertTrue(wrong_chat_query.answer.call_args.kwargs["show_alert"])
        self.assertIn("configured admin request group", wrong_chat_query.answer.call_args.kwargs["text"])
        self.assertEqual((await self.req_db.get_request(doc["request_id"]))["status"], "pending")

    def test_admin_auth_and_formatting_helpers(self):
        self.assertTrue(is_authorized_admin(_make_user(1315069250), [1315069250]))
        self.assertFalse(is_authorized_admin(_make_user(12345), [1315069250]))
        self.assertFalse(is_authorized_admin(None, [1315069250]))
        self.assertIsNone(normalize_request_doc(None))

        kb = build_admin_request_keyboard("REQ-1001", message_link="https://t.me/c/1/2")
        self.assertEqual(len(kb.inline_keyboard), 3)
        kb_pm = build_admin_request_keyboard("REQ-1001", message_link=None)
        self.assertEqual(len(kb_pm.inline_keyboard), 2)
        kb_invalid = build_admin_request_keyboard("REQ-1001", message_link="invalid://link")
        self.assertEqual(len(kb_invalid.inline_keyboard), 2)
        text = format_admin_request_text(
            {
                "request_id": "REQ-1001",
                "user_id": 123,
                "user_name": "<Wasim>",
                "requested_title": "Matrix",
                "status": "pending",
                "created_at": datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc),
            }
        )
        self.assertIn("NEW REQUEST", text)
        self.assertIn("&lt;Wasim&gt;", text)

    async def test_request_handlers_plugin_group_priority_and_stop_propagation(self):
        # Install minimal pyrogram + motor/users_chats_db stubs if not present in test env
        added_modules = []
        if "pyrogram" not in sys.modules:
            pyrogram_mod = types.ModuleType("pyrogram")
            types_mod = types.ModuleType("pyrogram.types")
            errors_mod = types.ModuleType("pyrogram.errors")
            enums_mod = types.ModuleType("pyrogram.enums")

            class StopPropagation(Exception):
                pass

            class Client:
                pass

            class _FilterObj:
                def __and__(self, other):
                    return self

                def __or__(self, other):
                    return self

            class _Filters:
                group = _FilterObj()
                private = _FilterObj()
                incoming = _FilterObj()

                @staticmethod
                def regex(*args, **kwargs):
                    return _FilterObj()

                @staticmethod
                def create(fn):
                    return _FilterObj()

            pyrogram_mod.Client = Client
            pyrogram_mod.StopPropagation = StopPropagation
            pyrogram_mod.filters = _Filters()
            pyrogram_mod.enums = enums_mod
            enums_mod.ParseMode = SimpleNamespace(HTML="HTML")
            types_mod.CallbackQuery = object
            types_mod.Message = object
            types_mod.ForceReply = lambda selective=True: SimpleNamespace(selective=selective)
            types_mod.InlineKeyboardButton = lambda *a, **kw: SimpleNamespace(a=a, kw=kw)
            types_mod.InlineKeyboardMarkup = lambda kb: SimpleNamespace(inline_keyboard=kb)
            errors_mod.FloodWait = FloodWait
            errors_mod.UserIsBlocked = UserIsBlocked
            errors_mod.InputUserDeactivated = InputUserDeactivated
            errors_mod.PeerIdInvalid = PeerIdInvalid
            errors_mod.ChatWriteForbidden = Exception
            errors_mod.MessageNotModified = Exception
            sys.modules["pyrogram"] = pyrogram_mod
            sys.modules["pyrogram.types"] = types_mod
            sys.modules["pyrogram.errors"] = errors_mod
            sys.modules["pyrogram.enums"] = enums_mod
            added_modules.extend(["pyrogram", "pyrogram.types", "pyrogram.errors", "pyrogram.enums"])

        if "VLCBox.util.base_clients" not in sys.modules:
            base_mod = types.ModuleType("VLCBox.util.base_clients")
            recorded_handlers = []

            class MainBot:
                @staticmethod
                def on_callback_query(*args, **kwargs):
                    def deco(fn):
                        recorded_handlers.append(("callback", kwargs.get("group", 0), fn))
                        return fn
                    return deco

                @staticmethod
                def on_message(*args, **kwargs):
                    def deco(fn):
                        recorded_handlers.append(("message", kwargs.get("group", 0), fn))
                        return fn
                    return deco

            base_mod.MainBot = MainBot
            base_mod._recorded_handlers = recorded_handlers
            sys.modules["VLCBox.util.base_clients"] = base_mod
            added_modules.append("VLCBox.util.base_clients")

        if "plugins" not in sys.modules:
            plugins_pkg = types.ModuleType("plugins")
            plugins_pkg.__path__ = [str(ROOT / "plugins")]
            sys.modules["plugins"] = plugins_pkg
            added_modules.append("plugins")

        try:
            import plugins.request_handlers as rh
            importlib.reload(rh)
            StopProp = sys.modules["pyrogram"].StopPropagation

            # Verify both handlers registered in group=-1
            recorded = sys.modules["VLCBox.util.base_clients"]._recorded_handlers
            self.assertTrue(any(kind == "callback" and grp == -1 for kind, grp, _ in recorded))
            self.assertTrue(any(kind == "message" and grp == -1 for kind, grp, _ in recorded))

            with patch.object(rh, "request_manager", self.manager):
                doc = await self._submit()
                admin = _make_user(self.ADMIN_1, first_name="Boss")

                # Callback stops propagation
                q_app = _make_query(
                    data=f"req_app#{doc['request_id']}",
                    user=admin,
                    message_id=doc["admin_message_id"],
                )
                with self.assertRaises(StopProp):
                    await rh.handle_request_action_callback(self.client, q_app)

                # Normal group message with NO active session passes through (no StopPropagation)
                normal_msg = _make_group_message(text="Inception", user=admin, chat_id=self.ADMIN_CHAT)
                await rh.handle_admin_reply_session_message(self.client, normal_msg)

                # Start a custom reply session on a new request, then /cancel stops propagation
                doc2 = await self._submit(title="Interstellar")
                q_rep = _make_query(
                    data=f"req_rep#{doc2['request_id']}",
                    user=admin,
                    message_id=doc2["admin_message_id"],
                )
                with self.assertRaises(StopProp):
                    await rh.handle_request_action_callback(self.client, q_rep)

                cancel_msg = _make_group_message(text="/cancel", user=admin, chat_id=self.ADMIN_CHAT)
                with self.assertRaises(StopProp):
                    await rh.handle_admin_reply_session_message(self.client, cancel_msg)
        finally:
            for mod_name in added_modules:
                sys.modules.pop(mod_name, None)

    def test_commands_and_pm_filter_wiring_preserved(self):
        commands_src = (ROOT / "plugins" / "commands.py").read_text(encoding="utf-8")
        pm_filter_src = (ROOT / "plugins" / "pm_filter.py").read_text(encoding="utf-8")

        self.assertIn("request_manager.submit_request(", commands_src)
        self.assertIn("(filters.group | filters.private)", commands_src)
        self.assertIn("async def total_requests", commands_src)
        self.assertIn("async def purge_requests", commands_src)

        self.assertIn("build_request_file_callback(mv_rqst)", pm_filter_src)
        self.assertIn("resolve_request_file_query(payload)", pm_filter_src)
        self.assertIn("request_manager.submit_request(", pm_filter_src)
        self.assertIn("is_authorized_admin(query.from_user)", pm_filter_src)


if __name__ == "__main__":
    unittest.main()
