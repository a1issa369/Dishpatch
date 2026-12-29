"""Settings loaded from environment variables (or a local .env file)."""
import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    discord_token: str = os.getenv("DISCORD_TOKEN", "")
    # Local dev defaults to SQLite; production uses Postgres, e.g.
    # postgresql+asyncpg://dishpatch:dishpatch@db:5432/dishpatch
    database_url: str = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///dishpatch.db")
    # Set this to your test server's ID so slash commands sync instantly while developing.
    dev_guild_id: int | None = int(os.getenv("DEV_GUILD_ID")) if os.getenv("DEV_GUILD_ID") else None
    # How often the dispatcher checks for overdue calls, in minutes.
    dispatch_interval_minutes: int = int(os.getenv("DISPATCH_INTERVAL_MINUTES", "5"))
    # Hours after the due time before a call counts as missed and passes to the next roommate.
    grace_hours: int = int(os.getenv("GRACE_HOURS", "24"))
    # Hours after a call is closed during which roommates can dispute it.
    dispute_hours: int = int(os.getenv("DISPUTE_HOURS", "24"))
    # Hours a chore proposal stays open for voting.
    proposal_hours: int = int(os.getenv("PROPOSAL_HOURS", "48"))
    # Days between hazard pay reviews.
    hazard_days: int = int(os.getenv("HAZARD_DAYS", "7"))


settings = Settings()
