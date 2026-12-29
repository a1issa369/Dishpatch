"""Interactive buttons. They keep working after the bot restarts because the call id
lives in each button's custom_id instead of in memory."""
import discord

from . import governance as gov
from . import services as svc
from .db import Session
from .models import ProposalStatus
from .ui import (
    DIFFICULTY_LABELS,
    HELP_TABS,
    ballot_open_embed,
    ballot_result_embed,
    call_message,
    case_file_message,
    closed_card,
    disputed_card,
    revoked_card,
)


def _first_embed(interaction: discord.Interaction) -> discord.Embed | None:
    msg = interaction.message
    return msg.embeds[0] if msg and msg.embeds else None


class CloseCallButton(discord.ui.DynamicItem[discord.ui.Button], template=r"dishpatch:close:(?P<call_id>[0-9]+)"):
    """✅ on a dispatch card. Closes without a photo; required-proof chores point you to /done."""

    def __init__(self, call_id: int):
        super().__init__(
            discord.ui.Button(
                label="Close call", emoji="✅", style=discord.ButtonStyle.success, custom_id=f"dishpatch:close:{call_id}"
            )
        )
        self.call_id = call_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["call_id"]))

    async def callback(self, interaction: discord.Interaction):
        try:
            async with Session.begin() as s:
                result = await svc.complete_call(s, interaction.guild_id, self.call_id, interaction.user.id)
        except svc.DishpatchError as e:
            await interaction.response.send_message(f"⚠️ {e}", ephemeral=True)
            return

        original = _first_embed(interaction)
        if original:
            await interaction.response.edit_message(
                embed=closed_card(original, result.call.chore.name, interaction.user), view=None
            )
        else:
            await interaction.response.edit_message(view=None)
        await interaction.followup.send(**case_file_message(interaction.user, result))
        if result.next_call:
            await interaction.followup.send(**call_message(result.next_call, "next"))


class DisputeButton(discord.ui.DynamicItem[discord.ui.Button], template=r"dishpatch:dispute:(?P<call_id>[0-9]+)"):
    """🚩 on a case file. Enough disputes revoke the points and reopen the chore."""

    def __init__(self, call_id: int):
        super().__init__(
            discord.ui.Button(
                label="Dispute", emoji="🚩", style=discord.ButtonStyle.secondary, custom_id=f"dishpatch:dispute:{call_id}"
            )
        )
        self.call_id = call_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["call_id"]))

    async def callback(self, interaction: discord.Interaction):
        try:
            async with Session.begin() as s:
                result = await svc.dispute(s, interaction.guild_id, self.call_id, interaction.user.id)
        except svc.DishpatchError as e:
            await interaction.response.send_message(f"⚠️ {e}", ephemeral=True)
            return

        original = _first_embed(interaction)
        name = result.call.chore.name
        if not result.revoked:
            if original:
                await interaction.response.edit_message(embed=disputed_card(original, result.votes, result.needed))
            else:
                await interaction.response.defer()
            await interaction.followup.send(
                f"🚩 Dispute filed ({result.votes}/{result.needed}). It stays anonymous.", ephemeral=True
            )
            return

        reason = "The house disputed this one. Points revoked and the chore is back on the board."
        if original:
            await interaction.response.edit_message(embed=revoked_card(original, name, reason), view=None)
        else:
            await interaction.response.edit_message(view=None)
        if result.reopened:
            await interaction.followup.send(**call_message(result.reopened, "reopened"))


class RemoveProofButton(discord.ui.DynamicItem[discord.ui.Button], template=r"dishpatch:remove:(?P<call_id>[0-9]+)"):
    """🗑️ on a case file. Admins only: deletes the photo and revokes the completion."""

    def __init__(self, call_id: int):
        super().__init__(
            discord.ui.Button(
                label="Remove", emoji="🗑️", style=discord.ButtonStyle.danger, custom_id=f"dishpatch:remove:{call_id}"
            )
        )
        self.call_id = call_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["call_id"]))

    async def callback(self, interaction: discord.Interaction):
        perms = interaction.permissions
        if not (perms.manage_messages or perms.manage_guild):
            await interaction.response.send_message(
                "⚠️ Only admins (Manage Messages) can remove a case file. Use 🚩 Dispute instead.", ephemeral=True
            )
            return
        try:
            async with Session.begin() as s:
                call, reopened = await svc.admin_remove(s, interaction.guild_id, self.call_id)
        except svc.DishpatchError as e:
            await interaction.response.send_message(f"⚠️ {e}", ephemeral=True)
            return

        original = _first_embed(interaction)
        reason = f"Removed by an admin ({interaction.user.mention}). Points revoked and the chore is back on the board."
        kwargs = {"view": None, "attachments": []}  # attachments=[] deletes the photo from the message
        if original:
            kwargs["embed"] = revoked_card(original, call.chore.name, reason, remove_photo=True)
        await interaction.response.edit_message(**kwargs)
        if reopened:
            await interaction.followup.send(**call_message(reopened, "reopened"))


# ---------- ballots ----------

