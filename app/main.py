"""Main application entrypoint and healthcheck runner for Madridista AI."""

import asyncio
import signal
import sys
from typing import Optional
from sqlalchemy import select

from app.config import settings
from app.db.models import SettingsModel
from app.db.session import get_session, init_db
from app.logging_conf import get_logger, setup_logging
from app.services.scheduler import MadridistaScheduler
from app.telegram_bot.bot import create_bot_application

logger = get_logger("madridista.main")


async def run_healthcheck() -> bool:
    """Verify system readiness: configuration, paths, and database connectivity."""
    logger.info(
        "Running Madridista AI system health check",
        app_env=settings.app_env,
        dry_run=settings.dry_run,
        gemini_model=settings.gemini_model,
        fd_plan=settings.fd_plan,
        timezone=settings.schedule.owner_timezone,
    )

    try:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        settings.media_dir.mkdir(parents=True, exist_ok=True)

        await init_db()
        async with get_session() as session:
            result = await session.execute(select(SettingsModel).where(SettingsModel.id == 1))
            current_settings = result.scalar_one_or_none()
            if not current_settings:
                logger.error("Health check failed: Default settings record could not be loaded")
                return False

            logger.info(
                "Database health check passed",
                db_url=settings.database_url,
                paused=current_settings.paused,
                killed=current_settings.killed,
                locale=current_settings.locale,
            )

        if settings.dry_run:
            logger.warning(
                "DRY_RUN is ACTIVE. All external publishes will be simulated safely via Telegram/logs."
            )

        return True
    except Exception as exc:
        logger.error("Health check encountered unhandled exception", error=str(exc), exc_info=True)
        return False


def _has_valid_telegram_token() -> bool:
    tok = settings.telegram_bot_token
    return bool(tok and tok != "your_bot_token_from_botfather" and settings.owner_chat_id != 0)


async def app_loop() -> None:
    """Core application lifecycle loop."""
    logger.info("Starting Madridista AI daemon...")
    is_healthy = await run_healthcheck()
    if not is_healthy:
        logger.critical("Health check failed. Aborting startup.")
        sys.exit(1)

    if "--healthcheck" in sys.argv:
        logger.info("Healthcheck flag passed; exiting with success.")
        return

    bot_app = None
    if _has_valid_telegram_token():
        logger.info("Starting Telegram control room bot...")
        bot_app = create_bot_application()
        await bot_app.initialize()
        await bot_app.start()
        await bot_app.updater.start_polling(drop_pending_updates=True)  # type: ignore[union-attr]
        logger.info("Telegram bot polling active.")
    else:
        logger.warning(
            "TELEGRAM_BOT_TOKEN or OWNER_CHAT_ID not configured; running without Telegram bot."
        )

    # Initialize and start APScheduler
    scheduler = MadridistaScheduler(bot_app=bot_app)
    scheduler.start()

    # Start FastAPI Dashboard / Telegram Mini App web server
    import uvicorn
    from app.dashboard.server import dashboard_app

    uvi_config = uvicorn.Config(
        app=dashboard_app,
        host=settings.dashboard_host,
        port=settings.dashboard_port,
        log_level="warning",
        access_log=False,
    )
    uvi_server = uvicorn.Server(uvi_config)
    dashboard_task = asyncio.create_task(uvi_server.serve())
    logger.info(
        "Telegram Mini App Dashboard web server running",
        host=settings.dashboard_host,
        port=settings.dashboard_port,
        public_url=settings.dashboard_public_url,
    )

    stop_event = asyncio.Event()

    def _handle_signal() -> None:
        logger.info("Shutdown signal received, shutting down gracefully...")
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_signal)
        except NotImplementedError:
            pass

    try:
        logger.info("Application is running. Press Ctrl+C or send SIGTERM to stop.")
        while not stop_event.is_set():
            await asyncio.sleep(1)
    except (asyncio.CancelledError, KeyboardInterrupt):
        logger.info("Shutdown initiated by user/process.")
    finally:
        logger.info("Stopping dashboard server...")
        uvi_server.should_exit = True
        try:
            await asyncio.wait_for(dashboard_task, timeout=3.0)
        except Exception:
            pass
        logger.info("Stopping scheduler...")
        scheduler.shutdown()
        if bot_app is not None:
            logger.info("Stopping Telegram bot...")
            await bot_app.updater.stop()  # type: ignore[union-attr]
            await bot_app.stop()
            await bot_app.shutdown()
        logger.info("Madridista AI stopped cleanly.")


def main() -> None:
    """CLI Entrypoint."""
    setup_logging(log_level=settings.log_level, app_env=settings.app_env)
    try:
        asyncio.run(app_loop())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
