"""/setup, /join, /leave, /roster"""
import discord
from discord import app_commands
from discord.ext import commands

from .. import services as svc
from ..db import Session
from ..ui import embed, mention, ts


class Household(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(description="Set up Dishpatch and pick the channel where calls get posted.")
    @app_commands.describe(channel="Where Dishpatch posts new calls and reminders")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def setup(self, interaction: discord.Interaction, channel: discord.TextChannel):
        async with Session.begin() as s:
            await svc.setup_household(s, interaction.guild_id, channel.id)
        await interaction.response.send_message(
            embed(
                "📟 Dispatch is online",
                f"Calls will be posted in {channel.mention}.\n\n"
                "**Next:** everyone runs `/join`, then add chores with `/chore add`.",
            )
        )

    @app_commands.command(description="Join the chore rotation.")
    @app_commands.guild_only()
    async def join(self, interaction: discord.Interaction):
        async with Session.begin() as s:
            created = await svc.join(s, interaction.guild_id, interaction.user.id)
        lines = [f"{interaction.user.mention} is now on the roster. Welcome to the team. 🫡"]
        for call in created:
            lines.append(f"📟 **{call.chore.name}** → {mention(call.assignee.user_id)}, due {ts(call.due_at)}")
        await interaction.response.send_message("\n".join(lines))

    @app_commands.command(description="Leave the chore rotation. Your open calls pass to the next roommate.")
    @app_commands.guild_only()
    async def leave(self, interaction: discord.Interaction):
        async with Session.begin() as s:
            handed = await svc.leave(s, interaction.guild_id, interaction.user.id)
        lines = [f"{interaction.user.mention} is off the roster."]
        for call in handed:
            lines.append(f"↪️ **{call.chore.name}** handed to {mention(call.assignee.user_id)}")
        await interaction.response.send_message("\n".join(lines))

    @app_commands.command(description="See who's in the rotation.")
    @app_commands.guild_only()
    async def roster(self, interaction: discord.Interaction):
        async with Session() as s:
            await svc.require_household(s, interaction.guild_id)
            mates = await svc.roster(s, interaction.guild_id)
        body = "\n".join(f"{i}. {mention(m.user_id)}" for i, m in enumerate(mates, 1)) or "Nobody yet. Run `/join`!"
        await interaction.response.send_message(
            embed("🧑‍🚒 Responders", body), allowed_mentions=discord.AllowedMentions.none()
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Household(bot))
