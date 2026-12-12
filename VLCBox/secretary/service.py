# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

"""Core orchestration service for VLCBOX Private-Chat Secretary Mode."""

from __future__ import annotations

import html
import logging
import math
import os
import re
import uuid
from typing import Any, Callable, Dict, List, Optional, Sequence

from VLCBox.secretary.delivery import (
    AccessCheckResult,
    DeliveryResult,
    check_user_access,
    deliver_catalogue_file,
)
from VLCBox.secretary.matcher import (
    CatalogueFile,
    MatchAssessment,
    TitleGroup,
    assess_matches,
    filter_series_files,
    normalize_title,
    search_catalogue,
)
from VLCBox.secretary.parser import MediaIntent, parse_intent
from VLCBox.secretary.state import SecretarySession, SecretaryStateStore, state_store
from VLCBox.telegram.streaming import is_private_chat

try:
    from pyrogram import enums
    from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup
except ImportError:  # pragma: no cover - lightweight fallback for unit tests
    enums = None

    class InlineKeyboardButton:  # type: ignore[no-redef]
        def __init__(self, text: str, callback_data: Optional[str] = None, url: Optional[str] = None):
            self.text = text
            self.callback_data = callback_data
            self.url = url

    class InlineKeyboardMarkup:  # type: ignore[no-redef]
        def __init__(self, inline_keyboard):
            self.inline_keyboard = inline_keyboard


logger = logging.getLogger(__name__)
if logger.level == logging.NOTSET:
    logger.setLevel(logging.INFO)

ITEMS_PER_PAGE = 8
EPISODES_PER_PAGE = 12


def is_secretary_mode_enabled() -> bool:
    """Return whether Secretary Mode is enabled via SECRETARY_MODE_ENABLED (supports runtime env)."""
    try:
        import info
        current_env = os.environ.get("SECRETARY_MODE_ENABLED")
        import_env = getattr(info, "_SECRETARY_MODE_ENV_AT_IMPORT", None)
        if current_env != import_env:
            if current_env is None or str(current_env).strip() == "":
                return False
            return str(current_env).strip().lower() in ("true", "1", "yes", "on")
        return bool(getattr(info, "SECRETARY_MODE_ENABLED", False))
    except Exception:
        return False


def _html_parse_mode() -> Any:
    return getattr(enums, "ParseMode", None).HTML if enums is not None and hasattr(enums, "ParseMode") else None


def _format_size(num_bytes: int) -> str:
    try:
        from utils import get_size
        return get_size(int(num_bytes or 0))
    except Exception:
        return f"{num_bytes} B"


def _format_file_label(cf: CatalogueFile) -> str:
    parts: List[str] = []
    if cf.season is not None and cf.episode is not None:
        parts.append(f"S{cf.season:02d}E{cf.episode:02d}")
    elif cf.season is not None:
        parts.append(f"S{cf.season:02d}")
    if cf.quality:
        parts.append(cf.quality)
    if cf.language:
        parts.append(cf.language)
    parts.append(_format_size(cf.file_size))
    label = " • ".join(parts)
    if len(label) < 42:
        short_name = cf.display_name
        if len(short_name) > 28:
            short_name = short_name[:25] + "..."
        return f"{label} | {short_name}"
    return label[:60]


async def _send_panel(
    client: Any,
    chat_id: int,
    *,
    title: str,
    body_lines: List[Any],
    html_text: str,
    button_rows: List[List[Any]],
    reply_to_message_id: Optional[int] = None,
    edit_message: Any = None,
) -> Optional[int]:
    """Send or edit a Secretary UI panel using Rich Messages with clean HTML fallback."""
    from VLCBox.util.rich_message import (
        edit_rich_message,
        is_rich_messages_enabled,
        send_rich_message,
    )
    from VLCBox.util.rich_templates import build_link_delivery_rich_message

    if is_rich_messages_enabled():
        try:
            rich_payload = build_link_delivery_rich_message(title, body_lines, button_rows)
            if edit_message is not None and getattr(edit_message, "id", None) is not None:
                ok = await edit_rich_message(client, chat_id, int(edit_message.id), rich_payload)
                if ok:
                    return int(edit_message.id)
            else:
                sent = await send_rich_message(
                    client,
                    chat_id,
                    rich_payload,
                    reply_to_message_id=reply_to_message_id,
                )
                if sent:
                    return int(sent["message_id"])
        except Exception as exc:
            logger.warning("Rich panel fallback triggered (%s)", type(exc).__name__)

    markup = InlineKeyboardMarkup(button_rows) if button_rows else None
    pm_html = _html_parse_mode()
    if edit_message is not None and hasattr(edit_message, "edit_text"):
        try:
            edit_kwargs: Dict[str, Any] = {
                "reply_markup": markup,
                "disable_web_page_preview": True,
            }
            if pm_html is not None:
                edit_kwargs["parse_mode"] = pm_html
            await edit_message.edit_text(html_text, **edit_kwargs)
            return getattr(edit_message, "id", None)
        except Exception:
            pass

    send_kwargs: Dict[str, Any] = {
        "chat_id": chat_id,
        "text": html_text,
        "reply_markup": markup,
        "reply_to_message_id": reply_to_message_id,
        "disable_web_page_preview": True,
    }
    if pm_html is not None:
        send_kwargs["parse_mode"] = pm_html
    sent_msg = await client.send_message(**send_kwargs)
    return getattr(sent_msg, "id", None)


async def _answer_cb_safe(query: Any, text: Optional[str] = None, *, show_alert: bool = False) -> None:
    try:
        kwargs: Dict[str, Any] = {}
        if text is not None:
            kwargs["text"] = text
        if show_alert:
            kwargs["show_alert"] = True
        await query.answer(**kwargs)
    except Exception:
        pass


