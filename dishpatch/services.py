"""Business logic. Cogs call these; nothing here imports discord, so it is all unit-testable."""
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Call, CallStatus, Chore, Household, Roommate, utcnow
from .rotation import next_in_rotation

COVER_BONUS = 1  # extra point for doing a chore that was dispatched to someone else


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


async def add_chore(s: AsyncSession, guild_id: int, name: str, every_days: int, points: int) -> tuple[Chore, Call | None]:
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

    chore = Chore(guild_id=guild_id, name=name, every_days=every_days, points=points)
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


@dataclass
class Completion:
    call: Call
    covered_for: Roommate | None  # set when someone did a chore that wasn't theirs
    points: int
    next_call: Call | None


async def complete(s: AsyncSession, guild_id: int, chore_name: str, user_id: int) -> Completion:
    """Mark a chore's open call done. Anyone on the roster can do it; covering for someone earns a bonus."""
    mate = await get_roommate(s, guild_id, user_id)
    if mate is None or not mate.active:
        raise DishpatchError("Join the rotation with `/join` first.")
    chore = await get_chore(s, guild_id, chore_name)
    if chore is None:
        raise DishpatchError(f"No chore called **{chore_name}**.")
    call = await open_call_for(s, chore.id)
    if call is None:
        raise DishpatchError(f"**{chore.name}** has no open call right now.")

    covered_for = call.assignee if call.assignee_id != mate.id else None
    points = chore.points + (COVER_BONUS if covered_for else 0)

    call.status = CallStatus.DONE
    call.completed_at = utcnow()
    call.completed_by_id = mate.id
    call.points_awarded = points
    await s.flush()

    # The rotation continues from whoever it was dispatched to, so covering doesn't skip your own turn.
    next_call = await dispatch(s, chore, call.assignee_id, utcnow() + timedelta(days=chore.every_days))
    return Completion(call=call, covered_for=covered_for, points=points, next_call=next_call)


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
