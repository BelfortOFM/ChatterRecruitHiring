import asyncio

from src import db, discord_setup, maintenance
from src.config import config
from src.discord_bot import build_discord_client
from src.logging_setup import get_logger, setup_logging
from src.telegram_bot import build_telegram_application

logger = get_logger("main")

PURGE_INTERVAL_S = 3600


async def _purge_loop() -> None:
    while True:
        try:
            removed = maintenance.purge_expired(config)
            if removed:
                logger.info("purged", extra={"extra_fields": {"count": removed}})
        except Exception as exc:  # noqa: BLE001
            logger.error("purge_error", extra={"extra_fields": {"err": str(exc)}})
        await asyncio.sleep(PURGE_INTERVAL_S)


async def _setup_after_ready(client) -> None:
    try:
        await client.wait_until_ready()
        await discord_setup.ensure_setup(client)
        logger.info("discord_setup_complete")
    except Exception as exc:  # noqa: BLE001
        logger.error("setup_failed", extra={"extra_fields": {"err": str(exc)}})


async def run() -> None:
    db.init_db()
    logger.info("db_initialized")

    tg_app = build_telegram_application(config)
    await tg_app.initialize()
    await tg_app.start()
    await tg_app.updater.start_polling()
    logger.info("telegram_started")

    asyncio.create_task(_purge_loop())

    client = build_discord_client(config)
    asyncio.create_task(_setup_after_ready(client))
    await client.start(config.env("DISCORD_BOT_TOKEN"))


def main() -> None:
    setup_logging()
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.info("shutdown")


if __name__ == "__main__":
    main()
