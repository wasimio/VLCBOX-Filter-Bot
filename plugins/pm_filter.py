from VLCBox.util.base_clients import MainBot
# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

import os, logging, string, asyncio, time, re, ast, random, math, pytz, pyrogram, html
from typing import Optional
from datetime import datetime, timedelta, date, time
from Script import script
from info import *
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, InputMediaPhoto, ChatPermissions, WebAppInfo
from pyrogram import Client, filters, enums
from pyrogram.errors import FloodWait, UserIsBlocked, MessageNotModified, PeerIdInvalid
from pyrogram.errors.exceptions.bad_request_400 import MediaEmpty, PhotoInvalidDimensions, WebpageMediaEmpty
from utils import get_size, is_subscribed, pub_is_subscribed, get_poster, search_gagala, temp, get_settings, save_group_settings, get_shortlink, get_tutorial, send_all, get_cap
from database.users_chats_db import db
from database.ia_filterdb import col, sec_col, db as vjdb, sec_db, get_file_details, get_search_results, get_bad_files
from database.filters_mdb import del_all, find_filter, get_filters
from database.connections_mdb import mydb, active_connection, all_connections, delete_connection, if_active, make_active, make_inactive
from database.gfilters_mdb import find_gfilter, get_gfilters, del_allg
from urllib.parse import quote_plus
from VLCBox.request_manager import (
    UNAUTHORIZED_ALERT,
    build_request_file_callback,
    is_authorized_admin,
    request_manager,
    resolve_request_file_query,
)
from VLCBox.telegram.streaming import (
    StreamingReplyManager,
    get_streaming_manager,
    is_private_chat,
    is_streaming_reply_enabled,
)
from VLCBox.util.file_properties import get_name, get_hash, get_media_file_size
from VLCBox.util.rich_message import (
    answer_callback_safe,
    delete_message_safe,
    edit_rich_message,
    is_rich_messages_enabled,
    send_rich_message,
)
from VLCBox.util.rich_templates import (
    build_about_rich_message,
    build_filter_picker_rich_message,
    build_group_fsub_rich_message,
    build_help_rich_message,
    build_menu_rich_message,
    build_search_results_rich_message,
    build_start_rich_message,
)

logger = logging.getLogger(__name__)
logger.setLevel(logging.ERROR)
lock = asyncio.Lock()

BUTTON = {}
BUTTONS = {}
FRESH = {}
BUTTONS0 = {}
BUTTONS1 = {}
BUTTONS2 = {}
SPELL_CHECK = {}
SEARCH_OWNERS = {}
SEARCH_CONTEXT = {}
_CB_DEDUP = {}
_MAX_STATE_ENTRIES = 2000

_SERIES_QUERY_RE = re.compile(
    r"\b(season|seasons|series|episode|episodes|s\d{1,2}|e\d{1,2}|s\d{1,2}e\d{1,2})\b",
    re.IGNORECASE,
)
_AUTO_FILTER_IGNORED_PREFIX_RE = re.compile(r"((^/|^,|^!|^\.|^[\U0001F600-\U000E007F]).*)")


def _classify_search_operation(query_text: str, files: Optional[list] = None) -> str:
    """Classify a search query as series_search or movie_search for streaming prompts."""
    if query_text and _SERIES_QUERY_RE.search(query_text):
        return "series_search"
    for item in files or ():
        fname = item.get("file_name", "") if isinstance(item, dict) else ""
        if fname and _SERIES_QUERY_RE.search(fname):
            return "series_search"
    return "movie_search"


def _is_eligible_auto_filter_text(content: Optional[str]) -> bool:
    if not isinstance(content, str) or not content.strip():
        return False
    if content.startswith("/") or content.startswith("#"):
        return False
    if _AUTO_FILTER_IGNORED_PREFIX_RE.findall(content):
        return False
    return len(content) < 100


def _should_stream_private_search(message, content: Optional[str]) -> bool:
    if not is_streaming_reply_enabled():
        return False
    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None)
    chat_type = getattr(chat, "type", None)
    if not is_private_chat(chat_id, chat_type):
        return False
    return _is_eligible_auto_filter_text(content)


async def _safe_stream_update(
    manager: Optional[StreamingReplyManager],
    chat_id: int,
    op_id: Optional[str],
    text: str,
) -> None:
    if not manager or not op_id:
        return
    try:
        await manager.update(chat_id, op_id, text)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Streaming draft update skipped: %s", type(exc).__name__)


async def _deliver_or_edit_reply(client, message, reply_msg, text: str, **kwargs):
    """Edit legacy progress message when present, or send a new permanent reply when streaming was used."""
    if reply_msg is not None:
        return await reply_msg.edit_text(text=text, **kwargs)
    if hasattr(message, "reply_text"):
        return await message.reply_text(text=text, **kwargs)
    return await client.send_message(
        chat_id=message.chat.id,
        text=text,
        reply_to_message_id=getattr(message, "id", None),
        **kwargs,
    )

_DEBOUNCED_CB_EXACT = {
    "start", "clone", "filters", "global_filters", "help", "about",
    "subscription", "manuelfilter", "button", "autofilter", "coct",
    "admin", "store_file", "r_txt", "s_txt", "extra", "stats",
    "shortlink_info", "tele", "ytdl", "share", "song", "social_dl", "json", "sticker",
    "tamil_info", "english_info", "hindi_info", "telugu_info",
    "malayalam_info", "urdu_info", "bangladesh_info", "kannada_info",
    "gujarati_info",
}


def _trim_dict_if_needed(store: dict) -> None:
    """Keep in-memory callback/search tracking bounded for Heroku memory safety."""
    while len(store) > _MAX_STATE_ENTRIES:
        oldest = next(iter(store), None)
        if oldest is None:
            break
        store.pop(oldest, None)


def _record_search_owner(
    key: str,
    chat_id: int,
    msg_id: Optional[int],
    req: int,
    context: Optional[dict] = None,
) -> None:
    """Remember requester ID and search metadata by both key and sent message ID."""
    if key:
        SEARCH_OWNERS[key] = req
        if context is not None:
            SEARCH_CONTEXT[key] = context
    if chat_id is not None and msg_id:
        msg_key = f"msg:{chat_id}:{msg_id}"
        SEARCH_OWNERS[msg_key] = req
        if context is not None:
            SEARCH_CONTEXT[msg_key] = context
    _trim_dict_if_needed(SEARCH_OWNERS)
    _trim_dict_if_needed(SEARCH_CONTEXT)


def _check_search_owner(query: CallbackQuery, key: Optional[str] = None, explicit_req: Optional[int] = None) -> bool:
    """Verify the user pressing a search/filter/pagination button owns that search."""
    user_id = query.from_user.id if getattr(query, "from_user", None) else 0
    expected = explicit_req if explicit_req not in (None, "") else None
    if expected is None and key:
        expected = SEARCH_OWNERS.get(key)
    if expected is None and getattr(query, "message", None):
        msg_key = f"msg:{query.message.chat.id}:{query.message.id}"
        expected = SEARCH_OWNERS.get(msg_key)
    if expected is None and getattr(query, "message", None) and getattr(query.message, "reply_to_message", None):
        r_user = getattr(query.message.reply_to_message, "from_user", None)
        if r_user:
            expected = r_user.id
    if expected in (None, 0):
        return True
    return int(user_id) == int(expected)


def _is_duplicate_cb(query: CallbackQuery, ttl: float = 0.8) -> bool:
    """Prevent rapid double-tap races on navigation and picker callbacks."""
    data = getattr(query, "data", "") or ""
    if data not in _DEBOUNCED_CB_EXACT and not data.startswith((
        "next_", "years#", "fy#", "episodes#", "fe#",
        "languages#", "fl#", "seasons#", "fs#", "qualities#",
    )):
        return False
    try:
        now = asyncio.get_running_loop().time()
    except RuntimeError:
        return False
    msg = getattr(query, "message", None)
    chat_id = msg.chat.id if msg and getattr(msg, "chat", None) else 0
    msg_id = msg.id if msg else 0
    user_id = query.from_user.id if getattr(query, "from_user", None) else 0
    dedup_key = (user_id, chat_id, msg_id, data)
    prev = _CB_DEDUP.get(dedup_key)
    if prev is not None and (now - prev) < ttl:
        return True
    _CB_DEDUP[dedup_key] = now
    if len(_CB_DEDUP) > _MAX_STATE_ENTRIES:
        cutoff = now - ttl * 5
        stale = [k for k, ts in _CB_DEDUP.items() if ts < cutoff]
        for k in stale:
            _CB_DEDUP.pop(k, None)
        _trim_dict_if_needed(_CB_DEDUP)
    return False


async def _edit_search_results_message(
    client: Client,
    query: CallbackQuery,
    *,
    key: str,
    search: str,
    files: list,
    btn: list,
    total_results: int,
    settings: dict,
) -> None:
    """Update paginated or filtered search results via Rich Message with legacy fallback."""
    msg = query.message
    if not msg:
        return
    msg_key = f"msg:{msg.chat.id}:{msg.id}"
    ctx = SEARCH_CONTEXT.get(key) or SEARCH_CONTEXT.get(msg_key) or {}
    imdb = ctx.get("imdb")
    chat_title = getattr(msg.chat, "title", None) or ctx.get("chat_title")
    owner = ctx.get("req", SEARCH_OWNERS.get(key, SEARCH_OWNERS.get(msg_key, query.from_user.id)))

    if is_rich_messages_enabled() and not getattr(msg, "photo", None):
        try:
            has_poster = bool(imdb and imdb.get("poster"))
            rich_msg = build_search_results_rich_message(
                search=search,
                from_user=query.from_user,
                chat_title=chat_title,
                total_results=int(total_results),
                files=files,
                button_rows=btn,
                button_mode=bool(settings.get("button", True)),
                bot_username=temp.U_NAME,
                chat_id_str=str(msg.chat.id).replace("-", "00"),
                size_fn=get_size,
                imdb=imdb,
                include_poster=has_poster,
            )
            edited = await edit_rich_message(client, msg.chat.id, msg.id, rich_msg)
            if not edited and has_poster:
                rich_msg_no_poster = build_search_results_rich_message(
                    search=search,
                    from_user=query.from_user,
                    chat_title=chat_title,
                    total_results=int(total_results),
                    files=files,
                    button_rows=btn,
                    button_mode=bool(settings.get("button", True)),
                    bot_username=temp.U_NAME,
                    chat_id_str=str(msg.chat.id).replace("-", "00"),
                    size_fn=get_size,
                    imdb=imdb,
                    include_poster=False,
                )
                edited = await edit_rich_message(client, msg.chat.id, msg.id, rich_msg_no_poster)
            if edited:
                _record_search_owner(
                    key,
                    msg.chat.id,
                    msg.id,
                    owner,
                    context={**ctx, "search": search, "total": int(total_results), "chat_title": chat_title, "req": owner},
                )
                return
        except Exception as exc:
            logger.warning("Rich search edit fallback (%s)", type(exc).__name__)

    if not settings.get("button", True):
        cap = await get_cap(settings, "0.00", files, query, total_results, search)
        try:
            await msg.edit_text(text=cap, reply_markup=InlineKeyboardMarkup(btn), disable_web_page_preview=True)
        except MessageNotModified:
            pass
    else:
        try:
            await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(btn))
        except MessageNotModified:
            pass


async def _edit_filter_picker_message(
    client: Client,
    query: CallbackQuery,
    *,
    title: str,
    search: str,
    btn: list,
) -> None:
    """Switch a search message to a filter picker (Years/Languages/Quality/Seasons/Episodes)."""
    msg = query.message
    if not msg:
        await answer_callback_safe(query)
        return
    if is_rich_messages_enabled() and not getattr(msg, "photo", None):
        rich_picker = build_filter_picker_rich_message(title, search, btn)
        if await edit_rich_message(client, msg.chat.id, msg.id, rich_picker):
            await answer_callback_safe(query)
            return
    try:
        await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(btn))
    except MessageNotModified:
        pass
    await answer_callback_safe(query)


async def _render_cb_menu(
    client: Client,
    query: CallbackQuery,
    *,
    title: str,
    legacy_text: str,
    button_rows: list,
    rich_msg: dict = None,
    answer_text: str = None,
) -> None:
    """Safely render a navigation menu on either a Rich Message or legacy photo/text message."""
    await answer_callback_safe(query, answer_text)
    reply_markup = InlineKeyboardMarkup(button_rows)
    if rich_msg is None and is_rich_messages_enabled():
        rich_msg = build_menu_rich_message(title, legacy_text, button_rows)

    msg = getattr(query, "message", None)
    if not msg:
        if rich_msg and await send_rich_message(client, query.from_user.id, rich_msg):
            return
        try:
            await client.send_photo(
                query.from_user.id,
                photo=random.choice(PICS),
                caption=legacy_text,
                reply_markup=reply_markup,
                parse_mode=enums.ParseMode.HTML,
            )
        except Exception as exc:
            logger.warning("Fallback menu send failed: %s", type(exc).__name__)
        return

    has_media = bool(getattr(msg, "photo", None) or getattr(msg, "media", None))
    if is_rich_messages_enabled() and rich_msg and not has_media:
        if await edit_rich_message(client, msg.chat.id, msg.id, rich_msg):
            return

    if has_media:
        try:
            await client.edit_message_media(
                msg.chat.id,
                msg.id,
                InputMediaPhoto(
                    random.choice(PICS),
                    caption=legacy_text,
                    parse_mode=enums.ParseMode.HTML,
                ),
                reply_markup=reply_markup,
            )
            return
        except MessageNotModified:
            return
        except Exception as exc:
            logger.warning("Atomic media edit failed (%s); falling back to text edit", type(exc).__name__)

    try:
        await msg.edit_text(
            text=legacy_text,
            reply_markup=reply_markup,
            parse_mode=enums.ParseMode.HTML,
        )
        return
    except MessageNotModified:
        return
    except Exception as exc:
        logger.warning("Text edit failed (%s); falling back to media/new send", type(exc).__name__)

    try:
        await client.edit_message_media(
            msg.chat.id,
            msg.id,
            InputMediaPhoto(
                random.choice(PICS),
                caption=legacy_text,
                parse_mode=enums.ParseMode.HTML,
            ),
            reply_markup=reply_markup,
        )
        return
    except MessageNotModified:
        return
    except Exception:
        pass

    if rich_msg and await send_rich_message(client, msg.chat.id, rich_msg):
        return
    try:
        await client.send_message(
            chat_id=msg.chat.id,
            text=legacy_text,
            reply_markup=reply_markup,
            parse_mode=enums.ParseMode.HTML,
        )
    except Exception as exc:
        logger.warning("Menu fallback send failed: %s", type(exc).__name__)


