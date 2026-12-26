"""Small helpers for formatting Discord messages."""
from datetime import datetime, timezone

import discord

BRAND = discord.Color.from_str("#F4A300")  # dispatcher amber


def ts(dt: datetime, style: str = "R") -> str:
    """Discord timestamp: renders in each viewer's own time zone. 'R' = relative ('in 2 days')."""
    return f"<t:{int(dt.replace(tzinfo=timezone.utc).timestamp())}:{style}>"


def mention(user_id: int) -> str:
    return f"<@{user_id}>"


def embed(title: str, description: str = "", color: discord.Color = BRAND) -> discord.Embed:
    e = discord.Embed(title=title, description=description, color=color)
    e.set_footer(text="Dishpatch 📟")
    return e
