"""Everything Dishpatch looks like: dispatch cards, the board, the leaderboard and the help guide."""
from datetime import datetime, timedelta, timezone

import discord

from .config import settings
from .models import Call, utcnow

BRAND = discord.Color.from_str("#F4A300")  # dispatcher amber
GREEN = discord.Color.from_str("#3BA55C")
BLUE = discord.Color.from_str("#5865F2")
RED = discord.Color.from_str("#ED4245")
GRAY = discord.Color.from_str("#4F545C")
FOOTER = "Dishpatch 📟 · /help for the guide"

PINGS = discord.AllowedMentions(users=True, roles=False, everyone=False)
NO_PINGS = discord.AllowedMentions.none()

# (max points, dot, label, color)
PRIORITIES = [
    (1, "🟢", "Low", GREEN),
    (3, "🟡", "Medium", discord.Color.gold()),
    (6, "🟠", "High", discord.Color.orange()),
    (10**9, "🔴", "Critical", RED),
]

CARD_KINDS = {
    "new": ("📟 Incoming call", "you're up!"),
    "next": ("📟 Next call", "you're up next!"),
    "overdue": ("🚨 Overdue call", "this one's overdue! Close it, or someone can cover it for a bonus."),
    "handoff": ("↪️ Call transferred", "this call is yours now."),
    "reopened": ("🔁 Call reopened", "the house disputed this one, so it's back to you."),
}

PROOF_LABELS = {
    "required": "📸 Required: no photo, no close",
    "optional": f"📸 Optional: a photo earns +1",
    "off": "📸 Off: photos welcome, no bonus",
}


def ts(dt: datetime, style: str = "R") -> str:
    """Discord timestamp: renders in each viewer's own time zone. 'R' = relative, 'f' = full date."""
    return f"<t:{int(dt.replace(tzinfo=timezone.utc).timestamp())}:{style}>"


def mention(user_id: int) -> str:
    return f"<@{user_id}>"


def embed(title: str, description: str = "", color: discord.Color = BRAND) -> discord.Embed:
    e = discord.Embed(title=title, description=description, color=color)
    e.set_footer(text=FOOTER)
    return e


def priority(points: int) -> tuple[str, str, discord.Color]:
    for limit, dot, label, color in PRIORITIES:
        if points <= limit:
            return dot, label, color
    raise AssertionError("unreachable")


def status_dot(call: Call, now: datetime) -> str:
    if call.due_at <= now:
        return "🔴"
    if call.due_at - now <= timedelta(hours=24):
        return "🟡"
    return "🟢"


def bar(value: int, top: int, width: int = 10) -> str:
    filled = round(width * value / top) if top else 0
    return "▰" * filled + "▱" * (width - filled)


# ---------- dispatch cards ----------

def call_message(call: Call, kind: str = "new") -> dict:
    """A dispatch card for one call, with a ✅ Close call button. Unpack into channel.send(**...)."""
    from .views import CloseCallButton  # local import: views imports this module

    title, line = CARD_KINDS[kind]
    dot, label, color = priority(call.chore.points)
    e = embed(f"{title}: {call.chore.name}", color=RED if kind == "overdue" else color)
    e.add_field(name="🧑‍🚒 Responder", value=mention(call.assignee.user_id))
    e.add_field(name="⏰ Due", value=f"{ts(call.due_at)}\n{ts(call.due_at, 'f')}")
    e.add_field(name="🎚️ Priority", value=f"{dot} {label} · {call.chore.points} pt")
    e.set_footer(
        text=f"Call #{call.id} · Repeats every {call.chore.every_days} day(s) · "
        "Attach a photo with /done for proof · Cover someone's call for +1"
    )

    view = discord.ui.View(timeout=None)
    view.add_item(CloseCallButton(call.id))
    return {
        "content": f"{mention(call.assignee.user_id)}, {line}",
        "embed": e,
        "view": view,
        "allowed_mentions": PINGS,
    }


def closed_card(original: discord.Embed, chore_name: str, closer: discord.abc.User) -> discord.Embed:
    """Gray out a dispatch card once its call is closed."""
    e = original.copy()
    e.title = f"✅ Closed: {chore_name}"
    e.color = GRAY
    e.description = f"Closed by {closer.mention} {ts(utcnow())}"
    return e


def completion_embed(user: discord.abc.User, result) -> discord.Embed:
    name = result.call.chore.name
    if result.covered_for:
        e = embed(
            f"🦸 Covered: {name}",
            f"{user.mention} covered for {mention(result.covered_for.user_id)}. Absolute hero behavior.",
            BLUE,
        )
    else:
        e = embed(f"✅ Call closed: {name}", f"{user.mention} handled it. Dispatch thanks you. 🫡", GREEN)
    e.add_field(name="Points", value=f"**+{result.points}**")
    return e


