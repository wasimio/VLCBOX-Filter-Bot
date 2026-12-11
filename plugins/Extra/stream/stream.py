from VLCBox.util.base_clients import MainBot
# Don't Remove Credit @vlcbox
# Subscribe YouTube Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

from pyrogram import Client, filters, enums
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, ForceReply, CallbackQuery
from info import STREAM_MODE, URL, LOG_CHANNEL
from urllib.parse import quote_plus
from VLCBox.util.file_properties import get_name, get_hash, get_media_file_size
from VLCBox.util.human_readable import humanbytes
from VLCBox.util.rich_message import bold, code, send_rich_message
from VLCBox.util.rich_templates import build_link_delivery_rich_message
import humanize
import random

@MainBot.on_message(filters.private & filters.command("stream"))
async def stream_start(client, message):
    if STREAM_MODE == False:
        return 
    msg = await client.ask(message.chat.id, "**Now send me your file/video to get stream and download link**")
    if not msg.media in [enums.MessageMediaType.VIDEO, enums.MessageMediaType.DOCUMENT]:
        return await message.reply("**Please send me supported media.**")
    if msg.media in [enums.MessageMediaType.VIDEO, enums.MessageMediaType.DOCUMENT]:
        file = getattr(msg, msg.media.value)
        filename = file.file_name
        filesize = humanize.naturalsize(file.file_size) 
        fileid = file.file_id
        user_id = message.from_user.id
        username =  message.from_user.mention 

        log_msg = await client.send_cached_media(
            chat_id=LOG_CHANNEL,
            file_id=fileid,
        )
        fileName = {quote_plus(get_name(log_msg))}
        stream = f"{URL}watch/{str(log_msg.id)}/{quote_plus(get_name(log_msg))}?hash={get_hash(log_msg)}"
        download = f"{URL}{str(log_msg.id)}/{quote_plus(get_name(log_msg))}?hash={get_hash(log_msg)}"
 
        await log_msg.reply_text(
            text=f"•• ʟɪɴᴋ ɢᴇɴᴇʀᴀᴛᴇᴅ ꜰᴏʀ ɪᴅ #{user_id} \n•• ᴜꜱᴇʀɴᴀᴍᴇ : {username} \n\n•• ᖴᎥᒪᗴ Nᗩᗰᗴ : {fileName}",
            quote=True,
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(
                [[
                    InlineKeyboardButton("🚀 Fast Download 🚀", url=download),  # web download Link
                    InlineKeyboardButton('🖥️ Watch online 🖥️', url=stream)   # web stream Link
                ]]
            )
        )
        btn_rows = [[
            InlineKeyboardButton("sᴛʀᴇᴀᴍ 🖥", url=stream),
            InlineKeyboardButton('ᴅᴏᴡɴʟᴏᴀᴅ 📥', url=download)
        ]]
        rm = InlineKeyboardMarkup(btn_rows)
        file_title = get_name(log_msg)
        file_size_str = humanbytes(get_media_file_size(msg))
        rich_msg = build_link_delivery_rich_message(
            "🎬 Your Link Generated!",
            [
                "📂 ", bold("Fɪʟᴇ ɴᴀᴍᴇ : "), code(str(file_title)), "\n\n",
                "📦 ", bold("Fɪʟᴇ ꜱɪᴢᴇ : "), str(file_size_str), "\n\n",
                "🚸 ", bold("Nᴏᴛᴇ : "), "ʟɪɴᴋ ᴡᴏɴ'ᴛ ᴇxᴘɪʀᴇ ᴛɪʟʟ ɪ ᴅᴇʟᴇᴛᴇ",
            ],
            btn_rows,
        )
        if await send_rich_message(
            client,
            message.chat.id,
            rich_msg,
            reply_to_message_id=message.id,
        ):
            return

        msg_text = """<i><u>𝗬𝗼𝘂𝗿 𝗟𝗶𝗻𝗸 𝗚𝗲𝗻𝗲𝗿𝗮𝘁𝗲𝗱 !</u></i>\n\n<b>📂 Fɪʟᴇ ɴᴀᴍᴇ :</b> <i>{}</i>\n\n<b>📦 Fɪʟᴇ ꜱɪᴢᴇ :</b> <i>{}</i>\n\n<b>📥 Dᴏᴡɴʟᴏᴀᴅ :</b> <i>{}</i>\n\n<b> 🖥ᴡᴀᴛᴄʜ  :</b> <i>{}</i>\n\n<b>🚸 Nᴏᴛᴇ : ʟɪɴᴋ ᴡᴏɴ'ᴛ ᴇxᴘɪʀᴇ ᴛɪʟʟ ɪ ᴅᴇʟᴇᴛᴇ</b>"""

        await message.reply_text(text=msg_text.format(file_title, file_size_str, download, stream), quote=True, disable_web_page_preview=True, reply_markup=rm)
