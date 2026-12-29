from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from dishpatch import services as svc
from dishpatch.models import Base, CallStatus, utcnow

GUILD = 100
ALICE, BOB, CARL = 1, 2, 3


@pytest_asyncio.fixture
async def s():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        await svc.setup_household(session, GUILD, channel_id=555)
        yield session
    await engine.dispose()


async def test_requires_setup(s):
    with pytest.raises(svc.DishpatchError):
        await svc.join(s, guild_id=999, user_id=ALICE)


async def test_chore_added_before_anyone_joins_gets_dispatched_on_join(s):
    _, call = await svc.add_chore(s, GUILD, "Dishes", every_days=2, points=1)
    assert call is None
    created = await svc.join(s, GUILD, ALICE)
    assert len(created) == 1 and created[0].assignee.user_id == ALICE


async def test_rotation_moves_through_roommates(s):
    for u in (ALICE, BOB, CARL):
        await svc.join(s, GUILD, u)
    _, call = await svc.add_chore(s, GUILD, "Trash", every_days=3, points=2)
    assert call.assignee.user_id == ALICE

    done = await svc.complete(s, GUILD, "trash", ALICE)  # case-insensitive
    assert done.points == 2 and done.covered_for is None
    assert done.next_call.assignee.user_id == BOB

    done = await svc.complete(s, GUILD, "Trash", BOB)
    assert done.next_call.assignee.user_id == CARL


async def test_covering_earns_bonus_and_keeps_rotation(s):
    for u in (ALICE, BOB, CARL):
        await svc.join(s, GUILD, u)
    await svc.add_chore(s, GUILD, "Dishes", every_days=1, points=1)  # dispatched to Alice

    done = await svc.complete(s, GUILD, "Dishes", CARL)  # Carl covers for Alice
    assert done.covered_for.user_id == ALICE
    assert done.points == 1 + svc.COVER_BONUS
    assert done.next_call.assignee.user_id == BOB  # follows Alice, not Carl

    board = await svc.leaderboard(s, GUILD)
    assert board[0] == (CARL, 2, 1)


async def test_leave_hands_off_open_calls(s):
    await svc.join(s, GUILD, ALICE)
    await svc.join(s, GUILD, BOB)
    await svc.add_chore(s, GUILD, "Vacuum", every_days=7, points=3)  # Alice
    handed = await svc.leave(s, GUILD, ALICE)
    assert [c.assignee.user_id for c in handed] == [BOB]


async def test_sweep_reminds_once_then_passes_call_on(s):
    await svc.join(s, GUILD, ALICE)
    await svc.join(s, GUILD, BOB)
    _, call = await svc.add_chore(s, GUILD, "Bathroom", every_days=7, points=3)
    grace = timedelta(hours=24)

    events = await svc.sweep(s, call.due_at + timedelta(minutes=1), grace)
    assert [e.kind for e in events] == ["reminder"]
    assert await svc.sweep(s, call.due_at + timedelta(hours=2), grace) == []  # no double ping

    events = await svc.sweep(s, call.due_at + grace, grace)
    assert events[0].kind == "missed"
    assert call.status == CallStatus.MISSED
    assert events[0].next_call.assignee.user_id == BOB


async def test_close_button_closes_only_open_calls(s):
    await svc.join(s, GUILD, ALICE)
    await svc.join(s, GUILD, BOB)
    _, call = await svc.add_chore(s, GUILD, "Dishes", every_days=1, points=1)

    done = await svc.complete_call(s, GUILD, call.id, ALICE)
    assert done.next_call.assignee.user_id == BOB
    with pytest.raises(svc.DishpatchError, match="already closed"):
        await svc.complete_call(s, GUILD, call.id, BOB)  # old card's button pressed again
    with pytest.raises(svc.DishpatchError):
        await svc.complete_call(s, guild_id=999, call_id=done.next_call.id, user_id=BOB)  # other server


async def test_duplicate_and_invalid_chores(s):
    await svc.add_chore(s, GUILD, "Dishes", 2, 1)
    with pytest.raises(svc.DishpatchError):
        await svc.add_chore(s, GUILD, "dishes", 2, 1)
    with pytest.raises(svc.DishpatchError):
        await svc.add_chore(s, GUILD, "Mop", 0, 1)


async def test_open_calls_sorted_by_due(s):
    await svc.join(s, GUILD, ALICE)
    await svc.add_chore(s, GUILD, "Weekly", 7, 1)
    await svc.add_chore(s, GUILD, "Daily", 1, 1)
    calls = await svc.open_calls(s, GUILD)
    assert [c.chore.name for c in calls] == ["Daily", "Weekly"]
    assert all(c.due_at > utcnow() for c in calls)
