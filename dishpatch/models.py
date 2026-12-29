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
    REVOKED = "revoked"  # closed, then disputed by the group or removed by an admin
    CANCELLED = "cancelled"  # replaced when a revoked call got reopened


class ProofMode(str, Enum):
    REQUIRED = "required"  # can't close without a photo
    OPTIONAL = "optional"  # a photo earns a bonus point
    OFF = "off"  # photos allowed, no bonus


class RulesMode(str, Enum):
    DEMOCRATIC = "democratic"  # chores are proposed and voted on; points = median difficulty vote
    ADMIN = "admin"  # admins add chores and set points directly


class ProposalStatus(str, Enum):
    OPEN = "open"
    PASSED = "passed"
    REJECTED = "rejected"
    VETOED = "vetoed"


class Household(Base):
    """One Discord server = one household."""

    __tablename__ = "households"

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    dispatch_channel_id: Mapped[int] = mapped_column(BigInteger)
    proof_mode: Mapped[ProofMode] = mapped_column(SAEnum(ProofMode), default=ProofMode.OPTIONAL)
    rules_mode: Mapped[RulesMode] = mapped_column(SAEnum(RulesMode), default=RulesMode.DEMOCRATIC)
    hazard_pay: Mapped[bool] = mapped_column(Boolean, default=True)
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
    # None = use the household's setting
    proof_mode: Mapped[ProofMode | None] = mapped_column(SAEnum(ProofMode), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Hazard pay: points added automatically because this chore kept getting dodged.
    hazard_bonus: Mapped[int] = mapped_column(Integer, default=0)
    hazard_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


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
    has_proof: Mapped[bool] = mapped_column(Boolean, default=False)

    chore: Mapped[Chore] = relationship(lazy="joined")
    assignee: Mapped[Roommate] = relationship(foreign_keys=[assignee_id], lazy="joined")


class Proposal(Base):
    """A chore put up for a house vote (democratic mode)."""

    __tablename__ = "proposals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(ForeignKey("households.guild_id", ondelete="CASCADE"), index=True)
    proposer_id: Mapped[int] = mapped_column(ForeignKey("roommates.id"))
    name: Mapped[str] = mapped_column(String(80))
    every_days: Mapped[int] = mapped_column(Integer)
    proof_mode: Mapped[ProofMode | None] = mapped_column(SAEnum(ProofMode), nullable=True)
    status: Mapped[ProposalStatus] = mapped_column(SAEnum(ProposalStatus), default=ProposalStatus.OPEN, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    closes_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    chore_id: Mapped[int | None] = mapped_column(ForeignKey("chores.id"), nullable=True)
    # Where the ballot card lives, so the dispatcher can update it when voting closes.
    channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    proposer: Mapped[Roommate] = relationship(lazy="joined")


class ProposalVote(Base):
    __tablename__ = "proposal_votes"
    __table_args__ = (UniqueConstraint("proposal_id", "roommate_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    proposal_id: Mapped[int] = mapped_column(ForeignKey("proposals.id", ondelete="CASCADE"), index=True)
    roommate_id: Mapped[int] = mapped_column(ForeignKey("roommates.id"))
    approve: Mapped[bool] = mapped_column(Boolean)
    difficulty: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 1–10, only on yes votes


class Dispute(Base):
    """One roommate flagging a closed call as not actually done."""

    __tablename__ = "disputes"
    __table_args__ = (UniqueConstraint("call_id", "roommate_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    call_id: Mapped[int] = mapped_column(ForeignKey("calls.id", ondelete="CASCADE"), index=True)
    roommate_id: Mapped[int] = mapped_column(ForeignKey("roommates.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
