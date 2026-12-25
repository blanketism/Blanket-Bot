"""Finding and creating exercise posts, and adding reports to them."""

import asyncio
from typing import cast

import discord

from config import Book, Config
from db import Database, Report
from report.messages import Draft, report_embed

STATUS_TAGS = ("Open", "Resolved", "Rejected")


class Reporter:
    def __init__(self, client: discord.Client, config: Config, db: Database):
        self.client = client
        self.config = config
        self.db = db
        # One report at a time, so two people can't create the same post at once.
        self.lock = asyncio.Lock()

    def forum(self, guild: discord.Guild) -> discord.ForumChannel:
        for forum in guild.forums:
            if forum.name.lower() == self.config.forum.lower():
                return forum
        raise RuntimeError(f"No forum named #{self.config.forum} that the bot can see.")

    async def find_thread(self, forum: discord.ForumChannel, title: str) -> discord.Thread | None:
        for thread in forum.threads:
            if thread.name.lower() == title.lower():
                return thread
        async for thread in forum.archived_threads(limit=None):
            if thread.name.lower() == title.lower():
                return thread
        return None

    async def post_for(
        self, forum: discord.ForumChannel, book: Book, exercise: str
    ) -> discord.Thread | None:
        thread_id = self.db.thread_id(book.tag, exercise)
        if thread_id is not None:
            try:
                return cast(discord.Thread, await self.client.fetch_channel(thread_id))
            except discord.NotFound:
                pass
        # blanket can also make posts by hand, which the database doesn't know about.
        return await self.find_thread(forum, f"{book.tag} {exercise}")

    def open_tags(self, forum: discord.ForumChannel, book: Book) -> list[discord.ForumTag]:
        wanted = {book.tag.lower(), "open"}
        return [t for t in forum.available_tags if t.name.lower() in wanted]

    async def add(
        self,
        guild: discord.Guild,
        user: discord.abc.User,
        draft: Draft,
        exercise: str,
        view: discord.ui.View,
    ) -> discord.Message:
        """Post and save a report. Hold self.lock while calling this."""
        book = self.config.book(draft.book)
        forum = self.forum(guild)
        thread = await self.post_for(forum, book, exercise)
        content = f"Reported by {user.mention}"
        embed = report_embed(draft.kind, draft.details)
        mentions = discord.AllowedMentions(users=[user])

        if thread is None:
            thread, message = await forum.create_thread(
                name=f"{book.tag} {exercise}",
                content=content,
                embed=embed,
                view=view,
                applied_tags=self.open_tags(forum, book),
                allowed_mentions=mentions,
            )
        else:
            tags = self.open_tags(forum, book)
            if thread.archived or thread.locked or set(thread.applied_tags) != set(tags):
                await thread.edit(archived=False, locked=False, applied_tags=tags)
            message = await thread.send(
                content, embed=embed, view=view, allowed_mentions=mentions
            )

        self.db.add_report(
            book=book.tag,
            exercise=exercise,
            thread_id=thread.id,
            message_id=message.id,
            kind=draft.kind,
            details=draft.details,
            reporter_id=user.id,
            reporter_name=user.display_name,
        )
        return message

    async def existing(
        self, guild: discord.Guild, book: Book, exercise: str
    ) -> tuple[discord.Thread | None, list[Report]]:
        reports = self.db.reports(book.tag, exercise)
        if not reports:
            return None, []
        thread = await self.post_for(self.forum(guild), book, exercise)
        return (thread, reports) if thread else (None, [])
