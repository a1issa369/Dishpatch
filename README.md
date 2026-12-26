# 📟 Dishpatch

**A Discord bot that dispatches chores to roommates, like a 911 dispatcher for your dishes.**

Chores become *calls*, roommates are *responders*, and Dishpatch sends each call to the next person in the rotation. Miss a call and it gets passed on. Cover for a roommate and you earn bonus points. Every week, the leaderboard shows who carried the house.

## Commands

| Command | What it does |
|---|---|
| `/setup #channel` | (Admin) Turn on Dishpatch and pick where calls get posted |
| `/join` · `/leave` | Get on or off the rotation (your open calls get handed off) |
| `/roster` | See who's in the rotation |
| `/chore add <name> <every_days> [points]` | Add a recurring chore |
| `/chore remove <name>` | Retire a chore |
| `/calls` | Every open call, who has it, and when it's due |
| `/done <chore>` | Close a call. Doing someone else's earns +1 bonus |
| `/leaderboard` | Points over the last 7 days |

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

- [ ] Alembic migrations
- [ ] Buttons on call messages ("✅ Done" / "🙋 I'll cover it")
- [ ] Per-chore assignees (only some people do the cooking)
- [ ] Streaks and badges
- [ ] Weekly recap post every Sunday
- [ ] Web dashboard with household stats
- [ ] Deploy (Fly.io / Railway) + public invite link
