#!/usr/bin/env python3
"""One-time interactive Telegram login. Run this before first use of Jarvis."""
import asyncio, os
from pathlib import Path
from dotenv import load_dotenv
from telethon import TelegramClient

load_dotenv()
SESSION = str(Path(__file__).parent / "config" / "telegram.session")


async def main():
    api_id = int(os.environ["TELEGRAM_API_ID"])
    api_hash = os.environ["TELEGRAM_API_HASH"]
    phone = os.environ.get("TELEGRAM_PHONE")
    async with TelegramClient(SESSION, api_id, api_hash) as c:
        if not await c.is_user_authorized():
            await c.start(phone=phone)
        me = await c.get_me()
        print(f"Telegram authorised as {me.username or me.first_name} ({me.id})")


asyncio.run(main())
