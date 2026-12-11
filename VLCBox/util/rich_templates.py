# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

import html as html_lib
import re
from typing import Any, Dict, List, Optional
from VLCBox.util.rich_message import (
    bold,
    build_rich_message,
    button_callback,
    button_row,
    button_url,
    code,
    divider,
    heading,
    inline_buttons_to_rich_blocks,
    italic,
    paragraph,
    photo_block,
    url_text,
    user_mention,
)

_TAG_RE = re.compile(r"<[^>]+>")


def strip_html_to_text(raw_html: str) -> str:
    """Convert legacy Script HTML snippets into clean plain text without broken tags."""
    if not raw_html:
        return ""
    text = raw_html.replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n")
    text = _TAG_RE.sub("", text)
    text = html_lib.unescape(text)
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(lines).strip()


def build_start_rich_message(
    from_user: Any,
    chat_title: Optional[str],
    bot_username: str,
    *,
    chnl_lnk: str,
    grp_lnk: str,
    support_chat: str,
    clone_mode: bool = False,
) -> Dict[str, Any]:
    """Build the Bot API 10.3 Rich Message for /start and Home navigation."""
    mention_node = user_mention(from_user, fallback=chat_title or "there")
    support_url = f"https://t.me/{str(support_chat).lstrip('@')}"

    blocks: List[Dict[str, Any]] = [
        paragraph([
            bold("ʜᴇʏ "),
            bold(mention_node),
            bold(" 👋\nᴡᴇʟᴄᴏᴍᴇ ᴛᴏ ᴠʟᴄʙᴏx! 🎬"),
        ]),
        paragraph("ʏᴏᴜʀ ᴘᴇʀsᴏɴᴀʟ ᴍᴏᴠɪᴇ & sᴇʀɪᴇs ғɪɴᴅᴇʀ."),
        divider(),
        paragraph([
            bold("🔎 ᴡʜᴀᴛ ᴄᴀɴ ɪ ᴅᴏ?"),
            "\n➜ ғɪɴᴅ ᴍᴏᴠɪᴇs & ᴡᴇʙ sᴇʀɪᴇs"
            "\n➜ sᴇᴀʀᴄʜ ʏᴏᴜʀ ғᴀᴠᴏᴜʀɪᴛᴇ ᴄᴏɴᴛᴇɴᴛ"
            "\n➜ ɢᴇᴛ ɪɴsᴛᴀɴᴛ ғɪʟᴇ ʀᴇsᴜʟᴛs"
            "\n➜ sᴛʀᴇᴀᴍ ᴏʀ ᴅᴏᴡɴʟᴏᴀᴅ ᴡʜᴇʀᴇ ᴀᴠᴀɪʟᴀʙʟᴇ",
        ]),
        paragraph(bold("✨ sᴇɴᴅ ᴍᴇ ᴀ ᴍᴏᴠɪᴇ ᴏʀ sᴇʀɪᴇs ɴᴀᴍᴇ ᴛᴏ ɢᴇᴛ sᴛᴀʀᴛᴇᴅ!")),
        paragraph([
            "👨‍💻 ᴍᴀɪɴᴛᴀɪɴᴇᴅ ʙʏ: ",
            url_text("ʀɪᴄᴋᴀᴋʜᴛᴀʀ", "https://t.me/rickakhtar/"),
        ]),
        divider(),
        button_row([
            button_url("ADD ME TO YOUR GROUP", f"https://t.me/{bot_username}?startgroup=true", style="primary"),
            button_url("MOVIE GROUP", grp_lnk),
        ]),
        button_row([
            button_url("UPDATES", chnl_lnk),
            button_url("SUPPORT GROUP", support_url),
        ]),
        button_row([
            button_callback("HELP", "help"),
            button_callback("ABOUT", "about"),
        ]),
    ]

    if clone_mode:
        blocks.append(button_row([
            button_callback("ᴄʀᴇᴀᴛᴇ ᴏᴡɴ ᴄʟᴏɴᴇ ʙᴏᴛ", "clone"),
        ]))

    return build_rich_message(blocks)