class SecretaryService:
    """Private-chat intelligent movie and TV-series request assistant."""

    def __init__(
        self,
        *,
        state: Optional[SecretaryStateStore] = None,
        search_fn: Optional[Callable[..., Any]] = None,
        collections: Optional[Sequence[Any]] = None,
        get_file_details_fn: Optional[Callable[[str], Any]] = None,
        access_checker: Optional[Callable[..., Any]] = None,
        file_deliverer: Optional[Callable[..., Any]] = None,
        request_manager_obj: Any = None,
        reqst_channel_provider: Optional[Callable[[], Optional[int]]] = None,
        schedule_auto_delete: bool = True,
    ):
        self.state = state or state_store
        self._search_fn = search_fn
        self._collections = collections
        self._get_file_details_fn = get_file_details_fn
        self._access_checker = access_checker or check_user_access
        self._file_deliverer = file_deliverer or deliver_catalogue_file
        self._request_manager = request_manager_obj
        self._reqst_channel_provider = reqst_channel_provider
        self._schedule_auto_delete = schedule_auto_delete

    def _get_request_manager(self) -> Any:
        if self._request_manager is not None:
            return self._request_manager
        from VLCBox.request_manager import request_manager
        return request_manager

    def _get_reqst_channel(self) -> Optional[int]:
        if self._reqst_channel_provider is not None:
            return self._reqst_channel_provider()
        from info import REQST_CHANNEL
        return REQST_CHANNEL

    @staticmethod
    def _is_valid_private_context(chat: Any, user: Any) -> bool:
        if chat is None or user is None:
            return False
        if getattr(user, "is_bot", False):
            return False
        chat_id = getattr(chat, "id", None)
        chat_type = getattr(chat, "type", None)
        if not is_private_chat(chat_id, chat_type):
            return False
        uid = getattr(user, "id", None)
        return uid is not None and int(uid) > 0

    async def handle_message(
        self,
        client: Any,
        message: Any,
        *,
        correlation_id: Optional[str] = None,
    ) -> bool:
        """
        Handle an incoming private text message for Secretary Mode.

        Returns True if handled by Secretary Mode; False if rejected (non-private chat,
        bot sender, command/hashtag, or invalid context).
        """
        cid = correlation_id or uuid.uuid4().hex[:8]
        chat = getattr(message, "chat", None)
        user = getattr(message, "from_user", None)
        chat_valid = self._is_valid_private_context(chat, user)
        logger.info(
            "[SECRETARY][cid=%s] 4. Chat type validated valid=%s chat_type=%s",
            cid,
            chat_valid,
            getattr(getattr(chat, "type", None), "value", getattr(chat, "type", None)),
        )
        if not chat_valid:
            return False

        raw_text = getattr(message, "text", None)
        if not isinstance(raw_text, str):
            return False
        stripped = raw_text.strip()
        if stripped.startswith("/") or stripped.startswith("#"):
            return False

        user_id = int(user.id)
        chat_id = int(chat.id)
        msg_id = getattr(message, "id", None)

        lock = self.state.get_user_lock(user_id)
        async with lock:
            logger.info("[SECRETARY][cid=%s] 6. Intent parser called", cid)
            intent = parse_intent(stripped)
            logger.info(
                "[SECRETARY][cid=%s] 7. Intent detected content_type=%s intent=%s year=%s season=%s episode=%s quality=%s followup=%s",
                cid,
                intent.content_type,
                intent.intent,
                intent.year,
                intent.season,
                intent.episode,
                intent.quality,
                intent.is_follow_up_hint,
            )

            if intent.intent == "cancel":
                cleared = self.state.clear_session(user_id)
                reply_txt = (
                    "❌ Cancelled your current selection. Send any movie or series name whenever you're ready."
                    if cleared
                    else "👍 Nothing active to cancel. Send a movie or series name to search!"
                )
                await client.send_message(chat_id=chat_id, text=reply_txt, reply_to_message_id=msg_id)
                logger.info("[SECRETARY][cid=%s] 9. Response generated outcome=cancel", cid)
                return True

            # Check whether this message is a short follow-up to an active session
            active_session, was_expired = self.state.get_session(user_id)
            if active_session is not None and self._is_session_followup(active_session, stripped, intent):
                res_ok = await self._handle_followup_message(
                    client, message, active_session, stripped, intent
                )
                logger.info("[SECRETARY][cid=%s] 9. Response generated outcome=followup handled=%s", cid, res_ok)
                return res_ok

            if active_session is None and was_expired and (
                intent.is_follow_up_hint or stripped.isdigit()
            ):
                await client.send_message(
                    chat_id=chat_id,
                    text="⌛ Your previous selection has expired. Please send the movie or series name again.",
                    reply_to_message_id=msg_id,
                )
                logger.info("[SECRETARY][cid=%s] 9. Response generated outcome=expired_followup", cid)
                return True

            if intent.is_follow_up_hint and active_session is None:
                await client.send_message(
                    chat_id=chat_id,
                    text="🎬 Please include the movie or series name (for example: <code>Interstellar 2014</code> or <code>Breaking Bad S01E01</code>).",
                    reply_to_message_id=msg_id,
                    **({"parse_mode": _html_parse_mode()} if _html_parse_mode() is not None else {}),
                )
                logger.info("[SECRETARY][cid=%s] 9. Response generated outcome=missing_title_hint", cid)
                return True

            if intent.intent == "empty":
                await client.send_message(
                    chat_id=chat_id,
                    text="💬 Please type a movie or TV-series name so I can look it up for you.",
                    reply_to_message_id=msg_id,
                )
                logger.info("[SECRETARY][cid=%s] 9. Response generated outcome=empty", cid)
                return True

            if intent.intent == "non_media":
                await client.send_message(
                    chat_id=chat_id,
                    text=(
                        "👋 Hi! I'm your VLCBOX movie & series assistant.\n\n"
                        "Just tell me what you want to watch, for example:\n"
                        "• <code>Give me Interstellar 2014</code>\n"
                        "• <code>Breaking Bad S01E01</code>\n"
                        "• <code>Find Money Heist 1080p</code>"
                    ),
                    reply_to_message_id=msg_id,
                    **({"parse_mode": _html_parse_mode()} if _html_parse_mode() is not None else {}),
                )
                logger.info("[SECRETARY][cid=%s] 9. Response generated outcome=non_media", cid)
                return True

            if intent.intent == "latest_episode" and not intent.title:
                await client.send_message(
                    chat_id=chat_id,
                    text="📺 Which series would you like the latest episode for? Example: <code>Latest episode of Breaking Bad</code>",
                    reply_to_message_id=msg_id,
                    **({"parse_mode": _html_parse_mode()} if _html_parse_mode() is not None else {}),
                )
                logger.info("[SECRETARY][cid=%s] 9. Response generated outcome=latest_missing_title", cid)
                return True

            # Topic change or fresh request: safely replace any old pending session
            self.state.clear_session(user_id)

            # Enforce global ban & subscription checks before exposing/delivering catalogue items
            access = await self._access_checker(
                client,
                user,
                message,
                notify_on_deny=True,
                reply_to_message_id=msg_id,
            )
            logger.info(
                "[SECRETARY][cid=%s] 5. User permission checked allowed=%s reason=%s",
                cid,
                access.allowed,
                access.reason,
            )
            if not access.allowed:
                logger.info("[SECRETARY][cid=%s] 9. Response generated outcome=access_denied reason=%s", cid, access.reason)
                return True

            docs = await search_catalogue(
                intent,
                chat_id,
                search_fn=self._search_fn,
                collections=self._collections,
            )
            assessment = assess_matches(intent, docs)
            logger.info(
                "[SECRETARY][cid=%s] 8. Catalogue search called candidate_count=%s confidence=%s",
                cid,
                len(docs),
                assessment.confidence,
            )
            handled = await self._process_assessment(
                client, message, intent, assessment, access
            )
            logger.info(
                "[SECRETARY][cid=%s] 9. Response generated outcome=processed handled=%s confidence=%s",
                cid,
                handled,
                assessment.confidence,
            )
            return handled

    @staticmethod
    def _is_session_followup(session: SecretarySession, raw_text: str, intent: MediaIntent) -> bool:
        if intent.is_follow_up_hint:
            return True
        if raw_text.strip().isdigit():
            return True
        if session.stage == "awaiting_quality" and intent.quality and not intent.title:
            return True
        if session.stage in ("awaiting_season", "awaiting_episode") and (
            (intent.season is not None or intent.episode is not None) and not intent.title
        ):
            return True
        return False

    async def _handle_followup_message(
        self,
        client: Any,
        message: Any,
        session: SecretarySession,
        raw_text: str,
        intent: MediaIntent,
    ) -> bool:
        user = message.from_user
        chat_id = int(message.chat.id)
        msg_id = getattr(message, "id", None)
        self.state.refresh_session(session)

        # Numeric index follow-up ("1", "2", ...)
        if raw_text.strip().isdigit():
            num = int(raw_text.strip())
            if session.stage == "awaiting_title_choice":
                idx = num - 1
                if 0 <= idx < len(session.groups):
                    chosen = session.groups[idx]
                    return await self._route_selected_group(
                        client, user, chat_id, session, chosen, reply_to_message_id=msg_id
                    )
                await client.send_message(
                    chat_id=chat_id,
                    text=f"⚠️ Please choose a number between 1 and {len(session.groups)}, or tap a button above.",
                    reply_to_message_id=msg_id,
                )
                return True

            if session.stage == "awaiting_quality":
                idx = num - 1
                if 0 <= idx < len(session.files):
                    return await self._deliver_from_session(
                        client, user, chat_id, session, idx, reply_to_message_id=msg_id
                    )
                await client.send_message(
                    chat_id=chat_id,
                    text=f"⚠️ Please pick a valid option (1–{len(session.files)}), or tap a button above.",
                    reply_to_message_id=msg_id,
                )
                return True

            if session.stage == "awaiting_season":
                if num in session.available_seasons:
                    return await self._handle_season_selection(
                        client, user, chat_id, session, num, reply_to_message_id=msg_id
                    )
                await client.send_message(
                    chat_id=chat_id,
                    text=f"⚠️ Season {num} isn't listed. Available seasons: {', '.join(str(s) for s in session.available_seasons)}.",
                    reply_to_message_id=msg_id,
                )
                return True

            if session.stage == "awaiting_episode":
                if num in session.available_episodes:
                    return await self._handle_episode_selection(
                        client, user, chat_id, session, session.selected_season, num, reply_to_message_id=msg_id
                    )
                await client.send_message(
                    chat_id=chat_id,
                    text=f"⚠️ Episode {num} isn't in that list. Please pick one of the listed episodes or tap a button.",
                    reply_to_message_id=msg_id,
                )
                return True

        # Quality follow-up ("720p", "1080p")
        if intent.quality and session.stage == "awaiting_quality":
            matching_indices = [
                i for i, cf in enumerate(session.files)
                if cf.quality == intent.quality
            ]
            if len(matching_indices) == 1:
                return await self._deliver_from_session(
                    client, user, chat_id, session, matching_indices[0], reply_to_message_id=msg_id
                )
            if len(matching_indices) > 1:
                filtered = [session.files[i] for i in matching_indices]
                session.files = filtered
                session.page = 0
                await self._present_quality_selection(
                    client, chat_id, session, reply_to_message_id=msg_id
                )
                return True
            avail_q = sorted({cf.quality for cf in session.files if cf.quality})
            hint = f" Available: {', '.join(avail_q)}." if avail_q else ""
            await client.send_message(
                chat_id=chat_id,
                text=f"⚠️ No {intent.quality} version found for this title.{hint} Please choose one of the buttons above or send /cancel.",
                reply_to_message_id=msg_id,
            )
            return True

        # Season / Episode follow-up ("Season 1", "S01E02", "Episode 5")
        if session.selected_group and session.selected_group.is_series:
            if intent.season is not None and intent.episode is not None:
                return await self._handle_episode_selection(
                    client, user, chat_id, session, intent.season, intent.episode, reply_to_message_id=msg_id
                )
            if intent.season is not None:
                return await self._handle_season_selection(
                    client, user, chat_id, session, intent.season, reply_to_message_id=msg_id
                )
            if intent.episode is not None:
                return await self._handle_episode_selection(
                    client, user, chat_id, session, session.selected_season, intent.episode, reply_to_message_id=msg_id
                )

        await client.send_message(
            chat_id=chat_id,
            text="🤔 I didn't understand that follow-up. Please tap one of the options above, type a new title, or send <code>cancel</code>.",
            reply_to_message_id=msg_id,
        )
        return True

    async def _process_assessment(
        self,
        client: Any,
        message: Any,
        intent: MediaIntent,
        assessment: MatchAssessment,
        access: AccessCheckResult,
    ) -> bool:
        chat_id = int(message.chat.id)
        user = message.from_user
        msg_id = getattr(message, "id", None)

        if assessment.confidence in ("none", "low"):
            return await self._present_not_found(
                client, user, chat_id, intent, assessment, reply_to_message_id=msg_id
            )

        if assessment.confidence == "medium":
            return await self._present_title_disambiguation(
                client, user, chat_id, intent, assessment.suggestions, reply_to_message_id=msg_id
            )

        # High confidence single match
        assert assessment.best_group is not None
        session = self.state.create_session(
            user_id=int(user.id),
            chat_id=chat_id,
            stage="routing",
            intent=intent,
            selected_group=assessment.best_group,
            requested_query=intent.title or intent.raw_text,
        )
        return await self._route_selected_group(
            client,
            user,
            chat_id,
            session,
            assessment.best_group,
            access=access,
            reply_to_message_id=msg_id,
        )

    async def _present_not_found(
        self,
        client: Any,
        user: Any,
        chat_id: int,
        intent: MediaIntent,
        assessment: MatchAssessment,
        *,
        reply_to_message_id: Optional[int] = None,
        custom_label: Optional[str] = None,
    ) -> bool:
        query_label = custom_label or intent.title or intent.raw_text
        if intent.year and str(intent.year) not in query_label:
            query_label = f"{query_label} ({intent.year})"

        session = self.state.create_session(
            user_id=int(user.id),
            chat_id=chat_id,
            stage="not_found",
            intent=intent,
            requested_query=query_label,
        )

        safe_label = html.escape(query_label)
        if assessment.year_mismatch and intent.year is not None:
            msg_text = (
                f"😕 I couldn't find <b>{safe_label}</b> for the year <b>{intent.year}</b> in our catalogue.\n\n"
                "Make sure the title and year are spelled correctly, or request it below."
            )
            plain_msg = (
                f"I couldn't find {query_label} for the year {intent.year} in our catalogue.\n\n"
                "Please double-check the spelling or submit a request below."
            )
        elif assessment.confidence == "low":
            msg_text = (
                f"🤔 I couldn't find a confident match for <b>{safe_label}</b>.\n\n"
                "Please clarify the full title (and year if it's a movie), or submit a request below."
            )
            plain_msg = (
                f"I couldn't find a confident match for {query_label}.\n\n"
                "Please clarify the full title or submit a request below."
            )
        else:
            msg_text = (
                f"❌ <b>{safe_label}</b> is not currently available in our catalogue.\n\n"
                "You can submit a request to our admins below."
            )
            plain_msg = (
                f"{query_label} is not currently available in our catalogue.\n\n"
                "You can submit a request to our admins below."
            )

        btn_rows: List[List[Any]] = []
        if self._get_reqst_channel() is not None:
            btn_rows.append([
                InlineKeyboardButton("📩 Request This Title", callback_data=f"sec#req#{session.session_id}")
            ])
        btn_rows.append([
            InlineKeyboardButton("✖️ Cancel", callback_data=f"sec#cancel#{session.session_id}")
        ])

        sent_id = await _send_panel(
            client,
            chat_id,
            title="🔍 Not Found in Catalogue",
            body_lines=[plain_msg],
            html_text=msg_text,
            button_rows=btn_rows,
            reply_to_message_id=reply_to_message_id,
        )
        session.prompt_message_id = sent_id
        return True

    async def _present_title_disambiguation(
        self,
        client: Any,
        user: Any,
        chat_id: int,
        intent: MediaIntent,
        groups: List[TitleGroup],
        *,
        reply_to_message_id: Optional[int] = None,
    ) -> bool:
        session = self.state.create_session(
            user_id=int(user.id),
            chat_id=chat_id,
            stage="awaiting_title_choice",
            intent=intent,
            groups=groups[:6],
            requested_query=intent.title or intent.raw_text,
        )

        lines_html = ["🔎 <b>Multiple matching titles found.</b> Please choose the exact one:\n"]
        lines_plain = ["Multiple matching titles found. Please choose the exact one:\n"]
        btn_rows: List[List[Any]] = []

        for idx, grp in enumerate(session.groups):
            yr = f" ({grp.year})" if grp.year else ""
            kind = "Series" if grp.is_series else "Movie"
            label = f"{idx + 1}. {grp.display_title}{yr} [{kind}]"
            lines_html.append(f"• <b>{idx + 1}.</b> {html.escape(grp.display_title)}{yr} <i>({kind}, {len(grp.files)} file{'s' if len(grp.files) != 1 else ''})</i>")
            lines_plain.append(f"• {label} ({len(grp.files)} files)")
            btn_rows.append([
                InlineKeyboardButton(label[:60], callback_data=f"sec#pick#{session.session_id}#{idx}")
            ])

        btn_rows.append([
            InlineKeyboardButton("✖️ Cancel", callback_data=f"sec#cancel#{session.session_id}")
        ])

        sent_id = await _send_panel(
            client,
            chat_id,
            title="🎬 Select Matching Title",
            body_lines=["\n".join(lines_plain)],
            html_text="\n".join(lines_html),
            button_rows=btn_rows,
            reply_to_message_id=reply_to_message_id,
        )
        session.prompt_message_id = sent_id
        return True

    async def _route_selected_group(
        self,
        client: Any,
        user: Any,
        chat_id: int,
        session: SecretarySession,
        group: TitleGroup,
        *,
        access: Optional[AccessCheckResult] = None,
        reply_to_message_id: Optional[int] = None,
        edit_message: Any = None,
    ) -> bool:
        session.selected_group = group
        intent = session.intent

        # Series routing
        if group.is_series or intent.season is not None or intent.episode is not None or intent.intent == "latest_episode":
            res = filter_series_files(
                group,
                season=intent.season,
                episode=intent.episode,
                quality=intent.quality,
                latest=(intent.intent == "latest_episode"),
            )
            status = res["status"]

            if status == "episode_found":
                ep_files: List[CatalogueFile] = res["files"]
                session.selected_season = res.get("season")
                session.selected_episode = res.get("episode")
                session.files = ep_files
                if len(ep_files) == 1:
                    return await self._deliver_from_session(
                        client, user, chat_id, session, 0, access=access, reply_to_message_id=reply_to_message_id
                    )
                session.stage = "awaiting_quality"
                session.page = 0
                await self._present_quality_selection(
                    client, chat_id, session, reply_to_message_id=reply_to_message_id, edit_message=edit_message
                )
                return True

            if status == "ambiguous_season":
                session.stage = "awaiting_season"
                session.selected_episode = intent.episode
                session.available_seasons = res["available_seasons"]
                await self._present_season_picker(
                    client, chat_id, session, reply_to_message_id=reply_to_message_id, edit_message=edit_message
                )
                return True

            if status == "season_found":
                session.selected_season = res["season"]
                session.files = res["files"]
                session.available_seasons = res["available_seasons"]
                session.available_episodes = res["available_episodes"]
                if session.available_episodes:
                    session.stage = "awaiting_episode"
                    session.page = 0
                    await self._present_episode_picker(
                        client, chat_id, session, reply_to_message_id=reply_to_message_id, edit_message=edit_message
                    )
                    return True
                # Only season pack(s) available
                if len(session.files) == 1:
                    return await self._deliver_from_session(
                        client, user, chat_id, session, 0, access=access, reply_to_message_id=reply_to_message_id
                    )
                session.stage = "awaiting_quality"
                session.page = 0
                await self._present_quality_selection(
                    client, chat_id, session, reply_to_message_id=reply_to_message_id, edit_message=edit_message
                )
                return True

            if status == "series_overview":
                session.available_seasons = res["available_seasons"]
                session.available_episodes = res["available_episodes"]
                session.files = res["files"]
                if session.available_seasons:
                    session.stage = "awaiting_season"
                    await self._present_season_picker(
                        client, chat_id, session, reply_to_message_id=reply_to_message_id, edit_message=edit_message
                    )
                    return True
                if len(session.files) == 1:
                    return await self._deliver_from_session(
                        client, user, chat_id, session, 0, access=access, reply_to_message_id=reply_to_message_id
                    )
                session.stage = "awaiting_quality"
                session.page = 0
                await self._present_quality_selection(
                    client, chat_id, session, reply_to_message_id=reply_to_message_id, edit_message=edit_message
                )
                return True

            # missing_season / missing_episode / no_episodes
            return await self._present_missing_series_part(
                client,
                user,
                chat_id,
                session,
                status=status,
                season=intent.season,
                episode=intent.episode,
                available_seasons=res.get("available_seasons", []),
                reply_to_message_id=reply_to_message_id,
                edit_message=edit_message,
            )

        # Movie routing
        files = list(group.files)
        quality_note = ""
        if intent.quality:
            q_files = [f for f in files if f.quality == intent.quality]
            if q_files:
                files = q_files
            else:
                quality_note = f"⚠️ Requested quality ({intent.quality}) wasn't found. Showing available versions instead.\n\n"

        session.files = files
        if len(files) == 1 and not quality_note:
            return await self._deliver_from_session(
                client, user, chat_id, session, 0, access=access, reply_to_message_id=reply_to_message_id
            )

        session.stage = "awaiting_quality"
        session.page = 0
        await self._present_quality_selection(
            client,
            chat_id,
            session,
            note=quality_note,
            reply_to_message_id=reply_to_message_id,
            edit_message=edit_message,
        )
        return True

    async def _present_season_picker(
        self,
        client: Any,
        chat_id: int,
        session: SecretarySession,
        *,
        reply_to_message_id: Optional[int] = None,
        edit_message: Any = None,
    ) -> None:
        grp = session.selected_group
        title_str = grp.display_title if grp else session.requested_query
        yr = f" ({grp.year})" if grp and grp.year else ""
        ep_hint = f" (for Episode {session.selected_episode})" if session.selected_episode else ""

        html_text = (
            f"📺 <b>{html.escape(title_str)}{yr}</b>\n\n"
            f"Which season would you like{ep_hint}?"
        )
        plain_text = f"{title_str}{yr}\n\nWhich season would you like{ep_hint}?"

        btn_rows: List[List[Any]] = []
        row: List[Any] = []
        for s_num in session.available_seasons:
            row.append(InlineKeyboardButton(f"Season {s_num}", callback_data=f"sec#sea#{session.session_id}#{s_num}"))
            if len(row) == 2:
                btn_rows.append(row)
                row = []
        if row:
            btn_rows.append(row)
        btn_rows.append([InlineKeyboardButton("✖️ Cancel", callback_data=f"sec#cancel#{session.session_id}")])

        sent_id = await _send_panel(
            client,
            chat_id,
            title=f"📺 {title_str}{yr}",
            body_lines=[plain_text],
            html_text=html_text,
            button_rows=btn_rows,
            reply_to_message_id=reply_to_message_id,
            edit_message=edit_message,
        )
        session.prompt_message_id = sent_id

    async def _present_episode_picker(
        self,
        client: Any,
        chat_id: int,
        session: SecretarySession,
        *,
        reply_to_message_id: Optional[int] = None,
        edit_message: Any = None,
    ) -> None:
        grp = session.selected_group
        title_str = grp.display_title if grp else session.requested_query
        season_num = session.selected_season
        eps = session.available_episodes
        total_pages = max(1, math.ceil(len(eps) / EPISODES_PER_PAGE))
        page = max(0, min(session.page, total_pages - 1))
        session.page = page
        chunk = eps[page * EPISODES_PER_PAGE:(page + 1) * EPISODES_PER_PAGE]

        html_text = (
            f"📺 <b>{html.escape(title_str)} — Season {season_num}</b>\n\n"
            f"Select an episode ({len(eps)} available):"
        )
        plain_text = f"{title_str} — Season {season_num}\nSelect an episode ({len(eps)} available):"

        btn_rows: List[List[Any]] = []
        row: List[Any] = []
        for ep in chunk:
            row.append(
                InlineKeyboardButton(
                    f"E{ep:02d}",
                    callback_data=f"sec#ep#{session.session_id}#{season_num or 0}#{ep}",
                )
            )
            if len(row) == 4:
                btn_rows.append(row)
                row = []
        if row:
            btn_rows.append(row)

        if total_pages > 1:
            nav: List[Any] = []
            if page > 0:
                nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"sec#page#{session.session_id}#{page - 1}"))
            nav.append(InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data=f"sec#page#{session.session_id}#{page}"))
            if page + 1 < total_pages:
                nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"sec#page#{session.session_id}#{page + 1}"))
            btn_rows.append(nav)

        btn_rows.append([InlineKeyboardButton("✖️ Cancel", callback_data=f"sec#cancel#{session.session_id}")])

        sent_id = await _send_panel(
            client,
            chat_id,
            title=f"📺 {title_str} — Season {season_num}",
            body_lines=[plain_text],
            html_text=html_text,
            button_rows=btn_rows,
            reply_to_message_id=reply_to_message_id,
            edit_message=edit_message,
        )
        session.prompt_message_id = sent_id

    async def _present_quality_selection(
        self,
        client: Any,
        chat_id: int,
        session: SecretarySession,
        *,
        note: str = "",
        reply_to_message_id: Optional[int] = None,
        edit_message: Any = None,
    ) -> None:
        grp = session.selected_group
        title_str = grp.display_title if grp else session.requested_query
        yr = f" ({grp.year})" if grp and grp.year else ""
        ep_part = ""
        if session.selected_season is not None and session.selected_episode is not None:
            ep_part = f" — S{session.selected_season:02d}E{session.selected_episode:02d}"
        elif session.selected_season is not None:
            ep_part = f" — Season {session.selected_season}"

        files = session.files
        total_pages = max(1, math.ceil(len(files) / ITEMS_PER_PAGE))
        page = max(0, min(session.page, total_pages - 1))
        session.page = page
        start = page * ITEMS_PER_PAGE
        chunk = files[start:start + ITEMS_PER_PAGE]

        lines_html = [f"🎬 <b>{html.escape(title_str)}{yr}{ep_part}</b>\n"]
        lines_plain = [f"{title_str}{yr}{ep_part}\n"]
        if note:
            lines_html.append(html.escape(note))
            lines_plain.append(note)
        lines_html.append("Which version would you like?\n")
        lines_plain.append("Which version would you like?\n")

        btn_rows: List[List[Any]] = []
        for offset_i, cf in enumerate(chunk):
            idx = start + offset_i
            q_label = cf.quality or "Standard"
            size_label = _format_size(cf.file_size)
            lang_label = f" • {cf.language}" if cf.language else ""
            lines_html.append(f"• <b>{idx + 1}.</b> {html.escape(q_label)}{html.escape(lang_label)} — {size_label}")
            lines_plain.append(f"• {idx + 1}. {q_label}{lang_label} — {size_label}")
            btn_rows.append([
                InlineKeyboardButton(
                    _format_file_label(cf),
                    callback_data=f"sec#file#{session.session_id}#{idx}",
                )
            ])

        if total_pages > 1:
            nav: List[Any] = []
            if page > 0:
                nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"sec#page#{session.session_id}#{page - 1}"))
            nav.append(InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data=f"sec#page#{session.session_id}#{page}"))
            if page + 1 < total_pages:
                nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"sec#page#{session.session_id}#{page + 1}"))
            btn_rows.append(nav)

        btn_rows.append([InlineKeyboardButton("✖️ Cancel", callback_data=f"sec#cancel#{session.session_id}")])

        sent_id = await _send_panel(
            client,
            chat_id,
            title=f"🎞️ {title_str}{yr}{ep_part}",
            body_lines=["\n".join(lines_plain)],
            html_text="\n".join(lines_html),
            button_rows=btn_rows,
            reply_to_message_id=reply_to_message_id,
            edit_message=edit_message,
        )
        session.prompt_message_id = sent_id

    async def _present_missing_series_part(
        self,
        client: Any,
        user: Any,
        chat_id: int,
        session: SecretarySession,
        *,
        status: str,
        season: Optional[int],
        episode: Optional[int],
        available_seasons: List[int],
        reply_to_message_id: Optional[int] = None,
        edit_message: Any = None,
    ) -> bool:
        grp = session.selected_group
        title_str = grp.display_title if grp else session.requested_query
        if season is not None and episode is not None:
            requested_part = f"{title_str} S{season:02d}E{episode:02d}"
            what = f"Season {season} Episode {episode}"
        elif episode is not None:
            requested_part = f"{title_str} E{episode:02d}"
            what = f"Episode {episode}"
        elif season is not None:
            requested_part = f"{title_str} Season {season}"
            what = f"Season {season}"
        else:
            requested_part = title_str
            what = "Requested episodes"

        session.stage = "not_found"
        session.requested_query = requested_part

        avail_note = ""
        if available_seasons:
            avail_note = f"\nAvailable seasons in catalogue: {', '.join(f'S{s:02d}' for s in available_seasons)}."

        html_text = (
            f"❌ <b>{html.escape(what)}</b> of <b>{html.escape(title_str)}</b> is not available right now."
            f"{html.escape(avail_note)}\n\n"
            "You can request it from our admins below."
        )
        plain_text = (
            f"{what} of {title_str} is not available right now.{avail_note}\n\n"
            "You can request it from our admins below."
        )

        btn_rows: List[List[Any]] = []
        if self._get_reqst_channel() is not None:
            btn_rows.append([
                InlineKeyboardButton("📩 Request Missing Episode/Season", callback_data=f"sec#req#{session.session_id}")
            ])
        btn_rows.append([InlineKeyboardButton("✖️ Cancel", callback_data=f"sec#cancel#{session.session_id}")])

        sent_id = await _send_panel(
            client,
            chat_id,
            title="📺 Episode Unavailable",
            body_lines=[plain_text],
            html_text=html_text,
            button_rows=btn_rows,
            reply_to_message_id=reply_to_message_id,
            edit_message=edit_message,
        )
        session.prompt_message_id = sent_id
        return True

    async def _handle_season_selection(
        self,
        client: Any,
        user: Any,
        chat_id: int,
        session: SecretarySession,
        season_num: int,
        *,
        reply_to_message_id: Optional[int] = None,
        edit_message: Any = None,
    ) -> bool:
        grp = session.selected_group
        if grp is None:
            return False
        ep_target = session.selected_episode
        res = filter_series_files(
            grp,
            season=season_num,
            episode=ep_target,
            quality=session.intent.quality,
        )
        if res["status"] == "episode_found":
            session.selected_season = season_num
            session.selected_episode = ep_target
            session.files = res["files"]
            if len(session.files) == 1:
                return await self._deliver_from_session(
                    client, user, chat_id, session, 0, reply_to_message_id=reply_to_message_id
                )
            session.stage = "awaiting_quality"
            session.page = 0
            await self._present_quality_selection(
                client, chat_id, session, reply_to_message_id=reply_to_message_id, edit_message=edit_message
            )
            return True

        if res["status"] == "season_found":
            session.selected_season = season_num
            session.files = res["files"]
            session.available_episodes = res["available_episodes"]
            if session.available_episodes:
                session.stage = "awaiting_episode"
                session.page = 0
                await self._present_episode_picker(
                    client, chat_id, session, reply_to_message_id=reply_to_message_id, edit_message=edit_message
                )
                return True
            if len(session.files) == 1:
                return await self._deliver_from_session(
                    client, user, chat_id, session, 0, reply_to_message_id=reply_to_message_id
                )
            session.stage = "awaiting_quality"
            session.page = 0
            await self._present_quality_selection(
                client, chat_id, session, reply_to_message_id=reply_to_message_id, edit_message=edit_message
            )
            return True

        return await self._present_missing_series_part(
            client,
            user,
            chat_id,
            session,
            status=res["status"],
            season=season_num,
            episode=ep_target,
            available_seasons=res.get("available_seasons", []),
            reply_to_message_id=reply_to_message_id,
            edit_message=edit_message,
        )

    async def _handle_episode_selection(
        self,
        client: Any,
        user: Any,
        chat_id: int,
        session: SecretarySession,
        season_num: Optional[int],
        episode_num: int,
        *,
        reply_to_message_id: Optional[int] = None,
        edit_message: Any = None,
    ) -> bool:
        grp = session.selected_group
        if grp is None:
            return False
        res = filter_series_files(
            grp,
            season=season_num,
            episode=episode_num,
            quality=session.intent.quality,
        )
        if res["status"] == "episode_found":
            session.selected_season = res.get("season")
            session.selected_episode = episode_num
            session.files = res["files"]
            if len(session.files) == 1:
                return await self._deliver_from_session(
                    client, user, chat_id, session, 0, reply_to_message_id=reply_to_message_id
                )
            session.stage = "awaiting_quality"
            session.page = 0
            await self._present_quality_selection(
                client, chat_id, session, reply_to_message_id=reply_to_message_id, edit_message=edit_message
            )
            return True

        if res["status"] == "ambiguous_season":
            session.stage = "awaiting_season"
            session.selected_episode = episode_num
            session.available_seasons = res["available_seasons"]
            await self._present_season_picker(
                client, chat_id, session, reply_to_message_id=reply_to_message_id, edit_message=edit_message
            )
            return True

        return await self._present_missing_series_part(
            client,
            user,
            chat_id,
            session,
            status=res["status"],
            season=season_num,
            episode=episode_num,
            available_seasons=res.get("available_seasons", []),
            reply_to_message_id=reply_to_message_id,
            edit_message=edit_message,
        )

    async def _deliver_from_session(
        self,
        client: Any,
        user: Any,
        chat_id: int,
        session: SecretarySession,
        file_idx: int,
        *,
        access: Optional[AccessCheckResult] = None,
        context_obj: Any = None,
        reply_to_message_id: Optional[int] = None,
    ) -> bool:
        if file_idx < 0 or file_idx >= len(session.files):
            await client.send_message(chat_id=chat_id, text="⚠️ Invalid file selection.")
            return True

        chosen = session.files[file_idx]
        user_id = int(user.id)

        if self.state.is_duplicate_delivery(user_id, session.session_id, chosen.file_id):
            await client.send_message(
                chat_id=chat_id,
                text="✅ That file was already delivered for this selection.",
                reply_to_message_id=reply_to_message_id,
            )
            return True

        # Always recheck permissions before every delivery
        retry_cb = f"sec#retry#{session.session_id}#{file_idx}"
        check_target = context_obj if context_obj is not None else type("_Ctx", (), {"from_user": user})()
        fresh_access = await self._access_checker(
            client,
            user,
            check_target,
            retry_callback=retry_cb,
            notify_on_deny=True,
            reply_to_message_id=reply_to_message_id,
        )
        if not fresh_access.allowed:
            return True

        result: DeliveryResult = await self._file_deliverer(
            client,
            user,
            chosen.file_id,
            fresh_access,
            get_file_details_fn=self._get_file_details_fn,
            schedule_auto_delete=self._schedule_auto_delete,
        )
        if result.ok:
            self.state.mark_delivered(user_id, session.session_id, chosen.file_id)
            return True

        err_msg = result.error_message or "Unable to deliver this file right now."
        await client.send_message(
            chat_id=chat_id,
            text=f"❌ {html.escape(err_msg)}",
            reply_to_message_id=reply_to_message_id,
        )
        return True

    async def _has_active_db_request(self, req_mgr: Any, user_id: int, title: str) -> bool:
        norm = normalize_title(title)
        try:
            requests_col = req_mgr.db.requests
        except Exception:
            return False
        for status in ("pending", "approved"):
            try:
                existing = await requests_col.find_one({"user_id": int(user_id), "status": status})
                if existing and normalize_title(str(existing.get("requested_title") or "")) == norm:
                    return True
            except Exception:
                continue
        return False

    async def handle_callback(self, client: Any, query: Any) -> bool:
        """Handle Secretary Mode inline callbacks (sec#...) strictly scoped to private chats & owner."""
        data = getattr(query, "data", None)
        if not isinstance(data, str) or not data.startswith("sec#"):
            return False

        msg = getattr(query, "message", None)
        chat = getattr(msg, "chat", None) if msg else None
        user = getattr(query, "from_user", None)
        if not self._is_valid_private_context(chat, user):
            await _answer_cb_safe(query, "Secretary Mode only works in private chat.", show_alert=True)
            return True

        parts = data.split("#")
        if len(parts) < 3:
            await _answer_cb_safe(query, "Invalid selection.", show_alert=True)
            return True

        action = parts[1]
        sid = parts[2]
        user_id = int(user.id)
        chat_id = int(chat.id)

        lock = self.state.get_user_lock(user_id)
        async with lock:
            session, was_expired = self.state.get_session(user_id, session_id=sid)
            if session is None or session.user_id != user_id:
                notice = (
                    "⌛ This selection has expired. Please send your request again."
                    if was_expired
                    else "⚠️ This selection is no longer active or belongs to another request."
                )
                await _answer_cb_safe(query, notice, show_alert=True)
                return True

            self.state.refresh_session(session)

            if action == "cancel":
                self.state.clear_session(user_id, session_id=sid)
                await _answer_cb_safe(query, "Cancelled.")
                if msg and hasattr(msg, "edit_text"):
                    try:
                        await msg.edit_text("❌ Selection cancelled.")
                    except Exception:
                        pass
                return True

            if action == "pick" and len(parts) == 4:
                try:
                    idx = int(parts[3])
                except ValueError:
                    await _answer_cb_safe(query, "Invalid title selection.", show_alert=True)
                    return True
                if idx < 0 or idx >= len(session.groups):
                    await _answer_cb_safe(query, "Invalid title selection.", show_alert=True)
                    return True
                await _answer_cb_safe(query)
                await self._route_selected_group(
                    client, user, chat_id, session, session.groups[idx], edit_message=msg
                )
                return True

            if action == "sea" and len(parts) == 4:
                try:
                    season_num = int(parts[3])
                except ValueError:
                    await _answer_cb_safe(query, "Invalid season.", show_alert=True)
                    return True
                await _answer_cb_safe(query)
                await self._handle_season_selection(
                    client, user, chat_id, session, season_num, edit_message=msg
                )
                return True

            if action == "ep" and len(parts) == 5:
                try:
                    s_raw = int(parts[3])
                    ep_num = int(parts[4])
                except ValueError:
                    await _answer_cb_safe(query, "Invalid episode.", show_alert=True)
                    return True
                season_num = s_raw if s_raw > 0 else session.selected_season
                await _answer_cb_safe(query)
                await self._handle_episode_selection(
                    client, user, chat_id, session, season_num, ep_num, edit_message=msg
                )
                return True

            if action == "page" and len(parts) == 4:
                try:
                    page = int(parts[3])
                except ValueError:
                    await _answer_cb_safe(query)
                    return True
                session.page = max(0, page)
                await _answer_cb_safe(query)
                if session.stage == "awaiting_episode":
                    await self._present_episode_picker(client, chat_id, session, edit_message=msg)
                elif session.stage == "awaiting_quality":
                    await self._present_quality_selection(client, chat_id, session, edit_message=msg)
                return True

            if action == "file" and len(parts) == 4:
                try:
                    file_idx = int(parts[3])
                except ValueError:
                    await _answer_cb_safe(query, "Invalid file selection.", show_alert=True)
                    return True
                if file_idx < 0 or file_idx >= len(session.files):
                    await _answer_cb_safe(query, "File option no longer valid.", show_alert=True)
                    return True
                chosen = session.files[file_idx]
                if self.state.is_duplicate_delivery(user_id, sid, chosen.file_id):
                    await _answer_cb_safe(query, "✅ Already delivered for this selection.", show_alert=True)
                    return True
                await _answer_cb_safe(query, "Sending file...")
                await self._deliver_from_session(
                    client, user, chat_id, session, file_idx, context_obj=query
                )
                return True

            if action == "retry":
                file_idx = 0
                if len(parts) == 4:
                    try:
                        file_idx = int(parts[3])
                    except ValueError:
                        file_idx = 0
                await _answer_cb_safe(query, "Checking access...")
                await self._deliver_from_session(
                    client, user, chat_id, session, file_idx, context_obj=query
                )
                return True

            if action == "req":
                if self._get_reqst_channel() is None:
                    await _answer_cb_safe(query, "Request system is currently disabled.", show_alert=True)
                    return True

                req_title = session.requested_query or session.intent.title or session.intent.raw_text
                norm_title = normalize_title(req_title)
                if session.request_submitted or self.state.is_recent_request(user_id, norm_title):
                    await _answer_cb_safe(
                        query,
                        "⚠️ You already submitted a request for this title.",
                        show_alert=True,
                    )
                    return True

                req_mgr = self._get_request_manager()
                if await self._has_active_db_request(req_mgr, user_id, req_title):
                    session.request_submitted = True
                    self.state.mark_request_submitted(user_id, norm_title)
                    await _answer_cb_safe(
                        query,
                        "⚠️ You already have an open request for this title.",
                        show_alert=True,
                    )
                    return True

                try:
                    req_doc = await req_mgr.submit_request(
                        client,
                        user=user,
                        requested_title=req_title,
                        source="secretary",
                        source_chat_id=chat_id,
                        source_message_link=None,
                    )
                except Exception as exc:
                    logger.error("Secretary request submission failed (%s)", type(exc).__name__)
                    await _answer_cb_safe(query, "Unable to submit request right now.", show_alert=True)
                    return True

                if not req_doc:
                    await _answer_cb_safe(query, "Unable to submit request.", show_alert=True)
                    return True

                session.request_submitted = True
                self.state.mark_request_submitted(user_id, norm_title)
                await _answer_cb_safe(query, "Request submitted!", show_alert=False)

                confirm_html = (
                    "✅ <b>Your request has been submitted to our admins.</b>\n\n"
                    f"🔖 <b>Request ID:</b> <code>{html.escape(str(req_doc['request_id']))}</code>\n"
                    f"🎞 <b>Title:</b> <code>{html.escape(str(req_doc.get('requested_title') or req_title))}</code>\n\n"
                    "You'll receive a notification if an admin approves or uploads it."
                )
                if msg and hasattr(msg, "edit_text"):
                    try:
                        await msg.edit_text(confirm_html)
                    except Exception:
                        await client.send_message(chat_id=chat_id, text=confirm_html)
                else:
                    await client.send_message(chat_id=chat_id, text=confirm_html)
                return True

            await _answer_cb_safe(query, "Unsupported action.", show_alert=True)
            return True


secretary_service = SecretaryService()
