"""Background loop: pings people when a call is overdue and passes missed calls on."""
import logging
from datetime import timedelta

import discord
from discord.ext import commands, tasks

from .. import services as svc
from ..config import settings
from ..db import Session
from ..models import utcnow
from ..ui import embed, mention, ts

log = logging.getLogger(__name__)


class Dispatcher(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.sweep.change_interval(minutes=settings.dispatch_interval_minutes)
        self.sweep.start()

    def cog_unload(self):
        self.sweep.cancel()

    @tasks.loop(minutes=5)
    async def sweep(self):
        async with Session.begin() as s:
            events = await svc.sweep(s, utcnow(), timedelta(hours=settings.grace_hours))
            channels = {e.guild_id: (await svc.get_household(s, e.guild_id)).dispatch_channel_id for e in events}

        for e in events:
            channel = self.bot.get_channel(channels[e.guild_id])
            if not isinstance(channel, discord.TextChannel):
                continue
            name = e.call.chore.name
            try:
                if e.kind == "reminder":
                    await channel.send(
                        f"🚨 {mention(e.call.assignee.user_id)}, **{name}** is overdue! "
                        f"Close it with `/done` or someone else can cover it for a bonus."
                    )
                else:
                    text = f"**{name}** went unanswered by {mention(e.call.assignee.user_id)}."
                    if e.next_call:
                        text += f"\n↪️ Re-dispatched to {mention(e.next_call.assignee.user_id)}, due {ts(e.next_call.due_at)}"
                    await channel.send(embed("📵 Missed call", text, discord.Color.red()))
            except discord.HTTPException:
                log.exception("Couldn't post to channel %s", channel.id)

    @sweep.before_loop
    async def before_sweep(self):
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot):
    await bot.add_cog(Dispatcher(bot))
