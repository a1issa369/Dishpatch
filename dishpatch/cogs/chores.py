"""/chore add|remove, /calls, /done, /leaderboard"""
import discord
from discord import app_commands
from discord.ext import commands

from .. import services as svc
from ..db import Session
from ..ui import embed, mention, ts

MEDALS = ["🥇", "🥈", "🥉"]


async def chore_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    """Suggest this server's chores as you type."""
    async with Session() as s:
        calls = await svc.open_calls(s, interaction.guild_id)
    names = [c.chore.name for c in calls if current.lower() in c.chore.name.lower()]
    return [app_commands.Choice(name=n, value=n) for n in names[:25]]


class Chores(commands.Cog):
    chore = app_commands.Group(name="chore", description="Manage the house chores", guild_only=True)

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @chore.command(name="add", description="Add a recurring chore.")
    @app_commands.describe(name="e.g. Dishes", every_days="How often it repeats", points="Harder chores, more points")
    async def chore_add(
        self,
        interaction: discord.Interaction,
        name: str,
        every_days: app_commands.Range[int, 1, 60],
        points: app_commands.Range[int, 1, 10] = 1,
    ):
        async with Session.begin() as s:
            chore, call = await svc.add_chore(s, interaction.guild_id, name, every_days, points)
        msg = f"🆕 Added **{chore.name}**: every {every_days} day(s), worth {points} pt(s)."
        if call:
            msg += f"\n📟 First call → {mention(call.assignee.user_id)}, due {ts(call.due_at)}"
        else:
            msg += "\nNobody's on the roster yet, so it'll be dispatched when someone runs `/join`."
        await interaction.response.send_message(msg)

    @chore.command(name="remove", description="Retire a chore.")
    @app_commands.autocomplete(name=chore_autocomplete)
    async def chore_remove(self, interaction: discord.Interaction, name: str):
        async with Session.begin() as s:
            chore = await svc.remove_chore(s, interaction.guild_id, name)
        await interaction.response.send_message(f"🗑️ Retired **{chore.name}**.")

    @app_commands.command(description="See every open call and who it's dispatched to.")
    @app_commands.guild_only()
    async def calls(self, interaction: discord.Interaction):
        async with Session() as s:
            await svc.require_household(s, interaction.guild_id)
            calls = await svc.open_calls(s, interaction.guild_id)
        if not calls:
            body = "No open calls. Add one with `/chore add`."
        else:
            body = "\n".join(
                f"**{c.chore.name}** → {mention(c.assignee.user_id)} · due {ts(c.due_at)} · {c.chore.points} pt"
                for c in calls
            )
        await interaction.response.send_message(
            embed("📟 Open calls", body), allowed_mentions=discord.AllowedMentions.none()
        )

    @app_commands.command(description="Mark a chore done. Doing someone else's earns a bonus point.")
    @app_commands.autocomplete(chore=chore_autocomplete)
    @app_commands.guild_only()
    async def done(self, interaction: discord.Interaction, chore: str):
        async with Session.begin() as s:
            result = await svc.complete(s, interaction.guild_id, chore, interaction.user.id)
        name = result.call.chore.name
        if result.covered_for:
            msg = (
                f"🦸 {interaction.user.mention} covered **{name}** for {mention(result.covered_for.user_id)}! "
                f"+{result.points} pts"
            )
        else:
            msg = f"✅ {interaction.user.mention} closed out **{name}**. +{result.points} pt(s)"
        if result.next_call:
            msg += f"\n📟 Next call → {mention(result.next_call.assignee.user_id)}, due {ts(result.next_call.due_at)}"
        await interaction.response.send_message(msg)

    @app_commands.command(description="Who carried the house this week?")
    @app_commands.guild_only()
    async def leaderboard(self, interaction: discord.Interaction):
        async with Session() as s:
            await svc.require_household(s, interaction.guild_id)
            board = await svc.leaderboard(s, interaction.guild_id, days=7)
        if not board:
            body = "No chores done this week yet. 👀"
        else:
            body = "\n".join(
                f"{MEDALS[i] if i < 3 else f'{i + 1}.'} {mention(uid)}: **{pts} pts** ({n} done)"
                for i, (uid, pts, n) in enumerate(board)
            )
            body += f"\n\n👑 {mention(board[0][0])} carried the house this week."
        await interaction.response.send_message(
            embed("🏆 Weekly leaderboard", body), allowed_mentions=discord.AllowedMentions.none()
        )


async def send_error(interaction: discord.Interaction, error: Exception):
    """Show DishpatchErrors to the user privately; log anything unexpected."""
    original = getattr(error, "original", error)
    if isinstance(original, svc.DishpatchError):
        text = f"⚠️ {original}"
    else:
        interaction.client.dispatch("dishpatch_unexpected_error", original)
        text = "Something went wrong on our end. Try again in a bit."
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Chores(bot))
