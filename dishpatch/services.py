"""Business logic. Cogs call these; nothing here imports discord, so it is all unit-testable."""
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .models import Call, CallStatus, Chore, Dispute, Household, ProofMode, Roommate, utcnow
from .rotation import next_in_rotation

COVER_BONUS = 1  # extra point for doing a chore that was dispatched to someone else
PHOTO_BONUS = 1  # extra point for attaching photo proof (in optional mode)


class DishpatchError(Exception):
    """A user-facing error. The message is shown back in Discord."""


# ---------- households and roommates ----------

async def get_household(s: AsyncSession, guild_id: int) -> Household | None:
    return await s.get(Household, guild_id)


async def require_household(s: AsyncSession, guild_id: int) -> Household:
    house = await get_household(s, guild_id)
    if house is None:
        raise DishpatchError("This server isn't set up yet. An admin needs to run `/setup` first.")
    return house


async def setup_household(s: AsyncSession, guild_id: int, channel_id: int) -> Household:
    house = await get_household(s, guild_id)
    if house is None:
        house = Household(guild_id=guild_id, dispatch_channel_id=channel_id)
        s.add(house)
    else:
        house.dispatch_channel_id = channel_id
    await s.flush()
    return house


async def get_roommate(s: AsyncSession, guild_id: int, user_id: int) -> Roommate | None:
    return await s.scalar(select(Roommate).where(Roommate.guild_id == guild_id, Roommate.user_id == user_id))


async def roster(s: AsyncSession, guild_id: int) -> list[Roommate]:
    rows = await s.scalars(
        select(Roommate).where(Roommate.guild_id == guild_id, Roommate.active.is_(True)).order_by(Roommate.id)
    )
    return list(rows)


async def join(s: AsyncSession, guild_id: int, user_id: int) -> list[Call]:
    """Add someone to the rotation. Returns any calls that got dispatched because of it."""
    await require_household(s, guild_id)
    mate = await get_roommate(s, guild_id, user_id)
    if mate and mate.active:
        raise DishpatchError("You're already on the roster.")
    if mate:
        mate.active = True
    else:
        s.add(Roommate(guild_id=guild_id, user_id=user_id))
    await s.flush()
    return await dispatch_unassigned(s, guild_id)


async def leave(s: AsyncSession, guild_id: int, user_id: int) -> list[Call]:
    """Take someone out of the rotation and hand their open calls to the next person."""
    mate = await get_roommate(s, guild_id, user_id)
    if mate is None or not mate.active:
        raise DishpatchError("You're not on the roster.")
    mate.active = False
    await s.flush()

    handed_off: list[Call] = []
    open_calls = await s.scalars(select(Call).where(Call.assignee_id == mate.id, Call.status == CallStatus.OPEN))
    for call in open_calls:
        nxt = next_in_rotation([r.id for r in await roster(s, guild_id)], mate.id)
        if nxt is None:
            call.status = CallStatus.MISSED  # house is empty; park it
            continue
        call.assignee_id = nxt
        call.reminded = False
        handed_off.append(call)
    await s.flush()
    for call in handed_off:
        await s.refresh(call)  # reload the new assignee relationship
    return handed_off


# ---------- chores and calls ----------

async def get_chore(s: AsyncSession, guild_id: int, name: str) -> Chore | None:
    return await s.scalar(
        select(Chore).where(
            Chore.guild_id == guild_id, func.lower(Chore.name) == name.strip().lower(), Chore.active.is_(True)
        )
    )


async def open_call_for(s: AsyncSession, chore_id: int) -> Call | None:
    return await s.scalar(select(Call).where(Call.chore_id == chore_id, Call.status == CallStatus.OPEN))


async def last_assignee(s: AsyncSession, chore_id: int) -> int | None:
    return await s.scalar(select(Call.assignee_id).where(Call.chore_id == chore_id).order_by(Call.id.desc()).limit(1))


async def dispatch(s: AsyncSession, chore: Chore, after: int | None, due_at: datetime) -> Call | None:
    """Create the next call for a chore, going to whoever follows `after` in the rotation."""
    nxt = next_in_rotation([r.id for r in await roster(s, chore.guild_id)], after)
    if nxt is None:
        return None
    call = Call(chore_id=chore.id, assignee_id=nxt, due_at=due_at)
    s.add(call)
    await s.flush()
    await s.refresh(call)
    return call


async def dispatch_unassigned(s: AsyncSession, guild_id: int) -> list[Call]:
    """Give every active chore without an open call a new one (e.g. after the first person joins)."""
    created = []
    chores = await s.scalars(select(Chore).where(Chore.guild_id == guild_id, Chore.active.is_(True)))
    for chore in chores:
        if await open_call_for(s, chore.id) is None:
            call = await dispatch(s, chore, await last_assignee(s, chore.id), utcnow() + timedelta(days=chore.every_days))
            if call:
                created.append(call)
    return created