_SIMPLE_MENU_SPECS = {
    "clone": ("🤖 Create Your Own Clone Bot", lambda q: script.CLONE_TXT, lambda: [[InlineKeyboardButton('⟸ Bᴀᴄᴋ', callback_data='start')]]),
    "filters": ("🧰 Filters Guide", lambda q: script.ALL_FILTERS.format(q.from_user.mention), lambda: [[InlineKeyboardButton('Mᴀɴᴜᴀʟ FIʟᴛᴇʀ', callback_data='manuelfilter'), InlineKeyboardButton('Aᴜᴛᴏ FIʟᴛᴇʀ', callback_data='autofilter')], [InlineKeyboardButton('⟸ Bᴀᴄᴋ', callback_data='help'), InlineKeyboardButton('Gʟᴏʙᴀʟ Fɪʟᴛᴇʀs', callback_data='global_filters')]]),
    "global_filters": ("🌐 Global Filters", lambda q: script.GFILTER_TXT, lambda: [[InlineKeyboardButton('⟸ Bᴀᴄᴋ', callback_data='filters')]]),
    "subscription": ("💎 Premium & Referral", lambda q: script.SUBSCRIPTION_TXT.format(REFERAL_PREMEIUM_TIME, temp.U_NAME, q.from_user.id, REFERAL_COUNT), lambda: [[InlineKeyboardButton('⇚Back', callback_data='start')]]),
    "manuelfilter": ("🛠️ Manual Filters", lambda q: script.MANUELFILTER_TXT, lambda: [[InlineKeyboardButton('⟸ Bᴀᴄᴋ', callback_data='filters'), InlineKeyboardButton('Bᴜᴛᴛᴏɴs', callback_data='button')]]),
    "button": ("🔘 Filter Buttons", lambda q: script.BUTTON_TXT, lambda: [[InlineKeyboardButton('⟸ Bᴀᴄᴋ', callback_data='manuelfilter')]]),
    "autofilter": ("⚡ Auto Filter", lambda q: script.AUTOFILTER_TXT, lambda: [[InlineKeyboardButton('⟸ Bᴀᴄᴋ', callback_data='filters')]]),
    "coct": ("🔗 Connections", lambda q: script.CONNECTION_TXT, lambda: [[InlineKeyboardButton('⟸ Bᴀᴄᴋ', callback_data='help')]]),
    "admin": ("⚙️ Admin Only", lambda q: script.ADMIN_TXT, lambda: [[InlineKeyboardButton('⟸ Bᴀᴄᴋ', callback_data='help'), InlineKeyboardButton('ᴇxᴛʀᴀ', callback_data='extra')]]),
    "store_file": ("📦 File Store", lambda q: script.FILE_STORE_TXT, lambda: [[InlineKeyboardButton('⟸ Bᴀᴄᴋ', callback_data='help')]]),
    "r_txt": ("✏️ File Rename", lambda q: script.RENAME_TXT, lambda: [[InlineKeyboardButton('⟸ Bᴀᴄᴋ', callback_data='help')]]),
    "s_txt": ("🎬 Stream & Download", lambda q: script.STREAM_TXT, lambda: [[InlineKeyboardButton('⟸ Bᴀᴄᴋ', callback_data='help')]]),
    "extra": ("🧩 Extra Modules", lambda q: script.EXTRAMOD_TXT.format(OWNER_LNK, CHNL_LNK), lambda: [[InlineKeyboardButton('⟸ Bᴀᴄᴋ', callback_data='admin')]]),
    "tele": ("🖼️ Telegraph", lambda q: script.TELE_TXT, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="help"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
    "share": ("📤 Share Text", lambda q: script.SHARE_TXT, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="help"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
    "song": ("🎵 Song Download", lambda q: script.SONG_TXT, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="help"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
    "social_dl": ("📥 Instagram & X Downloader", lambda q: script.SOCIAL_DL_TXT, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="help"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
    "sticker": ("🏷️ Sticker ID", lambda q: script.STICKER_TXT, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="help"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
    "tamil_info": ("🎬 Tamil Guide", lambda q: script.TAMIL_INFO, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="start"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
    "english_info": ("🎬 English Guide", lambda q: script.ENGLISH_INFO, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="start"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
    "hindi_info": ("🎬 Hindi Guide", lambda q: script.HINDI_INFO, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="start"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
    "telugu_info": ("🎬 Telugu Guide", lambda q: script.TELUGU_INFO, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="start"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
    "malayalam_info": ("🎬 Malayalam Guide", lambda q: script.MALAYALAM_INFO, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="start"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
    "urdu_info": ("🎬 Urdu Guide", lambda q: script.URDU_INFO, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="start"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
    "bangladesh_info": ("🎬 Bangla Guide", lambda q: script.BANGLADESH_INFO, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="start"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
    "kannada_info": ("🎬 Kannada Guide", lambda q: script.KANNADA_INFO, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="start"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
    "gujarati_info": ("🎬 Gujarati Guide", lambda q: script.GUJARATI_INFO, lambda: [[InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="start"), InlineKeyboardButton("Cᴏɴᴛᴀᴄᴛ", url="telegram.me/rickakhtar")]]),
}

@MainBot.on_message(filters.group & filters.text & filters.incoming)
async def give_filter(client, message):
    if message.chat.id != SUPPORT_CHAT_ID:
        settings = await get_settings(message.chat.id)
        chatid = message.chat.id 
        user_id = message.from_user.id if message.from_user else 0
        if settings['fsub'] != None:
            try:
                btn = await pub_is_subscribed(client, message, settings['fsub'])
                if btn:
                    btn.append([InlineKeyboardButton("Unmute Me 🔕", callback_data=f"unmuteme#{int(user_id)}")])
                    await client.restrict_chat_member(chatid, message.from_user.id, ChatPermissions(can_send_messages=False))
                    rich_fsub = build_group_fsub_rich_message(message.from_user, btn)
                    if await send_rich_message(
                        client,
                        chatid,
                        rich_fsub,
                        reply_to_message_id=message.id,
                    ):
                        return
                    await message.reply_photo(photo=random.choice(PICS), caption=f"👋 Hello {message.from_user.mention},\n\nPlease join the channel then click on unmute me button. 😇", reply_markup=InlineKeyboardMarkup(btn), parse_mode=enums.ParseMode.HTML)
                    return
            except Exception as e:
                print(e)
            
        manual = await manual_filters(client, message)
        if manual == False:
            settings = await get_settings(message.chat.id)
            try:
                if settings['auto_ffilter']:
                    ai_search = True
                    reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                    await auto_filter(client, message.text, message, reply_msg, ai_search)
            except KeyError:
                grpid = await active_connection(str(message.from_user.id))
                await save_group_settings(grpid, 'auto_ffilter', True)
                settings = await get_settings(message.chat.id)
                if settings['auto_ffilter']:
                    ai_search = True
                    reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                    await auto_filter(client, message.text, message, reply_msg, ai_search)
    else: #a better logic to avoid repeated lines of code in auto_filter function
        search = message.text
        temp_files, temp_offset, total_results = await get_search_results(chat_id=message.chat.id, query=search.lower(), offset=0, filter=True)
        if total_results == 0:
            return
        else:
            return await message.reply_text(f"<b>Hᴇʏ {message.from_user.mention}, {str(total_results)} ʀᴇsᴜʟᴛs ᴀʀᴇ ғᴏᴜɴᴅ ɪɴ ᴍʏ ᴅᴀᴛᴀʙᴀsᴇ ғᴏʀ ʏᴏᴜʀ ᴏ̨ᴜᴇʀʏ {search}. \n\nTʜɪs ɪs ᴀ sᴜᴘᴘᴏʀᴛ ɢʀᴏᴜᴘ sᴏ ᴛʜᴀᴛ ʏᴏᴜ ᴄᴀɴ'ᴛ ɢᴇᴛ ғɪʟᴇs ғʀᴏᴍ ʜᴇʀᴇ...\n\nJᴏɪɴ ᴀɴᴅ Sᴇᴀʀᴄʜ Hᴇʀᴇ - {GRP_LNK}</b>")

@MainBot.on_message(filters.private & filters.text & filters.incoming)
async def pm_text(bot, message):
    content = message.text
    user = message.from_user.first_name
    user_id = message.from_user.id
    if content.startswith("/") or content.startswith("#"): return  # ignore commands and hashtags
    if PM_SEARCH == True:
        ai_search = True
        if _should_stream_private_search(message, content):
            manager = get_streaming_manager()
            op_type = _classify_search_operation(content)
            op_id = f"pm:{message.chat.id}:{getattr(message, 'id', 0)}"
            initial_text = (
                "Searching the VLCBOX series catalogue..."
                if op_type == "series_search"
                else "Searching the VLCBOX catalogue..."
            )
            draft_id = None
            try:
                draft_id = await manager.start(
                    message.chat.id,
                    op_id,
                    initial_text,
                    chat_type=getattr(message.chat, "type", None),
                    operation_type=op_type,
                    client=bot,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Streaming start fallback (%s)", type(exc).__name__)
                draft_id = None

            if draft_id is not None:
                try:
                    await auto_filter(
                        bot,
                        content,
                        message,
                        None,
                        ai_search,
                        streaming_op_id=op_id,
                        streaming_op_type=op_type,
                        streaming_manager=manager,
                    )
                finally:
                    if manager.get_draft_id(message.chat.id, op_id) is not None:
                        await manager.cancel(message.chat.id, op_id)
                return

        reply_msg = await bot.send_message(message.from_user.id, f"<b><i>Searching For {content} 🔍</i></b>", reply_to_message_id=message.id)
        await auto_filter(bot, content, message, reply_msg, ai_search)
    
@MainBot.on_callback_query(filters.regex(r"^next"))
async def next_page(bot, query):
    if _is_duplicate_cb(query):
        return await answer_callback_safe(query)
    ident, req, key, offset = query.data.split("_")
    curr_time = datetime.now(pytz.timezone('Asia/Kolkata')).time()
    if not _check_search_owner(query, key, explicit_req=int(req)):
        return await answer_callback_safe(query, script.ALRT_TXT.format(query.from_user.first_name), show_alert=True)
    try:
        offset = int(offset)
    except:
        offset = 0
    search = FRESH.get(key)
    if not search:
        return await answer_callback_safe(query, script.OLD_ALRT_TXT.format(query.from_user.first_name), show_alert=True)

    files, n_offset, total = await get_search_results(query.message.chat.id, search, offset=offset, filter=True)
    try:
        n_offset = int(n_offset)
    except:
        n_offset = 0

    if not files:
        return
    temp.GETALL[key] = files
    temp.SHORT[query.from_user.id] = query.message.chat.id
    settings = await get_settings(query.message.chat.id)
    pre = 'filep' if settings['file_secure'] else 'file'
    if settings['button']:
        btn = [
            [
                InlineKeyboardButton(
                    text=f"[{get_size(file['file_size'])}] {' '.join(filter(lambda x: not x.startswith('[') and not x.startswith('@') and not x.startswith('www.'), file['file_name'].split()))}", callback_data=f'{pre}#{file["file_id"]}'
                ),
            ]
            for file in files
        ]

        btn.insert(0, 
            [
                InlineKeyboardButton('ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])
    else:
        btn = []
        btn.insert(0, 
            [
                InlineKeyboardButton('ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])
    try:
        if settings['max_btn']:
            if 0 < offset <= 10:
                off_set = 0
            elif offset == 0:
                off_set = None
            else:
                off_set = offset - 10
            if n_offset == 0:
                btn.append(
                    [InlineKeyboardButton("⌫ 𝐁𝐀𝐂𝐊", callback_data=f"next_{req}_{key}_{off_set}"), InlineKeyboardButton(f"{math.ceil(int(offset)/10)+1} / {math.ceil(total/10)}", callback_data="pages")]
                )
            elif off_set is None:
                btn.append([InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(f"{math.ceil(int(offset)/10)+1} / {math.ceil(total/10)}", callback_data="pages"), InlineKeyboardButton("𝐍𝐄𝐗𝐓 ➪", callback_data=f"next_{req}_{key}_{n_offset}")])
            else:
                btn.append(
                    [
                        InlineKeyboardButton("⌫ 𝐁𝐀𝐂𝐊", callback_data=f"next_{req}_{key}_{off_set}"),
                        InlineKeyboardButton(f"{math.ceil(int(offset)/10)+1} / {math.ceil(total/10)}", callback_data="pages"),
                        InlineKeyboardButton("𝐍𝐄𝐗𝐓 ➪", callback_data=f"next_{req}_{key}_{n_offset}")
                    ],
                )
        else:
            if 0 < offset <= int(MAX_B_TN):
                off_set = 0
            elif offset == 0:
                off_set = None
            else:
                off_set = offset - int(MAX_B_TN)
            if n_offset == 0:
                btn.append(
                    [InlineKeyboardButton("⌫ 𝐁𝐀𝐂𝐊", callback_data=f"next_{req}_{key}_{off_set}"), InlineKeyboardButton(f"{math.ceil(int(offset)/int(MAX_B_TN))+1} / {math.ceil(total/int(MAX_B_TN))}", callback_data="pages")]
                )
            elif off_set is None:
                btn.append([InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(f"{math.ceil(int(offset)/int(MAX_B_TN))+1} / {math.ceil(total/int(MAX_B_TN))}", callback_data="pages"), InlineKeyboardButton("𝐍𝐄𝐗𝐓 ➪", callback_data=f"next_{req}_{key}_{n_offset}")])
            else:
                btn.append(
                    [
                        InlineKeyboardButton("⌫ 𝐁𝐀𝐂𝐊", callback_data=f"next_{req}_{key}_{off_set}"),
                        InlineKeyboardButton(f"{math.ceil(int(offset)/int(MAX_B_TN))+1} / {math.ceil(total/int(MAX_B_TN))}", callback_data="pages"),
                        InlineKeyboardButton("𝐍𝐄𝐗𝐓 ➪", callback_data=f"next_{req}_{key}_{n_offset}")
                    ],
                )
    except KeyError:
        await save_group_settings(query.message.chat.id, 'max_btn', True)
        if 0 < offset <= 10:
            off_set = 0
        elif offset == 0:
            off_set = None
        else:
            off_set = offset - 10
        if n_offset == 0:
            btn.append(
                [InlineKeyboardButton("⌫ 𝐁𝐀𝐂𝐊", callback_data=f"next_{req}_{key}_{off_set}"), InlineKeyboardButton(f"{math.ceil(int(offset)/10)+1} / {math.ceil(total/10)}", callback_data="pages")]
            )
        elif off_set is None:
            btn.append([InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(f"{math.ceil(int(offset)/10)+1} / {math.ceil(total/10)}", callback_data="pages"), InlineKeyboardButton("𝐍𝐄𝐗𝐓 ➪", callback_data=f"next_{req}_{key}_{n_offset}")])
        else:
            btn.append(
                [
                    InlineKeyboardButton("⌫ 𝐁𝐀𝐂𝐊", callback_data=f"next_{req}_{key}_{off_set}"),
                    InlineKeyboardButton(f"{math.ceil(int(offset)/10)+1} / {math.ceil(total/10)}", callback_data="pages"),
                    InlineKeyboardButton("𝐍𝐄𝐗𝐓 ➪", callback_data=f"next_{req}_{key}_{n_offset}")
                ],
            )
    await _edit_search_results_message(
        bot,
        query,
        key=key,
        search=search,
        files=files,
        btn=btn,
        total_results=total,
        settings=settings,
    )
    await answer_callback_safe(query)

@MainBot.on_callback_query(filters.regex(r"^spol"))
async def advantage_spoll_choker(bot, query):
    _, user, movie_ = query.data.split('#')
    movies = SPELL_CHECK.get(query.message.reply_to_message.id)
  #  if not movies:
     #   return await query.answer(script.OLD_ALRT_TXT.format(query.from_user.first_name), show_alert=True)
    if int(user) != 0 and query.from_user.id != int(user):
        return await query.answer(script.ALRT_TXT.format(query.from_user.first_name), show_alert=True)
    if movie_ == "close_spellcheck":
        return await query.message.delete()
    movie = movies[(int(movie_))]
    movie = re.sub(r"[:\-]", " ", movie)
    movie = re.sub(r"\s+", " ", movie).strip()
    await query.answer(script.TOP_ALRT_MSG)
    gl = await global_filters(bot, query.message, text=movie)
    if gl == False:
        k = await manual_filters(bot, query.message, text=movie)
        if k == False:
            files, offset, total_results = await get_search_results(query.message.chat.id, movie, offset=0, filter=True)
            if files:
                k = (movie, files, offset, total_results)
                ai_search = True
                reply_msg = await query.message.edit_text(f"<b><i>Searching For {movie} 🔍</i></b>")
                await auto_filter(bot, movie, query, reply_msg, ai_search, k)
            else:
                reqstr1 = query.from_user.id if query.from_user else 0
                reqstr = await bot.get_users(reqstr1)
                if NO_RESULTS_MSG:
                    await bot.send_message(chat_id=LOG_CHANNEL, text=(script.NORSLTS.format(reqstr.id, reqstr.mention, movie)))
                k = await query.message.edit(script.MVE_NT_FND)
                await asyncio.sleep(10)
                await k.delete()

# Year 
@MainBot.on_callback_query(filters.regex(r"^years#"))
async def years_cb_handler(client: Client, query: CallbackQuery):
    if _is_duplicate_cb(query):
        return await answer_callback_safe(query)
    _, key = query.data.split("#")
    if not _check_search_owner(query, key):
        return await answer_callback_safe(
            query,
            f"⚠️ ʜᴇʟʟᴏ {query.from_user.first_name},\nᴛʜɪꜱ ɪꜱ ɴᴏᴛ ʏᴏᴜʀ ᴍᴏᴠɪᴇ ʀᴇQᴜᴇꜱᴛ,\nʀᴇQᴜᴇꜱᴛ ʏᴏᴜʀ'ꜱ...",
            show_alert=True,
        )
    search = FRESH.get(key)
    if not search:
        return await answer_callback_safe(query, script.OLD_ALRT_TXT.format(query.from_user.first_name), show_alert=True)
    raw_search = search
    try:
        search = search.replace(' ', '_')
    except:
        pass
    btn = []
    for i in range(0, len(YEARS)-1, 4):
        row = []
        for j in range(4):
            if i+j < len(YEARS):
                row.append(
                    InlineKeyboardButton(
                        text=YEARS[i+j].title(),
                        callback_data=f"fy#{YEARS[i+j].lower()}#{key}"
                    )
                )
        btn.append(row)

    btn.insert(
        0,
        [
            InlineKeyboardButton(
                text="sᴇʟᴇᴄᴛ ʏᴏᴜʀ ʏᴇᴀʀ", callback_data="ident"
            )
        ],
    )
    req = query.from_user.id
    offset = 0
    btn.append([InlineKeyboardButton(text="↭ ʙᴀᴄᴋ ᴛᴏ ʜᴏᴍᴇ ↭", callback_data=f"fy#homepage#{key}")])

    await _edit_filter_picker_message(client, query, title="📅 Select Release Year", search=raw_search, btn=btn)

@MainBot.on_callback_query(filters.regex(r"^fy#"))
async def filter_yearss_cb_handler(client: Client, query: CallbackQuery):
    if _is_duplicate_cb(query):
        return await answer_callback_safe(query)
    _, lang, key = query.data.split("#")
    curr_time = datetime.now(pytz.timezone('Asia/Kolkata')).time()
    if not _check_search_owner(query, key):
        return await answer_callback_safe(
            query,
            f"⚠️ ʜᴇʟʟᴏ {query.from_user.first_name},\nᴛʜɪꜱ ɪꜱ ɴᴏᴛ ʏᴏᴜʀ ᴍᴏᴠɪᴇ ʀᴇQᴜᴇꜱᴛ,\nʀᴇQᴜᴇꜱᴛ ʏᴏᴜʀ'ꜱ...",
            show_alert=True,
        )
    search = FRESH.get(key)
    if not search:
        return await answer_callback_safe(query, script.OLD_ALRT_TXT.format(query.from_user.first_name), show_alert=True)
    try:
        search = search.replace(' ', '_')
    except:
        pass
    baal = lang in search
    if baal:
        search = search.replace(lang, "")
    else:
        search = search
    req = query.from_user.id
    chat_id = query.message.chat.id
    message = query.message
    if lang != "homepage":
        search = f"{search} {lang}" 
    BUTTONS[key] = search

    files, offset, total_results = await get_search_results(chat_id, search, offset=0, filter=True)
    if not files:
        await query.answer("🚫 𝗡𝗼 𝗙𝗶𝗹𝗲 𝗪𝗲𝗿𝗲 𝗙𝗼𝘂𝗻𝗱 🚫", show_alert=1)
        return
    temp.GETALL[key] = files
    settings = await get_settings(message.chat.id)
    pre = 'filep' if settings['file_secure'] else 'file'
    if settings["button"]:
        btn = [
            [
                InlineKeyboardButton(
                    text=f"[{get_size(file['file_size'])}] {' '.join(filter(lambda x: not x.startswith('[') and not x.startswith('@') and not x.startswith('www.'), file['file_name'].split()))}", callback_data=f'{pre}#{file["file_id"]}'
                ),
            ]
            for file in files
        ]
        btn.insert(0, 
            [
                InlineKeyboardButton(f'ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])
    else:
        btn = []
        btn.insert(0, 
            [
                InlineKeyboardButton(f'ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])

    if offset != "":
        try:
            if settings['max_btn']:
                btn.append(
                    [InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/10)}",callback_data="pages"), InlineKeyboardButton(text="𝐍𝐄𝐗𝐓 ➪",callback_data=f"next_{req}_{key}_{offset}")]
                )
    
            else:
                btn.append(
                    [InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/int(MAX_B_TN))}",callback_data="pages"), InlineKeyboardButton(text="𝐍𝐄𝐗𝐓 ➪",callback_data=f"next_{req}_{key}_{offset}")]
                )
        except KeyError:
            await save_group_settings(query.message.chat.id, 'max_btn', True)
            btn.append(
                [InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/10)}",callback_data="pages"), InlineKeyboardButton(text="𝐍𝐄𝐗𝐓 ➪",callback_data=f"next_{req}_{key}_{offset}")]
            )
    else:
        btn.append(
            [InlineKeyboardButton(text="𝐍𝐎 𝐌𝐎𝐑𝐄 𝐏𝐀𝐆𝐄𝐒 𝐀𝐕𝐀𝐈𝐋𝐀𝐁𝐋𝐄",callback_data="pages")]
        )
    if lang != "homepage":
        req = query.from_user.id
        offset = 0
        btn.append([InlineKeyboardButton(text="↭ ʙᴀᴄᴋ ᴛᴏ ʜᴏᴍᴇ ↭", callback_data=f"fy#homepage#{key}")])
    
    await _edit_search_results_message(
        client,
        query,
        key=key,
        search=search,
        files=files,
        btn=btn,
        total_results=total_results,
        settings=settings,
    )
    await answer_callback_safe(query)

# Episode

@MainBot.on_callback_query(filters.regex(r"^episodes#"))
async def episodes_cb_handler(client: Client, query: CallbackQuery):
    if _is_duplicate_cb(query):
        return await answer_callback_safe(query)
    _, key = query.data.split("#")
    if not _check_search_owner(query, key):
        return await answer_callback_safe(
            query,
            f"⚠️ ʜᴇʟʟᴏ {query.from_user.first_name},\nᴛʜɪꜱ ɪꜱ ɴᴏᴛ ʏᴏᴜʀ ᴍᴏᴠɪᴇ ʀᴇQᴜᴇꜱᴛ,\nʀᴇQᴜᴇꜱᴛ ʏᴏᴜʀ'ꜱ...",
            show_alert=True,
        )
    search = FRESH.get(key)
    if not search:
        return await answer_callback_safe(query, script.OLD_ALRT_TXT.format(query.from_user.first_name), show_alert=True)
    raw_search = search
    try:
        search = search.replace(' ', '_')
    except:
        pass
    btn = []
    for i in range(0, len(EPISODES)-1, 4):
        row = []
        for j in range(4):
            if i+j < len(EPISODES):
                row.append(
                    InlineKeyboardButton(
                        text=EPISODES[i+j].title(),
                        callback_data=f"fe#{EPISODES[i+j].lower()}#{key}"
                    )
                )
        btn.append(row)

    btn.insert(
        0,
        [
            InlineKeyboardButton(
                text="sᴇʟᴇᴄᴛ ʏᴏᴜʀ ᴇᴘɪsᴏᴅᴇ", callback_data="ident"
            )
        ],
    )
    req = query.from_user.id
    offset = 0
    btn.append([InlineKeyboardButton(text="↭ ʙᴀᴄᴋ ᴛᴏ ʜᴏᴍᴇ ↭", callback_data=f"fe#homepage#{key}")])

    await _edit_filter_picker_message(client, query, title="🎞️ Select Episode", search=raw_search, btn=btn)

@MainBot.on_callback_query(filters.regex(r"^fe#"))
async def filter_episodes_cb_handler(client: Client, query: CallbackQuery):
    if _is_duplicate_cb(query):
        return await answer_callback_safe(query)
    _, lang, key = query.data.split("#")
    curr_time = datetime.now(pytz.timezone('Asia/Kolkata')).time()
    if not _check_search_owner(query, key):
        return await answer_callback_safe(
            query,
            f"⚠️ ʜᴇʟʟᴏ {query.from_user.first_name},\nᴛʜɪꜱ ɪꜱ ɴᴏᴛ ʏᴏᴜʀ ᴍᴏᴠɪᴇ ʀᴇQᴜᴇꜱᴛ,\nʀᴇQᴜᴇꜱᴛ ʏᴏᴜʀ'ꜱ...",
            show_alert=True,
        )
    search = FRESH.get(key)
    if not search:
        return await answer_callback_safe(query, script.OLD_ALRT_TXT.format(query.from_user.first_name), show_alert=True)
    try:
        search = search.replace(' ', '_')
    except:
        pass
    baal = lang in search
    if baal:
        search = search.replace(lang, "")
    else:
        search = search
    req = query.from_user.id
    chat_id = query.message.chat.id
    message = query.message
    if lang != "homepage":
        search = f"{search} {lang}" 
    BUTTONS[key] = search

    files, offset, total_results = await get_search_results(chat_id, search, offset=0, filter=True)
    if not files:
        await query.answer("🚫 𝗡𝗼 𝗙𝗶𝗹𝗲 𝗪𝗲𝗿𝗲 𝗙𝗼𝘂𝗻𝗱 🚫", show_alert=1)
        return
    temp.GETALL[key] = files
    settings = await get_settings(message.chat.id)
    pre = 'filep' if settings['file_secure'] else 'file'
    if settings["button"]:
        btn = [
            [
                InlineKeyboardButton(
                    text=f"[{get_size(file['file_size'])}] {' '.join(filter(lambda x: not x.startswith('[') and not x.startswith('@') and not x.startswith('www.'), file['file_name'].split()))}", callback_data=f'{pre}#{file["file_id"]}'
                ),
            ]
            for file in files
        ]
        btn.insert(0, 
            [
                InlineKeyboardButton(f'ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])
    else:
        btn = []
        btn.insert(0, 
            [
                InlineKeyboardButton(f'ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])

    if offset != "":
        try:
            if settings['max_btn']:
                btn.append(
                    [InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/10)}",callback_data="pages"), InlineKeyboardButton(text="𝐍𝐄𝐗𝐓 ➪",callback_data=f"next_{req}_{key}_{offset}")]
                )
    
            else:
                btn.append(
                    [InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/int(MAX_B_TN))}",callback_data="pages"), InlineKeyboardButton(text="𝐍𝐄𝐗𝐓 ➪",callback_data=f"next_{req}_{key}_{offset}")]
                )
        except KeyError:
            await save_group_settings(query.message.chat.id, 'max_btn', True)
            btn.append(
                [InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/10)}",callback_data="pages"), InlineKeyboardButton(text="𝐍𝐄𝐗𝐓 ➪",callback_data=f"next_{req}_{key}_{offset}")]
            )
    else:
        btn.append(
            [InlineKeyboardButton(text="𝐍𝐎 𝐌𝐎𝐑𝐄 𝐏𝐀𝐆𝐄𝐒 𝐀𝐕𝐀𝐈𝐋𝐀𝐁𝐋𝐄",callback_data="pages")]
        )
    if lang != "homepage":
        req = query.from_user.id
        offset = 0
        btn.append([InlineKeyboardButton(text="↭ ʙᴀᴄᴋ ᴛᴏ ʜᴏᴍᴇ ↭", callback_data=f"fe#homepage#{key}")])
    
    await _edit_search_results_message(
        client,
        query,
        key=key,
        search=search,
        files=files,
        btn=btn,
        total_results=total_results,
        settings=settings,
    )
    await answer_callback_safe(query)


#languages

@MainBot.on_callback_query(filters.regex(r"^languages#"))
async def languages_cb_handler(client: Client, query: CallbackQuery):
    if _is_duplicate_cb(query):
        return await answer_callback_safe(query)
    _, key = query.data.split("#")
    if not _check_search_owner(query, key):
        return await answer_callback_safe(
            query,
            f"⚠️ ʜᴇʟʟᴏ {query.from_user.first_name},\nᴛʜɪꜱ ɪꜱ ɴᴏᴛ ʏᴏᴜʀ ᴍᴏᴠɪᴇ ʀᴇQᴜᴇꜱᴛ,\nʀᴇQᴜᴇꜱᴛ ʏᴏᴜʀ'ꜱ...",
            show_alert=True,
        )
    search = FRESH.get(key)
    if not search:
        return await answer_callback_safe(query, script.OLD_ALRT_TXT.format(query.from_user.first_name), show_alert=True)
    raw_search = search
    try:
        search = search.replace(' ', '_')
    except:
        pass
    btn = []
    for i in range(0, len(LANGUAGES)-1, 2):
        btn.append([
            InlineKeyboardButton(
                text=LANGUAGES[i].title(),
                callback_data=f"fl#{LANGUAGES[i].lower()}#{key}"
            ),
            InlineKeyboardButton(
                text=LANGUAGES[i+1].title(),
                callback_data=f"fl#{LANGUAGES[i+1].lower()}#{key}"
            ),
        ])

    btn.insert(
        0,
        [
            InlineKeyboardButton(
                text="👇 𝖲𝖾𝗅𝖾𝖼𝗍 𝖸𝗈𝗎𝗋 𝖫𝖺𝗇𝗀𝗎𝖺𝗀𝖾𝗌 👇", callback_data="ident"
            )
        ],
    )
    req = query.from_user.id
    offset = 0
    btn.append([InlineKeyboardButton(text="↭ ʙᴀᴄᴋ ᴛᴏ ʜᴏᴍᴇ ​↭", callback_data=f"fl#homepage#{key}")])

    await _edit_filter_picker_message(client, query, title="🗣️ Select Language", search=raw_search, btn=btn)

@MainBot.on_callback_query(filters.regex(r"^fl#"))
async def filter_languages_cb_handler(client: Client, query: CallbackQuery):
    if _is_duplicate_cb(query):
        return await answer_callback_safe(query)
    _, lang, key = query.data.split("#")
    curr_time = datetime.now(pytz.timezone('Asia/Kolkata')).time()
    if not _check_search_owner(query, key):
        return await answer_callback_safe(
            query,
            f"⚠️ ʜᴇʟʟᴏ {query.from_user.first_name},\nᴛʜɪꜱ ɪꜱ ɴᴏᴛ ʏᴏᴜʀ ᴍᴏᴠɪᴇ ʀᴇQᴜᴇꜱᴛ,\nʀᴇQᴜᴇꜱᴛ ʏᴏᴜʀ'ꜱ...",
            show_alert=True,
        )
    search = FRESH.get(key)
    if not search:
        return await answer_callback_safe(query, script.OLD_ALRT_TXT.format(query.from_user.first_name), show_alert=True)
    try:
        search = search.replace(' ', '_')
    except:
        pass
    baal = lang in search
    if baal:
        search = search.replace(lang, "")
    else:
        search = search
    req = query.from_user.id
    chat_id = query.message.chat.id
    message = query.message
    if lang != "homepage":
        search = f"{search} {lang}" 
    BUTTONS[key] = search

    files, offset, total_results = await get_search_results(chat_id, search, offset=0, filter=True)
    if not files:
        await query.answer("🚫 𝗡𝗼 𝗙𝗶𝗹𝗲 𝗪𝗲𝗿𝗲 𝗙𝗼𝘂𝗻𝗱 🚫", show_alert=1)
        return
    temp.GETALL[key] = files
    settings = await get_settings(message.chat.id)
    pre = 'filep' if settings['file_secure'] else 'file'
    if settings["button"]:
        btn = [
            [
                InlineKeyboardButton(
                    text=f"[{get_size(file['file_size'])}] {' '.join(filter(lambda x: not x.startswith('[') and not x.startswith('@') and not x.startswith('www.'), file['file_name'].split()))}", callback_data=f'{pre}#{file["file_id"]}'
                ),
            ]
            for file in files
        ]
        btn.insert(0, 
            [
                InlineKeyboardButton(f'ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])
    else:
        btn = []
        btn.insert(0, 
            [
                InlineKeyboardButton(f'ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])

    if offset != "":
        try:
            if settings['max_btn']:
                btn.append(
                    [InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/10)}",callback_data="pages"), InlineKeyboardButton(text="𝐍𝐄𝐗𝐓 ➪",callback_data=f"next_{req}_{key}_{offset}")]
                )
    
            else:
                btn.append(
                    [InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/int(MAX_B_TN))}",callback_data="pages"), InlineKeyboardButton(text="𝐍𝐄𝐗𝐓 ➪",callback_data=f"next_{req}_{key}_{offset}")]
                )
        except KeyError:
            await save_group_settings(query.message.chat.id, 'max_btn', True)
            btn.append(
                [InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/10)}",callback_data="pages"), InlineKeyboardButton(text="𝐍𝐄𝐗𝐓 ➪",callback_data=f"next_{req}_{key}_{offset}")]
            )
    else:
        btn.append(
            [InlineKeyboardButton(text="𝐍𝐎 𝐌𝐎𝐑𝐄 𝐏𝐀𝐆𝐄𝐒 𝐀𝐕𝐀𝐈𝐋𝐀𝐁𝐋𝐄",callback_data="pages")]
        )
    if lang != "homepage":
        req = query.from_user.id
        offset = 0
        btn.append([InlineKeyboardButton(text="↭ ʙᴀᴄᴋ ᴛᴏ ʜᴏᴍᴇ ↭", callback_data=f"fl#homepage#{key}")])
    
    await _edit_search_results_message(
        client,
        query,
        key=key,
        search=search,
        files=files,
        btn=btn,
        total_results=total_results,
        settings=settings,
    )
    await answer_callback_safe(query)


@MainBot.on_callback_query(filters.regex(r"^seasons#"))
async def seasons_cb_handler(client: Client, query: CallbackQuery):
    if _is_duplicate_cb(query):
        return await answer_callback_safe(query)
    _, key = query.data.split("#")
    if not _check_search_owner(query, key):
        return await answer_callback_safe(
            query,
            f"⚠️ ʜᴇʟʟᴏ {query.from_user.first_name},\nᴛʜɪꜱ ɪꜱ ɴᴏᴛ ʏᴏᴜʀ ᴍᴏᴠɪᴇ ʀᴇQᴜᴇꜱᴛ,\nʀᴇQᴜᴇꜱᴛ ʏᴏᴜʀ'ꜱ...",
            show_alert=True,
        )
    search = FRESH.get(key)
    if not search:
        return await answer_callback_safe(query, script.OLD_ALRT_TXT.format(query.from_user.first_name), show_alert=True)
    raw_search = search
    BUTTONS[key] = None
    try:
        search = search.replace(' ', '_')
    except:
        pass
    btn = []
    for i in range(0, len(SEASONS)-1, 2):
        btn.append([
            InlineKeyboardButton(
                text=SEASONS[i].title(),
                callback_data=f"fs#{SEASONS[i].lower()}#{key}"
            ),
            InlineKeyboardButton(
                text=SEASONS[i+1].title(),
                callback_data=f"fs#{SEASONS[i+1].lower()}#{key}"
            ),
        ])

    btn.insert(
        0,
        [
            InlineKeyboardButton(
                text="👇 𝖲𝖾𝗅𝖾𝖼𝗍 Season 👇", callback_data="ident"
            )
        ],
    )
    req = query.from_user.id
    offset = 0
    btn.append([InlineKeyboardButton(text="↭ ʙᴀᴄᴋ ᴛᴏ ʜᴏᴍᴇ ​↭", callback_data=f"next_{req}_{key}_{offset}")])

    await _edit_filter_picker_message(client, query, title="📺 Select Season", search=raw_search, btn=btn)

@MainBot.on_callback_query(filters.regex(r"^fs#"))
async def filter_seasons_cb_handler(client: Client, query: CallbackQuery):
    if _is_duplicate_cb(query):
        return await answer_callback_safe(query)
    _, seas, key = query.data.split("#")
    curr_time = datetime.now(pytz.timezone('Asia/Kolkata')).time()
    if not _check_search_owner(query, key):
        return await answer_callback_safe(
            query,
            f"⚠️ ʜᴇʟʟᴏ {query.from_user.first_name},\nᴛʜɪꜱ ɪꜱ ɴᴏᴛ ʏᴏᴜʀ ᴍᴏᴠɪᴇ ʀᴇQᴜᴇꜱᴛ,\nʀᴇQᴜᴇꜱᴛ ʏᴏᴜʀ'ꜱ...",
            show_alert=True,
        )
    search = FRESH.get(key)
    if not search:
        return await answer_callback_safe(query, script.OLD_ALRT_TXT.format(query.from_user.first_name), show_alert=True)
    try:
        search = search.replace(' ', '_')
    except:
        pass
    sea = ""
    season_search = ["s01","s02", "s03", "s04", "s05", "s06", "s07", "s08", "s09", "s10", "season 01","season 02","season 03","season 04","season 05","season 06","season 07","season 08","season 09","season 10", "season 1","season 2","season 3","season 4","season 5","season 6","season 7","season 8","season 9"]
    for x in range (len(season_search)):
        if season_search[x] in search:
            sea = season_search[x]
            break
    if sea:
        search = search.replace(sea, "")
    else:
        search = search
    
    req = query.from_user.id
    chat_id = query.message.chat.id
    message = query.message

    searchagn = search
    search1 = search
    search2 = search
    search = f"{search} {seas}"
    BUTTONS0[key] = search
    
    files, _, _ = await get_search_results(chat_id, search, max_results=10)
    files = [file for file in files if re.search(seas, file["file_name"], re.IGNORECASE)]
    
    seas1 = "s01" if seas == "season 1" else "s02" if seas == "season 2" else "s03" if seas == "season 3" else "s04" if seas == "season 4" else "s05" if seas == "season 5" else "s06" if seas == "season 6" else "s07" if seas == "season 7" else "s08" if seas == "season 8" else "s09" if seas == "season 9" else "s10" if seas == "season 10" else ""
    search1 = f"{search1} {seas1}"
    BUTTONS1[key] = search1
    files1, _, _ = await get_search_results(chat_id, search1, max_results=10)
    files1 = [file for file in files1 if re.search(seas1, file["file_name"], re.IGNORECASE)]
    
    if files1:
        files.extend(files1)
    
    seas2 = "season 01" if seas == "season 1" else "season 02" if seas == "season 2" else "season 03" if seas == "season 3" else "season 04" if seas == "season 4" else "season 05" if seas == "season 5" else "season 06" if seas == "season 6" else "season 07" if seas == "season 7" else "season 08" if seas == "season 8" else "season 09" if seas == "season 9" else "s010"
    search2 = f"{search2} {seas2}"
    BUTTONS2[key] = search2
    files2, _, _ = await get_search_results(chat_id, search2, max_results=10)
    files2 = [file for file in files2 if re.search(seas2, file["file_name"], re.IGNORECASE)]

    if files2:
        files.extend(files2)
        
    if not files:
        await query.answer("🚫 𝗡𝗼 𝗙𝗶𝗹𝗲 𝗪𝗲𝗿𝗲 𝗙𝗼𝘂𝗻𝗱 🚫", show_alert=1)
        return
    temp.GETALL[key] = files
    settings = await get_settings(message.chat.id)
    pre = 'filep' if settings['file_secure'] else 'file'
    if settings["button"]:
        btn = [
            [
                InlineKeyboardButton(
                    text=f"[{get_size(file['file_size'])}] {' '.join(filter(lambda x: not x.startswith('[') and not x.startswith('@') and not x.startswith('www.'), file['file_name'].split()))}", callback_data=f'{pre}#{file["file_id"]}'
                ),
            ]
            for file in files
        ]
        btn.insert(0, 
            [
                InlineKeyboardButton(f'ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])
    else:
        btn = []
        btn.insert(0, 
            [
                InlineKeyboardButton(f'ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])
    if seas != "homepage":
        req = query.from_user.id
        offset = 0
        btn.append([InlineKeyboardButton(text="↭ ʙᴀᴄᴋ ᴛᴏ ʜᴏᴍᴇ ↭", callback_data=f"next_{req}_{key}_{offset}")])
    
    total_results = len(files)
    await _edit_search_results_message(
        client,
        query,
        key=key,
        search=search,
        files=files,
        btn=btn,
        total_results=total_results,
        settings=settings,
    )
    await answer_callback_safe(query)

@MainBot.on_callback_query(filters.regex(r"^qualities#"))
async def qualities_cb_handler(client: Client, query: CallbackQuery):
    if _is_duplicate_cb(query):
        return await answer_callback_safe(query)
    _, key = query.data.split("#")
    if not _check_search_owner(query, key):
        return await answer_callback_safe(
            query,
            f"⚠️ ʜᴇʟʟᴏ {query.from_user.first_name},\nᴛʜɪꜱ ɪꜱ ɴᴏᴛ ʏᴏᴜʀ ᴍᴏᴠɪᴇ ʀᴇQᴜᴇꜱᴛ,\nʀᴇQᴜᴇꜱᴛ ʏᴏᴜʀ'ꜱ...",
            show_alert=False,
        )
    search = FRESH.get(key)
    if not search:
        return await answer_callback_safe(query, script.OLD_ALRT_TXT.format(query.from_user.first_name), show_alert=True)
    raw_search = search
    try:
        search = search.replace(' ', '_')
    except:
        pass
    btn = []
    for i in range(0, len(QUALITIES)-1, 2):
        btn.append([
            InlineKeyboardButton(
                text=QUALITIES[i].title(),
                callback_data=f"fl#{QUALITIES[i].lower()}#{key}"
            ),
            InlineKeyboardButton(
                text=QUALITIES[i+1].title(),
                callback_data=f"fl#{QUALITIES[i+1].lower()}#{key}"
            ),
        ])

    btn.insert(
        0,
        [
            InlineKeyboardButton(
                text="⇊ ꜱᴇʟᴇᴄᴛ ʏᴏᴜʀ ǫᴜᴀʟɪᴛʏ ⇊", callback_data="ident"
            )
        ],
    )
    req = query.from_user.id
    offset = 0
    btn.append([InlineKeyboardButton(text="↭ ʙᴀᴄᴋ ᴛᴏ ʜᴏᴍᴇ ↭", callback_data=f"fl#homepage#{key}")])

    await _edit_filter_picker_message(client, query, title="🎞️ Select Quality", search=raw_search, btn=btn)

@MainBot.on_callback_query(filters.regex(r"^fl#"))
async def filter_qualities_cb_handler(client: Client, query: CallbackQuery):
    if _is_duplicate_cb(query):
        return await answer_callback_safe(query)
    _, qual, key = query.data.split("#")
    if not _check_search_owner(query, key):
        return await answer_callback_safe(
            query,
            f"⚠️ ʜᴇʟʟᴏ {query.from_user.first_name},\nᴛʜɪꜱ ɪꜱ ɴᴏᴛ ʏᴏᴜʀ ᴍᴏᴠɪᴇ ʀᴇQᴜᴇꜱᴛ,\nʀᴇQᴜᴇꜱᴛ ʏᴏᴜʀ'ꜱ...",
            show_alert=False,
        )
    search = FRESH.get(key)
    if not search:
        return await answer_callback_safe(query, script.OLD_ALRT_TXT.format(query.from_user.first_name), show_alert=True)
    try:
        search = search.replace(' ', '_')
    except:
        pass
    baal = qual in search
    if baal:
        search = search.replace(qual, "")
    else:
        search = search
    req = query.from_user.id
    chat_id = query.message.chat.id
    message = query.message
    searchagain = search
    if qual != "homepage":
        search = f"{search} {qual}" 
    BUTTONS[key] = search

    files, offset, total_results = await get_search_results(chat_id, search, offset=0, filter=True)
    # files = [file for file in files if re.search(lang, file["file_name"], re.IGNORECASE)]
    if not files:
        await query.answer("🚫 𝗡𝗼 𝗙𝗶𝗹𝗲 𝗪𝗲𝗿𝗲 𝗙𝗼𝘂𝗻𝗱 🚫", show_alert=1)
        return
    temp.GETALL[key] = files
    settings = await get_settings(message.chat.id)
    pre = 'filep' if settings['file_secure'] else 'file'
    if settings["button"]:
        btn = [
            [
                InlineKeyboardButton(
                    text=f"[{get_size(file['file_size'])}] {' '.join(filter(lambda x: not x.startswith('[') and not x.startswith('@') and not x.startswith('www.'), file['file_name'].split()))}", callback_data=f'{pre}#{file["file_id"]}'
                ),
            ]
            for file in files
        ]
        btn.insert(0, 
            [
                InlineKeyboardButton(f'ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])
    else:
        btn = []
        btn.insert(0, 
            [
                InlineKeyboardButton(f'ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])

    if offset != "":
        try:
            if settings['max_btn']:
                btn.append(
                    [InlineKeyboardButton("ᴘᴀɢᴇ", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/10)}",callback_data="pages"), InlineKeyboardButton(text="ɴᴇxᴛ ⇛",callback_data=f"next_{req}_{key}_{offset}")]
                )
    
            else:
                btn.append(
                    [InlineKeyboardButton("ᴘᴀɢᴇ", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/int(MAX_B_TN))}",callback_data="pages"), InlineKeyboardButton(text="ɴᴇxᴛ ⇛",callback_data=f"next_{req}_{key}_{offset}")]
                )
        except KeyError:
            await save_group_settings(query.message.chat.id, 'max_btn', True)
            btn.append(
                [InlineKeyboardButton("ᴘᴀɢᴇ", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/10)}",callback_data="pages"), InlineKeyboardButton(text="ɴᴇxᴛ ⇛",callback_data=f"next_{req}_{key}_{offset}")]
            )
    else:
        btn.append(
            [InlineKeyboardButton(text="😶 ɴᴏ ᴍᴏʀᴇ ᴘᴀɢᴇꜱ ᴀᴠᴀɪʟᴀʙʟᴇ 😶",callback_data="pages")]
        )
    if qual != "homepage":
        req = query.from_user.id
        offset = 0
        btn.append([InlineKeyboardButton(text="↭ ʙᴀᴄᴋ ᴛᴏ ʜᴏᴍᴇ ↭", callback_data=f"next_{req}_{key}_{offset}")])
    
    total_results = len(files)
    await _edit_search_results_message(
        client,
        query,
        key=key,
        search=search,
        files=files,
        btn=btn,
        total_results=total_results,
        settings=settings,
    )
    await answer_callback_safe(query)
                
@MainBot.on_callback_query()
async def cb_handler(client: Client, query: CallbackQuery):
    if _is_duplicate_cb(query):
        return await answer_callback_safe(query)
    if query.data == "close_data":
        if getattr(query, "message", None):
            await delete_message_safe(client, query.message.chat.id, query.message.id)
        await answer_callback_safe(query)
        return
    elif query.data == "get_trail":
        user_id = query.from_user.id
        free_trial_status = await db.get_free_trial_status(user_id)
        if not free_trial_status:            
            await db.give_free_trail(user_id)
            new_text = "**ʏᴏᴜ ᴄᴀɴ ᴜsᴇ ꜰʀᴇᴇ ᴛʀᴀɪʟ ꜰᴏʀ 5 ᴍɪɴᴜᴛᴇs ꜰʀᴏᴍ ɴᴏᴡ 😀\n\nआप अब से 5 मिनट के लिए निःशुल्क ट्रायल का उपयोग कर सकते हैं 😀**"        
            await query.message.edit_text(text=new_text)
            return
        else:
            new_text= "**🤣 you already used free now no more free trail. please buy subscription here are our 👉 /plans**"
            await query.message.edit_text(text=new_text)
            return
            
    elif query.data == "buy_premium":
        btn = [[            
            InlineKeyboardButton("✅sᴇɴᴅ ʏᴏᴜʀ ᴘᴀʏᴍᴇɴᴛ ʀᴇᴄᴇɪᴘᴛ ʜᴇʀᴇ ✅", url = OWNER_LINK)
        ]
            for admin in ADMINS
        ]
        btn.append(
            [InlineKeyboardButton("⚠️ᴄʟᴏsᴇ / ᴅᴇʟᴇᴛᴇ⚠️", callback_data="close_data")]
        )
        reply_markup = InlineKeyboardMarkup(btn)
        await query.message.reply_photo(
            photo=PAYMENT_QR,
            caption=PAYMENT_TEXT,
            reply_markup=reply_markup
        )
        return 
    elif query.data == "gfiltersdeleteallconfirm":
        await del_allg(query.message, 'gfilters')
        await query.answer("Done !")
        return
    elif query.data == "gfiltersdeleteallcancel": 
        await query.message.reply_to_message.delete()
        await query.message.delete()
        await query.answer("Process Cancelled !")
        return
    elif query.data == "delallconfirm":
        userid = query.from_user.id
        chat_type = query.message.chat.type

        if chat_type == enums.ChatType.PRIVATE:
            grpid = await active_connection(str(userid))
            if grpid is not None:
                grp_id = grpid
                try:
                    chat = await client.get_chat(grpid)
                    title = chat.title
                except:
                    await query.message.edit_text("Mᴀᴋᴇ sᴜʀᴇ I'ᴍ ᴘʀᴇsᴇɴᴛ ɪɴ ʏᴏᴜʀ ɢʀᴏᴜᴘ!!", quote=True)
                    return await query.answer(MSG_ALRT)
            else:
                await query.message.edit_text(
                    "I'ᴍ ɴᴏᴛ ᴄᴏɴɴᴇᴄᴛᴇᴅ ᴛᴏ ᴀɴʏ ɢʀᴏᴜᴘs!\nCʜᴇᴄᴋ /connections ᴏʀ ᴄᴏɴɴᴇᴄᴛ ᴛᴏ ᴀɴʏ ɢʀᴏᴜᴘs",
                    quote=True
                )
                return await query.answer(MSG_ALRT)

        elif chat_type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
            grp_id = query.message.chat.id
            title = query.message.chat.title

        else:
            return await query.answer(MSG_ALRT)

        st = await client.get_chat_member(grp_id, userid)
        if (st.status == enums.ChatMemberStatus.OWNER) or (str(userid) in ADMINS):
            await del_all(query.message, grp_id, title)
        else:
            await query.answer("Yᴏᴜ ɴᴇᴇᴅ ᴛᴏ ʙᴇ Gʀᴏᴜᴘ Oᴡɴᴇʀ ᴏʀ ᴀɴ Aᴜᴛʜ Usᴇʀ ᴛᴏ ᴅᴏ ᴛʜᴀᴛ!", show_alert=True)
    elif query.data == "delallcancel":
        userid = query.from_user.id
        chat_type = query.message.chat.type

        if chat_type == enums.ChatType.PRIVATE:
            await query.message.reply_to_message.delete()
            await query.message.delete()

        elif chat_type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
            grp_id = query.message.chat.id
            st = await client.get_chat_member(grp_id, userid)
            if (st.status == enums.ChatMemberStatus.OWNER) or (str(userid) in ADMINS):
                await query.message.delete()
                try:
                    await query.message.reply_to_message.delete()
                except:
                    pass
            else:
                await query.answer("Tʜᴀᴛ's ɴᴏᴛ ғᴏʀ ʏᴏᴜ!!", show_alert=True)
    elif "groupcb" in query.data:
        await query.answer()

        group_id = query.data.split(":")[1]

        act = query.data.split(":")[2]
        hr = await client.get_chat(int(group_id))
        title = hr.title
        user_id = query.from_user.id

        if act == "":
            stat = "CONNECT"
            cb = "connectcb"
        else:
            stat = "DISCONNECT"
            cb = "disconnect"

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"{stat}", callback_data=f"{cb}:{group_id}"),
             InlineKeyboardButton("DELETE", callback_data=f"deletecb:{group_id}")],
            [InlineKeyboardButton("BACK", callback_data="backcb")]
        ])

        await query.message.edit_text(
            f"Gʀᴏᴜᴘ Nᴀᴍᴇ : **{title}**\nGʀᴏᴜᴘ ID : `{group_id}`",
            reply_markup=keyboard,
            parse_mode=enums.ParseMode.MARKDOWN
        )
        return await query.answer(MSG_ALRT)
    elif "connectcb" in query.data:
        await query.answer()

        group_id = query.data.split(":")[1]

        hr = await client.get_chat(int(group_id))

        title = hr.title

        user_id = query.from_user.id

        mkact = await make_active(str(user_id), str(group_id))

        if mkact:
            await query.message.edit_text(
                f"Cᴏɴɴᴇᴄᴛᴇᴅ ᴛᴏ **{title}**",
                parse_mode=enums.ParseMode.MARKDOWN
            )
        else:
            await query.message.edit_text('Sᴏᴍᴇ ᴇʀʀᴏʀ ᴏᴄᴄᴜʀʀᴇᴅ!!', parse_mode=enums.ParseMode.MARKDOWN)
        return await query.answer(MSG_ALRT)
    elif "disconnect" in query.data:
        await query.answer()

        group_id = query.data.split(":")[1]

        hr = await client.get_chat(int(group_id))

        title = hr.title
        user_id = query.from_user.id

        mkinact = await make_inactive(str(user_id))

        if mkinact:
            await query.message.edit_text(
                f"Dɪsᴄᴏɴɴᴇᴄᴛᴇᴅ ғʀᴏᴍ **{title}**",
                parse_mode=enums.ParseMode.MARKDOWN
            )
        else:
            await query.message.edit_text(
                f"Sᴏᴍᴇ ᴇʀʀᴏʀ ᴏᴄᴄᴜʀʀᴇᴅ!!",
                parse_mode=enums.ParseMode.MARKDOWN
            )
        return await query.answer(MSG_ALRT)
    elif "deletecb" in query.data:
        await query.answer()

        user_id = query.from_user.id
        group_id = query.data.split(":")[1]

        delcon = await delete_connection(str(user_id), str(group_id))

        if delcon:
            await query.message.edit_text(
                "Sᴜᴄᴄᴇssғᴜʟʟʏ ᴅᴇʟᴇᴛᴇᴅ ᴄᴏɴɴᴇᴄᴛɪᴏɴ !"
            )
        else:
            await query.message.edit_text(
                f"Sᴏᴍᴇ ᴇʀʀᴏʀ ᴏᴄᴄᴜʀʀᴇᴅ!!",
                parse_mode=enums.ParseMode.MARKDOWN
            )
        return await query.answer(MSG_ALRT)
    elif query.data == "backcb":
        await query.answer()

        userid = query.from_user.id

        groupids = await all_connections(str(userid))
        if groupids is None:
            await query.message.edit_text(
                "Tʜᴇʀᴇ ᴀʀᴇ ɴᴏ ᴀᴄᴛɪᴠᴇ ᴄᴏɴɴᴇᴄᴛɪᴏɴs!! Cᴏɴɴᴇᴄᴛ ᴛᴏ sᴏᴍᴇ ɢʀᴏᴜᴘs ғɪʀsᴛ.",
            )
            return await query.answer(MSG_ALRT)
        buttons = []
        for groupid in groupids:
            try:
                ttl = await client.get_chat(int(groupid))
                title = ttl.title
                active = await if_active(str(userid), str(groupid))
                act = " - ACTIVE" if active else ""
                buttons.append(
                    [
                        InlineKeyboardButton(
                            text=f"{title}{act}", callback_data=f"groupcb:{groupid}:{act}"
                        )
                    ]
                )
            except:
                pass
        if buttons:
            await query.message.edit_text(
                "Yᴏᴜʀ ᴄᴏɴɴᴇᴄᴛᴇᴅ ɢʀᴏᴜᴘ ᴅᴇᴛᴀɪʟs ;\n\n",
                reply_markup=InlineKeyboardMarkup(buttons)
            )
    elif "gfilteralert" in query.data:
        grp_id = query.message.chat.id
        i = query.data.split(":")[1]
        keyword = query.data.split(":")[2]
        reply_text, btn, alerts, fileid = await find_gfilter('gfilters', keyword)
        if alerts is not None:
            alerts = ast.literal_eval(alerts)
            alert = alerts[int(i)]
            alert = alert.replace("\\n", "\n").replace("\\t", "\t")
            await query.answer(alert, show_alert=True)
    
    elif "alertmessage" in query.data:
        grp_id = query.message.chat.id
        i = query.data.split(":")[1]
        keyword = query.data.split(":")[2]
        reply_text, btn, alerts, fileid = await find_filter(grp_id, keyword)
        if alerts is not None:
            alerts = ast.literal_eval(alerts)
            alert = alerts[int(i)]
            alert = alert.replace("\\n", "\n").replace("\\t", "\t")
            await query.answer(alert, show_alert=True)
        
    if query.data.startswith("file"):
        clicked = query.from_user.id
        msg_owner = SEARCH_OWNERS.get(f"msg:{query.message.chat.id}:{query.message.id}") if getattr(query, "message", None) else None
        if msg_owner is not None:
            typed = msg_owner
        else:
            try:
                typed = query.message.reply_to_message.from_user.id
            except:
                typed = query.from_user.id
        is_owner = (typed == 0) or (clicked == typed)
        ident, file_id = query.data.split("#")
        files_ = await get_file_details(file_id)
        if not files_:
            return await answer_callback_safe(query, 'Nᴏ sᴜᴄʜ ғɪʟᴇ ᴇxɪsᴛ.', show_alert=True)
        files = files_
        title = files["file_name"]
        size = get_size(files["file_size"])
        f_caption = files["caption"]
        settings = await get_settings(query.message.chat.id)
        if CUSTOM_FILE_CAPTION:
            try:
                f_caption = CUSTOM_FILE_CAPTION.format(file_name='' if title is None else title,
                                                       file_size='' if size is None else size,
                                                       file_caption='' if f_caption is None else f_caption)
            except Exception as e:
                logger.exception(e)
            f_caption = f_caption
        if f_caption is None:
            f_caption = f"{files['file_name']}"

        try:
            if settings['is_shortlink'] and not await db.has_premium_access(query.from_user.id) and not VERIFY:
                if is_owner:
                    temp.SHORT[clicked] = query.message.chat.id
                    # Encode chat_id into URL so it survives bot restarts (temp.SHORT is in-memory)
                    chat_id_str = str(query.message.chat.id).replace("-", "00")
                    await query.answer(url=f"https://telegram.me/{temp.U_NAME}?start=short_{chat_id_str}_{file_id}")
                    return
                else:
                    await answer_callback_safe(query, f"Hᴇʏ {query.from_user.first_name}, Tʜɪs Is Nᴏᴛ Yᴏᴜʀ Mᴏᴠɪᴇ Rᴇǫᴜᴇsᴛ. Rᴇǫᴜᴇsᴛ Yᴏᴜʀ's !", show_alert=True)
                    return
            elif settings['is_shortlink'] and await db.has_premium_access(query.from_user.id) and not VERIFY:
                if is_owner:
                    await query.answer(url=f"https://telegram.me/{temp.U_NAME}?start={ident}_{file_id}")
                    return
                else:
                    await answer_callback_safe(query, f"Hᴇʏ {query.from_user.first_name}, Tʜɪs Is Nᴏᴛ Yᴏᴜʀ Mᴏᴠɪᴇ Rᴇǫᴜᴇsᴛ. Rᴇǫᴜᴇsᴛ Yᴏᴜʀ's !", show_alert=True)
                    return

            else:
                if is_owner:
                    await query.answer(url=f"https://telegram.me/{temp.U_NAME}?start={ident}_{file_id}")
                    return
                else:
                    await answer_callback_safe(query, f"Hᴇʏ {query.from_user.first_name}, Tʜɪs Is Nᴏᴛ Yᴏᴜʀ Mᴏᴠɪᴇ Rᴇǫᴜᴇsᴛ. Rᴇǫᴜᴇsᴛ Yᴏᴜʀ's !", show_alert=True)
                    return
        except UserIsBlocked:
            await answer_callback_safe(query, 'Uɴʙʟᴏᴄᴋ ᴛʜᴇ ʙᴏᴛ ᴍᴀʜɴ !', show_alert=True)
        except PeerIdInvalid:
            await answer_callback_safe(query, url=f"https://telegram.me/{temp.U_NAME}?start={ident}_{file_id}")
        except Exception as e:
            await answer_callback_safe(query, url=f"https://telegram.me/{temp.U_NAME}?start={ident}_{file_id}")

    elif query.data.startswith("sendfiles"):
        clicked = query.from_user.id
        ident, key = query.data.split("#")
        if not _check_search_owner(query, key):
            return await answer_callback_safe(query, script.ALRT_TXT.format(query.from_user.first_name), show_alert=True)
        chat_id = query.message.chat.id
        chat_id_str = str(chat_id).replace("-", "00")
        settings = await get_settings(chat_id)
        pre = 'allfilesp' if settings['file_secure'] else 'allfiles'
        try:
            if settings['is_shortlink'] and not await db.has_premium_access(query.from_user.id) and not VERIFY:
                await query.answer(url=f"https://telegram.me/{temp.U_NAME}?start=sendfiles1_{chat_id_str}_{key}")
            elif settings['is_shortlink'] and await db.has_premium_access(query.from_user.id) and not VERIFY:
                await query.answer(url=f"https://telegram.me/{temp.U_NAME}?start={pre}_{key}")
            else:
                await query.answer(url=f"https://telegram.me/{temp.U_NAME}?start={pre}_{key}")
        except UserIsBlocked:
            await answer_callback_safe(query, 'Uɴʙʟᴏᴄᴋ ᴛʜᴇ ʙᴏᴛ ᴍᴀʜɴ !', show_alert=True)
        except PeerIdInvalid:
            await answer_callback_safe(query, url=f"https://telegram.me/{temp.U_NAME}?start=sendfiles3_{chat_id_str}_{key}")
        except Exception as e:
            logger.exception(e)
            await answer_callback_safe(query, url=f"https://telegram.me/{temp.U_NAME}?start=sendfiles4_{chat_id_str}_{key}")
        return

    elif query.data.startswith("unmuteme"):
        ident, userid = query.data.split("#")
        user_id = query.from_user.id
        settings = await get_settings(int(query.message.chat.id))
        expected_uid = int(userid)
        if expected_uid == 0:
            await answer_callback_safe(query, "You are anonymous admin !", show_alert=True)
            return
        if user_id != expected_uid:
            await answer_callback_safe(query, "Not For You My Dear", show_alert=True)
            return
        try:
            btn = await pub_is_subscribed(client, query, settings['fsub'])
            if btn:
                await answer_callback_safe(query, "Kindly Join Given Channel Then Click On Unmute Button", show_alert=True)
            else:
                await client.unban_chat_member(query.message.chat.id, user_id)
                await answer_callback_safe(query, "Unmuted Successfully !", show_alert=True)
                await delete_message_safe(client, query.message.chat.id, query.message.id)
        except:
            await answer_callback_safe(query, "Not For You My Dear", show_alert=True)
        return

    elif query.data.startswith("del"):
        ident, file_id = query.data.split("#")
        files_ = await get_file_details(file_id)
        if not files_:
            return await answer_callback_safe(query, 'Nᴏ sᴜᴄʜ ғɪʟᴇ ᴇxɪsᴛ.', show_alert=True)
        files = files_
        title = files['file_name']
        size = get_size(files['file_size'])
        f_caption = files['caption']
        settings = await get_settings(query.message.chat.id)
        if CUSTOM_FILE_CAPTION:
            try:
                f_caption = CUSTOM_FILE_CAPTION.format(file_name='' if title is None else title,
                                                       file_size='' if size is None else size,
                                                       file_caption='' if f_caption is None else f_caption)
            except Exception as e:
                logger.exception(e)
            f_caption = f_caption
        if f_caption is None:
            f_caption = f"{files['file_name']}"
        await answer_callback_safe(query, url=f"https://telegram.me/{temp.U_NAME}?start=file_{file_id}")
        return

    elif query.data.startswith("checksub"):
        if AUTH_CHANNEL and not await is_subscribed(client, query):
            await answer_callback_safe(query, f"Jᴏɪɴ ᴏᴜʀ Bᴀᴄᴋ-ᴜᴘ {'ᴄʜᴀɴɴᴇʟs' if len(AUTH_CHANNEL) > 1 else 'ᴄʜᴀɴɴᴇʟ'} ᴍᴀʜɴ! 😒", show_alert=True)
            return
        try:
            ident, kk, file_id = query.data.split("#", 2)
        except ValueError:
            await answer_callback_safe(query, "Invalid or expired verification request.", show_alert=True)
            return
        await answer_callback_safe(query, url=f"https://t.me/{temp.U_NAME}?start={kk}_{file_id}")
        return

    elif query.data == "pages":
        await answer_callback_safe(query)
        return
    
    elif query.data.startswith("send_fsall"):
        temp_var, ident, key, offset = query.data.split("#")
        search = BUTTON0.get(key)
     #   if not search:
      #      await query.answer(script.OLD_ALRT_TXT.format(query.from_user.first_name),show_alert=True)
      #      return
        files, n_offset, total = await get_search_results(query.message.chat.id, search, offset=int(offset), filter=True)
        await send_all(client, query.from_user.id, files, ident, query.message.chat.id, query.from_user.first_name, query)
        search = BUTTONS1.get(key)
        files, n_offset, total = await get_search_results(query.message.chat.id, search, offset=int(offset), filter=True)
        await send_all(client, query.from_user.id, files, ident, query.message.chat.id, query.from_user.first_name, query)
        search = BUTTONS2.get(key)
        files, n_offset, total = await get_search_results(query.message.chat.id, search, offset=int(offset), filter=True)
        await send_all(client, query.from_user.id, files, ident, query.message.chat.id, query.from_user.first_name, query)
        await query.answer(f"Hey {query.from_user.first_name}, All files on this page has been sent successfully to your PM !", show_alert=True)
        
    elif query.data.startswith("send_fall"):
        temp_var, ident, key, offset = query.data.split("#")
        search = FRESH.get(key)
     #   if not search:
       #     await query.answer(script.OLD_ALRT_TXT.format(query.from_user.first_name),show_alert=True)
      #      return
        files, n_offset, total = await get_search_results(query.message.chat.id, search, offset=int(offset), filter=True)
        await send_all(client, query.from_user.id, files, ident, query.message.chat.id, query.from_user.first_name, query)
        await query.answer(f"Hey {query.from_user.first_name}, All files on this page has been sent successfully to your PM !", show_alert=True)
        
    elif query.data.startswith("killfilesdq"):
        ident, keyword = query.data.split("#")
        #await query.message.edit_text(f"<b>Fetching Files for your query {keyword} on DB... Please wait...</b>")
        files, total = await get_bad_files(keyword)
        await query.message.edit_text("<b>File deletion process will start in 5 seconds !</b>")
        await asyncio.sleep(5)
        deleted = 0
        async with lock:
            try:
                for file in files:
                    file_ids = file["file_id"]
                    file_name = file["file_name"]
                    result = col.delete_one({
                        'file_id': file_ids,
                    })
                    if not result.deleted_count:
                        result = sec_col.delete_one({
                            'file_id': file_ids,
                        })
                    if result.deleted_count:
                        logger.info(f'File Found for your query {keyword}! Successfully deleted {file_name} from database.')
                    deleted += 1
                    if deleted % 50 == 0:
                        await query.message.edit_text(f"<b>Process started for deleting files from DB. Successfully deleted {str(deleted)} files from DB for your query {keyword} !\n\nPlease wait...</b>")
            except Exception as e:
                logger.exception(e)
                await query.message.edit_text(f'Error: {e}')
            else:
                await query.message.edit_text(f"<b>Process Completed for file deletion !\n\nSuccessfully deleted {str(deleted)} files from database for your query {keyword}.</b>")
    
    elif query.data.startswith("opnsetgrp"):
        ident, grp_id = query.data.split("#")
        userid = query.from_user.id if query.from_user else None
        st = await client.get_chat_member(grp_id, userid)
        if (
                st.status != enums.ChatMemberStatus.ADMINISTRATOR
                and st.status != enums.ChatMemberStatus.OWNER
                and str(userid) not in ADMINS
        ):
            await query.answer("Yᴏᴜ Dᴏɴ'ᴛ Hᴀᴠᴇ Tʜᴇ Rɪɢʜᴛs Tᴏ Dᴏ Tʜɪs !", show_alert=True)
            return
        title = query.message.chat.title
        settings = await get_settings(grp_id)
        if settings is not None:
            buttons = [
                [
                    InlineKeyboardButton('Rᴇsᴜʟᴛ Pᴀɢᴇ',
                                         callback_data=f'setgs#button#{settings["button"]}#{str(grp_id)}'),
                    InlineKeyboardButton('Bᴜᴛᴛᴏɴ' if settings["button"] else 'Tᴇxᴛ',
                                         callback_data=f'setgs#button#{settings["button"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('Pʀᴏᴛᴇᴄᴛ Cᴏɴᴛᴇɴᴛ',
                                         callback_data=f'setgs#file_secure#{settings["file_secure"]}#{str(grp_id)}'),
                    InlineKeyboardButton('✔ Oɴ' if settings["file_secure"] else '✘ Oғғ',
                                         callback_data=f'setgs#file_secure#{settings["file_secure"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('TMDB', callback_data=f'setgs#tmdb#{settings["tmdb"]}#{str(grp_id)}'),
                    InlineKeyboardButton('✔ Oɴ' if settings["tmdb"] else '✘ Oғғ',
                                         callback_data=f'setgs#tmdb#{settings["tmdb"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('Sᴘᴇʟʟ Cʜᴇᴄᴋ',
                                         callback_data=f'setgs#spell_check#{settings["spell_check"]}#{str(grp_id)}'),
                    InlineKeyboardButton('✔ Oɴ' if settings["spell_check"] else '✘ Oғғ',
                                         callback_data=f'setgs#spell_check#{settings["spell_check"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('Wᴇʟᴄᴏᴍᴇ Msɢ', callback_data=f'setgs#welcome#{settings["welcome"]}#{str(grp_id)}'),
                    InlineKeyboardButton('✔ Oɴ' if settings["welcome"] else '✘ Oғғ',
                                         callback_data=f'setgs#welcome#{settings["welcome"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('Aᴜᴛᴏ-Dᴇʟᴇᴛᴇ',
                                         callback_data=f'setgs#auto_delete#{settings["auto_delete"]}#{str(grp_id)}'),
                    InlineKeyboardButton('5 Mɪɴs' if settings["auto_delete"] else '✘ Oғғ',
                                         callback_data=f'setgs#auto_delete#{settings["auto_delete"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('SʜᴏʀᴛLɪɴᴋ',
                                         callback_data=f'setgs#is_shortlink#{settings["is_shortlink"]}#{str(grp_id)}'),
                    InlineKeyboardButton('✔ Oɴ' if settings["is_shortlink"] else '✘ Oғғ',
                                         callback_data=f'setgs#is_shortlink#{settings["is_shortlink"]}#{str(grp_id)}')
                ]
            ]
            reply_markup = InlineKeyboardMarkup(buttons)
            await query.message.edit_reply_markup(reply_markup)

    elif query.data.startswith("show_option"):
        try:
            _, from_user = query.data.split("#", 1)
        except ValueError:
            return await answer_callback_safe(query, "Invalid request action.", show_alert=True)
        btn = [[
                InlineKeyboardButton("Uɴᴀᴠᴀɪʟᴀʙʟᴇ", callback_data=f"unavailable#{from_user}"),
                InlineKeyboardButton("Uᴘʟᴏᴀᴅᴇᴅ", callback_data=f"uploaded#{from_user}")
             ],[
                InlineKeyboardButton("Aʟʀᴇᴀᴅʏ Aᴠᴀɪʟᴀʙʟᴇ", callback_data=f"already_available#{from_user}")
              ]]
        if is_authorized_admin(query.from_user):
            try:
                await query.message.edit_reply_markup(InlineKeyboardMarkup(btn))
                await answer_callback_safe(query, "Hᴇʀᴇ ᴀʀᴇ ᴛʜᴇ ᴏᴘᴛɪᴏɴs !")
            except Exception as e:
                logger.error("Error in show_option handler: %s", type(e).__name__)
                await answer_callback_safe(query, "Could not update options.", show_alert=True)
        else:
            await answer_callback_safe(query, UNAUTHORIZED_ALERT, show_alert=True)
        return
        
    elif query.data.startswith("unavailable"):
        try:
            _, from_user = query.data.split("#", 1)
            target_uid = int(from_user)
        except (ValueError, TypeError):
            return await answer_callback_safe(query, "Invalid request data.", show_alert=True)
        btn = [[InlineKeyboardButton("⚠️ Uɴᴀᴠᴀɪʟᴀʙʟᴇ ⚠️", callback_data=f"unalert#{target_uid}")]]
        btn2 = [[
                 InlineKeyboardButton('ᴜᴘᴅᴀᴛᴇs ᴄʜᴀɴɴᴇʟ', url=CHNL_LNK),
                 InlineKeyboardButton('sᴜᴘᴘᴏʀᴛ ɢʀᴏᴜᴘ', url=f"https://t.me/{SUPPORT_CHAT.lstrip('@')}")
               ]]
        if is_authorized_admin(query.from_user):
            try:
                content = html.escape(query.message.text or "Request")
                try:
                    await query.message.edit_text(f"<b><strike>{content}</strike></b>", reply_markup=InlineKeyboardMarkup(btn))
                except Exception:
                    pass
                await answer_callback_safe(query, "Sᴇᴛ ᴛᴏ Uɴᴀᴠᴀɪʟᴀʙʟᴇ !")
                try:
                    await client.send_message(chat_id=target_uid, text="<b>Hᴇʏ, Sᴏʀʀʏ Yᴏᴜʀ ʀᴇᴏ̨ᴜᴇsᴛ ɪs ᴜɴᴀᴠᴀɪʟᴀʙʟᴇ. Sᴏ ᴏᴜʀ ᴍᴏᴅᴇʀᴀᴛᴏʀs ᴄᴀɴ'ᴛ ᴜᴘʟᴏᴀᴅ ɪᴛ.</b>", reply_markup=InlineKeyboardMarkup(btn2))
                except (UserIsBlocked, PeerIdInvalid) as e:
                    logger.warning("Could not DM user %s for unavailable request: %s", target_uid, type(e).__name__)
                except Exception as e:
                    logger.error("Error notifying user %s: %s", target_uid, type(e).__name__)
            except Exception as e:
                logger.error("Error in unavailable handler: %s", type(e).__name__)
                await answer_callback_safe(query, "Error processing request!", show_alert=True)
        else:
            await answer_callback_safe(query, UNAUTHORIZED_ALERT, show_alert=True)
        return

    elif query.data.startswith("uploaded"):
        try:
            _, from_user = query.data.split("#", 1)
            target_uid = int(from_user)
        except (ValueError, TypeError):
            return await answer_callback_safe(query, "Invalid request data.", show_alert=True)
        btn = [[InlineKeyboardButton("✅ Uᴘʟᴏᴀᴅᴇᴅ ✅", callback_data=f"upalert#{target_uid}")]]
        btn2 = [[
                 InlineKeyboardButton('ᴜᴘᴅᴀᴛᴇs ᴄʜᴀɴɴᴇʟ', url=CHNL_LNK),
                 InlineKeyboardButton('sᴜᴘᴘᴏʀᴛ ɢʀᴏᴜᴘ', url=f"https://t.me/{SUPPORT_CHAT.lstrip('@')}")
               ],[
                 InlineKeyboardButton("ʀᴇᴏ̨ᴜᴇsᴛ ɢʀᴏᴜᴘ ʟɪɴᴋ", url=GRP_LNK)
               ]]
        if is_authorized_admin(query.from_user):
            try:
                content = html.escape(query.message.text or "Request")
                try:
                    await query.message.edit_text(f"<b><strike>{content}</strike></b>", reply_markup=InlineKeyboardMarkup(btn))
                except Exception:
                    pass
                await answer_callback_safe(query, "Sᴇᴛ ᴛᴏ Uᴘʟᴏᴀᴅᴇᴅ !")
                try:
                    await client.send_message(chat_id=target_uid, text="<b>Hᴇʏ, Yᴏᴜʀ ʀᴇᴏ̨ᴜᴇsᴛ ʜᴀs ʙᴇᴇɴ ᴜᴘʟᴏᴀᴅᴇᴅ ʙʏ ᴏᴜʀ ᴍᴏᴅᴇʀᴀᴛᴏʀs. Kɪɴᴅʟʏ sᴇᴀʀᴄʜ ɪɴ ᴏᴜʀ Gʀᴏᴜᴘ.</b>", reply_markup=InlineKeyboardMarkup(btn2))
                except (UserIsBlocked, PeerIdInvalid) as e:
                    logger.warning("Could not DM user %s for uploaded request: %s", target_uid, type(e).__name__)
                except Exception as e:
                    logger.error("Error notifying user %s: %s", target_uid, type(e).__name__)
            except Exception as e:
                logger.error("Error in uploaded handler: %s", type(e).__name__)
                await answer_callback_safe(query, "Error processing request!", show_alert=True)
        else:
            await answer_callback_safe(query, UNAUTHORIZED_ALERT, show_alert=True)
        return

    elif query.data.startswith("already_available"):
        try:
            _, from_user = query.data.split("#", 1)
            target_uid = int(from_user)
        except (ValueError, TypeError):
            return await answer_callback_safe(query, "Invalid request data.", show_alert=True)
        btn = [[InlineKeyboardButton("🟢 Aʟʀᴇᴀᴅʏ Aᴠᴀɪʟᴀʙʟᴇ 🟢", callback_data=f"alalert#{target_uid}")]]
        btn2 = [[
             InlineKeyboardButton('ᴜᴘᴅᴀᴛᴇs ᴄʜᴀɴɴᴇʟ', url=CHNL_LNK),
             InlineKeyboardButton('sᴜᴘᴘᴏʀᴛ ɢʀᴏᴜᴘ', url=f"https://t.me/{SUPPORT_CHAT.lstrip('@')}")
        ],[
             InlineKeyboardButton("ʀᴇᴏ̨ᴜᴇsᴛ ɢʀᴏᴜᴘ ʟɪɴᴋ", url=GRP_LNK)
        ]]
        if is_authorized_admin(query.from_user):
            try:
                content = html.escape(query.message.text or "Request")
                try:
                    await query.message.edit_text(f"<b><strike>{content}</strike></b>", reply_markup=InlineKeyboardMarkup(btn))
                except Exception:
                    pass
                await answer_callback_safe(query, "Sᴇᴛ ᴛᴏ Aʟʀᴇᴀᴅʏ Aᴠᴀɪʟᴀʙʟᴇ !")
                try:
                    await client.send_message(chat_id=target_uid, text="<b>Hᴇʏ, Yᴏᴜʀ ʀᴇᴏ̨ᴜᴇsᴛ ɪs ᴀʟʀᴇᴀᴅʏ ᴀᴠᴀɪʟᴀʙʟᴇ ᴏɴ ᴏᴜʀ ʙᴏᴛ's ᴅᴀᴛᴀʙᴀsᴇ. Kɪɴᴅʟʏ sᴇᴀʀᴄʜ ɪɴ ᴏᴜʀ Gʀᴏᴜᴘ.</b>", reply_markup=InlineKeyboardMarkup(btn2))
                except (UserIsBlocked, PeerIdInvalid) as e:
                    logger.warning("Could not DM user %s for already_available request: %s", target_uid, type(e).__name__)
                except Exception as e:
                    logger.error("Error notifying user %s: %s", target_uid, type(e).__name__)
            except Exception as e:
                logger.error("Error in already_available handler: %s", type(e).__name__)
                await answer_callback_safe(query, "Error processing request!", show_alert=True)
        else:
            await answer_callback_safe(query, UNAUTHORIZED_ALERT, show_alert=True)
        return

    elif query.data.startswith("alalert"):
        ident, from_user = query.data.split("#")
        if int(query.from_user.id) == int(from_user):
            user = await client.get_users(int(from_user))
            await query.answer(f"Hᴇʏ {user.first_name}, Yᴏᴜʀ Rᴇᴏ̨ᴜᴇsᴛ ɪs Aʟʀᴇᴀᴅʏ Aᴠᴀɪʟᴀʙʟᴇ !", show_alert=True)
        else:
            await query.answer("Yᴏᴜ ᴅᴏɴ'ᴛ ʜᴀᴠᴇ sᴜғғɪᴄɪᴀɴᴛ ʀɪɢʜᴛs ᴛᴏ ᴅᴏ ᴛʜɪs !", show_alert=True)

    elif query.data.startswith("upalert"):
        ident, from_user = query.data.split("#")
        if int(query.from_user.id) == int(from_user):
            user = await client.get_users(int(from_user))
            await query.answer(f"Hᴇʏ {user.first_name}, Yᴏᴜʀ Rᴇᴏ̨ᴜᴇsᴛ ɪs Uᴘʟᴏᴀᴅᴇᴅ !", show_alert=True)
        else:
            await query.answer("Yᴏᴜ ᴅᴏɴ'ᴛ ʜᴀᴠᴇ sᴜғғɪᴄɪᴀɴᴛ ʀɪɢʜᴛs ᴛᴏ ᴅᴏ ᴛʜɪs !", show_alert=True)
        
    elif query.data.startswith("unalert"):
        ident, from_user = query.data.split("#")
        if int(query.from_user.id) == int(from_user):
            user = await client.get_users(int(from_user))
            await query.answer(f"Hᴇʏ {user.first_name}, Yᴏᴜʀ Rᴇᴏ̨ᴜᴇsᴛ ɪs Uɴᴀᴠᴀɪʟᴀʙʟᴇ !", show_alert=True)
        else:
            await query.answer("Yᴏᴜ ᴅᴏɴ'ᴛ ʜᴀᴠᴇ sᴜғғɪᴄɪᴀɴᴛ ʀɪɢʜᴛs ᴛᴏ ᴅᴏ ᴛʜɪs !", show_alert=True)
    elif query.data.startswith("request_file"):
        try:
            _, payload = query.data.split("#", 1)
        except ValueError:
            return await answer_callback_safe(query, "Invalid request data.", show_alert=True)

        if REQST_CHANNEL is None:
            return await answer_callback_safe(query, "Request system is currently disabled.", show_alert=True)

        content = resolve_request_file_query(payload)
        if not content or len(content.strip()) < 3:
            return await answer_callback_safe(
                query,
                "This request button has expired or is too short. Please use /request <title>.",
                show_alert=True,
            )

        msg = getattr(query, "message", None)
        chat = getattr(msg, "chat", None)
        chat_id = getattr(chat, "id", None)
        chat_type = getattr(chat, "type", None)
        is_private = chat_type == enums.ChatType.PRIVATE or str(chat_type).lower().endswith("private")
        msg_link = None if is_private else getattr(msg, "link", None)
        try:
            req_doc = await request_manager.submit_request(
                client,
                user=query.from_user,
                requested_title=content,
                source="button",
                source_chat_id=chat_id,
                source_message_link=msg_link,
            )
        except Exception as exc:
            logger.error("Failed request_file submission: %s", type(exc).__name__)
            return await answer_callback_safe(query, "Unable to submit request right now.", show_alert=True)

        if not req_doc:
            return await answer_callback_safe(query, "Unable to submit request.", show_alert=True)

        await answer_callback_safe(query, "Your request has been added! Please wait for some time.", show_alert=True)
        if msg is not None:
            try:
                await msg.edit_text(
                    f"<b>ʏᴏᴜʀ ʀᴇǫᴜᴇsᴛ ʜᴀs ʙᴇᴇɴ ᴀᴅᴅᴇᴅ! ᴘʟᴇᴀsᴇ ᴡᴀɪᴛ ғᴏʀ sᴏᴍᴇ ᴛɪᴍᴇ.\n\n"
                    f"🔖 Request ID: <code>{req_doc['request_id']}</code>\n\n"
                    f"ᴏᴜʀ ᴀᴅᴍɪɴs ᴡɪʟʟ ᴜᴘʟᴏᴀᴅ ʏᴏᴜʀ ʀᴇᴏ̨ᴜᴇsᴛᴇᴅ ᴄᴏɴᴛᴇɴᴛ sᴏᴏɴ!</b>"
                )
            except Exception:
                pass
        return

    elif query.data.startswith("generate_stream_link"):
        _, file_id = query.data.split(":")
        try:
            log_msg = await client.send_cached_media(chat_id=LOG_CHANNEL, file_id=file_id)
            fileName = {quote_plus(get_name(log_msg))}
            stream = f"{URL}watch/{str(log_msg.id)}/{quote_plus(get_name(log_msg))}?hash={get_hash(log_msg)}"
            download = f"{URL}{str(log_msg.id)}/{quote_plus(get_name(log_msg))}?hash={get_hash(log_msg)}"
            button = [[
                InlineKeyboardButton("• ᴅᴏᴡɴʟᴏᴀᴅ •", url=download),
                InlineKeyboardButton('• ᴡᴀᴛᴄʜ •', url=stream)
            ],[
                InlineKeyboardButton("• ᴡᴀᴛᴄʜ ɪɴ ᴡᴇʙ ᴀᴘᴘ •", web_app=WebAppInfo(url=stream))
            ]]
            await query.message.edit_reply_markup(InlineKeyboardMarkup(button))
        except Exception as e:
            print(e)
            await query.answer(f"something went wrong\n\n{e}", show_alert=True)
            return
    
    elif query.data == "reqinfo":
        await query.answer(text=script.REQINFO, show_alert=True)

    elif query.data == "select":
        await query.answer(text=script.SELECT, show_alert=True)

    elif query.data == "sinfo":
        await query.answer(text=script.SINFO, show_alert=True)

    elif query.data == "start":
        buttons = [[
            InlineKeyboardButton('⤬ ᴀᴅᴅ ᴍᴇ ᴛᴏ ʏᴏᴜʀ ɢʀᴏᴜᴘ ⤬', url=f'http://t.me/{temp.U_NAME}?startgroup=true')
        ],[
            InlineKeyboardButton('ᴜᴘᴅᴀᴛᴇs', url=CHNL_LNK),
            InlineKeyboardButton('sᴜᴘᴘʀᴛ ɢʀᴏᴜᴘ', url=f'https://t.me/{SUPPORT_CHAT.lstrip("@")}')
        ],[
            InlineKeyboardButton('ʜᴇʟᴘ', callback_data='help'),
            InlineKeyboardButton('ᴀʙᴏᴜᴛ', callback_data='about')
        ],[
            InlineKeyboardButton('ᴍᴏᴠɪᴇ ɢʀᴏᴜᴘ', url=GRP_LNK)
        ]]
        if CLONE_MODE == True:
            buttons.append([InlineKeyboardButton('ᴄʀᴇᴀᴛᴇ ᴏᴡɴ ᴄʟᴏɴᴇ ʙᴏᴛ', callback_data='clone')])
        start_rich = build_start_rich_message(
            query.from_user,
            getattr(query.message.chat, "title", None) if getattr(query, "message", None) else None,
            temp.U_NAME,
            chnl_lnk=CHNL_LNK,
            grp_lnk=GRP_LNK,
            support_chat=SUPPORT_CHAT,
            clone_mode=bool(CLONE_MODE == True),
        )
        await _render_cb_menu(
            client,
            query,
            title="🎬 VLCBox",
            legacy_text=script.START_TXT.format(query.from_user.mention, temp.U_NAME, temp.B_NAME),
            button_rows=buttons,
            rich_msg=start_rich,
            answer_text=MSG_ALRT,
        )
        return

    elif query.data == "help":
        buttons = [[
             InlineKeyboardButton('⚙️ ᴀᴅᴍɪɴ ᴏɴʟʏ 🔧', callback_data='admin'),
         ], [
             InlineKeyboardButton('ʀᴇɴᴀᴍᴇ', callback_data='r_txt'),
             InlineKeyboardButton('sᴛʀᴇᴀᴍ/ᴅᴏᴡɴʟᴏᴀᴅ', callback_data='s_txt')
         ], [
             InlineKeyboardButton('ꜰɪʟᴇ ꜱᴛᴏʀᴇ', callback_data='store_file'),
             InlineKeyboardButton('ᴛᴇʟᴇɢʀᴀᴘʜ', callback_data='tele')
         ], [
             InlineKeyboardButton('ᴄᴏɴɴᴇᴄᴛɪᴏɴꜱ', callback_data='coct'),
             InlineKeyboardButton('ꜰɪʟᴛᴇʀꜱ', callback_data='filters')
         ], [
             InlineKeyboardButton('ʏᴛ-ᴅʟ', callback_data='ytdl'),
             InlineKeyboardButton('ꜱʜᴀʀᴇ ᴛᴇxᴛ', callback_data='share')
         ], [
             InlineKeyboardButton('ꜱᴏɴɢ', callback_data='song'),
             InlineKeyboardButton('ɪɢ / x / ᴅʟ', callback_data='social_dl')
         ], [
             InlineKeyboardButton('ꜱᴛɪᴄᴋᴇʀ-ɪᴅ', callback_data='sticker'),
             InlineKeyboardButton('ᴊ-ꜱᴏɴ', callback_data='json')
         ], [
             InlineKeyboardButton('🏠 𝙷𝙾𝙼𝙴 🏠', callback_data='start')
        ]]
        await _render_cb_menu(
            client,
            query,
            title="🛠️ VLCBOX Help Menu",
            legacy_text=script.HELP_TXT.format(query.from_user.mention),
            button_rows=buttons,
            rich_msg=build_help_rich_message(query.from_user, buttons),
            answer_text=MSG_ALRT,
        )
        return

    elif query.data == "about":
        buttons = [[
            InlineKeyboardButton('Sᴜᴘᴘᴏʀᴛ Gʀᴏᴜᴘ', url=GRP_LNK),
            InlineKeyboardButton('Sᴏᴜʀᴄᴇ Cᴏᴅᴇ', url="https://t.me/rickakhtar")
        ],[
            InlineKeyboardButton('Hᴏᴍᴇ', callback_data='start'),
            InlineKeyboardButton('Cʟᴏsᴇ', callback_data='close_data')
        ]]
        about_rich = build_about_rich_message(temp.U_NAME, temp.B_NAME, OWNER_LNK, buttons)
        await _render_cb_menu(
            client,
            query,
            title="⍟───[ ᴍʏ ᴅᴇᴛᴀɪʟꜱ ]───⍟",
            legacy_text=script.ABOUT_TXT.format(temp.U_NAME, temp.B_NAME, OWNER_LNK),
            button_rows=buttons,
            rich_msg=about_rich,
            answer_text=MSG_ALRT,
        )
        return

    elif query.data in _SIMPLE_MENU_SPECS:
        title, text_fn, buttons_fn = _SIMPLE_MENU_SPECS[query.data]
        await _render_cb_menu(
            client,
            query,
            title=title,
            legacy_text=text_fn(query),
            button_rows=buttons_fn(),
            answer_text=MSG_ALRT,
        )
        return

    elif query.data in ("stats", "rfrsh"):
        ans = "Fetching MongoDb DataBase" if query.data == "rfrsh" else MSG_ALRT
        buttons = [[
            InlineKeyboardButton('⟸ Bᴀᴄᴋ', callback_data='help'),
            InlineKeyboardButton('⟲ Rᴇғʀᴇsʜ', callback_data='rfrsh')
        ]]
        total_users = await db.total_users_count()
        totl_chats = await db.total_chat_count()
        filesp = col.count_documents({})
        totalsec = sec_col.count_documents({})
        stats = vjdb.command('dbStats')
        used_dbSize = (stats['dataSize']/(1024*1024))+(stats['indexSize']/(1024*1024))
        free_dbSize = 512-used_dbSize
        stats2 = sec_db.command('dbStats')
        used_dbSize2 = (stats2['dataSize']/(1024*1024))+(stats2['indexSize']/(1024*1024))
        free_dbSize2 = 512-used_dbSize2
        stats3 = mydb.command('dbStats')
        used_dbSize3 = (stats3['dataSize']/(1024*1024))+(stats3['indexSize']/(1024*1024))
        free_dbSize3 = 512-used_dbSize3
        status_text = script.STATUS_TXT.format(
            (int(filesp)+int(totalsec)), total_users, totl_chats,
            filesp, round(used_dbSize, 2), round(free_dbSize, 2),
            totalsec, round(used_dbSize2, 2), round(free_dbSize2, 2),
            round(used_dbSize3, 2), round(free_dbSize3, 2),
        )
        await _render_cb_menu(
            client,
            query,
            title="📊 Bot & Database Status",
            legacy_text=status_text,
            button_rows=buttons,
            answer_text=ans,
        )
        return

    elif query.data == "shortlink_info":
        btn = [[
            InlineKeyboardButton("👇Select Your Language 👇", callback_data="laninfo")
        ],[
            InlineKeyboardButton("Tamil", callback_data="tamil_info"),
            InlineKeyboardButton("English", callback_data="english_info"),
            InlineKeyboardButton("Hindi", callback_data="hindi_info")
        ],[
            InlineKeyboardButton("Malayalam", callback_data="malayalam_info"),
            InlineKeyboardButton("Urdu", callback_data="urdu_info"),
            InlineKeyboardButton("Bangla", callback_data="bangladesh_info")
        ],[
            InlineKeyboardButton("Telugu", callback_data="telugu_info"),
            InlineKeyboardButton("Kannada", callback_data="kannada_info"),
            InlineKeyboardButton("Gujarati", callback_data="gujarati_info")
        ],[
            InlineKeyboardButton("⟸ Bᴀᴄᴋ", callback_data="start")
        ]]
        await _render_cb_menu(
            client,
            query,
            title="🌐 How To Open Shortlinks",
            legacy_text=script.SHORTLINK_INFO,
            button_rows=btn,
            answer_text=MSG_ALRT,
        )
        return

    elif query.data == "ytdl":
        buttons = [[InlineKeyboardButton('⇍ ʙᴀᴄᴋ ⇏', callback_data='help')]]
        await _render_cb_menu(
            client,
            query,
            title="📥 YouTube Downloader",
            legacy_text=script.YTDL_TXT,
            button_rows=buttons,
            answer_text=MSG_ALRT,
        )
        return

    elif query.data == "json":
        buttons = [[InlineKeyboardButton('⇍ ʙᴀᴄᴋ ⇏', callback_data='help')]]
        await _render_cb_menu(
            client,
            query,
            title="🧾 JSON Inspector",
            legacy_text=script.JSON_TXT,
            button_rows=buttons,
            answer_text=MSG_ALRT,
        )
        return
    elif query.data.startswith("setgs"):
        ident, set_type, status, grp_id = query.data.split("#")
        grpid = await active_connection(str(query.from_user.id))

        if str(grp_id) != str(grpid):
            await query.message.edit("Yᴏᴜʀ Aᴄᴛɪᴠᴇ Cᴏɴɴᴇᴄᴛɪᴏɴ Hᴀs Bᴇᴇɴ Cʜᴀɴɢᴇᴅ. Gᴏ Tᴏ /connections ᴀɴᴅ ᴄʜᴀɴɢᴇ ʏᴏᴜʀ ᴀᴄᴛɪᴠᴇ ᴄᴏɴɴᴇᴄᴛɪᴏɴ.")
            return await query.answer(MSG_ALRT)

        if status == "True":
            await save_group_settings(grpid, set_type, False)
        else:
            settings = await get_settings(grpid)
            if set_type == "is_shortlink" and not settings['shortlink']:
                return await query.answer(text = "First Add Your Shortlink Url And Api By /shortlink Command, Then Turn Me On.", show_alert = True)
            await save_group_settings(grpid, set_type, True)

        settings = await get_settings(grpid)

        if settings is not None:
            buttons = [
                [
                    InlineKeyboardButton('Rᴇsᴜʟᴛ Pᴀɢᴇ',
                                         callback_data=f'setgs#button#{settings["button"]}#{str(grp_id)}'),
                    InlineKeyboardButton('Bᴜᴛᴛᴏɴ' if settings["button"] else 'Tᴇxᴛ',
                                         callback_data=f'setgs#button#{settings["button"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('Pʀᴏᴛᴇᴄᴛ Cᴏɴᴛᴇɴᴛ',
                                         callback_data=f'setgs#file_secure#{settings["file_secure"]}#{str(grp_id)}'),
                    InlineKeyboardButton('✔ Oɴ' if settings["file_secure"] else '✘ Oғғ',
                                         callback_data=f'setgs#file_secure#{settings["file_secure"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('TMDB', callback_data=f'setgs#tmdb#{settings["tmdb"]}#{str(grp_id)}'),
                    InlineKeyboardButton('✔ Oɴ' if settings["tmdb"] else '✘ Oғғ',
                                         callback_data=f'setgs#tmdb#{settings["tmdb"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('Sᴘᴇʟʟ Cʜᴇᴄᴋ',
                                         callback_data=f'setgs#spell_check#{settings["spell_check"]}#{str(grp_id)}'),
                    InlineKeyboardButton('✔ Oɴ' if settings["spell_check"] else '✘ Oғғ',
                                         callback_data=f'setgs#spell_check#{settings["spell_check"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('Wᴇʟᴄᴏᴍᴇ Msɢ', callback_data=f'setgs#welcome#{settings["welcome"]}#{str(grp_id)}'),
                    InlineKeyboardButton('✔ Oɴ' if settings["welcome"] else '✘ Oғғ',
                                         callback_data=f'setgs#welcome#{settings["welcome"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('Aᴜᴛᴏ-Dᴇʟᴇᴛᴇ',
                                         callback_data=f'setgs#auto_delete#{settings["auto_delete"]}#{str(grp_id)}'),
                    InlineKeyboardButton('5 Mɪɴs' if settings["auto_delete"] else '✘ Oғғ',
                                         callback_data=f'setgs#auto_delete#{settings["auto_delete"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('Aᴜᴛᴏ-Fɪʟᴛᴇʀ',
                                         callback_data=f'setgs#auto_ffilter#{settings["auto_ffilter"]}#{str(grp_id)}'),
                    InlineKeyboardButton('✔ Oɴ' if settings["auto_ffilter"] else '✘ Oғғ',
                                         callback_data=f'setgs#auto_ffilter#{settings["auto_ffilter"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('Mᴀx Bᴜᴛᴛᴏɴs',
                                         callback_data=f'setgs#max_btn#{settings["max_btn"]}#{str(grp_id)}'),
                    InlineKeyboardButton('10' if settings["max_btn"] else f'{MAX_B_TN}',
                                         callback_data=f'setgs#max_btn#{settings["max_btn"]}#{str(grp_id)}')
                ],
                [
                    InlineKeyboardButton('SʜᴏʀᴛLɪɴᴋ',
                                         callback_data=f'setgs#is_shortlink#{settings["is_shortlink"]}#{str(grp_id)}'),
                    InlineKeyboardButton('✔ Oɴ' if settings["is_shortlink"] else '✘ Oғғ',
                                         callback_data=f'setgs#is_shortlink#{settings["is_shortlink"]}#{str(grp_id)}')
                ]
            ]
            reply_markup = InlineKeyboardMarkup(buttons)
            await query.message.edit_reply_markup(reply_markup)
    await answer_callback_safe(query, MSG_ALRT)

async def auto_filter(
    client,
    name,
    msg,
    reply_msg,
    ai_search,
    spoll=False,
    *,
    streaming_op_id: Optional[str] = None,
    streaming_op_type: Optional[str] = None,
    streaming_manager: Optional[StreamingReplyManager] = None,
):
    curr_time = datetime.now(pytz.timezone('Asia/Kolkata')).time()
    manager = streaming_manager or (get_streaming_manager() if streaming_op_id else None)
    if not spoll:
        message = msg
        if message.text.startswith("/"): return False  # ignore commands
        if re.findall("((^\/|^,|^!|^\.|^[\U0001F600-\U000E007F]).*)", message.text):
            return False
        if len(message.text) < 100:
            search = name
            search = search.lower()
            find = search.split(" ")
            search = ""
            removes = ["in","upload", "series", "full", "horror", "thriller", "mystery", "print", "file"]
            for x in find:
                if x in removes:
                    continue
                else:
                    search = search + x + " "
            search = re.sub(r"\b(pl(i|e)*?(s|z+|ease|se|ese|(e+)s(e)?)|((send|snd|giv(e)?|gib)(\sme)?)|movie(s)?|new|latest|bro|bruh|broh|helo|that|find|dubbed|link|venum|iruka|pannunga|pannungga|anuppunga|anupunga|anuppungga|anupungga|film|undo|kitti|kitty|tharu|kittumo|kittum|movie|any(one)|with\ssubtitle(s)?)", "", search, flags=re.IGNORECASE)
            search = re.sub(r"\s+", " ", search).strip()
            search = search.replace("-", " ")
            search = search.replace(":", "")
            search = search.replace(".", "")
            files, offset, total_results = await get_search_results(message.chat.id ,search, offset=0, filter=True)
            settings = await get_settings(message.chat.id)
            if not files:
                if settings["spell_check"]:
                    return await advantage_spell_chok(
                        client,
                        name,
                        msg,
                        reply_msg,
                        ai_search,
                        streaming_op_id=streaming_op_id,
                        streaming_manager=manager,
                    )
                else:
                    async def _send_not_found():
                        return await _deliver_or_edit_reply(
                            client,
                            message,
                            reply_msg,
                            f"**⚠️ No File Found For Your Query - {name}**\n**Make Sure Spelling Is Correct.**",
                        )

                    if streaming_op_id and manager:
                        await manager.finish(message.chat.id, streaming_op_id, send_final_fn=_send_not_found)
                    else:
                        await _send_not_found()
                    return False
        else:
            return False
    else:
        message = msg.message.reply_to_message  # msg will be callback query
        search, files, offset, total_results = spoll
        settings = await get_settings(message.chat.id)
        await msg.message.delete()

    effective_op_type = streaming_op_type or _classify_search_operation(search, files)
    if streaming_op_id and manager:
        check_msg = (
            "Checking matching series & episodes..."
            if effective_op_type == "series_search"
            else "Checking matching titles..."
        )
        await _safe_stream_update(manager, message.chat.id, streaming_op_id, check_msg)
    pre = 'filep' if settings['file_secure'] else 'file'
    key = f"{message.chat.id}-{message.id}"
    req = message.from_user.id if message.from_user else 0
    FRESH[key] = search
    temp.GETALL[key] = files
    temp.SHORT[req] = message.chat.id
    _record_search_owner(key, message.chat.id, None, req, context={"search": search, "req": req, "chat_title": getattr(message.chat, "title", None)})
    if settings["button"]:
        btn = [
            [
                InlineKeyboardButton(
                    text=f"[{get_size(file['file_size'])}] {' '.join(filter(lambda x: not x.startswith('[') and not x.startswith('@') and not x.startswith('www.'), file['file_name'].split()))}", callback_data=f'{pre}#{file["file_id"]}'
                ),
            ]
            for file in files
        ]
        btn.insert(0, 
            [
                InlineKeyboardButton(f'ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])
    else:
        btn = []
        btn.insert(0, 
            [
                InlineKeyboardButton(f'ǫᴜᴀʟɪᴛʏ', callback_data=f"qualities#{key}"),
                InlineKeyboardButton("ᴇᴘɪsᴏᴅᴇs", callback_data=f"episodes#{key}"),
                InlineKeyboardButton("sᴇᴀsᴏɴs",  callback_data=f"seasons#{key}")
            ]
        )
        btn.insert(0, [
            InlineKeyboardButton("𝐒𝐞𝐧𝐝 𝐀𝐥𝐥", callback_data=f"sendfiles#{key}"),
            InlineKeyboardButton("ʟᴀɴɢᴜᴀɢᴇs", callback_data=f"languages#{key}"),
            InlineKeyboardButton("ʏᴇᴀʀs", callback_data=f"years#{key}")
        ])
    if offset != "":
        try:
            if settings['max_btn']:
                btn.append(
                    [InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/10)}",callback_data="pages"), InlineKeyboardButton(text="𝐍𝐄𝐗𝐓 ➪",callback_data=f"next_{req}_{key}_{offset}")]
                )
            else:
                btn.append(
                    [InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/int(MAX_B_TN))}",callback_data="pages"), InlineKeyboardButton(text="𝐍𝐄𝐗𝐓 ➪",callback_data=f"next_{req}_{key}_{offset}")]
                )
        except KeyError:
            await save_group_settings(message.chat.id, 'max_btn', True)
            btn.append(
                [InlineKeyboardButton("𝐏𝐀𝐆𝐄", callback_data="pages"), InlineKeyboardButton(text=f"1/{math.ceil(int(total_results)/10)}",callback_data="pages"), InlineKeyboardButton(text="𝐍𝐄𝐗𝐓 ➪",callback_data=f"next_{req}_{key}_{offset}")]
            )
    else:
        btn.append(
            [InlineKeyboardButton(text="𝐍𝐎 𝐌𝐎𝐑𝐄 𝐏𝐀𝐆𝐄𝐒 𝐀𝐕𝐀𝐈𝐋𝐀𝐁𝐋𝐄",callback_data="pages")]
        )
    if streaming_op_id and manager and settings.get("tmdb", TMDB):
        await _safe_stream_update(manager, message.chat.id, streaming_op_id, "Fetching title details & metadata...")
    imdb = await get_poster(search, file=(files[0])['file_name']) if settings.get("tmdb", TMDB) else None
    cur_time = datetime.now(pytz.timezone('Asia/Kolkata')).time()
    time_difference = timedelta(hours=cur_time.hour, minutes=cur_time.minute, seconds=(cur_time.second+(cur_time.microsecond/1000000))) - timedelta(hours=curr_time.hour, minutes=curr_time.minute, seconds=(curr_time.second+(curr_time.microsecond/1000000)))
    remaining_seconds = "{:.2f}".format(time_difference.total_seconds())
    TEMPLATE = script.TMDB_TEMPLATE_TXT
    chat_id_str = str(message.chat.id).replace("-", "00")
    if imdb:
        cap = TEMPLATE.format(
            title=imdb['title'],
            rating=imdb['rating'],
            year=imdb['year'],
            genres=imdb['genres'],
            plot=imdb['plot'],
            url=imdb['url'],
            **locals()
        )
        temp.IMDB_CAP[message.from_user.id] = cap
        if not settings["button"]:
            cap+="<b>\n\n<u>🍿 Your Movie Files 👇</u></b>\n"
            for file in files:
                cap += f"<b>\n📁 <a href='https://telegram.me/{temp.U_NAME}?start=files_{chat_id_str}_{file['file_id']}'>[{get_size(file['file_size'])}] {' '.join(filter(lambda x: not x.startswith('[') and not x.startswith('@') and not x.startswith('www.'), file['file_name'].split()))}\n</a></b>"
    else:
        if settings["button"]:
            cap = f"<b>Tʜᴇ Rᴇꜱᴜʟᴛꜱ Fᴏʀ ☞ {search}\n\nRᴇǫᴜᴇsᴛᴇᴅ Bʏ ☞ {message.from_user.mention}\n\nʀᴇsᴜʟᴛ sʜᴏᴡ ɪɴ ☞ {remaining_seconds} sᴇᴄᴏɴᴅs\n\nᴘᴏᴡᴇʀᴇᴅ ʙʏ ☞ : {message.chat.title} \n\n⚠️ ᴀꜰᴛᴇʀ 5 ᴍɪɴᴜᴛᴇꜱ ᴛʜɪꜱ ᴍᴇꜱꜱᴀɢᴇ ᴡɪʟʟ ʙᴇ ᴀᴜᴛᴏᴍᴀᴛɪᴄᴀʟʟʏ ᴅᴇʟᴇᴛᴇᴅ 🗑️\n\n</b>"
        else:
            cap = f"<b>Tʜᴇ Rᴇꜱᴜʟᴛꜱ Fᴏʀ ☞ {search}\n\nRᴇǫᴜᴇsᴛᴇᴅ Bʏ ☞ {message.from_user.mention}\n\nʀᴇsᴜʟᴛ sʜᴏᴡ ɪɴ ☞ {remaining_seconds} sᴇᴄᴏɴᴅs\n\nᴘᴏᴡᴇʀᴇᴅ ʙʏ ☞ : {message.chat.title} \n\n⚠️ ᴀꜰᴛᴇʀ 5 ᴍɪɴᴜᴛᴇꜱ ᴛʜɪꜱ ᴍᴇꜱꜱᴀɢᴇ ᴡɪʟʟ ʙᴇ ᴀᴜᴛᴏᴍᴀᴛɪᴄᴀʟʟʏ ᴅᴇʟᴇᴛᴇᴅ 🗑️\n\n</b>"
            cap+="<b><u>🍿 Your Movie Files 👇</u></b>\n\n"
            for file in files:
                cap += f"<b>📁 <a href='https://telegram.me/{temp.U_NAME}?start=files_{chat_id_str}_{file['file_id']}'>[{get_size(file['file_size'])}] {' '.join(filter(lambda x: not x.startswith('[') and not x.startswith('@') and not x.startswith('www.'), file['file_name'].split()))}\n\n</a></b>"

    search_ctx = {
        "search": search,
        "req": req,
        "imdb": imdb,
        "total": int(total_results),
        "chat_title": getattr(message.chat, "title", None),
    }
    _record_search_owner(key, message.chat.id, None, req, context=search_ctx)

    async def _run_auto_delete(target_chat_id: int, target_msg_id: int) -> None:
        try:
            should_delete = settings['auto_delete']
        except KeyError:
            await save_group_settings(target_chat_id, 'auto_delete', True)
            should_delete = True
        if should_delete:
            await asyncio.sleep(300)
            await delete_message_safe(client, target_chat_id, target_msg_id)
            await delete_message_safe(client, target_chat_id, message.id)

    if streaming_op_id and manager:
        prep_msg = (
            "Preparing season & episode results..."
            if effective_op_type == "series_search"
            else "Preparing available results..."
        )
        await _safe_stream_update(manager, message.chat.id, streaming_op_id, prep_msg)

    async def _deliver_final_search_result() -> Optional[int]:
        if is_rich_messages_enabled():
            try:
                has_poster = bool(imdb and imdb.get('poster'))
                rich_results = build_search_results_rich_message(
                    search=search,
                    from_user=message.from_user,
                    chat_title=getattr(message.chat, "title", None),
                    total_results=int(total_results),
                    files=files,
                    button_rows=btn,
                    button_mode=bool(settings["button"]),
                    bot_username=temp.U_NAME,
                    chat_id_str=chat_id_str,
                    size_fn=get_size,
                    imdb=imdb,
                    include_poster=has_poster,
                )
                sent_rich = await send_rich_message(
                    client,
                    message.chat.id,
                    rich_results,
                    reply_to_message_id=message.id,
                )
                if not sent_rich and has_poster:
                    rich_results_no_poster = build_search_results_rich_message(
                        search=search,
                        from_user=message.from_user,
                        chat_title=getattr(message.chat, "title", None),
                        total_results=int(total_results),
                        files=files,
                        button_rows=btn,
                        button_mode=bool(settings["button"]),
                        bot_username=temp.U_NAME,
                        chat_id_str=chat_id_str,
                        size_fn=get_size,
                        imdb=imdb,
                        include_poster=False,
                    )
                    sent_rich = await send_rich_message(
                        client,
                        message.chat.id,
                        rich_results_no_poster,
                        reply_to_message_id=message.id,
                    )
                if sent_rich:
                    _record_search_owner(key, message.chat.id, sent_rich["message_id"], req, context=search_ctx)
                    if reply_msg is not None:
                        await delete_message_safe(client, message.chat.id, reply_msg.id)
                    return sent_rich["message_id"]
            except Exception as exc:
                logger.warning("Rich search send fallback (%s)", type(exc).__name__)

        if imdb and imdb.get('poster'):
            try:
                hehe = await message.reply_photo(photo=imdb.get('poster'), caption=cap, reply_markup=InlineKeyboardMarkup(btn))
                _record_search_owner(key, message.chat.id, hehe.id, req, context=search_ctx)
                if reply_msg is not None:
                    await delete_message_safe(client, message.chat.id, reply_msg.id)
                return hehe.id
            except (MediaEmpty, PhotoInvalidDimensions, WebpageMediaEmpty):
                pic = imdb.get('poster')
                poster = pic.replace('.jpg', "._V1_UX360.jpg")
                hmm = await message.reply_photo(photo=poster, caption=cap, reply_markup=InlineKeyboardMarkup(btn))
                _record_search_owner(key, message.chat.id, hmm.id, req, context=search_ctx)
                if reply_msg is not None:
                    await delete_message_safe(client, message.chat.id, reply_msg.id)
                return hmm.id
            except Exception as e:
                logger.exception(e)
                fek = await _deliver_or_edit_reply(client, message, reply_msg, text=cap, reply_markup=InlineKeyboardMarkup(btn))
                _record_search_owner(key, message.chat.id, fek.id, req, context=search_ctx)
                return fek.id

        fuk = await _deliver_or_edit_reply(
            client,
            message,
            reply_msg,
            text=cap,
            reply_markup=InlineKeyboardMarkup(btn),
            disable_web_page_preview=True,
        )
        _record_search_owner(key, message.chat.id, fuk.id, req, context=search_ctx)
        return fuk.id

    if streaming_op_id and manager:
        try:
            sent_msg_id = await manager.finish(
                message.chat.id,
                streaming_op_id,
                send_final_fn=_deliver_final_search_result,
            )
        except Exception as exc:
            logger.error("Final search message delivery failed for chat_id=%s: %s", message.chat.id, type(exc).__name__)
            raise
    else:
        sent_msg_id = await _deliver_final_search_result()

    if sent_msg_id:
        await _run_auto_delete(message.chat.id, sent_msg_id)
    return True

async def advantage_spell_chok(
    client,
    name,
    msg,
    reply_msg,
    vj_search,
    *,
    streaming_op_id: Optional[str] = None,
    streaming_manager: Optional[StreamingReplyManager] = None,
):
    manager = streaming_manager or (get_streaming_manager() if streaming_op_id else None)
    mv_id = msg.id
    mv_rqst = name
    reqstr1 = msg.from_user.id if msg.from_user else 0
    reqstr = await client.get_users(reqstr1)
    settings = await get_settings(msg.chat.id)
    query = re.sub(
        r"\b(pl(i|e)*?(s|z+|ease|se|ese|(e+)s(e)?)|((send|snd|giv(e)?|gib)(\sme)?)|movie(s)?|new|latest|br((o|u)h?)*|^h(e|a)?(l)*(o)*|mal(ayalam)?|t(h)?amil|file|that|find|und(o)*|kit(t(i|y)?)?o(w)?|thar(u)?(o)*w?|kittum(o)*|aya(k)*(um(o)*)?|full\smovie|any(one)|with\ssubtitle(s)?)",
        "", msg.text, flags=re.IGNORECASE)  # plis contribute some common words
    query = query.strip() + " movie"
    if streaming_op_id and manager:
        await _safe_stream_update(manager, msg.chat.id, streaming_op_id, "Checking catalogue & spelling metadata...")
    try:
        movies = await get_poster(mv_rqst, bulk=True)
    except Exception as e:
        logger.exception(e)
        reqst_gle = mv_rqst.replace(" ", "+")
        button = [[
            InlineKeyboardButton("Gᴏᴏɢʟᴇ", url=f"https://www.google.com/search?q={reqst_gle}"),
            InlineKeyboardButton("Rᴇǫᴜᴇsᴛ", callback_data=build_request_file_callback(mv_rqst))
        ]]
        if NO_RESULTS_MSG:
            await client.send_message(chat_id=LOG_CHANNEL, text=(script.NORSLTS.format(reqstr.id, reqstr.mention, mv_rqst)))

        async def _send_spell_err():
            return await _deliver_or_edit_reply(
                client, msg, reply_msg, text=script.I_CUDNT.format(mv_rqst), reply_markup=InlineKeyboardMarkup(button)
            )

        if streaming_op_id and manager:
            k = await manager.finish(msg.chat.id, streaming_op_id, send_final_fn=_send_spell_err)
        else:
            k = await _send_spell_err()
        await asyncio.sleep(30)
        await k.delete()
        return False
    movielist = []
    if not movies:
        reqst_gle = mv_rqst.replace(" ", "+")
        button = [[
            InlineKeyboardButton("Gᴏᴏɢʟᴇ", url=f"https://www.google.com/search?q={reqst_gle}"),
            InlineKeyboardButton("Rᴇǫᴜᴇsᴛ", callback_data=build_request_file_callback(mv_rqst))
        ]]
        if NO_RESULTS_MSG:
            await client.send_message(chat_id=LOG_CHANNEL, text=(script.NORSLTS.format(reqstr.id, reqstr.mention, mv_rqst)))

        async def _send_spell_empty():
            return await _deliver_or_edit_reply(
                client, msg, reply_msg, text=script.I_CUDNT.format(mv_rqst), reply_markup=InlineKeyboardMarkup(button)
            )

        if streaming_op_id and manager:
            k = await manager.finish(msg.chat.id, streaming_op_id, send_final_fn=_send_spell_empty)
        else:
            k = await _send_spell_empty()
        await asyncio.sleep(30)
        await k.delete()
        return False
    movielist += [movie.get('title') for movie in movies]
    movielist += [f"{movie.get('title')} {movie.get('year')}" for movie in movies]
    SPELL_CHECK[mv_id] = movielist
    if AI_SPELL_CHECK == True and vj_search == True:
        vj_search_new = False
        if streaming_op_id and manager:
            await _safe_stream_update(manager, msg.chat.id, streaming_op_id, "Checking alternate spelling matches...")
        else:
            vj_ai_msg = await reply_msg.edit_text("<b><i>I Am Trying To Find Your Movie With Your Wrong Spelling.</i></b>")
        movienamelist = []
        movienamelist += [movie.get('title') for movie in movies]
        for VLCBox in movienamelist:
            try:
                mv_rqst = mv_rqst.capitalize()
            except:
                pass
            if mv_rqst.startswith(VLCBox[0]):
                delivered = await auto_filter(
                    client,
                    VLCBox,
                    msg,
                    reply_msg,
                    vj_search_new,
                    streaming_op_id=streaming_op_id,
                    streaming_manager=manager,
                )
                if streaming_op_id and delivered:
                    return True
                break
        reqst_gle = mv_rqst.replace(" ", "+")
        button = [[
            InlineKeyboardButton("Gᴏᴏɢʟᴇ", url=f"https://www.google.com/search?q={reqst_gle}"),
            InlineKeyboardButton("Rᴇǫᴜᴇsᴛ", callback_data=build_request_file_callback(mv_rqst))
        ]]
        if NO_RESULTS_MSG:
            await client.send_message(chat_id=LOG_CHANNEL, text=(script.NORSLTS.format(reqstr.id, reqstr.mention, mv_rqst)))

        async def _send_ai_not_found():
            return await _deliver_or_edit_reply(
                client, msg, reply_msg, text=script.I_CUDNT.format(mv_rqst), reply_markup=InlineKeyboardMarkup(button)
            )

        if streaming_op_id and manager and manager.get_draft_id(msg.chat.id, streaming_op_id) is not None:
            k = await manager.finish(msg.chat.id, streaming_op_id, send_final_fn=_send_ai_not_found)
        else:
            k = await _send_ai_not_found()
        await asyncio.sleep(30)
        await k.delete()
        return False
    else:
        btn = [
            [
                InlineKeyboardButton(
                    text=movie_name.strip(),
                    callback_data=f"spol#{reqstr1}#{k}",
                )
            ]
            for k, movie_name in enumerate(movielist)
        ]
        btn.append([
            InlineKeyboardButton(text="Rᴇǫᴜᴇsᴛ", callback_data=build_request_file_callback(mv_rqst)),
            InlineKeyboardButton(text="Close", callback_data=f'spol#{reqstr1}#close_spellcheck')
        ])

        async def _send_spell_options():
            return await _deliver_or_edit_reply(
                client,
                msg,
                reply_msg,
                text=script.CUDNT_FND.format(mv_rqst),
                reply_markup=InlineKeyboardMarkup(btn),
            )

        if streaming_op_id and manager:
            spell_check_del = await manager.finish(msg.chat.id, streaming_op_id, send_final_fn=_send_spell_options)
        else:
            spell_check_del = await _send_spell_options()
        try:
            if settings['auto_delete']:
                await asyncio.sleep(600)
                await spell_check_del.delete()
        except KeyError:
            grpid = await active_connection(str(msg.from_user.id))
            await save_group_settings(grpid, 'auto_delete', True)
            settings = await get_settings(msg.chat.id)
            if settings['auto_delete']:
                await asyncio.sleep(600)
                await spell_check_del.delete()
        return False

async def manual_filters(client, message, text=False):
    settings = await get_settings(message.chat.id)
    group_id = message.chat.id
    name = text or message.text
    reply_id = message.reply_to_message.id if message.reply_to_message else message.id
    keywords = await get_filters(group_id)
    for keyword in reversed(sorted(keywords, key=len)):
        pattern = r"( |^|[^\w])" + re.escape(keyword) + r"( |$|[^\w])"
        if re.search(pattern, name, flags=re.IGNORECASE):
            reply_text, btn, alert, fileid = await find_filter(group_id, keyword)

            if reply_text:
                reply_text = reply_text.replace("\\n", "\n").replace("\\t", "\t")

            if btn is not None:
                try:
                    if fileid == "None":
                        if btn == "[]":
                            joelkb = await client.send_message(
                                group_id, 
                                reply_text, 
                                disable_web_page_preview=True,
                                protect_content=True if settings["file_secure"] else False,
                                reply_to_message_id=reply_id
                            )
                            try:
                                if settings['auto_ffilter']:
                                    ai_search = True
                                    reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                    await auto_filter(client, message.text, message, reply_msg, ai_search)
                                    try:
                                        if settings['auto_delete']:
                                            await joelkb.delete()
                                    except KeyError:
                                        grpid = await active_connection(str(message.from_user.id))
                                        await save_group_settings(grpid, 'auto_delete', True)
                                        settings = await get_settings(message.chat.id)
                                        if settings['auto_delete']:
                                            await joelkb.delete()
                                else:
                                    try:
                                        if settings['auto_delete']:
                                            await asyncio.sleep(600)
                                            await joelkb.delete()
                                    except KeyError:
                                        grpid = await active_connection(str(message.from_user.id))
                                        await save_group_settings(grpid, 'auto_delete', True)
                                        settings = await get_settings(message.chat.id)
                                        if settings['auto_delete']:
                                            await asyncio.sleep(600)
                                            await joelkb.delete()
                            except KeyError:
                                grpid = await active_connection(str(message.from_user.id))
                                await save_group_settings(grpid, 'auto_ffilter', True)
                                settings = await get_settings(message.chat.id)
                                if settings['auto_ffilter']:
                                    ai_search = True
                                    reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                    await auto_filter(client, message.text, message, reply_msg, ai_search)

                        else:
                            button = eval(btn)
                            joelkb = await client.send_message(
                                group_id,
                                reply_text,
                                disable_web_page_preview=True,
                                reply_markup=InlineKeyboardMarkup(button),
                                protect_content=True if settings["file_secure"] else False,
                                reply_to_message_id=reply_id
                            )
                            try:
                                if settings['auto_ffilter']:
                                    ai_search = True
                                    reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                    await auto_filter(client, message.text, message, reply_msg, ai_search)
                                    try:
                                        if settings['auto_delete']:
                                            await joelkb.delete()
                                    except KeyError:
                                        grpid = await active_connection(str(message.from_user.id))
                                        await save_group_settings(grpid, 'auto_delete', True)
                                        settings = await get_settings(message.chat.id)
                                        if settings['auto_delete']:
                                            await joelkb.delete()
                                else:
                                    try:
                                        if settings['auto_delete']:
                                            await asyncio.sleep(600)
                                            await joelkb.delete()
                                    except KeyError:
                                        grpid = await active_connection(str(message.from_user.id))
                                        await save_group_settings(grpid, 'auto_delete', True)
                                        settings = await get_settings(message.chat.id)
                                        if settings['auto_delete']:
                                            await asyncio.sleep(600)
                                            await joelkb.delete()
                            except KeyError:
                                grpid = await active_connection(str(message.from_user.id))
                                await save_group_settings(grpid, 'auto_ffilter', True)
                                settings = await get_settings(message.chat.id)
                                if settings['auto_ffilter']:
                                    ai_search = True
                                    reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                    await auto_filter(client, message.text, message, reply_msg, ai_search)
                    elif btn == "[]":
                        joelkb = await client.send_cached_media(
                            group_id,
                            fileid,
                            caption=reply_text or "",
                            protect_content=True if settings["file_secure"] else False,
                            reply_to_message_id=reply_id
                        )
                        try:
                            if settings['auto_ffilter']:
                                ai_search = True
                                reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                await auto_filter(client, message.text, message, reply_msg, ai_search)
                                try:
                                    if settings['auto_delete']:
                                        await joelkb.delete()
                                except KeyError:
                                    grpid = await active_connection(str(message.from_user.id))
                                    await save_group_settings(grpid, 'auto_delete', True)
                                    settings = await get_settings(message.chat.id)
                                    if settings['auto_delete']:
                                        await joelkb.delete()
                            else:
                                try:
                                    if settings['auto_delete']:
                                        await asyncio.sleep(600)
                                        await joelkb.delete()
                                except KeyError:
                                    grpid = await active_connection(str(message.from_user.id))
                                    await save_group_settings(grpid, 'auto_delete', True)
                                    settings = await get_settings(message.chat.id)
                                    if settings['auto_delete']:
                                        await asyncio.sleep(600)
                                        await joelkb.delete()
                        except KeyError:
                            grpid = await active_connection(str(message.from_user.id))
                            await save_group_settings(grpid, 'auto_ffilter', True)
                            settings = await get_settings(message.chat.id)
                            if settings['auto_ffilter']:
                                ai_search = True
                                reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                await auto_filter(client, message.text, message, reply_msg, ai_search)
                    else:
                        button = eval(btn)
                        joelkb = await message.reply_cached_media(
                            fileid,
                            caption=reply_text or "",
                            reply_markup=InlineKeyboardMarkup(button),
                            reply_to_message_id=reply_id
                        )
                        try:
                            if settings['auto_ffilter']:
                                ai_search = True
                                reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                await auto_filter(client, message.text, message, reply_msg, ai_search)
                                try:
                                    if settings['auto_delete']:
                                        await joelkb.delete()
                                except KeyError:
                                    grpid = await active_connection(str(message.from_user.id))
                                    await save_group_settings(grpid, 'auto_delete', True)
                                    settings = await get_settings(message.chat.id)
                                    if settings['auto_delete']:
                                        await joelkb.delete()
                            else:
                                try:
                                    if settings['auto_delete']:
                                        await asyncio.sleep(600)
                                        await joelkb.delete()
                                except KeyError:
                                    grpid = await active_connection(str(message.from_user.id))
                                    await save_group_settings(grpid, 'auto_delete', True)
                                    settings = await get_settings(message.chat.id)
                                    if settings['auto_delete']:
                                        await asyncio.sleep(600)
                                        await joelkb.delete()
                        except KeyError:
                            grpid = await active_connection(str(message.from_user.id))
                            await save_group_settings(grpid, 'auto_ffilter', True)
                            settings = await get_settings(message.chat.id)
                            if settings['auto_ffilter']:
                                ai_search = True
                                reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                await auto_filter(client, message.text, message, reply_msg, ai_search)

                except Exception as e:
                    logger.exception(e)
                break
    else:
        return False

async def global_filters(client, message, text=False):
    settings = await get_settings(message.chat.id)
    group_id = message.chat.id
    name = text or message.text
    reply_id = message.reply_to_message.id if message.reply_to_message else message.id
    keywords = await get_gfilters('gfilters')
    for keyword in reversed(sorted(keywords, key=len)):
        pattern = r"( |^|[^\w])" + re.escape(keyword) + r"( |$|[^\w])"
        if re.search(pattern, name, flags=re.IGNORECASE):
            reply_text, btn, alert, fileid = await find_gfilter('gfilters', keyword)

            if reply_text:
                reply_text = reply_text.replace("\\n", "\n").replace("\\t", "\t")

            if btn is not None:
                try:
                    if fileid == "None":
                        if btn == "[]":
                            joelkb = await client.send_message(
                                group_id, 
                                reply_text, 
                                disable_web_page_preview=True,
                                reply_to_message_id=reply_id
                            )
                            manual = await manual_filters(client, message)
                            if manual == False:
                                settings = await get_settings(message.chat.id)
                                try:
                                    if settings['auto_ffilter']:
                                        ai_search = True
                                        reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                        await auto_filter(client, message.text, message, reply_msg, ai_search)
                                        try:
                                            if settings['auto_delete']:
                                                await joelkb.delete()
                                        except KeyError:
                                            grpid = await active_connection(str(message.from_user.id))
                                            await save_group_settings(grpid, 'auto_delete', True)
                                            settings = await get_settings(message.chat.id)
                                            if settings['auto_delete']:
                                                await joelkb.delete()
                                    else:
                                        try:
                                            if settings['auto_delete']:
                                                await asyncio.sleep(600)
                                                await joelkb.delete()
                                        except KeyError:
                                            grpid = await active_connection(str(message.from_user.id))
                                            await save_group_settings(grpid, 'auto_delete', True)
                                            settings = await get_settings(message.chat.id)
                                            if settings['auto_delete']:
                                                await asyncio.sleep(600)
                                                await joelkb.delete()
                                except KeyError:
                                    grpid = await active_connection(str(message.from_user.id))
                                    await save_group_settings(grpid, 'auto_ffilter', True)
                                    settings = await get_settings(message.chat.id)
                                    if settings['auto_ffilter']:
                                        ai_search = True
                                        reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                        await auto_filter(client, message.text, message, reply_msg, ai_search) 
                            else:
                                try:
                                    if settings['auto_delete']:
                                        await joelkb.delete()
                                except KeyError:
                                    grpid = await active_connection(str(message.from_user.id))
                                    await save_group_settings(grpid, 'auto_delete', True)
                                    settings = await get_settings(message.chat.id)
                                    if settings['auto_delete']:
                                        await joelkb.delete()
                            
                        else:
                            button = eval(btn)
                            joelkb = await client.send_message(
                                group_id,
                                reply_text,
                                disable_web_page_preview=True,
                                reply_markup=InlineKeyboardMarkup(button),
                                reply_to_message_id=reply_id
                            )
                            manual = await manual_filters(client, message)
                            if manual == False:
                                settings = await get_settings(message.chat.id)
                                try:
                                    if settings['auto_ffilter']:
                                        ai_search = True
                                        reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                        await auto_filter(client, message.text, message, reply_msg, ai_search)
                                        try:
                                            if settings['auto_delete']:
                                                await joelkb.delete()
                                        except KeyError:
                                            grpid = await active_connection(str(message.from_user.id))
                                            await save_group_settings(grpid, 'auto_delete', True)
                                            settings = await get_settings(message.chat.id)
                                            if settings['auto_delete']:
                                                await joelkb.delete()
                                    else:
                                        try:
                                            if settings['auto_delete']:
                                                await asyncio.sleep(600)
                                                await joelkb.delete()
                                        except KeyError:
                                            grpid = await active_connection(str(message.from_user.id))
                                            await save_group_settings(grpid, 'auto_delete', True)
                                            settings = await get_settings(message.chat.id)
                                            if settings['auto_delete']:
                                                await asyncio.sleep(600)
                                                await joelkb.delete()
                                except KeyError:
                                    grpid = await active_connection(str(message.from_user.id))
                                    await save_group_settings(grpid, 'auto_ffilter', True)
                                    settings = await get_settings(message.chat.id)
                                    if settings['auto_ffilter']:
                                        ai_search = True
                                        reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                        await auto_filter(client, message.text, message, reply_msg, ai_search)
                            else:
                                try:
                                    if settings['auto_delete']:
                                        await joelkb.delete()
                                except KeyError:
                                    grpid = await active_connection(str(message.from_user.id))
                                    await save_group_settings(grpid, 'auto_delete', True)
                                    settings = await get_settings(message.chat.id)
                                    if settings['auto_delete']:
                                        await joelkb.delete()

                    elif btn == "[]":
                        joelkb = await client.send_cached_media(
                            group_id,
                            fileid,
                            caption=reply_text or "",
                            reply_to_message_id=reply_id
                        )
                        manual = await manual_filters(client, message)
                        if manual == False:
                            settings = await get_settings(message.chat.id)
                            try:
                                if settings['auto_ffilter']:
                                    ai_search = True
                                    reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                    await auto_filter(client, message.text, message, reply_msg, ai_search)
                                    try:
                                        if settings['auto_delete']:
                                            await joelkb.delete()
                                    except KeyError:
                                        grpid = await active_connection(str(message.from_user.id))
                                        await save_group_settings(grpid, 'auto_delete', True)
                                        settings = await get_settings(message.chat.id)
                                        if settings['auto_delete']:
                                            await joelkb.delete()
                                else:
                                    try:
                                        if settings['auto_delete']:
                                            await asyncio.sleep(600)
                                            await joelkb.delete()
                                    except KeyError:
                                        grpid = await active_connection(str(message.from_user.id))
                                        await save_group_settings(grpid, 'auto_delete', True)
                                        settings = await get_settings(message.chat.id)
                                        if settings['auto_delete']:
                                            await asyncio.sleep(600)
                                            await joelkb.delete()
                            except KeyError:
                                grpid = await active_connection(str(message.from_user.id))
                                await save_group_settings(grpid, 'auto_ffilter', True)
                                settings = await get_settings(message.chat.id)
                                if settings['auto_ffilter']:
                                    ai_search = True
                                    reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                    await auto_filter(client, message.text, message, reply_msg, ai_search) 
                        else:
                            try:
                                if settings['auto_delete']:
                                    await joelkb.delete()
                            except KeyError:
                                grpid = await active_connection(str(message.from_user.id))
                                await save_group_settings(grpid, 'auto_delete', True)
                                settings = await get_settings(message.chat.id)
                                if settings['auto_delete']:
                                    await joelkb.delete()

                    else:
                        button = eval(btn)
                        joelkb = await message.reply_cached_media(
                            fileid,
                            caption=reply_text or "",
                            reply_markup=InlineKeyboardMarkup(button),
                            reply_to_message_id=reply_id
                        )
                        manual = await manual_filters(client, message)
                        if manual == False:
                            settings = await get_settings(message.chat.id)
                            try:
                                if settings['auto_ffilter']:
                                    ai_search = True
                                    reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                    await auto_filter(client, message.text, message, reply_msg, ai_search)
                                    try:
                                        if settings['auto_delete']:
                                            await joelkb.delete()
                                    except KeyError:
                                        grpid = await active_connection(str(message.from_user.id))
                                        await save_group_settings(grpid, 'auto_delete', True)
                                        settings = await get_settings(message.chat.id)
                                        if settings['auto_delete']:
                                            await joelkb.delete()
                                else:
                                    try:
                                        if settings['auto_delete']:
                                            await asyncio.sleep(600)
                                            await joelkb.delete()
                                    except KeyError:
                                        grpid = await active_connection(str(message.from_user.id))
                                        await save_group_settings(grpid, 'auto_delete', True)
                                        settings = await get_settings(message.chat.id)
                                        if settings['auto_delete']:
                                            await asyncio.sleep(600)
                                            await joelkb.delete()
                            except KeyError:
                                grpid = await active_connection(str(message.from_user.id))
                                await save_group_settings(grpid, 'auto_ffilter', True)
                                settings = await get_settings(message.chat.id)
                                if settings['auto_ffilter']:
                                    ai_search = True
                                    reply_msg = await message.reply_text(f"<b><i>Searching For {message.text} 🔍</i></b>")
                                    await auto_filter(client, message.text, message, reply_msg, ai_search)
                        else:
                            try:
                                if settings['auto_delete']:
                                    await joelkb.delete()
                            except KeyError:
                                grpid = await active_connection(str(message.from_user.id))
                                await save_group_settings(grpid, 'auto_delete', True)
                                settings = await get_settings(message.chat.id)
                                if settings['auto_delete']:
                                    await joelkb.delete()

                                
                except Exception as e:
                    logger.exception(e)
                break
    else:
        return False

