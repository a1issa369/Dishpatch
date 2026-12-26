"""Database models. Every row is scoped to a Discord server (guild), so one bot
process serves any number of households without their data mixing."""
from datetime import datetime, timezone
from enum import Enum

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    """Naive UTC timestamp. We store UTC everywhere and let Discord render local time."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class CallStatus(str, Enum):
    OPEN = "open"
    DONE = "done"
    MISSED = "missed"


class Household(Base):
    """One Discord server = one household."""

    __tablename__ = "households"

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    dispatch_channel_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Roommate(Base):
    """A responder: someone in the rotation."""

    __tablename__ = "roommates"
    __table_args__ = (UniqueConstraint("guild_id", "user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(ForeignKey("households.guild_id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(BigInteger)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Chore(Base):
    """A recurring chore, like 'Dishes' every 2 days."""

    __tablename__ = "chores"
    __table_args__ = (UniqueConstraint("guild_id", "name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(ForeignKey("households.guild_id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    every_days: Mapped[int] = mapped_column(Integer)
    points: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Call(Base):
    """One instance of a chore dispatched to one roommate (an 'assignment')."""

    __tablename__ = "calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chore_id: Mapped[int] = mapped_column(ForeignKey("chores.id", ondelete="CASCADE"), index=True)
    assignee_id: Mapped[int] = mapped_column(ForeignKey("roommates.id"), index=True)
    due_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    status: Mapped[CallStatus] = mapped_column(SAEnum(CallStatus), default=CallStatus.OPEN, index=True)
    reminded: Mapped[bool] = mapped_column(Boolean, default=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_by_id: Mapped[int | None] = mapped_column(ForeignKey("roommates.id"), nullable=True)
    points_awarded: Mapped[int] = mapped_column(Integer, default=0)

    chore: Mapped[Chore] = relationship(lazy="joined")
    assignee: Mapped[Roommate] = relationship(foreign_keys=[assignee_id], lazy="joined")
