"""Photo proof modes, disputes, and admin removal."""
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from dishpatch import services as svc
from dishpatch.models import Base, CallStatus, ProofMode

GUILD = 100
ALICE, BOB, CARL, DANA = 1, 2, 3, 4


@pytest_asyncio.fixture
async def s():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        await svc.setup_household(session, GUILD, channel_id=555)
        yield session
    await engine.dispose()


async def house(s, *users):
    for u in users:
        await svc.join(s, GUILD, u)


# ---------- proof modes ----------

async def test_default_is_optional_with_photo_bonus(s):
    await house(s, ALICE)
    await svc.add_chore(s, GUILD, "Dishes", 1, points=2)
    done = await svc.complete(s, GUILD, "Dishes", ALICE, has_proof=True)
    assert done.photo_bonus == svc.PHOTO_BONUS and done.points == 2 + svc.PHOTO_BONUS
    assert done.call.has_proof

    done = await svc.complete(s, GUILD, "Dishes", ALICE)  # no photo is fine in optional mode
    assert done.photo_bonus == 0 and done.points == 2


async def test_required_mode_blocks_closing_without_photo(s):
    await house(s, ALICE)
    await svc.set_proof_mode(s, GUILD, ProofMode.REQUIRED)
    await svc.add_chore(s, GUILD, "Bathroom", 7, points=5)
    with pytest.raises(svc.DishpatchError, match="needs photo proof"):
        await svc.complete(s, GUILD, "Bathroom", ALICE)
    done = await svc.complete(s, GUILD, "Bathroom", ALICE, has_proof=True)
    assert done.points == 5  # proof is the price of entry, no bonus


async def test_off_mode_gives_no_bonus(s):
    await house(s, ALICE)
    await svc.set_proof_mode(s, GUILD, ProofMode.OFF)
    await svc.add_chore(s, GUILD, "Trash", 3, points=1)
    done = await svc.complete(s, GUILD, "Trash", ALICE, has_proof=True)
    assert done.photo_bonus == 0


async def test_chore_override_beats_house_setting(s):
    await house(s, ALICE)
    await svc.add_chore(s, GUILD, "Bathroom", 7, points=5, proof_mode=ProofMode.REQUIRED)
    await svc.add_chore(s, GUILD, "Trash", 3, points=1)
    with pytest.raises(svc.DishpatchError):
        await svc.complete(s, GUILD, "Bathroom", ALICE)
    await svc.complete(s, GUILD, "Trash", ALICE)  # house is optional, so this is fine

    await svc.set_chore_proof(s, GUILD, "Bathroom", None)  # back to house default
    await svc.complete(s, GUILD, "Bathroom", ALICE)


async def test_close_button_respects_required_mode(s):
    await house(s, ALICE)
    _, call = await svc.add_chore(s, GUILD, "Bathroom", 7, points=5, proof_mode=ProofMode.REQUIRED)
    with pytest.raises(svc.DishpatchError, match="needs photo proof"):
        await svc.complete_call(s, GUILD, call.id, ALICE)


# ---------- disputes ----------

def test_disputes_needed():
    assert svc.disputes_needed(0) == 1
    assert svc.disputes_needed(1) == 1  # 2-person house: the other roommate decides
    assert svc.disputes_needed(2) == 1
    assert svc.disputes_needed(3) == 2
    assert svc.disputes_needed(10) == 2  # never more than 2


async def test_two_disputes_revoke_and_reopen_to_assignee(s):
    await house(s, ALICE, BOB, CARL, DANA)
    await svc.add_chore(s, GUILD, "Dishes", 2, points=3)  # dispatched to Alice
    done = await svc.complete(s, GUILD, "Dishes", ALICE, has_proof=True)
    assert done.next_call.assignee.user_id == BOB

    first = await svc.dispute(s, GUILD, done.call.id, BOB)
    assert (first.votes, first.needed, first.revoked) == (1, 2, False)

    second = await svc.dispute(s, GUILD, done.call.id, CARL)
    assert second.revoked
    assert done.call.status == CallStatus.REVOKED and done.call.points_awarded == 0
    assert done.next_call.status == CallStatus.CANCELLED  # Bob's turn is called off
    assert second.reopened.assignee.user_id == ALICE  # back to Alice
    assert (await svc.leaderboard(s, GUILD)) == []  # revoked points don't count

    # After Alice really does it, the rotation picks up with Bob again.
    redo = await svc.complete(s, GUILD, "Dishes", ALICE)
    assert redo.next_call.assignee.user_id == BOB


async def test_dispute_guards(s):
    await house(s, ALICE, BOB, CARL, DANA)
    await svc.add_chore(s, GUILD, "Dishes", 2, points=1)
    done = await svc.complete(s, GUILD, "Dishes", ALICE)

    with pytest.raises(svc.DishpatchError, match="your own"):
        await svc.dispute(s, GUILD, done.call.id, ALICE)
    await svc.dispute(s, GUILD, done.call.id, BOB)
    with pytest.raises(svc.DishpatchError, match="already disputed"):
        await svc.dispute(s, GUILD, done.call.id, BOB)
    with pytest.raises(svc.DishpatchError, match="Only closed"):
        await svc.dispute(s, GUILD, done.next_call.id, CARL)  # still open

    done.call.completed_at -= timedelta(hours=25)
    with pytest.raises(svc.DishpatchError, match="window has closed"):
        await svc.dispute(s, GUILD, done.call.id, CARL)


async def test_two_person_house_one_dispute_is_enough(s):
    await house(s, ALICE, BOB)
    await svc.add_chore(s, GUILD, "Dishes", 1, points=1)
    done = await svc.complete(s, GUILD, "Dishes", ALICE)
    result = await svc.dispute(s, GUILD, done.call.id, BOB)
    assert result.revoked and result.reopened.assignee.user_id == ALICE


async def test_cover_revoked_goes_back_to_original_assignee(s):
    await house(s, ALICE, BOB, CARL)
    await svc.add_chore(s, GUILD, "Dishes", 1, points=1)  # Alice's turn
    done = await svc.complete(s, GUILD, "Dishes", CARL)  # Carl claims he covered
    result = await svc.dispute(s, GUILD, done.call.id, BOB)  # 3 people: 1 dispute needed
    assert result.reopened.assignee.user_id == ALICE  # it was always Alice's chore


# ---------- admin removal ----------

async def test_admin_remove_revokes(s):
    await house(s, ALICE, BOB)
    await svc.add_chore(s, GUILD, "Dishes", 1, points=1)
    done = await svc.complete(s, GUILD, "Dishes", ALICE, has_proof=True)
    call, reopened = await svc.admin_remove(s, GUILD, done.call.id)
    assert call.status == CallStatus.REVOKED and reopened.assignee.user_id == ALICE
    with pytest.raises(svc.DishpatchError, match="already revoked"):
        await svc.admin_remove(s, GUILD, done.call.id)
