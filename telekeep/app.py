from __future__ import annotations

import argparse
import asyncio
import logging
import signal
from pathlib import Path

from aiohttp import web

from .bot import TelegramBotService
from .config import load_config
from .db import VideoDatabase
from .media import MediaManager
from .web import create_web_app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("telekeep")


async def run_server(
    *,
    env_file: Path | None = None,
    config_file: Path | None = None,
    host: str | None = None,
    port: int | None = None,
) -> None:
    config = load_config(config_file=config_file, env_file=env_file)
    if host:
        config.host = host
    if port:
        config.port = port

    db = VideoDatabase(config.db_path)
    media = MediaManager(config, db)
    await media.sync_folders()

    bot = TelegramBotService(config, db, media)
    app = create_web_app(config, db, media, bot)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, config.host, config.port)
    await site.start()
    await bot.start()

    logger.info("TeleKeep Web Gallery running at http://%s:%s", config.host, config.port)
    logger.info("Media folder: %s", config.media_dir)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    try:
        await stop_event.wait()
    finally:
        logger.info("Shutting down TeleKeep...")
        await bot.stop()
        await runner.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(description="TeleKeep — Telegram Video Saver & Gallery")
    parser.add_argument("--host", help="Bind host (default from config or 127.0.0.1)")
    parser.add_argument("--port", type=int, help="Bind port (default from config or 8765)")
    parser.add_argument("--env-file", type=Path, default=Path(".env"), help="Optional .env path")
    parser.add_argument("--config-file", type=Path, help="Optional config.json path")
    args = parser.parse_args()

    try:
        asyncio.run(
            run_server(
                env_file=args.env_file,
                config_file=args.config_file,
                host=args.host,
                port=args.port,
            )
        )
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