def case_file_message(user: discord.abc.User, result, file: discord.File | None = None) -> dict:
    """The completion card everyone sees: points, the photo if there is one, and Dispute/Remove buttons."""
    from .views import DisputeButton, RemoveProofButton

    e = completion_embed(user, result)
    e.title = f"📁 {e.title}"
    if file:
        e.set_image(url=f"attachment://{file.filename}")
        proof = f"Photo attached" + (f" (+{result.photo_bonus} bonus)" if result.photo_bonus else "")
    else:
        proof = "No photo"
    e.add_field(name="📸 Proof", value=proof)
    e.add_field(name="🚩 Disputes", value="None yet")
    e.set_footer(text=f"Call #{result.call.id} · Roommates have {settings.dispute_hours}h to dispute if it wasn't really done")

    view = discord.ui.View(timeout=None)
    view.add_item(DisputeButton(result.call.id))
    view.add_item(RemoveProofButton(result.call.id))
    msg = {"embed": e, "view": view, "allowed_mentions": NO_PINGS}
    if file:
        msg["file"] = file
    return msg


def _set_field(e: discord.Embed, name: str, value: str) -> None:
    for i, f in enumerate(e.fields):
        if f.name == name:
            e.set_field_at(i, name=name, value=value, inline=f.inline)
            return
    e.add_field(name=name, value=value)


def disputed_card(original: discord.Embed, votes: int, needed: int) -> discord.Embed:
    e = original.copy()
    _set_field(e, "🚩 Disputes", f"**{votes}/{needed}** needed to revoke")
    e.color = discord.Color.orange()
    return e


def revoked_card(original: discord.Embed, chore_name: str, reason: str, remove_photo: bool = False) -> discord.Embed:
    e = original.copy()
    e.title = f"🚫 Revoked: {chore_name}"
    e.description = reason
    e.color = RED
    _set_field(e, "Points", "~~revoked~~ **0**")
    if remove_photo:
        e.set_image(url=None)
        _set_field(e, "📸 Proof", "Removed by an admin")
    return e


# ---------- board and leaderboard ----------

def board_embed(calls: list[Call]) -> discord.Embed:
    now = utcnow()
    if not calls:
        return embed("📟 Dispatch Board", "All quiet. No open calls.\nAdd one with `/chore add`.")
    overdue = sum(c.due_at <= now for c in calls)
    soon = sum(now < c.due_at <= now + timedelta(hours=24) for c in calls)
    e = embed(
        "📟 Dispatch Board",
        f"**{len(calls)}** open · 🔴 **{overdue}** overdue · 🟡 **{soon}** due within 24h",
        RED if overdue else BRAND,
    )
    for c in calls[:25]:
        dot, label, _ = priority(c.chore.points)
        e.add_field(
            name=f"{status_dot(c, now)} {c.chore.name}",
            value=f"{mention(c.assignee.user_id)}\nDue {ts(c.due_at)}\n{dot} {c.chore.points} pt",
            inline=True,
        )
    e.set_footer(text="🔴 overdue · 🟡 due soon · 🟢 on track · close calls with /done or the ✅ button")
    return e


MEDALS = ["🥇", "🥈", "🥉"]


def leaderboard_embed(board: list[tuple[int, int, int]]) -> discord.Embed:
    if not board:
        return embed("🏆 Who carried the house?", "No calls closed this week yet. 👀\nFirst one to `/done` takes the lead.")
    top = board[0][1]
    lines = []
    for i, (uid, pts, n) in enumerate(board):
        rank = MEDALS[i] if i < 3 else f"`#{i + 1}`"
        lines.append(f"{rank} {mention(uid)}\n{bar(pts, top)} **{pts} pts** · {n} closed")
    e = embed("🏆 Who carried the house?", "\n\n".join(lines))
    e.add_field(name="👑 MVP this week", value=mention(board[0][0]))
    e.set_footer(text="Last 7 days · cover someone's call for +1 bonus")
    return e


def roster_embed(user_ids: list[int]) -> discord.Embed:
    if not user_ids:
        return embed("🧑‍🚒 Responders", "Nobody's on duty yet. Run `/join` to get on the rotation.")
    lines = [f"`{i}.` {mention(uid)}" for i, uid in enumerate(user_ids, 1)]
    return embed("🧑‍🚒 Responders", f"**{len(user_ids)}** on the rotation, in dispatch order:\n\n" + "\n".join(lines))


# ---------- the guide ----------

HELP_TABS = {
    "start": "🚀 Start",
    "voting": "🗳️ Voting",
    "proof": "📸 Proof",
    "points": "🏆 Points",
}


