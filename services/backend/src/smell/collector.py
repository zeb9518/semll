"""Opt-in Telegram ingestion entrypoint.

Only a configured chat whitelist is accepted. The process does not scrape history;
restart catch-up, deletion handling and session rotation remain integration work.
"""

import argparse
import asyncio
import json
import logging
from pathlib import Path

from redis.asyncio import Redis
from telethon import TelegramClient, events

from smell.config import get_settings
from smell.telegram import SessionLock

logger = logging.getLogger(__name__)


async def run(login: bool = False) -> None:
    settings = get_settings()
    if not settings.enable_collector:
        raise SystemExit("Collector disabled. Set ENABLE_COLLECTOR=true to opt in.")
    if not settings.tg_api_id or not settings.tg_api_hash or not settings.tg_chat_ids:
        raise SystemExit("Set TG_API_ID, TG_API_HASH and a nonempty TG_CHAT_IDS whitelist.")
    if not settings.redis_url:
        raise SystemExit("Set REDIS_URL before starting the collector.")

    session_path = Path(settings.tg_session_path)
    session_lock = SessionLock(str(session_path))
    session_lock.acquire()
    session_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    session_file = (
        Path(str(session_path) + ".session") if session_path.suffix != ".session" else session_path
    )
    session_file.touch(mode=0o600, exist_ok=True)
    session_file.chmod(0o600)
    try:
        client = TelegramClient(
            str(session_path), settings.tg_api_id, settings.tg_api_hash.get_secret_value()
        )
    except Exception:
        session_lock.release()
        raise
    redis = Redis.from_url(settings.redis_url.get_secret_value(), decode_responses=True)

    async def publish(event) -> None:
        if not event.raw_text or event.chat_id not in settings.tg_chat_ids:
            return
        message = {
            "chat_id": event.chat_id,
            "message_id": event.id,
            "revision": event.message.edit_date.isoformat()
            if event.message.edit_date
            else "original",
            "text": event.raw_text,
            "source": str(event.chat_id),
            "published_at": event.date.isoformat(),
        }
        await redis.xadd(settings.stream_name, {"message": json.dumps(message, ensure_ascii=False)})

    client.add_event_handler(publish, events.NewMessage(chats=settings.tg_chat_ids))
    client.add_event_handler(publish, events.MessageEdited(chats=settings.tg_chat_ids))
    try:
        await redis.ping()
        if login:
            await client.start()
        else:
            await client.connect()
            if not await client.is_user_authorized():
                raise SystemExit(
                    "No authorized Telegram session. Run collector --login interactively first."
                )
        logger.info("Collector running with %d whitelisted chats", len(settings.tg_chat_ids))
        await client.run_until_disconnected()
    finally:
        await client.disconnect()
        await redis.aclose()
        session_lock.release()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="smell opt-in Telegram collector")
    parser.add_argument("--login", action="store_true", help="Allow interactive Telegram sign-in")
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run(parser.parse_args().login))