def build_help_rich_message(from_user: Any, button_rows: List[List[Any]]) -> Dict[str, Any]:
    """Build the Rich Message for the HELP menu preserving existing callback buttons."""
    mention_node = user_mention(from_user, fallback="there")
    blocks: List[Dict[str, Any]] = [
        heading("🛠️ VLCBOX Help Menu", size=3),
        paragraph([
            bold("ʜᴇʟʟᴏ "),
            bold(mention_node),
            "\nʜᴇʀᴇ ɪs ᴀʟʟ ᴍʏ ᴜsᴇғᴜʟʟ ғᴇᴀᴛᴜʀᴇs.",
        ]),
        divider(),
    ]
    blocks.extend(inline_buttons_to_rich_blocks(button_rows))
    return build_rich_message(blocks)


def build_about_rich_message(
    bot_username: str,
    bot_name: str,
    owner_lnk: str,
    button_rows: List[List[Any]],
) -> Dict[str, Any]:
    """Build the Rich Message for the ABOUT menu with structured links and buttons."""
    blocks: List[Dict[str, Any]] = [
        heading("⍟───[ ᴍʏ ᴅᴇᴛᴀɪʟꜱ ]───⍟", size=3),
        paragraph([
            "‣ ᴍʏ ɴᴀᴍᴇ : ", url_text(bot_name or "VLCBox", f"https://t.me/{bot_username}"), "\n",
            "‣ ᴍʏ ʙᴇsᴛ ғʀɪᴇɴᴅ : ", url_text("ᴛʜɪs ᴘᴇʀsᴏɴ", "tg://settings"), "\n",
            "‣ ᴅᴇᴠᴇʟᴏᴘᴇʀ : ", url_text("ᴏᴡɴᴇʀ", owner_lnk), "\n",
            "‣ ʟɪʙʀᴀʀʏ : ", url_text("ᴘʏʀᴏɢʀᴀᴍ", "https://docs.pyrogram.org/"), "\n",
            "‣ ʟᴀɴɢᴜᴀɢᴇ : ", url_text("ᴘʏᴛʜᴏɴ 3", "https://www.python.org/"), "\n",
            "‣ ᴅᴀᴛᴀ ʙᴀsᴇ : ", url_text("ᴍᴏɴɢᴏ ᴅʙ", "https://www.mongodb.com/"), "\n",
            "‣ ʙᴏᴛ sᴇʀᴠᴇʀ : ", url_text("ʜᴇʀᴏᴋᴜ", "https://heroku.com"), "\n",
            "‣ ʙᴜɪʟᴅ sᴛᴀᴛᴜs : ", bold("ᴠ2.7.1 [sᴛᴀʙʟᴇ]"),
        ]),
        divider(),
    ]
    blocks.extend(inline_buttons_to_rich_blocks(button_rows))
    return build_rich_message(blocks)


def build_menu_rich_message(title: str, raw_body: str, button_rows: List[List[Any]]) -> Dict[str, Any]:
    """Build a generic structured Rich Message for sub-menus and info panels."""
    clean_body = strip_html_to_text(raw_body)
    blocks: List[Dict[str, Any]] = []
    if title:
        blocks.append(heading(title, size=4))
    if clean_body:
        blocks.append(paragraph(clean_body))
    if button_rows:
        blocks.append(divider())
        blocks.extend(inline_buttons_to_rich_blocks(button_rows))
    return build_rich_message(blocks)


def build_force_sub_rich_message(
    channel_count: int,
    button_rows: List[List[Any]],
    *,
    show_try_again: bool = True,
) -> Dict[str, Any]:
    """Build the Force-Subscription / AUTH Rich Message preserving join and checksub buttons."""
    noun = "ᴄʜᴀɴɴᴇʟs" if channel_count > 1 else "ᴄʜᴀɴɴᴇʟ"
    body = f"🕵️ ʏᴏᴜ ᴅᴏ ɴᴏᴛ ᴊᴏɪɴ ᴍʏ ʙᴀᴄᴋᴜᴘ {noun}. ғɪʀsᴛ ᴊᴏɪɴ {noun}"
    if show_try_again:
        body += " ᴛʜᴇɴ ᴛʀʏ ᴀɢᴀɪɴ."

    blocks: List[Dict[str, Any]] = [
        heading("🔒 Subscription Required", size=4),
        paragraph(bold(body)),
        divider(),
    ]
    blocks.extend(inline_buttons_to_rich_blocks(button_rows))
    return build_rich_message(blocks)


