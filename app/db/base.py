"""SQLAlchemy Declarative Base."""

from datetime import datetime, timezone
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy import DateTime


class Base(DeclarativeBase):
    pass


def utc_now() -> datetime:
    """Return current UTC datetime."""
    return datetime.now(timezone.utc)