async def _show_tally(interaction: discord.Interaction, t, confirmation: str) -> None:
    """Update the ballot card in place, or swap it for the result once the vote is settled."""
    original = _first_embed(interaction)
    if t.status == ProposalStatus.OPEN:
        if original:
            await interaction.response.edit_message(embed=ballot_open_embed(original, t))
        else:
            await interaction.response.defer()
        await interaction.followup.send(confirmation, ephemeral=True)
        return
    await interaction.response.edit_message(embed=ballot_result_embed(t), view=None)
    if t.call:
        await interaction.followup.send(**call_message(t.call, "new"))


class DifficultySelect(discord.ui.DynamicItem[discord.ui.Select], template=r"dishpatch:rate:(?P<proposal_id>[0-9]+)"):
    """👍 Picking a difficulty is a yes vote with that rating."""

    def __init__(self, proposal_id: int):
        super().__init__(
            discord.ui.Select(
                custom_id=f"dishpatch:rate:{proposal_id}",
                placeholder="👍 Vote yes: how hard is it? (1–10)",
                options=[
                    discord.SelectOption(label=f"{n} · {label}", value=str(n)) for n, label in DIFFICULTY_LABELS.items()
                ],
            )
        )
        self.proposal_id = proposal_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["proposal_id"]))

    async def callback(self, interaction: discord.Interaction):
        difficulty = int(self.item.values[0])
        try:
            async with Session.begin() as s:
                t = await gov.vote(s, interaction.guild_id, self.proposal_id, interaction.user.id, True, difficulty)
        except svc.DishpatchError as e:
            await interaction.response.send_message(f"⚠️ {e}", ephemeral=True)
            return
        await _show_tally(
            interaction, t, f"👍 You voted yes and rated it **{difficulty} · {DIFFICULTY_LABELS[difficulty]}**. "
            "You can change your vote until it closes."
        )


class VoteNoButton(discord.ui.DynamicItem[discord.ui.Button], template=r"dishpatch:no:(?P<proposal_id>[0-9]+)"):
    def __init__(self, proposal_id: int):
        super().__init__(
            discord.ui.Button(
                label="Not needed", emoji="👎", style=discord.ButtonStyle.secondary, custom_id=f"dishpatch:no:{proposal_id}"
            )
        )
        self.proposal_id = proposal_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["proposal_id"]))

    async def callback(self, interaction: discord.Interaction):
        try:
            async with Session.begin() as s:
                t = await gov.vote(s, interaction.guild_id, self.proposal_id, interaction.user.id, False)
        except svc.DishpatchError as e:
            await interaction.response.send_message(f"⚠️ {e}", ephemeral=True)
            return
        await _show_tally(interaction, t, "👎 You voted no. You can change your vote until it closes.")


class VetoButton(discord.ui.DynamicItem[discord.ui.Button], template=r"dishpatch:veto:(?P<proposal_id>[0-9]+)"):
    """🛑 Admins only: stop a proposal (against trolling). Admins can't force one through."""

    def __init__(self, proposal_id: int):
        super().__init__(
            discord.ui.Button(
                label="Veto", emoji="🛑", style=discord.ButtonStyle.danger, custom_id=f"dishpatch:veto:{proposal_id}"
            )
        )
        self.proposal_id = proposal_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["proposal_id"]))

    async def callback(self, interaction: discord.Interaction):
        if not interaction.permissions.manage_guild:
            await interaction.response.send_message(
                "⚠️ Only admins (Manage Server) can veto. Vote 👎 instead.", ephemeral=True
            )
            return
        try:
            async with Session.begin() as s:
                proposal = await gov.veto(s, interaction.guild_id, self.proposal_id)
                t = await gov.tally(s, proposal)
        except svc.DishpatchError as e:
            await interaction.response.send_message(f"⚠️ {e}", ephemeral=True)
            return
        await interaction.response.edit_message(embed=ballot_result_embed(t, vetoed_by=interaction.user), view=None)


# ---------- help tabs ----------

class HelpTabButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"dishpatch:help:(?P<page>start|voting|proof|points)"
):
    """One tab of the /help guide. The current tab is highlighted and disabled."""

    def __init__(self, page: str, active: bool = False):
        super().__init__(
            discord.ui.Button(
                label=HELP_TABS[page],
                style=discord.ButtonStyle.primary if active else discord.ButtonStyle.secondary,
                disabled=active,
                custom_id=f"dishpatch:help:{page}",
            )
        )
        self.page = page

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["page"])

    async def callback(self, interaction: discord.Interaction):
        from .ui import help_message

        msg = interaction.message
        if msg is not None and msg.flags.ephemeral:
            await interaction.response.edit_message(**help_message(self.page))  # your own copy: flip in place
        else:
            # The public welcome guide stays put for everyone; you get a private copy on that tab.
            await interaction.response.send_message(**help_message(self.page), ephemeral=True)


ALL_BUTTONS = (CloseCallButton, DisputeButton, RemoveProofButton, DifficultySelect, VoteNoButton, VetoButton, HelpTabButton)
