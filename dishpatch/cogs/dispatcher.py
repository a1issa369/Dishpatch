"""Background loop: chases overdue calls, closes finished votes, and pays hazard pay."""
import logging
from collections import defaultdict
from datetime import timedelta

import discord
from discord.ext import commands, tasks

from .. import governance as gov
from .. import services as svc
from ..config import settings
from ..db import Session
from ..models import utcnow
from ..ui import NO_PINGS, RED, ballot_result_embed, call_message, embed, hazard_embed, mention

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
        now = utcnow()
        async with Session.begin() as s:
            events = await svc.sweep(s, now, timedelta(hours=settings.grace_hours))
            closed = await gov.close_expired(s, now)
            bumps = await gov.hazard_review(s, now)
            guilds = {e.guild_id for e in events} | {t.proposal.guild_id for t in closed} | {b.chore.guild_id for b in bumps}
            channels = {g: (await svc.get_household(s, g)).dispatch_channel_id for g in guilds}

        for e in events:
            await self._safe(self._post_call_event, channels[e.guild_id], e)
        for t in closed:
            await self._safe(self._post_vote_result, channels[t.proposal.guild_id], t)
        by_guild = defaultdict(list)
        for b in bumps:
            by_guild[b.chore.guild_id].append(b)
        for guild_id, guild_bumps in by_guild.items():
            await self._safe(self._post_hazard, channels[guild_id], guild_bumps)

    async def _safe(self, fn, channel_id: int, payload) -> None:
        channel = self.bot.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            await fn(channel, payload)
        except discord.HTTPException:
            log.exception("Couldn't post to channel %s", channel_id)

    async def _post_call_event(self, channel: discord.TextChannel, e) -> None:
        if e.kind == "reminder":
            await channel.send(**call_message(e.call, "overdue"))
            return
        text = f"**{e.call.chore.name}** went unanswered by {mention(e.call.assignee.user_id)}."
        if e.next_call:
            text += "\nIt's been re-dispatched to the next responder."
        await channel.send(embed=embed("📵 Missed call", text, RED), allowed_mentions=NO_PINGS)
        if e.next_call:
            await channel.send(**call_message(e.next_call, "handoff"))

    async def _post_vote_result(self, channel: discord.TextChannel, t) -> None:
        result = ballot_result_embed(t)
        p = t.proposal
        posted_on_ballot = False
        if p.message_id and p.channel_id:
            ballot_channel = self.bot.get_channel(p.channel_id)
            if isinstance(ballot_channel, discord.TextChannel):
                try:
                    await ballot_channel.get_partial_message(p.message_id).edit(embed=result, view=None)
                    posted_on_ballot = True
                except discord.HTTPException:
                    pass  # ballot was deleted; post the result fresh below
        if not posted_on_ballot:
            await channel.send(embed=result)
        else:
            await channel.send(f"🗳️ Voting closed on **{p.name}**: {p.status.value}.", allowed_mentions=NO_PINGS)
        if t.call:
            await channel.send(**call_message(t.call, "new"))

    async def _post_hazard(self, channel: discord.TextChannel, bumps) -> None:
        await channel.send(embed=hazard_embed(bumps))

    @sweep.before_loop
    async def before_sweep(self):
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot):
    await bot.add_cog(Dispatcher(bot))
