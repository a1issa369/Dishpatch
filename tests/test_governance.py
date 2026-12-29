"""Proposals, voting, median points, vetoes, hazard pay, and the schema upgrader."""
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from dishpatch import governance as gov
from dishpatch import services as svc
from dishpatch.db import migrate
from dishpatch.models import Base, Household, ProposalStatus, RulesMode, utcnow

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


# ---------- math ----------

def test_majority():
    assert [gov.majority(n) for n in (1, 2, 3, 4, 5)] == [1, 2, 2, 3, 3]


def test_median_points_resists_outliers_and_rounds_half_up():
    assert gov.median_points([3, 4, 10]) == 4  # one "10" doesn't drag it up
    assert gov.median_points([1, 5, 5, 5]) == 5
    assert gov.median_points([2, 5]) == 4  # 3.5 rounds up
    assert gov.median_points([]) == 1


# ---------- proposals ----------

async def test_default_rules_are_democratic(s):
    assert (await s.get(Household, GUILD)).rules_mode == RulesMode.DEMOCRATIC


async def test_proposal_passes_on_majority_with_median_points(s):
    await house(s, ALICE, BOB, CARL, DANA)  # majority = 3
    t = await gov.propose_chore(s, GUILD, ALICE, "Bathroom", 7, difficulty=9)
    assert t.status == ProposalStatus.OPEN and (t.yes, t.needed) == (1, 3)

    t = await gov.vote(s, GUILD, t.proposal.id, BOB, approve=True, difficulty=6)
    assert t.status == ProposalStatus.OPEN
    t = await gov.vote(s, GUILD, t.proposal.id, CARL, approve=True, difficulty=7)
    assert t.status == ProposalStatus.PASSED
    assert t.points == 7  # median of 6, 7, 9
    assert t.call.assignee.user_id == ALICE  # first call goes out right away
    assert await svc.get_chore(s, GUILD, "bathroom")


async def test_majority_no_rejects(s):
    await house(s, ALICE, BOB, CARL)  # majority = 2
    t = await gov.propose_chore(s, GUILD, ALICE, "Ironing", 1, difficulty=2)
    t = await gov.vote(s, GUILD, t.proposal.id, BOB, approve=False)
    assert t.status == ProposalStatus.OPEN
    t = await gov.vote(s, GUILD, t.proposal.id, CARL, approve=False)
    assert t.status == ProposalStatus.REJECTED
    assert await svc.get_chore(s, GUILD, "Ironing") is None


async def test_solo_house_passes_immediately(s):
    await house(s, ALICE)
    t = await gov.propose_chore(s, GUILD, ALICE, "Dishes", 1, difficulty=3)
    assert t.status == ProposalStatus.PASSED and t.points == 3


async def test_changing_your_vote(s):
    await house(s, ALICE, BOB, CARL, DANA)
    t = await gov.propose_chore(s, GUILD, ALICE, "Trash", 3, difficulty=2)
    await gov.vote(s, GUILD, t.proposal.id, BOB, approve=False)
    t = await gov.vote(s, GUILD, t.proposal.id, BOB, approve=True, difficulty=4)  # changed mind
    assert (t.yes, t.no, t.ratings) == (2, 0, [2, 4])


async def test_deadline_passes_if_more_yes_than_no(s):
    await house(s, ALICE, BOB, CARL, DANA)  # 2 roommates never vote
    t = await gov.propose_chore(s, GUILD, ALICE, "Mop", 7, difficulty=4)
    await gov.vote(s, GUILD, t.proposal.id, BOB, approve=True, difficulty=6)
    results = await gov.close_expired(s, t.proposal.closes_at + timedelta(seconds=1))
    assert results[0].status == ProposalStatus.PASSED and results[0].points == 5  # median of 4, 6


async def test_deadline_tie_is_rejected(s):
    await house(s, ALICE, BOB, CARL, DANA)
    t = await gov.propose_chore(s, GUILD, ALICE, "Mop", 7, difficulty=4)
    await gov.vote(s, GUILD, t.proposal.id, BOB, approve=False)
    results = await gov.close_expired(s, t.proposal.closes_at + timedelta(seconds=1))
    assert results[0].status == ProposalStatus.REJECTED


async def test_people_who_left_dont_count(s):
    await house(s, ALICE, BOB, CARL)  # majority = 2
    t = await gov.propose_chore(s, GUILD, ALICE, "Fridge", 14, difficulty=5)
    await svc.leave(s, GUILD, ALICE)  # now 2 roommates, majority = 2, Alice's vote is gone
    t = await gov.vote(s, GUILD, t.proposal.id, BOB, approve=True, difficulty=5)
    assert t.status == ProposalStatus.OPEN and (t.yes, t.needed) == (1, 2)


