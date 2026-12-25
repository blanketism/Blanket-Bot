"""Everything done in the forum: posting, editing, moving and deleting reports."""

import asyncio
from typing import Any, cast

import discord

from config import Config
from db import Database, Post, Report
from report import messages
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

    async def fetch_thread(self, thread_id: int) -> discord.Thread:
        return cast(discord.Thread, await self.client.fetch_channel(thread_id))

    async def find_post(self, forum: discord.ForumChannel, draft: Draft) -> discord.Thread | None:
        thread_id = self.db.thread_id(draft.book, draft.exercise)
        if thread_id is not None:
            try:
                return await self.fetch_thread(thread_id)
            except discord.NotFound:
                pass
        # blanket can also make posts by hand, which the database doesn't know about.
        return await self.find_thread(forum, draft.title)

    async def find_existing(
        self, guild: discord.Guild, draft: Draft
    ) -> tuple[discord.Thread | None, list[Report]]:
        reports = self.db.reports(draft.book, draft.exercise)
        if not reports:
            return None, []
        thread = await self.find_post(self.forum(guild), draft)
        return (thread, reports) if thread else (None, [])

    # Hold self.lock while calling add or edit.

    async def add(
        self, guild: discord.Guild, user: discord.abc.User, draft: Draft, view: discord.ui.View
    ) -> tuple[int, str]:
        """Post and save a new report. Returns its id and link."""
        thread, message = await self.send(guild, draft, user.id, view)
        report_id = self.db.add_report(
            book=draft.book,
            exercise=draft.exercise,
            thread_id=thread.id,
            message_id=message.id,
            kind=draft.kind,
            details=draft.details,
            reporter_id=user.id,
            reporter_name=user.display_name,
        )
        return report_id, message.jump_url

    async def edit(
        self,
        guild: discord.Guild,
        report: Report,
        draft: Draft,
        editor_id: int,
        view: discord.ui.View,
    ) -> str:
        """Change a report, moving it if its exercise changed. Returns its link.

        Discord goes first, since it's more likely to fail than the database.
        """
        post = self.db.post(report.post_id)
        moving = (draft.book, draft.exercise) != (post.book, post.exercise)
        if not moving or await self.rename(guild, post, draft):
            self.db.edit_report(
                report.id, kind=draft.kind, details=draft.details, editor_id=editor_id
            )
            if moving:
                self.db.rename_post(post, draft.book, draft.exercise)
            return await self.change_message(post, report.message_id, embed=report_embed(draft))

        thread, message = await self.send(guild, draft, report.reporter_id, view)
        self.db.edit_report(report.id, kind=draft.kind, details=draft.details, editor_id=editor_id)
        self.db.move_report(
            report.id,
            book=draft.book,
            exercise=draft.exercise,
            thread_id=thread.id,
            message_id=message.id,
        )
        text = messages.moved_text(draft.title, message.jump_url)
        try:
            await self.change_message(post, report.message_id, content=text, embed=None, view=None)
        except discord.NotFound:
            pass  # deleted by hand
        await self.lock_if_empty(post)
        return message.jump_url

    async def send(
        self, guild: discord.Guild, draft: Draft, reporter_id: int, view: discord.ui.View
    ) -> tuple[discord.Thread, discord.Message]:
        """Post a report on Discord without saving it."""
        forum = self.forum(guild)
        thread = await self.find_post(forum, draft)
        content = messages.reported_text(reporter_id)
        embed = report_embed(draft)
        mentions = discord.AllowedMentions(users=[discord.Object(reporter_id)])
        wanted = {draft.book.lower(), "open"}
        tags = [t for t in forum.available_tags if t.name.lower() in wanted]

        if thread is None:
            return await forum.create_thread(
                name=draft.title,
                content=content,
                embed=embed,
                view=view,
                applied_tags=tags,
                allowed_mentions=mentions,
            )
        if thread.archived or thread.locked or set(thread.applied_tags) != set(tags):
            await thread.edit(archived=False, locked=False, applied_tags=tags)
        message = await thread.send(content, embed=embed, view=view, allowed_mentions=mentions)
        return thread, message

    async def rename(self, guild: discord.Guild, post: Post, draft: Draft) -> bool:
        """Rename a post on Discord to the right exercise.

        Returns False if it can't be: it has other reports, or that exercise has its own post.
        """
        forum = self.forum(guild)
        if len(self.db.reports(post.book, post.exercise)) > 1:
            return False
        other = await self.find_post(forum, draft)
        if other is not None and other.id != post.thread_id:
            return False
        thread = await self.fetch_thread(post.thread_id)
        books = {post.book.lower(), draft.book.lower()}
        tags = [t for t in thread.applied_tags if t.name.lower() not in books]
        tags += [t for t in forum.available_tags if t.name.lower() == draft.book.lower()]
        await thread.edit(name=draft.title, archived=False, applied_tags=tags)
        return True

    async def change_message(self, post: Post, message_id: int, **changes: Any) -> str:
        """Edit a message in a post. Returns the message's link."""
        thread = await self.fetch_thread(post.thread_id)
        if thread.archived:  # messages in archived posts can't be edited
            await thread.edit(archived=False)
        message = thread.get_partial_message(message_id)
        await message.edit(**changes)
        return message.jump_url

    async def lock_if_empty(self, post: Post) -> None:
        """Lock a post that has no reports left, and take off its Open tag."""
        if self.db.reports(post.book, post.exercise):
            return
        try:
            thread = await self.fetch_thread(post.thread_id)
        except discord.NotFound:
            return  # deleted by hand
        tags = [t for t in thread.applied_tags if t.name.lower() != "open"]
        await thread.edit(archived=False, locked=True, applied_tags=tags)

    async def message_deleted(self, message_id: int) -> None:
        """Handle a message deleted by hand, which may not be a report."""
        async with self.lock:
            report = self.db.report_at(message_id)
            if report is not None and report.status != "deleted":
                self.db.delete_report(report.id)
                await self.lock_if_empty(self.db.post(report.post_id))

    async def post_deleted(self, thread_id: int) -> None:
        """Handle a forum post deleted by hand."""
        async with self.lock:
            self.db.delete_reports_in(thread_id)