def _help_start(e: discord.Embed) -> None:
    e.add_field(
        name="🚀 Get started (2 minutes)",
        value=(
            "**1.** An admin runs `/setup` and picks a channel for calls\n"
            "**2.** Everyone runs `/join`\n"
            "**3.** Propose chores with `/chore add`, and the house votes\n"
            "**4.** Finished one? Run `/done` and attach a photo, or hit **✅ Close call**"
        ),
        inline=False,
    )
    e.add_field(
        name="📋 Everyday commands",
        value=(
            "`/calls` the dispatch board: what's open and who has it\n"
            "`/done` close a call (attach a photo for +1)\n"
            "`/leaderboard` who carried the house this week\n"
            "`/roster` who's on duty\n"
            "`/help` this guide"
        ),
        inline=False,
    )


def _help_voting(e: discord.Embed) -> None:
    e.add_field(
        name="🗳️ Proposing a chore",
        value="`/chore add name:Bathroom every_days:7 points:8` posts a ballot. Your `points` is your own "
        "difficulty vote. In **admin** mode, admins add chores directly instead.",
        inline=False,
    )
    e.add_field(
        name="👍 Voting",
        value="Vote yes by picking how hard the chore is, from **1 · Quick** to **10 · Dreaded**, or tap "
        "**👎 Not needed**. The chore's points become the **median** rating, so one extreme vote can't skew it. "
        "Ratings stay anonymous, and you can change your vote until it closes.",
        inline=False,
    )
    e.add_field(
        name="✅ Passing",
        value=f"A majority of the roster passes it right away. If voting closes after {settings.proposal_hours}h "
        "first, it passes only with more yes than no votes. Admins can **🛑 Veto** but can't force a chore through.",
        inline=False,
    )
    e.add_field(
        name="💸 Hazard pay",
        value=f"A chore that gets missed or covered gains **+1 pt** every {settings.hazard_days} days (max 10) "
        "until people stop dodging it.",
        inline=False,
    )
    e.add_field(name="⚙️ Admin commands", value="`/settings` · `/chore remove`", inline=False)


def _help_proof(e: discord.Embed) -> None:
    e.add_field(
        name="📸 Photo proof",
        value="Attach a photo to `/done` and it becomes a **case file**. Silly photos encouraged. "
        "By default a photo earns **+1**.",
        inline=False,
    )
    e.add_field(
        name="🚩 Disputes",
        value=f"Think a chore wasn't really done? Hit **🚩 Dispute** on its case file within {settings.dispute_hours}h. "
        "2 disputes (or half a small house) revoke the points and send the chore back to whoever it was "
        "dispatched to. Disputes are anonymous, and you can't dispute your own.",
        inline=False,
    )
    e.add_field(
        name="🗑️ Admin removal",
        value="Admins can **🗑️ Remove** any case file instantly. That deletes the photo and revokes the points.",
        inline=False,
    )
    e.add_field(
        name="⚙️ Proof rules",
        value="Admins set the house rule with `/settings proof:` (required, optional or off), "
        "or one chore with `/chore proof`.",
        inline=False,
    )


def _help_points(e: discord.Embed) -> None:
    e.add_field(
        name="🎚️ Priority",
        value="🟢 Low · 1 pt\n🟡 Medium · 2–3 pts\n🟠 High · 4–6 pts\n🔴 Critical · 7+ pts",
        inline=True,
    )
    e.add_field(
        name="➕ Bonuses",
        value="🦸 Cover someone's call: **+1**\n📸 Attach a photo: **+1**",
        inline=True,
    )
    e.add_field(
        name="🦸 Covering",
        value="Close a call that was dispatched to someone else and you **cover** it. "
        "Covering never skips your own turn.",
        inline=False,
    )
    e.add_field(
        name="📵 Missed calls",
        value=f"You get pinged once when a call is overdue. Still open **{settings.grace_hours}h** later? "
        "It's a missed call and goes to the next responder.",
        inline=False,
    )
    e.add_field(
        name="🏆 Leaderboard",
        value="`/leaderboard` ranks the last 7 days. Disputed or removed points don't count.",
        inline=False,
    )


HELP_PAGES = {"start": _help_start, "voting": _help_voting, "proof": _help_proof, "points": _help_points}


def help_embed(page: str = "start", welcome: bool = False) -> discord.Embed:
    if page == "start":
        title = "👋 Thanks for adding Dishpatch!" if welcome else "📟 Dishpatch: the chore dispatcher"
        description = (
            "Chores are **calls**. Roommates are **responders**. Dishpatch sends each call to the next "
            "person in the rotation, so nobody has to be the house nag."
        )
    else:
        title = f"📟 Dishpatch guide · {HELP_TABS[page]}"
        description = ""
    e = embed(title, description)
    HELP_PAGES[page](e)
    e.set_footer(text="Tap a tab below to see more · Dishpatch 📟")
    return e