async def add_chore(
    s: AsyncSession, guild_id: int, name: str, every_days: int, points: int, proof_mode: ProofMode | None = None
) -> tuple[Chore, Call | None]:
    await require_household(s, guild_id)
    name = name.strip()
    if not name:
        raise DishpatchError("Give the chore a name.")
    if every_days < 1:
        raise DishpatchError("`every_days` has to be at least 1.")
    if points < 1:
        raise DishpatchError("`points` has to be at least 1.")
    if await get_chore(s, guild_id, name):
        raise DishpatchError(f"There's already a chore called **{name}**.")

    chore = Chore(guild_id=guild_id, name=name, every_days=every_days, points=points, proof_mode=proof_mode)
    s.add(chore)
    await s.flush()
    call = await dispatch(s, chore, None, utcnow() + timedelta(days=every_days))
    return chore, call


async def remove_chore(s: AsyncSession, guild_id: int, name: str) -> Chore:
    chore = await get_chore(s, guild_id, name)
    if chore is None:
        raise DishpatchError(f"No chore called **{name}**.")
    chore.active = False
    call = await open_call_for(s, chore.id)
    if call:
        call.status = CallStatus.MISSED
    await s.flush()
    return chore


async def set_proof_mode(s: AsyncSession, guild_id: int, mode: ProofMode) -> Household:
    house = await require_household(s, guild_id)
    house.proof_mode = mode
    await s.flush()
    return house


async def set_chore_proof(s: AsyncSession, guild_id: int, name: str, mode: ProofMode | None) -> Chore:
    """Override photo proof for one chore. None = follow the house setting."""
    chore = await get_chore(s, guild_id, name)
    if chore is None:
        raise DishpatchError(f"No chore called **{name}**.")
    chore.proof_mode = mode
    await s.flush()
    return chore


async def effective_proof_mode(s: AsyncSession, chore: Chore) -> ProofMode:
    if chore.proof_mode is not None:
        return chore.proof_mode
    house = await get_household(s, chore.guild_id)
    return house.proof_mode if house else ProofMode.OPTIONAL


@dataclass
class Completion:
    call: Call
    covered_for: Roommate | None  # set when someone did a chore that wasn't theirs
    points: int
    next_call: Call | None
    photo_bonus: int = 0


async def _require_responder(s: AsyncSession, guild_id: int, user_id: int) -> Roommate:
    mate = await get_roommate(s, guild_id, user_id)
    if mate is None or not mate.active:
        raise DishpatchError("Join the rotation with `/join` first.")
    return mate


async def complete(
    s: AsyncSession, guild_id: int, chore_name: str, user_id: int, has_proof: bool = False
) -> Completion:
    """Mark a chore's open call done (used by /done). Anyone on the roster can do it."""
    mate = await _require_responder(s, guild_id, user_id)
    chore = await get_chore(s, guild_id, chore_name)
    if chore is None:
        raise DishpatchError(f"No chore called **{chore_name}**.")
    call = await open_call_for(s, chore.id)
    if call is None:
        raise DishpatchError(f"**{chore.name}** has no open call right now.")
    return await _close(s, call, chore, mate, has_proof)


async def complete_call(
    s: AsyncSession, guild_id: int, call_id: int, user_id: int, has_proof: bool = False
) -> Completion:
    """Close a specific call (used by the ✅ button on a dispatch card)."""
    mate = await _require_responder(s, guild_id, user_id)
    call = await _get_call(s, guild_id, call_id)
    if call.status != CallStatus.OPEN:
        raise DishpatchError(f"This **{call.chore.name}** call is already closed.")
    return await _close(s, call, call.chore, mate, has_proof)


async def _get_call(s: AsyncSession, guild_id: int, call_id: int) -> Call:
    call = await s.get(Call, call_id)
    if call is None or call.chore.guild_id != guild_id:
        raise DishpatchError("That call doesn't exist anymore.")
    return call


async def _close(s: AsyncSession, call: Call, chore: Chore, mate: Roommate, has_proof: bool) -> Completion:
    """Covering for someone earns a bonus point; so does photo proof in optional mode."""
    mode = await effective_proof_mode(s, chore)
    if mode == ProofMode.REQUIRED and not has_proof:
        raise DishpatchError(
            f"📸 **{chore.name}** needs photo proof. Run `/done chore:{chore.name}` and attach a photo in `proof`."
        )
    covered_for = call.assignee if call.assignee_id != mate.id else None
    photo_bonus = PHOTO_BONUS if has_proof and mode == ProofMode.OPTIONAL else 0
    points = chore.points + (COVER_BONUS if covered_for else 0) + photo_bonus

    call.status = CallStatus.DONE
    call.completed_at = utcnow()
    call.completed_by_id = mate.id
    call.points_awarded = points
    call.has_proof = has_proof
    await s.flush()

    # The rotation continues from whoever it was dispatched to, so covering doesn't skip your own turn.
    next_call = await dispatch(s, chore, call.assignee_id, utcnow() + timedelta(days=chore.every_days))
    return Completion(call=call, covered_for=covered_for, points=points, next_call=next_call, photo_bonus=photo_bonus)


