# 📟 Dishpatch

**A Discord bot that dispatches chores to roommates, like a 911 dispatcher for your dishes.**

Chores become *calls*, roommates are *responders*, and Dishpatch sends each call to the next person in the rotation. Miss a call and it gets passed on. Cover for a roommate and you earn bonus points. Every week, the leaderboard shows who carried the house.

**Proof, not promises:** close a call with a photo and it becomes a *case file*. Roommates can 🚩 dispute a completion within 24 hours. Two disputes (or half of a small house) revoke the points and send the chore back to whoever it was dispatched to. Admins can 🗑️ remove an inappropriate photo in one click.

**Fair by default:** in democratic mode, `/chore add` posts a ballot instead of creating the chore. Roommates vote yes by rating difficulty from 1 to 10, and the chore's points become the **median** rating, so one extreme vote can't skew it. A majority of the roster passes it, or more yes than no votes when voting closes after 48 hours. Admins can 🛑 veto against trolling but can't force a chore through. **Hazard pay** then corrects the points from real behavior: a chore that gets missed or covered gains +1 point each week until people stop dodging it.

## Commands

| Command | What it does |
|---|---|
| `/help` | The guide: how it works plus every command |
| `/setup #channel` | (Admin) Turn on Dishpatch and pick where calls get posted |
| `/settings` | See the house rules. Admins can set `rules` (democratic or admin), `proof` (required, optional or off) and `hazard_pay` |
| `/join` · `/leave` | Get on or off the rotation (your open calls get handed off) |
| `/roster` | See who's in the rotation |
| `/chore add <name> <every_days> [points] [proof]` | Propose a chore (your points are your difficulty vote), or add it directly in admin mode |
| `/chore proof <name> <mode>` | (Admin) Override photo proof for one chore |
| `/chore remove <name>` | (Admin) Retire a chore |
| `/calls` | The dispatch board: every open call, color-coded by urgency |
| `/done <chore> [proof photo]` | Close a call. Covering someone else's earns +1 |
| `/leaderboard` | Points over the last 7 days, with progress bars |

Every dispatch card has a **✅ Close call** button, and every case file has **🚩 Dispute** and **🗑️ Remove** buttons. The buttons keep working after the bot restarts.

**Automatic:** every few minutes the dispatcher checks for overdue calls. It pings the assignee once, and if the call is still open after the grace period (24h by default), it's marked missed and re-dispatched to the next roommate.

## How it works

```
Discord ──slash commands──▶ cogs/ (thin Discord layer)
                               │
                               ▼
                          services.py (all business logic, no Discord imports)
                               │            ▲
                               ▼            │
                     PostgreSQL / SQLite    cogs/dispatcher.py (background sweep loop)
```

- **Multi-tenant:** every row is scoped to a Discord server, so one bot process serves any number of households.
- **Fair rotation:** `rotation.py` is a pure function. Covering for someone doesn't skip your own turn, and when a roommate leaves, the order continues instead of resetting.
- **Testable core:** `services.py` doesn't import Discord, so the rotation, covering, missed-call, and leaderboard logic are all unit-tested against an in-memory database.
- **Time zones:** everything is stored in UTC and rendered with Discord timestamps, so each user sees due dates in their own time zone.

## Run it locally

1. Create an app at the [Discord Developer Portal](https://discord.com/developers/applications), add a **Bot**, and copy its token.
2. Invite it: **OAuth2 → URL Generator** → scopes `bot` + `applications.commands`, permissions *Send Messages* + *Embed Links*.
3. Set up and run:
   ```bash
   python -m venv .venv && source .venv/bin/activate
   pip install -r requirements-dev.txt
   cp .env.example .env        # paste your token, and your test server's ID as DEV_GUILD_ID
   python -m dishpatch.main
   ```
4. In your server: `/setup #chores`, everyone runs `/join`, then `/chore add Dishes 2`.

**Tests:** `pytest`

**With Postgres (closer to production):** `docker compose up --build`

## Roadmap

- [x] Automatic schema upgrades for added columns (Alembic for anything bigger)
- [x] Democratic chore proposals with median-difficulty points, vetoes and hazard pay
- [ ] Suites inside a floor server, shared-space chores, floor and college leaderboards
- [x] Buttons on call messages
- [x] Photo proof with peer disputes and admin removal
- [ ] Mark case files ✅ Verified when the dispute window closes
- [ ] Per-chore assignees (only some people do the cooking)
- [ ] Streaks and badges
- [ ] Weekly recap post every Sunday
- [ ] Web dashboard with household stats
- [ ] Deploy (Fly.io / Railway) + public invite link
