# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

"""Isolated Telegram Bot API Streaming Replies (sendMessageDraft) adapter and manager.

Architecture notes:
- The project runs on pyrofork==2.3.45 (released Sep 2024) using MTProto update
  handling (Client.start + idle). Pyrofork 2.3.45 does not expose Bot API
  sendMessageDraft, and MTProto update handlers do not receive Bot API
  stopped_message_generation updates.
- Therefore, sendMessageDraft is called directly over HTTPS via a shared
  aiohttp.ClientSession, with `can_stop` / `keep_on_stop` intentionally omitted
  until Bot API update ingestion is introduced.
"""

from __future__ import annotations

import asyncio
import html as html_lib
import logging
import re
import time
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, FrozenSet, Optional, Set, Tuple

try:
    import aiohttp
except ImportError:  # pragma: no cover - optional in minimal test environments
    aiohttp = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

DEFAULT_MIN_UPDATE_INTERVAL = 1.0
DEFAULT_REQUEST_TIMEOUT = 8.0
DEFAULT_MAX_RETRIES = 2
DEFAULT_MAX_RETRY_AFTER = 10.0
DEFAULT_MAX_ACTIVE_OPERATIONS = 1000
DEFAULT_OPERATION_TTL_SECONDS = 120.0
DEFAULT_MAX_COOLDOWN_ENTRIES = 1000

MAX_DRAFT_TEXT_LENGTH = 4096
MAX_DRAFT_ID = 2_147_483_647  # Safe non-zero 32-bit signed integer upper bound

ELIGIBLE_OPERATIONS: FrozenSet[str] = frozenset(
    {
        "movie_search",
        "series_search",
        "metadata_lookup",
    }
)

_ALLOWED_PARSE_MODES = frozenset({"HTML", "Markdown", "MarkdownV2"})
_TOKEN_RE = re.compile(r"(bot)?\d{5,}:[A-Za-z0-9_-]{20,}")
_HTML_TAG_RE = re.compile(r"<(/?)([a-zA-Z0-9-]+)(?:\s+[^>]*)?>")
_VOID_HTML_TAGS = frozenset({"br"})

_STREAMING_SESSION: Optional[Any] = None
_DEFAULT_MANAGER: Optional["StreamingReplyManager"] = None


def is_streaming_reply_enabled() -> bool:
    """Return whether Bot API sendMessageDraft streaming is enabled."""
    try:
        import info

        return bool(getattr(info, "STREAMING_REPLY_ENABLED", False))
    except Exception:
        return False


def _get_default_bot_token() -> Optional[str]:
    try:
        import info

        token = getattr(info, "BOT_TOKEN", None)
        return str(token).strip() if token else None
    except Exception:
        return None


def scrub_bot_token(value: Any, token: Optional[str] = None) -> str:
    """Redact bot tokens from logs and error descriptions."""
    text = str(value or "")
    if token:
        text = text.replace(token, "[REDACTED_TOKEN]")
    return _TOKEN_RE.sub("[REDACTED_TOKEN]", text)


def escape_html(value: Any) -> str:
    """Escape user-provided text safely for Telegram HTML parse_mode."""
    return html_lib.escape(str(value or ""), quote=False)


def _is_balanced_html(text: str) -> bool:
    """Verify basic tag balance so malformed HTML entities are never sent."""
    stack: list[str] = []
    for match in _HTML_TAG_RE.finditer(text):
        closing, tag = match.group(1), match.group(2).lower()
        if tag in _VOID_HTML_TAGS:
            continue
        if closing:
            if not stack or stack[-1] != tag:
                return False
            stack.pop()
        else:
            stack.append(tag)
    return len(stack) == 0


def _strip_html_tags(text: str) -> str:
    return html_lib.unescape(_HTML_TAG_RE.sub("", text))


def sanitize_draft_text(
    text: Optional[str],
    *,
    parse_mode: Optional[str] = None,
    max_length: int = MAX_DRAFT_TEXT_LENGTH,
    allow_empty: bool = True,
) -> Tuple[Optional[str], Optional[str]]:
    """Validate and normalize draft text and parse_mode.

    Returns (normalized_text, effective_parse_mode). Returns (None, None) when
    the text is invalid or empty when allow_empty=False.
    """
    if text is None:
        return ("", None) if allow_empty else (None, None)

    if not isinstance(text, str):
        text = str(text)

    if text == "":
        return ("", None) if allow_empty else (None, None)

    if not text.strip():
        return ("", None) if allow_empty else (None, None)

    effective_mode = parse_mode if parse_mode in _ALLOWED_PARSE_MODES else None

    if effective_mode == "HTML":
        if not _is_balanced_html(text):
            text = _strip_html_tags(text)
            effective_mode = None
        elif len(text) > max_length:
            # Strip HTML before truncation to avoid splitting open/close tags.
            text = _strip_html_tags(text)
            effective_mode = None

    if len(text) > max_length:
        if max_length > 3:
            text = text[: max_length - 3].rstrip() + "..."
        else:
            text = text[:max_length]

    return text, effective_mode