def help_message(page: str = "start", welcome: bool = False) -> dict:
    """The guide with tab buttons. Tapping a tab swaps the page in place."""
    from .views import HelpTabButton

    view = discord.ui.View(timeout=None)
    for key in HELP_TABS:
        view.add_item(HelpTabButton(key, active=key == page))
    return {"embed": help_embed(page, welcome), "view": view}


# ---------- house rules: ballots, settings, hazard pay ----------

DIFFICULTY_LABELS = {
    1: "Quick",
    2: "Easy",
    3: "Light",
    4: "Moderate",
    5: "Takes a while",
    6: "Annoying",
    7: "Tough",
    8: "Gross",
    9: "Brutal",
    10: "Dreaded",
}

RULES_LABELS = {
    "democratic": "🗳️ Democratic: anyone proposes chores, the house votes, points = median difficulty vote",
    "admin": "🛡️ Admin: admins add chores and set points directly",
}


def _votes_line(t) -> str:
    return f"👍 **{t.yes}** · 👎 **{t.no}**\n**{t.needed}** yes votes needed (majority of {t.roster_size})"


def ballot_message(t) -> dict:
    """A proposal up for a vote, with a difficulty picker (votes yes), a 👎 button, and an admin veto."""
    from .views import DifficultySelect, VetoButton, VoteNoButton

    p = t.proposal
    e = embed(
        f"🗳️ Chore proposal: {p.name}",
        f"{mention(p.proposer.user_id)} wants to add **{p.name}**, repeating every {p.every_days} day(s).\n\n"
        "**Vote yes** by rating how hard it is. The chore's points will be the **median** rating.",
        BLUE,
    )
    e.add_field(name="🗳️ Votes", value=_votes_line(t))
    e.add_field(name="⏳ Voting closes", value=f"{ts(p.closes_at)}\n{ts(p.closes_at, 'f')}")
    e.add_field(
        name="📸 Proof", value=PROOF_LABELS[p.proof_mode.value] if p.proof_mode else "House default", inline=False
    )
    e.set_footer(text=f"Proposal #{p.id} · Ratings stay anonymous · You can change your vote until it closes")

    view = discord.ui.View(timeout=None)
    view.add_item(DifficultySelect(p.id))
    view.add_item(VoteNoButton(p.id))
    view.add_item(VetoButton(p.id))
    return {"embed": e, "view": view, "allowed_mentions": NO_PINGS}


def ballot_open_embed(original: discord.Embed, t) -> discord.Embed:
    e = original.copy()
    _set_field(e, "🗳️ Votes", _votes_line(t))
    return e


def ballot_result_embed(t, vetoed_by: discord.abc.User | None = None) -> discord.Embed:
    p = t.proposal
    status = p.status.value
    if status == "passed":
        dot, label, color = priority(t.points)
        e = embed(f"✅ Passed: {p.name}", f"The house voted it in. **{p.name}** is on the board.", color)
        e.add_field(name="🎚️ Points", value=f"**{t.points} pts** · {dot} {label}")
        e.add_field(name="📊 Ratings", value=", ".join(map(str, t.ratings)) or "none")
        e.add_field(name="🗳️ Final vote", value=f"👍 {t.yes} · 👎 {t.no}")
        e.set_footer(text="Points = median of everyone's difficulty ratings · ratings shown without names")
    elif status == "vetoed":
        who = vetoed_by.mention if vetoed_by else "an admin"
        e = embed(f"🛑 Vetoed: {p.name}", f"{who} vetoed this proposal.", GRAY)
    else:
        e = embed(f"❌ Rejected: {p.name}", "The house voted it down.", RED)
        e.add_field(name="🗳️ Final vote", value=f"👍 {t.yes} · 👎 {t.no}")
    return e


def settings_embed(house) -> discord.Embed:
    e = embed("⚙️ House rules")
    e.add_field(name="Chores & points", value=RULES_LABELS[house.rules_mode.value], inline=False)
    e.add_field(name="Photo proof", value=PROOF_LABELS[house.proof_mode.value], inline=False)
    e.add_field(
        name="Hazard pay",
        value=f"💸 On: dodged chores gain +1 pt every {settings.hazard_days} days (max 10)"
        if house.hazard_pay
        else "Off: points only change by vote",
        inline=False,
    )
    e.set_footer(text="Admins change these with /settings · chores with their own proof rule keep it")
    return e


def hazard_embed(bumps) -> discord.Embed:
    lines = [
        f"**{b.chore.name}** got dodged {b.dodged}× · {b.old} → **{b.new} pts**"
        + (" (max)" if b.new >= 10 else "")
        for b in bumps
    ]
    e = embed("💸 Hazard pay", "Nobody wants these, so they're worth more now 👀\n\n" + "\n".join(lines), discord.Color.gold())
    e.set_footer(text=f"Chores that get missed or covered gain +1 pt every {settings.hazard_days} days")
    return e
