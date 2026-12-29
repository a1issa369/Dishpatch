"""/setup, /settings, /help, /join, /leave, /roster, and the welcome message when Dishpatch joins a server."""
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

from .. import governance as gov
from .. import services as svc
from ..db import Session
from ..models import ProofMode, RulesMode
from ..ui import GREEN, NO_PINGS, call_message, embed, help_embed, roster_embed, settings_embed


class Household(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild):
        """Post the guide as soon as someone adds Dishpatch, so nobody has to guess the first step."""
        me = guild.me
        channel = guild.system_channel
        if channel is None or not channel.permissions_for(me).send_messages:
            channel = next((c for c in guild.text_channels if c.permissions_for(me).send_messages), None)
        if channel:
            await channel.send(embed=help_embed(welcome=True))

    @app_commands.command(name="help", description="How Dishpatch works, plus every command.")
    async def help_(self, interaction: discord.Interaction):
        await interaction.response.send_message(embed=help_embed(), ephemeral=True)

    @app_commands.command(description="Set up Dishpatch and pick the channel where calls get posted.")
    @app_commands.describe(channel="Where Dishpatch posts new calls and reminders")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def setup(self, interaction: discord.Interaction, channel: discord.TextChannel):
        async with Session.begin() as s:
            await svc.setup_household(s, interaction.guild_id, channel.id)
        e = embed("📟 Dispatch is online", f"Calls and reminders will be posted in {channel.mention}.", GREEN)
        e.add_field(
            name="Next steps",
            value=(
                "**1.** Everyone runs `/join` to get on the rotation\n"
                "**2.** Propose chores with `/chore add`. Everyone votes and rates difficulty\n"
                "**3.** Check the board anytime with `/calls`"
            ),
            inline=False,
        )
        e.add_field(name="House rules", value="Voting is on by default. See or change the rules with `/settings`.", inline=False)
        e.add_field(name="New here?", value="`/help` shows the full guide.", inline=False)
        await interaction.response.send_message(embed=e)

    @app_commands.command(name="settings", description="See the house rules, or (admins) change them.")
    @app_commands.describe(
        rules="democratic: the house votes on chores and points · admin: admins decide",
        proof="required: no photo, no close · optional: photo earns +1 · off: no bonus",
        hazard_pay="Dodged chores gain +1 pt each week until someone does them",
    )
    @app_commands.guild_only()
    async def settings_(
        self,
        interaction: discord.Interaction,
        rules: Literal["democratic", "admin"] | None = None,
        proof: Literal["required", "optional", "off"] | None = None,
        hazard_pay: bool | None = None,
    ):
        changing = any(v is not None for v in (rules, proof, hazard_pay))
        if changing and not interaction.permissions.manage_guild:
            raise svc.DishpatchError("Only admins (Manage Server) can change house rules. Run `/settings` alone to see them.")
        async with Session.begin() as s:
            if changing:
                house = await gov.update_settings(
                    s,
                    interaction.guild_id,
                    proof=ProofMode(proof) if proof else None,
                    rules=RulesMode(rules) if rules else None,
                    hazard_pay=hazard_pay,
                )
            else:
                house = await svc.require_household(s, interaction.guild_id)
        e = settings_embed(house)
        if changing:
            e.title = "⚙️ House rules updated"
            e.color = GREEN
        await interaction.response.send_message(embed=e, ephemeral=not changing)

    @app_commands.command(description="Join the chore rotation.")
    @app_commands.guild_only()
    async def join(self, interaction: discord.Interaction):
        async with Session.begin() as s:
            created = await svc.join(s, interaction.guild_id, interaction.user.id)
            count = len(await svc.roster(s, interaction.guild_id))
        e = embed(
            "🧑‍🚒 New responder on duty",
            f"{interaction.user.mention} joined the rotation. Welcome to the team. 🫡\n"
            f"There are now **{count}** responder(s).",
            GREEN,
        )
        await interaction.response.send_message(embed=e, allowed_mentions=NO_PINGS)
        for call in created:
            await interaction.followup.send(**call_message(call, "new"))

    @app_commands.command(description="Leave the chore rotation. Your open calls pass to the next roommate.")
    @app_commands.guild_only()
    async def leave(self, interaction: discord.Interaction):
        async with Session.begin() as s:
            handed = await svc.leave(s, interaction.guild_id, interaction.user.id)
        await interaction.response.send_message(
            embed=embed("👋 Off duty", f"{interaction.user.mention} left the rotation."), allowed_mentions=NO_PINGS
        )
        for call in handed:
            await interaction.followup.send(**call_message(call, "handoff"))

    @app_commands.command(description="See who's in the rotation.")
    @app_commands.guild_only()
    async def roster(self, interaction: discord.Interaction):
        async with Session() as s:
            await svc.require_household(s, interaction.guild_id)
            mates = await svc.roster(s, interaction.guild_id)
        await interaction.response.send_message(
            embed=roster_embed([m.user_id for m in mates]), allowed_mentions=NO_PINGS
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Household(bot))