def is_private_chat(chat_id: Any, chat_type: Any = None) -> bool:
    """Confirm target chat is a Telegram private chat (positive user chat_id)."""
    if isinstance(chat_id, bool) or not isinstance(chat_id, int):
        try:
            if isinstance(chat_id, bool) or chat_id is None:
                return False
            chat_id = int(chat_id)
        except (TypeError, ValueError):
            return False

    if chat_id <= 0:
        return False

    if chat_type is not None:
        raw_type = getattr(chat_type, "value", chat_type)
        if str(raw_type).strip().lower() != "private":
            return False

    return True


async def _get_shared_aiohttp_session() -> Any:
    """Reuse the project's shared Bot API aiohttp.ClientSession when available."""
    global _STREAMING_SESSION

    try:
        from VLCBox.util import rich_message

        get_rich_session = getattr(rich_message, "_get_session", None)
        if callable(get_rich_session) and aiohttp is not None:
            return await get_rich_session()
    except Exception:
        pass

    if aiohttp is None:
        return None

    if _STREAMING_SESSION is None or getattr(_STREAMING_SESSION, "closed", False):
        _STREAMING_SESSION = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=DEFAULT_REQUEST_TIMEOUT)
        )
    return _STREAMING_SESSION


async def close_streaming_resources() -> None:
    """Cancel active streaming tasks and close any adapter-owned aiohttp sessions."""
    global _STREAMING_SESSION, _DEFAULT_MANAGER

    if _DEFAULT_MANAGER is not None:
        await _DEFAULT_MANAGER.aclose()

    if _STREAMING_SESSION is not None and not getattr(_STREAMING_SESSION, "closed", False):
        await _STREAMING_SESSION.close()
        _STREAMING_SESSION = None


@dataclass(frozen=True)
class SendMessageDraftResult:
    """Structured result from calling Bot API sendMessageDraft."""

    ok: bool
    status_code: Optional[int] = None
    error_code: Optional[int] = None
    description: str = ""
    retry_after: Optional[float] = None
    attempts: int = 0


