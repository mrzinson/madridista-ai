"""Automated SQLite VACUUM INTO backup script for Madridista AI."""

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from sqlalchemy import text
from app.config import settings
from app.db.session import get_engine
from app.logging_conf import get_logger, setup_logging

logger = get_logger("madridista.backup")


async def backup_sqlite() -> Optional[Path]:
    """Create a consistent SQLite backup using online VACUUM INTO (skipped for external DBs)."""
    if "sqlite" not in settings.database_url.lower():
        logger.info("Skipping SQLite VACUUM backup; external database configured")
        return None

    backup_dir = settings.data_dir / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    target_backup_file = backup_dir / f"madridista_{timestamp}.db"

    logger.info("Starting database backup", destination=str(target_backup_file))

    engine = get_engine()
    async with engine.begin() as conn:
        escaped_path = str(target_backup_file.resolve()).replace("'", "''")
        await conn.execute(text(f"VACUUM INTO '{escaped_path}'"))

    logger.info("Database backup completed successfully", backup_file=str(target_backup_file))
    return target_backup_file


if __name__ == "__main__":
    setup_logging(log_level=settings.log_level, app_env=settings.app_env)
    asyncio.run(backup_sqlite())
