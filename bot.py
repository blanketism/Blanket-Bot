"""Main bot structure for reporting errors in the solutions manual.
Remember to put DISCORD_TOKEN=... in .env, then run python bot.py.
Run /setup once in the channel where the "Report Error" button should be posted.
"""

import datetime as dt
import io
import logging
import sys
import time

import discord
from discord import app_commands
from discord.ext import tasks

import ratelimits
from config import ROOT, Config, load_config, load_token
from db import Database
from report import messages
from report.editing import PrivateEditButton, ReportView, TodoView, update_buttons
from report.form import PanelView
from report.forum import STATUS_TAGS, Reporter

log = logging.getLogger("errata")


class ErrataBot(discord.Client):
    def __init__(self, config: Config, db: Database):
        # Discord limits renaming and creating posts, sometimes for minutes. Fail instead of
        # waiting, because the lock would block everyone else's reports.
        ratelimits.install()
        super().__init__(intents=discord.Intents.default(), max_ratelimit_timeout=30)
        self.config = config
        self.reporter = Reporter(self, config, db)
        self.tree = app_commands.CommandTree(self)
        self.tree.add_command(setup)
        self.started = False
        self.last_backup = ROOT / "last_backup.db"

    async def setup_hook(self) -> None:
        self.add_view(PanelView(self.reporter))
        self.add_view(ReportView(self.reporter, ready=False))  # all of its buttons
        self.add_view(TodoView(self.reporter))
        self.add_dynamic_items(PrivateEditButton)

    async def on_ready(self) -> None:
        if self.started:  # on_ready runs again after a reconnect
            return
        self.started = True
        guild = self.pick_guild()
        if guild is None:
            await self.close()
            return
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)
        for problem in self.problems(guild):
            log.warning(problem)
        self.reporter.guild = guild
        await update_buttons(self.reporter)
        self.catch_up.start()
        self.back_up.start()
        log.info("Ready as %s in %s", self.user, guild.name)

    @tasks.loop(minutes=10)
    async def catch_up(self) -> None:
        await self.reporter.catch_up()

    @tasks.loop(hours=1)
    async def back_up(self) -> None:
        """Send blanket a copy of the database, at most once a day and only if it changed."""
        # The last copy sent is kept in a file, so a restart doesn't send it again.
        last = self.last_backup
        if last.exists() and time.time() - last.stat().st_mtime < 24 * 60 * 60:
            return
        copy = self.reporter.db.copy()
        if last.exists() and last.read_bytes() == copy:
            return
        name = f"errata-{dt.date.today()}.db"
        try:
            owner = await self.fetch_user(self.config.owner_id)
            await owner.send(messages.BACKUP, file=discord.File(io.BytesIO(copy), name))
            last.write_bytes(copy)
        except (discord.DiscordException, OSError):  # an error would stop the loop
            log.exception("Couldn't send the backup. Trying again in an hour.")

    # These only arrive while the bot is running. If it misses a deleted post, save_post in db.py
    # catches up when the exercise is next reported.
    async def on_raw_message_delete(self, event: discord.RawMessageDeleteEvent) -> None:
        await self.reporter.message_deleted(event.message_id)

    async def on_raw_bulk_message_delete(self, event: discord.RawBulkMessageDeleteEvent) -> None:
        for message_id in event.message_ids:
            await self.reporter.message_deleted(message_id)

    async def on_raw_thread_delete(self, event: discord.RawThreadDeleteEvent) -> None:
        await self.reporter.post_deleted(event.thread_id)

    def pick_guild(self) -> discord.Guild | None:
        if self.config.guild_id:
            guild = self.get_guild(self.config.guild_id)
        else:
            guild = self.guilds[0] if len(self.guilds) == 1 else None
        if guild is None:
            names = ", ".join(f"{g.name} ({g.id})" for g in self.guilds) or "none"
            log.error("Set guild_id in config.toml. %s is in: %s", self.user, names)
        return guild

    def problems(self, guild: discord.Guild) -> list[str]:
        found = []
        if not self.config.owner_id:
            found.append("Set owner_id in config.toml: nobody can run /setup yet.")
        role = self.config.review_role
        if role and guild.get_role(role) is None:
            found.append(f"The server has no role with the id {role} (review_role in config.toml).")
        channels = {c.name.lower() for c in guild.text_channels}
        found += [
            f"No text channel named #{name} that the bot can see."
            for name in (self.config.todo, self.config.log)
            if name.lower() not in channels
        ]
        try:
            forum = self.reporter.forum(guild)
        except RuntimeError as e:
            return [*found, str(e)]
        tags = {t.name.lower() for t in forum.available_tags}
        wanted = [*(b.tag for b in self.config.books), *STATUS_TAGS]
        found += [
            f"#{forum.name} has no tag '{name}'." for name in wanted if name.lower() not in tags
        ]
        return found


@app_commands.command(description=messages.SETUP_HELP)
@app_commands.default_permissions()  # empty: only admins see it
@app_commands.guild_only()
async def setup(interaction: discord.Interaction) -> None:
    bot, guild = interaction.client, interaction.guild
    assert isinstance(bot, ErrataBot) and guild is not None
    if interaction.user.id != bot.config.owner_id:
        await interaction.response.send_message(messages.ONLY_BLANKET, ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    lines = bot.problems(guild)
    channel = interaction.channel
    try:
        forum = bot.reporter.forum(guild)  # without it, the button couldn't work
        if isinstance(channel, discord.TextChannel):
            message = await channel.send(
                messages.panel_text(forum.mention), view=PanelView(bot.reporter)
            )
            lines.append(messages.button_posted_text(message.jump_url))
        else:
            lines.append(messages.NOT_TEXT_CHANNEL)
    except RuntimeError:
        pass  # no forum: already in lines
    except discord.HTTPException as e:
        lines.append(messages.discord_refused_text(e.text))
    await interaction.edit_original_response(content="\n".join(lines)[:2000])


def main() -> None:
    db = Database(ROOT / "errata.db")
    try:
        ErrataBot(load_config(), db).run(load_token(), root_logger=True)
    except discord.LoginFailure:
        sys.exit("Discord rejected the token. Reset it in the developer portal and update .env.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