class TelegramBotAPIStreamingAdapter:
    """Async HTTP adapter for Telegram Bot API sendMessageDraft."""

    def __init__(
        self,
        *,
        bot_token: Optional[str] = None,
        request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        max_retry_after: float = DEFAULT_MAX_RETRY_AFTER,
        session: Optional[Any] = None,
        session_provider: Optional[Callable[[], Awaitable[Any]]] = None,
        api_base_url: str = "https://api.telegram.org",
    ) -> None:
        self._has_explicit_token = bot_token is not None
        self._bot_token = bot_token.strip() if isinstance(bot_token, str) else None
        self.request_timeout = max(0.1, float(request_timeout))
        self.max_retries = max(0, int(max_retries))
        self.max_retry_after = max(0.0, float(max_retry_after))
        self._session = session
        self._session_provider = session_provider
        self._api_base_url = api_base_url.rstrip("/")
        self._owned_session: Optional[Any] = None

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(request_timeout={self.request_timeout}, "
            f"max_retries={self.max_retries})"
        )

    def _resolve_token(self, client: Any = None) -> Optional[str]:
        if self._has_explicit_token:
            candidate = self._bot_token
        else:
            candidate = getattr(client, "bot_token", None) or _get_default_bot_token()
        if not isinstance(candidate, str):
            return None
        token = candidate.strip()
        if not token or ":" not in token or any(ch.isspace() for ch in token):
            return None
        return token

    async def _acquire_session(self) -> Any:
        if self._session is not None and not getattr(self._session, "closed", False):
            return self._session
        if self._session_provider is not None:
            return await self._session_provider()
        shared = await _get_shared_aiohttp_session()
        if shared is not None:
            return shared
        if aiohttp is None:
            return None
        if self._owned_session is None or getattr(self._owned_session, "closed", False):
            self._owned_session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.request_timeout)
            )
        return self._owned_session

    async def close(self) -> None:
        """Close only an aiohttp session owned exclusively by this adapter."""
        if self._owned_session is not None and not getattr(self._owned_session, "closed", False):
            await self._owned_session.close()
            self._owned_session = None

    async def send_message_draft(
        self,
        *,
        chat_id: int,
        draft_id: int,
        text: Optional[str] = "",
        parse_mode: Optional[str] = None,
        message_thread_id: Optional[int] = None,
        client: Any = None,
    ) -> SendMessageDraftResult:
        """Call Telegram Bot API sendMessageDraft with bounded timeout and retries."""
        token = self._resolve_token(client)
        if not token:
            return SendMessageDraftResult(ok=False, description="missing or invalid bot token")

        if not is_private_chat(chat_id):
            return SendMessageDraftResult(ok=False, description="sendMessageDraft requires private chat_id")

        if isinstance(draft_id, bool) or not isinstance(draft_id, int) or draft_id <= 0 or draft_id > MAX_DRAFT_ID:
            return SendMessageDraftResult(ok=False, description="invalid draft_id")

        sanitized_text, effective_parse_mode = sanitize_draft_text(
            text, parse_mode=parse_mode, allow_empty=True
        )
        if sanitized_text is None:
            return SendMessageDraftResult(ok=False, description="invalid draft text")

        payload: Dict[str, Any] = {
            "chat_id": int(chat_id),
            "draft_id": int(draft_id),
            "text": sanitized_text,
        }
        if effective_parse_mode:
            payload["parse_mode"] = effective_parse_mode
        if message_thread_id is not None and not isinstance(message_thread_id, bool):
            try:
                thread_id_int = int(message_thread_id)
                if thread_id_int > 0:
                    payload["message_thread_id"] = thread_id_int
            except (TypeError, ValueError):
                pass

        session = await self._acquire_session()
        if session is None:
            return SendMessageDraftResult(ok=False, description="aiohttp session unavailable")

        url = f"{self._api_base_url}/bot{token}/sendMessageDraft"
        timeout_obj = aiohttp.ClientTimeout(total=self.request_timeout) if aiohttp is not None else None
        last_result = SendMessageDraftResult(ok=False, description="unknown error")

        for attempt in range(1, self.max_retries + 2):
            try:
                post_kwargs: Dict[str, Any] = {"json": payload}
                if timeout_obj is not None:
                    post_kwargs["timeout"] = timeout_obj

                async def _do_post() -> SendMessageDraftResult:
                    async with session.post(url, **post_kwargs) as resp:
                        status = int(getattr(resp, "status", 0) or 0)
                        try:
                            body = await resp.json(content_type=None)
                        except Exception:
                            body = None

                        if status == 200 and isinstance(body, dict) and body.get("ok") is True and bool(body.get("result")):
                            return SendMessageDraftResult(ok=True, status_code=status, attempts=attempt)

                        err_code = body.get("error_code") if isinstance(body, dict) else status or None
                        raw_desc = (
                            body.get("description")
                            if isinstance(body, dict) and body.get("description")
                            else f"HTTP {status}" if status else "invalid response"
                        )
                        desc = scrub_bot_token(raw_desc, token)
                        params = body.get("parameters") if isinstance(body, dict) else None
                        retry_after_raw = params.get("retry_after") if isinstance(params, dict) else None
                        retry_after: Optional[float] = None
                        if retry_after_raw is not None:
                            try:
                                retry_after = max(0.0, float(retry_after_raw))
                            except (TypeError, ValueError):
                                retry_after = None

                        return SendMessageDraftResult(
                            ok=False,
                            status_code=status or None,
                            error_code=err_code,
                            description=desc,
                            retry_after=retry_after,
                            attempts=attempt,
                        )

                result = await asyncio.wait_for(_do_post(), timeout=self.request_timeout + 0.5)
                if result.ok:
                    return result

                last_result = result
                is_rate_limited = result.status_code == 429 or result.error_code == 429
                is_transient_5xx = result.status_code is not None and 500 <= result.status_code < 600

                if is_rate_limited:
                    wait_seconds = result.retry_after if result.retry_after is not None else 1.0
                    if attempt <= self.max_retries and wait_seconds <= self.max_retry_after:
                        if wait_seconds > 0:
                            await asyncio.sleep(wait_seconds)
                        continue
                    return result

                if is_transient_5xx and attempt <= self.max_retries:
                    await asyncio.sleep(min(0.5 * attempt, 2.0))
                    continue

                # Permanent 4xx or non-retryable API error
                logger.warning(
                    "sendMessageDraft rejected chat_id=%s status=%s err=%s",
                    chat_id,
                    result.status_code,
                    result.description,
                )
                return result

            except asyncio.CancelledError:
                raise
            except (asyncio.TimeoutError, TimeoutError):
                last_result = SendMessageDraftResult(
                    ok=False,
                    description="request timeout",
                    attempts=attempt,
                )
                if attempt <= self.max_retries:
                    await asyncio.sleep(min(0.25 * attempt, 1.0))
                    continue
                logger.warning("sendMessageDraft timed out chat_id=%s attempts=%s", chat_id, attempt)
                return last_result
            except Exception as exc:
                err_name = type(exc).__name__
                is_aiohttp_err = aiohttp is not None and isinstance(exc, aiohttp.ClientError)
                last_result = SendMessageDraftResult(
                    ok=False,
                    description=scrub_bot_token(err_name, token),
                    attempts=attempt,
                )
                if (is_aiohttp_err or isinstance(exc, OSError)) and attempt <= self.max_retries:
                    await asyncio.sleep(min(0.25 * attempt, 1.0))
                    continue
                logger.warning("sendMessageDraft failed chat_id=%s err=%s", chat_id, last_result.description)
                return last_result

        return last_result