def build_group_fsub_rich_message(from_user: Any, button_rows: List[List[Any]]) -> Dict[str, Any]:
    """Build the group force-subscribe restriction Rich Message."""
    blocks: List[Dict[str, Any]] = [
        paragraph([
            "👋 Hello ",
            bold(user_mention(from_user, fallback="there")),
            ",\n\nPlease join the required channel(s) and then tap ",
            bold("Unmute Me"),
            " below. 😇",
        ]),
        divider(),
    ]
    blocks.extend(inline_buttons_to_rich_blocks(button_rows))
    return build_rich_message(blocks)


def build_search_results_rich_message(
    *,
    search: str,
    from_user: Any,
    chat_title: Optional[str],
    total_results: int,
    files: List[Dict[str, Any]],
    button_rows: List[List[Any]],
    button_mode: bool,
    bot_username: str,
    chat_id_str: str,
    size_fn,
    imdb: Optional[Dict[str, Any]] = None,
    include_poster: bool = True,
) -> Dict[str, Any]:
    """Build a Rich Message for private or group movie/series search results."""
    blocks: List[Dict[str, Any]] = []

    if include_poster and imdb and imdb.get("poster"):
        blocks.append(photo_block(imdb["poster"]))

    blocks.append(heading(f"🎬 Results for: {search}", size=3))

    meta_parts: List[Any] = [
        "👤 Requested by: ", bold(user_mention(from_user, fallback="User")),
        "\n📦 Total results: ", bold(str(total_results)),
    ]
    if chat_title:
        meta_parts.extend(["\n💬 Group: ", bold(chat_title)])

    if imdb:
        title = imdb.get("title") or search
        rating = imdb.get("rating") or "N/A"
        year = imdb.get("year") or "N/A"
        genres = imdb.get("genres") or "N/A"
        plot = imdb.get("plot") or ""
        meta_parts.extend([
            "\n\n🎥 ", bold(str(title)), f" ({year}) • ⭐ {rating}",
            f"\n🎭 Genres: {genres}",
        ])
        if plot:
            short_plot = plot[:260] + "…" if len(plot) > 260 else plot
            meta_parts.extend(["\n📝 ", italic(short_plot)])

    blocks.append(paragraph(meta_parts))

    if not button_mode and files:
        blocks.append(divider())
        file_nodes: List[Any] = [bold("🍿 Your Movie / Series Files:")]
        for f in files:
            clean_name = " ".join(
                x for x in str(f.get("file_name", "")).split()
                if not x.startswith("[") and not x.startswith("@") and not x.startswith("www.")
            )
            label = f"[{size_fn(f.get('file_size', 0))}] {clean_name}"
            deep_link = f"https://telegram.me/{bot_username}?start=files_{chat_id_str}_{f['file_id']}"
            file_nodes.extend(["\n📁 ", url_text(label, deep_link)])
        blocks.append(paragraph(file_nodes))

    if button_rows:
        blocks.append(divider())
        blocks.extend(inline_buttons_to_rich_blocks(button_rows))

    return build_rich_message(blocks)


def build_filter_picker_rich_message(
    title: str,
    search: Optional[str],
    button_rows: List[List[Any]],
) -> Dict[str, Any]:
    """Build a Rich Message when switching to Languages / Years / Quality / Seasons / Episodes pickers."""
    blocks: List[Dict[str, Any]] = [
        heading(title, size=4),
    ]
    if search:
        blocks.append(paragraph(["🔎 Query: ", code(search)]))
    if button_rows:
        blocks.append(divider())
        blocks.extend(inline_buttons_to_rich_blocks(button_rows))
    return build_rich_message(blocks)


def build_link_delivery_rich_message(
    title: str,
    body_lines: List[Any],
    button_rows: List[List[Any]],
) -> Dict[str, Any]:
    """Build a Rich Message for shortlink, verification, or stream/download link messages."""
    blocks: List[Dict[str, Any]] = [
        heading(title, size=4),
        paragraph(body_lines),
    ]
    if button_rows:
        blocks.append(divider())
        blocks.extend(inline_buttons_to_rich_blocks(button_rows))
    return build_rich_message(blocks)
