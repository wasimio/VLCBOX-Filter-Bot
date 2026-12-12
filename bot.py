# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

# Clone Code Credit : TG - @rickakhtar / TG - @vlcbox / GitHub - @rickakhtar

import sys, glob, importlib, logging, logging.config, pytz, asyncio
from pathlib import Path

# Get logging configurations
logging.config.fileConfig('logging.conf')
logging.getLogger().setLevel(logging.INFO)
logging.getLogger("pyrogram").setLevel(logging.ERROR)
logging.getLogger("cinemagoer").setLevel(logging.ERROR)

from pyrogram import Client, idle
from database.users_chats_db import db
from info import *
from utils import temp
from typing import Union, Optional, AsyncGenerator
from Script import script 
from datetime import date, datetime 
from aiohttp import web
from plugins import web_server
from plugins.clone import restart_bots

from VLCBox.bot import VLCBoxBot
from VLCBox.downloader.manager import get_download_manager
from VLCBox.telegram.streaming import close_streaming_resources
from VLCBox.util.keepalive import ping_server
from VLCBox.util.rich_message import close_rich_session
from VLCBox.bot.clients import initialize_clients

ppath = "plugins/*.py"
files = glob.glob(ppath)
loop = asyncio.get_event_loop()


async def start():
    print('\n')
    print('Initalizing Your Bot')
    await VLCBoxBot.start()
    try:
        sec_handlers = [
            h for h in getattr(VLCBoxBot, "dispatcher", None).groups.get(-1, [])
            if getattr(getattr(h, "callback", None), "__module__", "") == "plugins.secretary"
        ]
        logging.info("[SECRETARY] Dispatcher registered handlers in group=-1: count=%s", len(sec_handlers))
    except Exception as exc:
        logging.warning("[SECRETARY] Could not inspect dispatcher handlers: %s", type(exc).__name__)
    bot_info = await VLCBoxBot.get_me()
    await initialize_clients()
    # The following loop is redundant as VLCBoxBot already loads plugins automatically
    # for name in files:
    #     with open(name) as a:
    #         patt = Path(a.name)
    #         plugin_name = patt.stem.replace(".py", "")
    #         plugins_dir = Path(f"plugins/{plugin_name}.py")
    #         import_path = "plugins.{}".format(plugin_name)
    #         spec = importlib.util.spec_from_file_location(import_path, plugins_dir)
    #         load = importlib.util.module_from_spec(spec)
    #         spec.loader.exec_module(load)
    #         sys.modules["plugins." + plugin_name] = load
    #         print("VLCBox Imported => " + plugin_name)
    if ON_HEROKU:
        asyncio.create_task(ping_server())
    get_download_manager().cleanup_stale_temp_dirs()
    b_users, b_chats = await db.get_banned()
    temp.BANNED_USERS = b_users
    temp.BANNED_CHATS = b_chats
    me = await VLCBoxBot.get_me()
    temp.BOT = VLCBoxBot
    temp.ME = me.id
    temp.U_NAME = me.username
    temp.B_NAME = me.first_name
    logging.info(script.LOGO)
    tz = pytz.timezone('Asia/Kolkata')
    today = date.today()
    now = datetime.now(tz)
    time = now.strftime("%H:%M:%S %p")
    try:
        await VLCBoxBot.send_message(chat_id=LOG_CHANNEL, text=script.RESTART_TXT.format(today, time))
    except:
        print("Make Your Bot Admin In Log Channel With Full Rights")
    for ch in CHANNELS:
        try:
            k = await VLCBoxBot.send_message(chat_id=ch, text="**Bot Restarted**")
            await k.delete()
        except:
            print("Make Your Bot Admin In File Channels With Full Rights")

    if CLONE_MODE == True:
        print("Restarting All Clone Bots.......")
        await restart_bots()
        print("Restarted All Clone Bots.")
    app = web.AppRunner(await web_server())
    await app.setup()
    bind_address = "0.0.0.0"
    await web.TCPSite(app, bind_address, PORT).start()
    try:
        await idle()
    finally:
        await close_streaming_resources()
        await close_rich_session()


if __name__ == '__main__':
    try:
        loop.run_until_complete(start())
    except KeyboardInterrupt:
        logging.info('Service Stopped Bye 👋')
