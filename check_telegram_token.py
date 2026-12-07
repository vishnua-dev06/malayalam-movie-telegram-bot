"""Check the local bot token without ever printing it."""

from __future__ import annotations

import asyncio

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramUnauthorizedError
from dotenv import dotenv_values


async def main() -> int:
    token = (dotenv_values(".env").get("BOT_TOKEN") or "").strip()
    if not token:
        print("BOT_TOKEN is missing from .env.")
        return 1
    bot = Bot(token=token)
    try:
        me = await bot.get_me()
        print(f"Telegram API check succeeded for @{me.username or 'bot'}.")
        return 0
    except TelegramUnauthorizedError:
        print("Telegram rejected this token. Recopy a fresh token from BotFather.")
        return 1
    except TelegramNetworkError:
        print("Could not reach Telegram. Check this computer's internet connection.")
        return 1
    except TelegramAPIError as exc:
        print(f"Telegram API check failed ({type(exc).__name__}).")
        return 1
    except Exception as exc:
        print(f"Check failed ({type(exc).__name__}); no credentials were printed.")
        return 1
    finally:
        await bot.session.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