async def test_veto_and_closed_voting(s):
    await house(s, ALICE, BOB, CARL)
    t = await gov.propose_chore(s, GUILD, ALICE, "Ironing", 1, difficulty=2)
    await gov.veto(s, GUILD, t.proposal.id)
    with pytest.raises(svc.DishpatchError, match="closed"):
        await gov.vote(s, GUILD, t.proposal.id, BOB, approve=True, difficulty=3)
    with pytest.raises(svc.DishpatchError, match="already closed"):
        await gov.veto(s, GUILD, t.proposal.id)


async def test_proposal_guards(s):
    await house(s, ALICE, BOB, CARL)
    await gov.propose_chore(s, GUILD, ALICE, "Dishes", 1, difficulty=2)
    with pytest.raises(svc.DishpatchError, match="already up for a vote"):
        await gov.propose_chore(s, GUILD, BOB, "dishes", 1, difficulty=2)
    with pytest.raises(svc.DishpatchError, match="between 1 and 10"):
        await gov.propose_chore(s, GUILD, BOB, "Mop", 1, difficulty=11)
    with pytest.raises(svc.DishpatchError, match="/join"):
        await gov.propose_chore(s, GUILD, 99, "Mop", 1, difficulty=2)  # not on the roster
    t = await gov.propose_chore(s, GUILD, ALICE, "Mop", 1, difficulty=2)
    with pytest.raises(svc.DishpatchError, match="Pick a difficulty"):
        await gov.vote(s, GUILD, t.proposal.id, BOB, approve=True)


# ---------- hazard pay ----------

async def age_chore(s, name, days):
    chore = await svc.get_chore(s, GUILD, name)
    chore.created_at -= timedelta(days=days)
    return chore


async def test_dodged_chore_gets_hazard_pay(s):
    await house(s, ALICE, BOB, CARL)
    _, call = await svc.add_chore(s, GUILD, "Bathroom", 7, points=5)  # Alice's turn
    await svc.complete(s, GUILD, "Bathroom", CARL)  # Carl covers: Alice dodged it
    chore = await age_chore(s, "Bathroom", 8)

    bumps = await gov.hazard_review(s, utcnow())
    assert [(b.old, b.new, b.dodged) for b in bumps] == [(5, 6, 1)]
    assert chore.hazard_bonus == 1
    assert await gov.hazard_review(s, utcnow()) == []  # not again until the next period


async def test_chores_people_do_get_no_hazard_pay(s):
    await house(s, ALICE, BOB)
    await svc.add_chore(s, GUILD, "Dishes", 1, points=2)
    await svc.complete(s, GUILD, "Dishes", ALICE)  # done by the right person
    await age_chore(s, "Dishes", 8)
    assert await gov.hazard_review(s, utcnow()) == []


async def test_missed_calls_count_and_hazard_pay_caps_at_10(s):
    await house(s, ALICE, BOB)
    _, call = await svc.add_chore(s, GUILD, "Grill", 1, points=10)
    await svc.sweep(s, call.due_at + timedelta(hours=25), timedelta(hours=24))  # missed
    await age_chore(s, "Grill", 8)
    assert await gov.hazard_review(s, utcnow() + timedelta(days=2)) == []  # already at max


async def test_hazard_pay_can_be_turned_off(s):
    await house(s, ALICE, BOB, CARL)
    await svc.add_chore(s, GUILD, "Bathroom", 7, points=5)
    await svc.complete(s, GUILD, "Bathroom", CARL)
    await age_chore(s, "Bathroom", 8)
    await gov.update_settings(s, GUILD, hazard_pay=False)
    assert await gov.hazard_review(s, utcnow()) == []


# ---------- schema upgrader ----------

async def test_migrate_adds_new_columns_to_an_old_database(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")
    async with engine.begin() as conn:  # a database from before proof/rules existed
        await conn.execute(text("CREATE TABLE households (guild_id BIGINT PRIMARY KEY, dispatch_channel_id BIGINT, created_at DATETIME)"))
        await conn.execute(text("INSERT INTO households VALUES (1, 2, '2026-12-26 00:00:00')"))

    added = await migrate(engine)
    assert {"households.proof_mode", "households.rules_mode", "households.hazard_pay"} <= set(added)
    async with async_sessionmaker(engine)() as s:
        old = await s.get(Household, 1)
        assert old.rules_mode == RulesMode.DEMOCRATIC and old.hazard_pay is True  # defaults filled in
    assert await migrate(engine) == []  # running again is a no-op
    await engine.dispose()
