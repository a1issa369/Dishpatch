"""House rules: chore proposals, votes, and hazard pay.

Democratic mode: anyone can propose a chore. Voting yes means rating its difficulty
from 1 to 10, and the chore's points become the median rating, so one extreme vote
can't drag it around. A proposal passes as soon as a majority of the roster votes yes.
If voting closes before that, it passes when yes votes outnumber no votes. Admins keep
a veto against trolling but can't force a chore through alone.

Hazard pay: points come from votes, but behavior is better evidence. A chore that keeps
getting missed or covered gains a point each review period until people stop dodging it.
"""
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .models import (
    Call,
    CallStatus,
    Chore,
    Household,
    Proposal,
    ProposalStatus,
    ProposalVote,
    ProofMode,
    RulesMode,
    utcnow,
)
from .services import DishpatchError, _require_responder, add_chore, get_chore, require_household, roster

MAX_POINTS = 10


# ---------- settings ----------

async def update_settings(
    s: AsyncSession,
    guild_id: int,
    proof: ProofMode | None = None,
    rules: RulesMode | None = None,
    hazard_pay: bool | None = None,
) -> Household:
    house = await require_household(s, guild_id)
    if proof is not None:
        house.proof_mode = proof
    if rules is not None:
        house.rules_mode = rules
    if hazard_pay is not None:
        house.hazard_pay = hazard_pay
    await s.flush()
    return house


# ---------- proposals and votes ----------

def majority(roster_size: int) -> int:
    return roster_size // 2 + 1


def median_points(difficulties: list[int]) -> int:
    """Median rating, rounding halves up (so ratings of 2 and 5 give 4), clamped to 1–10."""
    if not difficulties:
        return 1
    return max(1, min(MAX_POINTS, math.floor(median(difficulties) + 0.5)))


@dataclass
class Tally:
    proposal: Proposal
    yes: int
    no: int
    needed: int
    roster_size: int
    ratings: list[int] = field(default_factory=list)
    chore: Chore | None = None
    call: Call | None = None

    @property
    def status(self) -> ProposalStatus:
        return self.proposal.status

    @property
    def points(self) -> int | None:
        return self.chore.points if self.chore else None


def _check_difficulty(difficulty: int) -> None:
    if not 1 <= difficulty <= MAX_POINTS:
        raise DishpatchError("Difficulty has to be between 1 and 10.")


async def open_proposal_named(s: AsyncSession, guild_id: int, name: str) -> Proposal | None:
    return await s.scalar(
        select(Proposal).where(
            Proposal.guild_id == guild_id,
            Proposal.status == ProposalStatus.OPEN,
            func.lower(Proposal.name) == name.strip().lower(),
        )
    )


async def propose_chore(
    s: AsyncSession,
    guild_id: int,
    user_id: int,
    name: str,
    every_days: int,
    difficulty: int,
    proof_mode: ProofMode | None = None,
) -> Tally:
    """Put a chore up for a vote. The proposer's own rating counts as the first yes vote."""
    await require_household(s, guild_id)
    mate = await _require_responder(s, guild_id, user_id)
    name = name.strip()
    if not name:
        raise DishpatchError("Give the chore a name.")
    if every_days < 1:
        raise DishpatchError("`every_days` has to be at least 1.")
    _check_difficulty(difficulty)
    if await get_chore(s, guild_id, name):
        raise DishpatchError(f"There's already a chore called **{name}**.")
    if await open_proposal_named(s, guild_id, name):
        raise DishpatchError(f"**{name}** is already up for a vote.")

    proposal = Proposal(
        guild_id=guild_id,
        proposer_id=mate.id,
        name=name,
        every_days=every_days,
        proof_mode=proof_mode,
        closes_at=utcnow() + timedelta(hours=settings.proposal_hours),
    )
    s.add(proposal)
    await s.flush()
    s.add(ProposalVote(proposal_id=proposal.id, roommate_id=mate.id, approve=True, difficulty=difficulty))
    await s.flush()
    await s.refresh(proposal)
    return await tally(s, proposal)


async def _get_proposal(s: AsyncSession, guild_id: int, proposal_id: int) -> Proposal:
    proposal = await s.get(Proposal, proposal_id)
    if proposal is None or proposal.guild_id != guild_id:
        raise DishpatchError("That proposal doesn't exist anymore.")
    return proposal


