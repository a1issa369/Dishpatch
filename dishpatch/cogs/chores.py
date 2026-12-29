"""/chore add|remove|proof, /calls, /done, /leaderboard"""
import logging
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

from .. import governance as gov
from .. import services as svc
from ..db import Session
from ..models import ProofMode, ProposalStatus, RulesMode
from ..ui import (
    NO_PINGS,
    PROOF_LABELS,
    ballot_message,
    ballot_result_embed,
    board_embed,
    call_message,
    case_file_message,
    embed,
    leaderboard_embed,
    priority,
)

log = logging.getLogger(__name__)

MAX_PROOF_BYTES = 10 * 1024 * 1024  # stay under Discord's upload limit for re-posting
ProofChoice = Literal["house default", "required", "optional", "off"]


def to_mode(choice: str) -> ProofMode | None:
    return None if choice == "house default" else ProofMode(choice)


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

    @chore.command(name="add", description="Propose a recurring chore (democratic mode) or add it (admin mode).")
    @app_commands.describe(
        name="e.g. Dishes",
        every_days="How often it repeats",
        points="How hard is it? 1 = quick, 10 = dreaded. In democratic mode this is your vote.",
        proof="Photo proof for this chore (default: follow the house setting)",
    )
    async def chore_add(
        self,
        interaction: discord.Interaction,
        name: str,
        every_days: app_commands.Range[int, 1, 60],
        points: app_commands.Range[int, 1, 10] = 1,
        proof: ProofChoice = "house default",
    ):
        async with Session.begin() as s:
            house = await svc.require_household(s, interaction.guild_id)
            democratic = house.rules_mode == RulesMode.DEMOCRATIC
            if democratic:
                tally = await gov.propose_chore(
                    s, interaction.guild_id, interaction.user.id, name, every_days, points, to_mode(proof)
                )
            else:
                if not interaction.permissions.manage_guild:
                    raise svc.DishpatchError(
                        "This house runs in **admin** mode, so only admins can add chores. "
                        "An admin can switch to voting with `/settings rules:democratic`."
                    )
                chore, call = await svc.add_chore(s, interaction.guild_id, name, every_days, points, to_mode(proof))
                mode = await svc.effective_proof_mode(s, chore)

        if democratic:
            await self._post_ballot(interaction, tally)
            return

        dot, label, color = priority(points)
        e = embed(f"🆕 New chore: {chore.name}", color=color)
        e.add_field(name="🔁 Repeats", value=f"every {every_days} day(s)")
        e.add_field(name="🎚️ Priority", value=f"{dot} {label} · {points} pt")
        e.add_field(name="📸 Proof", value=PROOF_LABELS[mode.value], inline=False)
        if call is None:
            e.description = "Nobody's on the rotation yet. It'll be dispatched when someone runs `/join`."
        await interaction.response.send_message(embed=e)
        if call:
            await interaction.followup.send(**call_message(call, "new"))

    async def _post_ballot(self, interaction: discord.Interaction, tally) -> None:
        if tally.status != ProposalStatus.OPEN:  # e.g. a one-person house passes instantly
            await interaction.response.send_message(embed=ballot_result_embed(tally))
            if tally.call:
                await interaction.followup.send(**call_message(tally.call, "new"))
            return
        await interaction.response.send_message(**ballot_message(tally))
        msg = await interaction.original_response()
        async with Session.begin() as s:  # remember the card so the dispatcher can close it later
            await gov.attach_ballot(s, tally.proposal.id, msg.channel.id, msg.id)

    @chore.command(name="remove", description="(Admin) Retire a chore.")
    @app_commands.autocomplete(name=chore_autocomplete)
    async def chore_remove(self, interaction: discord.Interaction, name: str):
        if not interaction.permissions.manage_guild:
            raise svc.DishpatchError("Only admins (Manage Server) can retire chores.")
        async with Session.begin() as s:
            chore = await svc.remove_chore(s, interaction.guild_id, name)
        await interaction.response.send_message(embed=embed("🗑️ Chore retired", f"**{chore.name}** is off the board."))

    @chore.command(name="proof", description="(Admin) Set photo proof for one chore.")
    @app_commands.autocomplete(name=chore_autocomplete)
    @app_commands.describe(mode="required: no photo, no close · optional: photo earns +1 · off: no bonus")
    async def chore_proof(self, interaction: discord.Interaction, name: str, mode: ProofChoice):
        if not interaction.permissions.manage_guild:
            raise svc.DishpatchError("Only admins (Manage Server) can change proof rules.")
        async with Session.begin() as s:
            chore = await svc.set_chore_proof(s, interaction.guild_id, name, to_mode(mode))
            effective = await svc.effective_proof_mode(s, chore)
        note = " (following the house setting)" if mode == "house default" else ""
        await interaction.response.send_message(
            embed=embed(f"📸 Proof rule updated: {chore.name}", PROOF_LABELS[effective.value] + note)
        )

    @app_commands.command(description="The dispatch board: every open call and who has it.")
    @app_commands.guild_only()
    async def calls(self, interaction: discord.Interaction):
        async with Session() as s:
            await svc.require_household(s, interaction.guild_id)
            calls = await svc.open_calls(s, interaction.guild_id)
        await interaction.response.send_message(embed=board_embed(calls), allowed_mentions=NO_PINGS)

    @app_commands.command(description="Close a call. Attach a photo as proof (silly photos encouraged).")
    @app_commands.autocomplete(chore=chore_autocomplete)
    @app_commands.describe(chore="Which chore you finished", proof="A photo of the finished chore")
    @app_commands.guild_only()
    async def done(self, interaction: discord.Interaction, chore: str, proof: discord.Attachment | None = None):
        if proof is not None:
            if not (proof.content_type or "").startswith("image/"):
                raise svc.DishpatchError("Proof has to be an image (PNG, JPG, GIF...).")
            if proof.size > MAX_PROOF_BYTES:
                raise svc.DishpatchError("That photo is over 10 MB. Try a screenshot or a smaller version.")

        async with Session.begin() as s:
            result = await svc.complete(s, interaction.guild_id, chore, interaction.user.id, has_proof=proof is not None)

        if proof is None:
            await interaction.response.send_message(**case_file_message(interaction.user, result))
        else:
            # Re-upload the photo inside our own message so the evidence doesn't expire with Discord's links.
            await interaction.response.defer()
            ext = proof.filename.rsplit(".", 1)[-1].lower() if "." in proof.filename else "png"
            try:
                file = await proof.to_file(filename=f"proof_{result.call.id}.{ext}")
            except discord.HTTPException:
                log.exception("Couldn't download proof photo")
                file = None
            await interaction.followup.send(**case_file_message(interaction.user, result, file))

        if result.next_call:
            await interaction.followup.send(**call_message(result.next_call, "next"))

    @app_commands.command(description="Who carried the house this week?")
    @app_commands.guild_only()
    async def leaderboard(self, interaction: discord.Interaction):
        async with Session() as s:
            await svc.require_household(s, interaction.guild_id)
            board = await svc.leaderboard(s, interaction.guild_id, days=7)
        await interaction.response.send_message(embed=leaderboard_embed(board), allowed_mentions=NO_PINGS)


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
