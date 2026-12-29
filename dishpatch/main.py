"""Entry point: `python -m dishpatch.main`"""
import logging

import discord
from discord.ext import commands

from .cogs.chores import send_error
from .config import settings
from .db import init_db
from .views import ALL_BUTTONS

log = logging.getLogger("dishpatch")

EXTENSIONS = ["dishpatch.cogs.household", "dishpatch.cogs.chores", "dishpatch.cogs.dispatcher"]


class Dishpatch(commands.Bot):
    def __init__(self):
        # Slash commands only, so no privileged intents are needed.
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default())
        self.tree.on_error = self.on_tree_error

    async def setup_hook(self):
        await init_db()
        self.add_dynamic_items(*ALL_BUTTONS)  # buttons on old cards keep working after restarts
        for ext in EXTENSIONS:
            await self.load_extension(ext)
        if settings.dev_guild_id:
            guild = discord.Object(id=settings.dev_guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            log.info("Synced %d commands to dev guild", len(synced))
        else:
            synced = await self.tree.sync()
            log.info("Synced %d global commands (can take up to an hour to appear)", len(synced))

    async def on_ready(self):
        log.info("Dispatch online as %s in %d server(s)", self.user, len(self.guilds))
        await self.change_presence(activity=discord.Activity(type=discord.ActivityType.listening, name="/help"))

    async def on_tree_error(self, interaction: discord.Interaction, error: discord.app_commands.AppCommandError):
        await send_error(interaction, error)

    async def on_dishpatch_unexpected_error(self, error: Exception):
        log.error("Unexpected error", exc_info=error)


def run():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not settings.discord_token:
        raise SystemExit("Set DISCORD_TOKEN in your environment or .env file.")
    Dishpatch().run(settings.discord_token, log_handler=None)


if __name__ == "__main__":
    run()