async def vote(
    s: AsyncSession, guild_id: int, proposal_id: int, user_id: int, approve: bool, difficulty: int | None = None
) -> Tally:
    """Vote yes (with a difficulty rating) or no. You can change your vote until it closes."""
    mate = await _require_responder(s, guild_id, user_id)
    proposal = await _get_proposal(s, guild_id, proposal_id)
    if proposal.status != ProposalStatus.OPEN:
        raise DishpatchError(f"Voting on **{proposal.name}** is closed ({proposal.status.value}).")
    if utcnow() >= proposal.closes_at:
        raise DishpatchError("Voting has closed. Results will be posted shortly.")
    if approve:
        if difficulty is None:
            raise DishpatchError("Pick a difficulty to vote yes.")
        _check_difficulty(difficulty)
    else:
        difficulty = None

    existing = await s.scalar(
        select(ProposalVote).where(ProposalVote.proposal_id == proposal.id, ProposalVote.roommate_id == mate.id)
    )
    if existing:
        existing.approve, existing.difficulty = approve, difficulty
    else:
        s.add(ProposalVote(proposal_id=proposal.id, roommate_id=mate.id, approve=approve, difficulty=difficulty))
    await s.flush()
    return await tally(s, proposal)


async def tally(s: AsyncSession, proposal: Proposal, final: bool = False) -> Tally:
    """Count votes from people still on the roster and decide the outcome if it's settled."""
    active = {r.id for r in await roster(s, proposal.guild_id)}
    votes = [
        v
        for v in await s.scalars(select(ProposalVote).where(ProposalVote.proposal_id == proposal.id))
        if v.roommate_id in active
    ]
    yes = [v for v in votes if v.approve]
    no = [v for v in votes if not v.approve]
    ratings = sorted(v.difficulty for v in yes if v.difficulty is not None)
    result = Tally(proposal, len(yes), len(no), majority(len(active)), len(active), ratings)

    if proposal.status != ProposalStatus.OPEN:
        return result
    if result.yes >= result.needed or (final and result.yes > result.no):
        await _pass(s, result)
    elif result.no >= result.needed or final:
        proposal.status = ProposalStatus.REJECTED
        await s.flush()
    return result


async def _pass(s: AsyncSession, result: Tally) -> None:
    p = result.proposal
    if await get_chore(s, p.guild_id, p.name):  # someone added it another way meanwhile
        p.status = ProposalStatus.REJECTED
        await s.flush()
        return
    chore, call = await add_chore(s, p.guild_id, p.name, p.every_days, median_points(result.ratings), p.proof_mode)
    p.status = ProposalStatus.PASSED
    p.chore_id = chore.id
    await s.flush()
    result.chore, result.call = chore, call


async def veto(s: AsyncSession, guild_id: int, proposal_id: int) -> Proposal:
    proposal = await _get_proposal(s, guild_id, proposal_id)
    if proposal.status != ProposalStatus.OPEN:
        raise DishpatchError(f"Voting on **{proposal.name}** is already closed.")
    proposal.status = ProposalStatus.VETOED
    await s.flush()
    return proposal


async def attach_ballot(s: AsyncSession, proposal_id: int, channel_id: int, message_id: int) -> None:
    proposal = await s.get(Proposal, proposal_id)
    if proposal:
        proposal.channel_id, proposal.message_id = channel_id, message_id
        await s.flush()


async def close_expired(s: AsyncSession, now: datetime) -> list[Tally]:
    """Final tally for every proposal whose voting window ended."""
    due = await s.scalars(select(Proposal).where(Proposal.status == ProposalStatus.OPEN, Proposal.closes_at <= now))
    return [await tally(s, p, final=True) for p in list(due.unique())]


# ---------- hazard pay ----------

@dataclass
class HazardBump:
    chore: Chore
    old: int
    new: int
    dodged: int


async def hazard_review(s: AsyncSession, now: datetime) -> list[HazardBump]:
    """Once per period, give +1 point to every chore that got missed or covered during it."""
    period = timedelta(days=settings.hazard_days)
    bumps: list[HazardBump] = []
    chores = await s.scalars(
        select(Chore).join(Household).where(Chore.active.is_(True), Household.hazard_pay.is_(True))
    )
    for chore in list(chores):
        since = chore.hazard_checked_at or chore.created_at
        if now - since < period:
            continue
        dodged = len(
            list(
                await s.scalars(
                    select(Call.id).where(
                        Call.chore_id == chore.id,
                        or_(
                            and_(Call.status == CallStatus.MISSED, Call.due_at >= since, Call.due_at < now),
                            and_(
                                Call.status == CallStatus.DONE,
                                Call.completed_by_id != Call.assignee_id,
                                Call.completed_at >= since,
                                Call.completed_at < now,
                            ),
                        ),
                    )
                )
            )
        )
        chore.hazard_checked_at = now
        if dodged and chore.points < MAX_POINTS:
            old = chore.points
            chore.points += 1
            chore.hazard_bonus += 1
            bumps.append(HazardBump(chore, old, chore.points, dodged))
    await s.flush()
    return bumps