# ---------- disputes and moderation ----------

def disputes_needed(other_roommates: int) -> int:
    """2 disputes, or half the house (rounded up) when the house is small. Never less than 1."""
    return min(2, max(1, math.ceil(other_roommates / 2)))


@dataclass
class DisputeResult:
    call: Call
    votes: int
    needed: int
    revoked: bool
    reopened: Call | None


async def dispute(s: AsyncSession, guild_id: int, call_id: int, user_id: int) -> DisputeResult:
    """A roommate flags a closed call. Enough flags within the window revoke it."""
    mate = await _require_responder(s, guild_id, user_id)
    call = await _get_call(s, guild_id, call_id)
    if call.status == CallStatus.REVOKED:
        raise DishpatchError("This call was already revoked.")
    if call.status != CallStatus.DONE:
        raise DishpatchError("Only closed calls can be disputed.")
    if call.completed_by_id == mate.id:
        raise DishpatchError("You can't dispute your own call. Nice try. 😏")
    if utcnow() > call.completed_at + timedelta(hours=settings.dispute_hours):
        raise DishpatchError(f"The {settings.dispute_hours}h dispute window has closed. This call is verified. ✅")
    already = await s.scalar(select(Dispute).where(Dispute.call_id == call.id, Dispute.roommate_id == mate.id))
    if already:
        raise DishpatchError("You already disputed this one.")

    s.add(Dispute(call_id=call.id, roommate_id=mate.id))
    await s.flush()
    votes = await s.scalar(select(func.count(Dispute.id)).where(Dispute.call_id == call.id))
    others = sum(1 for r in await roster(s, guild_id) if r.id != call.completed_by_id)
    needed = disputes_needed(others)

    reopened = None
    revoked = votes >= needed
    if revoked:
        reopened = await _revoke(s, call)
    return DisputeResult(call=call, votes=votes, needed=needed, revoked=revoked, reopened=reopened)


async def admin_remove(s: AsyncSession, guild_id: int, call_id: int) -> tuple[Call, Call | None]:
    """An admin removes a completion (e.g. an inappropriate photo). Revokes it like a dispute would."""
    call = await _get_call(s, guild_id, call_id)
    if call.status == CallStatus.REVOKED:
        raise DishpatchError("This call was already revoked.")
    if call.status != CallStatus.DONE:
        raise DishpatchError("Only closed calls can be removed.")
    return call, await _revoke(s, call)


async def _revoke(s: AsyncSession, call: Call) -> Call | None:
    """Take the points back and hand the chore back to whoever it was dispatched to."""
    call.status = CallStatus.REVOKED
    call.points_awarded = 0
    current = await open_call_for(s, call.chore_id)
    if current:
        current.status = CallStatus.CANCELLED
    await s.flush()
    if not call.chore.active:
        return None
    reopened = Call(chore_id=call.chore_id, assignee_id=call.assignee_id, due_at=utcnow() + timedelta(days=1))
    s.add(reopened)
    await s.flush()
    await s.refresh(reopened)
    return reopened


async def open_calls(s: AsyncSession, guild_id: int) -> list[Call]:
    rows = await s.scalars(
        select(Call).join(Chore).where(Chore.guild_id == guild_id, Call.status == CallStatus.OPEN).order_by(Call.due_at)
    )
    return list(rows.unique())


async def leaderboard(s: AsyncSession, guild_id: int, days: int = 7) -> list[tuple[int, int, int]]:
    """Rows of (user_id, points, chores_done) over the last `days`, best first."""
    since = utcnow() - timedelta(days=days)
    rows = await s.execute(
        select(Roommate.user_id, func.sum(Call.points_awarded), func.count(Call.id))
        .join(Call, Call.completed_by_id == Roommate.id)
        .where(Roommate.guild_id == guild_id, Call.status == CallStatus.DONE, Call.completed_at >= since)
        .group_by(Roommate.user_id)
        .order_by(func.sum(Call.points_awarded).desc())
    )
    return [(uid, int(pts), int(n)) for uid, pts, n in rows]


# ---------- the dispatcher loop ----------

@dataclass
class DispatchEvent:
    kind: str  # "reminder" or "missed"
    guild_id: int
    call: Call
    next_call: Call | None = None


async def sweep(s: AsyncSession, now: datetime, grace: timedelta) -> list[DispatchEvent]:
    """Find overdue calls: ping the assignee once, then pass the call on after the grace period."""
    events: list[DispatchEvent] = []
    overdue = (await s.scalars(select(Call).where(Call.status == CallStatus.OPEN, Call.due_at <= now))).unique()
    for call in overdue:
        chore = call.chore
        if now >= call.due_at + grace:
            call.status = CallStatus.MISSED
            await s.flush()
            nxt = await dispatch(s, chore, call.assignee_id, now + timedelta(days=1))
            events.append(DispatchEvent("missed", chore.guild_id, call, nxt))
        elif not call.reminded:
            call.reminded = True
            events.append(DispatchEvent("reminder", chore.guild_id, call))
    await s.flush()
    return events