@dataclass
class _DraftOperationState:
    chat_id: int
    operation_id: str
    draft_id: int
    operation_type: str
    message_thread_id: Optional[int] = None
    client: Any = None
    pending_text: Optional[str] = None
    pending_parse_mode: Optional[str] = None
    has_pending: bool = False
    last_sent_text: Optional[str] = None
    last_sent_at: float = 0.0
    created_at: float = 0.0
    last_activity_at: float = 0.0
    finished: bool = False
    cancelled: bool = False
    flush_task: Optional[asyncio.Task] = None


class StreamingReplyManager:
    """Coalescing, throttled, concurrency-safe manager for sendMessageDraft."""

    def __init__(
        self,
        adapter: Optional[TelegramBotAPIStreamingAdapter] = None,
        *,
        min_update_interval: float = DEFAULT_MIN_UPDATE_INTERVAL,
        max_active_operations: int = DEFAULT_MAX_ACTIVE_OPERATIONS,
        operation_ttl_seconds: float = DEFAULT_OPERATION_TTL_SECONDS,
        enabled_fn: Optional[Callable[[], bool]] = None,
        time_fn: Optional[Callable[[], float]] = None,
        allowed_operations: Optional[FrozenSet[str]] = ELIGIBLE_OPERATIONS,
    ) -> None:
        self._adapter = adapter or TelegramBotAPIStreamingAdapter()
        self.min_update_interval = max(0.0, float(min_update_interval))
        self.max_active_operations = max(1, int(max_active_operations))
        self.operation_ttl_seconds = max(1.0, float(operation_ttl_seconds))
        self._enabled_fn = enabled_fn or is_streaming_reply_enabled
        self._time_fn = time_fn or time.monotonic
        self._allowed_operations = allowed_operations

        self._operations: Dict[Tuple[int, str], _DraftOperationState] = {}
        self._active_draft_ids: Dict[int, Set[int]] = {}
        self._chat_cooldown_until: Dict[int, float] = {}
        self._draft_counter: int = 0

    def _is_enabled(self) -> bool:
        try:
            return bool(self._enabled_fn())
        except Exception:
            return False

    def _now(self) -> float:
        return float(self._time_fn())

    @property
    def active_operation_count(self) -> int:
        return len(self._operations)

    def get_draft_id(self, chat_id: int, operation_id: str) -> Optional[int]:
        state = self._operations.get((int(chat_id), str(operation_id)))
        return state.draft_id if state else None

    def _allocate_draft_id(self, chat_id: int) -> int:
        active = self._active_draft_ids.setdefault(chat_id, set())
        for _ in range(MAX_DRAFT_ID):
            self._draft_counter += 1
            if self._draft_counter > MAX_DRAFT_ID or self._draft_counter <= 0:
                self._draft_counter = 1
            candidate = self._draft_counter
            if candidate != 0 and candidate not in active:
                active.add(candidate)
                return candidate
        raise RuntimeError("No available draft_id in chat")

    def _release_draft_id(self, chat_id: int, draft_id: int) -> None:
        active = self._active_draft_ids.get(chat_id)
        if not active:
            return
        active.discard(draft_id)
        if not active:
            self._active_draft_ids.pop(chat_id, None)

    def _set_chat_cooldown(self, chat_id: int, retry_after: float) -> None:
        if retry_after <= 0:
            return
        until = self._now() + min(float(retry_after), 60.0)
        prev = self._chat_cooldown_until.get(chat_id, 0.0)
        if until > prev:
            self._chat_cooldown_until[chat_id] = until
        if len(self._chat_cooldown_until) > DEFAULT_MAX_COOLDOWN_ENTRIES:
            now = self._now()
            expired = [cid for cid, ts in self._chat_cooldown_until.items() if ts <= now]
            for cid in expired:
                self._chat_cooldown_until.pop(cid, None)
            while len(self._chat_cooldown_until) > DEFAULT_MAX_COOLDOWN_ENTRIES:
                oldest = next(iter(self._chat_cooldown_until), None)
                if oldest is None:
                    break
                self._chat_cooldown_until.pop(oldest, None)

    def _prune_stale_operations(self) -> None:
        now = self._now()
        stale_keys = [
            key
            for key, st in self._operations.items()
            if (now - st.last_activity_at) > self.operation_ttl_seconds
        ]
        for key in stale_keys:
            self._teardown_operation(key, cancelled=True)

        while len(self._operations) >= self.max_active_operations:
            oldest_key = min(
                self._operations.keys(),
                key=lambda k: self._operations[k].last_activity_at,
                default=None,
            )
            if oldest_key is None:
                break
            self._teardown_operation(oldest_key, cancelled=True)

    def _teardown_operation(self, key: Tuple[int, str], *, cancelled: bool) -> Optional[_DraftOperationState]:
        state = self._operations.pop(key, None)
        if state is None:
            return None
        state.finished = True
        if cancelled:
            state.cancelled = True
        state.has_pending = False
        task = state.flush_task
        if task is not None and not task.done():
            task.cancel()
        self._release_draft_id(state.chat_id, state.draft_id)
        return state

    async def _await_task_cleanup(self, task: Optional[asyncio.Task]) -> None:
        if task is None or task.done():
            return
        try:
            await asyncio.wait_for(task, timeout=0.05)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
            pass

    async def start(
        self,
        chat_id: int,
        operation_id: str,
        initial_text: Optional[str] = None,
        *,
        chat_type: Any = None,
        operation_type: str = "movie_search",
        parse_mode: Optional[str] = None,
        message_thread_id: Optional[int] = None,
        client: Any = None,
    ) -> Optional[int]:
        """Register an eligible private-chat streaming operation and send initial draft."""
        if not self._is_enabled():
            return None

        if not is_private_chat(chat_id, chat_type):
            return None

        if self._allowed_operations is not None and operation_type not in self._allowed_operations:
            return None

        op_id = str(operation_id or "").strip()
        if not op_id:
            return None

        chat_id_int = int(chat_id)
        sanitized, effective_pm = sanitize_draft_text(
            initial_text, parse_mode=parse_mode, allow_empty=True
        )
        if sanitized is None:
            return None

        key = (chat_id_int, op_id)
        if key in self._operations:
            self._teardown_operation(key, cancelled=True)

        self._prune_stale_operations()
        draft_id = self._allocate_draft_id(chat_id_int)
        now = self._now()

        state = _DraftOperationState(
            chat_id=chat_id_int,
            operation_id=op_id,
            draft_id=draft_id,
            operation_type=operation_type,
            message_thread_id=message_thread_id,
            client=client,
            pending_text=sanitized,
            pending_parse_mode=effective_pm,
            has_pending=True,
            created_at=now,
            last_activity_at=now,
        )
        self._operations[key] = state
        state.flush_task = asyncio.create_task(self._flush_loop(state))
        await asyncio.sleep(0)
        return draft_id

    async def update(
        self,
        chat_id: int,
        operation_id: str,
        text: str,
        *,
        parse_mode: Optional[str] = None,
    ) -> bool:
        """Queue/coalesce an updated draft text for an active operation."""
        if not self._is_enabled() or not is_private_chat(chat_id):
            return False

        key = (int(chat_id), str(operation_id))
        state = self._operations.get(key)
        if state is None or state.finished or state.cancelled:
            return False

        sanitized, effective_pm = sanitize_draft_text(
            text, parse_mode=parse_mode, allow_empty=False
        )
        if sanitized is None:
            return False

        # Suppress duplicate identical updates
        if sanitized == state.last_sent_text and effective_pm == state.pending_parse_mode:
            return False
        if state.has_pending and sanitized == state.pending_text and effective_pm == state.pending_parse_mode:
            return False

        state.pending_text = sanitized
        state.pending_parse_mode = effective_pm
        state.has_pending = True
        state.last_activity_at = self._now()

        if state.flush_task is None or state.flush_task.done():
            state.flush_task = asyncio.create_task(self._flush_loop(state))
        await asyncio.sleep(0)
        return True

    async def _flush_loop(self, state: _DraftOperationState) -> None:
        try:
            while not state.finished and not state.cancelled and state.has_pending:
                now = self._now()
                wait_for_interval = 0.0
                if state.last_sent_at > 0.0 and self.min_update_interval > 0.0:
                    elapsed = now - state.last_sent_at
                    if elapsed < self.min_update_interval:
                        wait_for_interval = self.min_update_interval - elapsed

                cooldown_until = self._chat_cooldown_until.get(state.chat_id, 0.0)
                wait_for_cooldown = max(0.0, cooldown_until - now)
                delay = max(wait_for_interval, wait_for_cooldown)

                if delay > 0.0:
                    await asyncio.sleep(delay)

                if state.finished or state.cancelled or not state.has_pending:
                    break

                text_to_send = state.pending_text
                pm_to_send = state.pending_parse_mode
                state.has_pending = False

                if text_to_send is None:
                    continue
                if state.last_sent_text is not None and text_to_send == state.last_sent_text:
                    continue

                result = await self._adapter.send_message_draft(
                    chat_id=state.chat_id,
                    draft_id=state.draft_id,
                    text=text_to_send,
                    parse_mode=pm_to_send,
                    message_thread_id=state.message_thread_id,
                    client=state.client,
                )

                if state.finished or state.cancelled:
                    break

                if result.ok:
                    state.last_sent_text = text_to_send
                    state.last_sent_at = self._now()
                    state.last_activity_at = state.last_sent_at
                else:
                    if result.retry_after:
                        self._set_chat_cooldown(state.chat_id, result.retry_after)
                    elif result.error_code == 429:
                        self._set_chat_cooldown(state.chat_id, max(1.0, self.min_update_interval))
                    # On failure without retry_after, do not tight-loop; wait for next explicit update.
                    if not state.has_pending:
                        break
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Streaming flush loop error: %s", type(exc).__name__)

    async def finish(
        self,
        chat_id: int,
        operation_id: str,
        final_text: Optional[str] = None,
        *,
        send_final_fn: Optional[Callable[[], Awaitable[Any]]] = None,
    ) -> Any:
        """Stop draft updates, clean up operation state, and deliver the permanent message."""
        try:
            chat_id_int = int(chat_id) if not isinstance(chat_id, bool) else 0
        except (TypeError, ValueError):
            chat_id_int = 0
        key = (chat_id_int, str(operation_id))
        state = self._teardown_operation(key, cancelled=False)
        if state is not None:
            await self._await_task_cleanup(state.flush_task)

        if send_final_fn is not None:
            return await send_final_fn()

        if final_text is not None and state is not None and state.client is not None:
            return await state.client.send_message(chat_id=chat_id_int, text=final_text)

        return None

    async def cancel(self, chat_id: int, operation_id: str) -> bool:
        """Cancel an active streaming operation and release its resources."""
        try:
            chat_id_int = int(chat_id) if not isinstance(chat_id, bool) else 0
        except (TypeError, ValueError):
            chat_id_int = 0
        key = (chat_id_int, str(operation_id))
        state = self._teardown_operation(key, cancelled=True)
        if state is None:
            return False
        await self._await_task_cleanup(state.flush_task)
        return True

    async def aclose(self) -> None:
        """Cancel all active operations cleanly during application shutdown."""
        keys = list(self._operations.keys())
        tasks = []
        for key in keys:
            state = self._teardown_operation(key, cancelled=True)
            if state is not None and state.flush_task is not None:
                tasks.append(state.flush_task)
        for task in tasks:
            with suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.shield(task), timeout=0.05)
        self._chat_cooldown_until.clear()
        await self._adapter.close()


def get_streaming_manager() -> StreamingReplyManager:
    """Return the singleton StreamingReplyManager instance."""
    global _DEFAULT_MANAGER
    if _DEFAULT_MANAGER is None:
        _DEFAULT_MANAGER = StreamingReplyManager()
    return _DEFAULT_MANAGER
