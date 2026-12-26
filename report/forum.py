"""Everything done in the forum: posting, editing, moving, resolving and deleting reports.
Also keeps the to-do and log channels up to date.
"""

import asyncio
import dataclasses
import datetime as dt
import logging
from typing import Any, cast

import discord

from config import Config
from db import Database, Post, Report
from report import messages
from report.editing import ReportView, TodoView, ready_after_edit
from report.messages import (
    RESULTS,
    Draft,
    log_message,
    needs_ready_button,
    report_embed,
    result_text,
    todo_message,
)

log = logging.getLogger("errata")

STATUS_TAGS = ("Open", "Resolved")
# After this long, a report is listed even if "Ready for review" wasn't pressed.
READY_AFTER = dt.timedelta(days=1)


class Reporter:
    def __init__(self, client: discord.Client, config: Config, db: Database):
        self.client = client
        self.config = config
        self.db = db
        # One report at a time, so two people can't create the same post at once.
        self.lock = asyncio.Lock()
        self.guild: discord.Guild | None = None  # set once the bot has connected
        self.outdated: set[int] = set()  # posts whose tags couldn't be updated yet

    def is_reviewer(self, user: discord.abc.User) -> bool:
        """Whether someone is blanket or on the review committee."""
        roles = getattr(user, "roles", ())  # only members of the server have them
        return user.id == self.config.owner_id or any(
            r.id == self.config.review_role for r in roles
        )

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

    # Hold self.lock while calling add, edit, resolve or mark_ready.
    # Once a report is saved, later problems are only logged, so nobody sends it twice.

    async def add(
        self, guild: discord.Guild, user: discord.abc.User, draft: Draft
    ) -> tuple[int, str]:
        """Post and save a new report. Returns its id and link."""
        ready = not needs_ready_button(draft.kind)
        embed = report_embed(draft.kind, draft.details, ready=ready)
        view = ReportView(self, ready=ready)
        thread, message = await self.send(guild, draft, user.id, embed, view)
        report_id = self.db.add_report(
            book=draft.book,
            exercise=draft.exercise,
            thread_id=thread.id,
            message_id=message.id,
            kind=draft.kind,
            details=draft.details,
            reporter_id=user.id,
            reporter_name=user.display_name,
            ready=ready,
        )
        await self.update_lists()
        return report_id, message.jump_url

    async def edit(self, guild: discord.Guild, report: Report, draft: Draft, editor_id: int) -> str:
        """Change a report, moving it if its exercise changed. Returns its link.

        Discord goes first, since it's more likely to fail than the database.
        """
        post = self.db.post(report.post_id)
        ready = ready_after_edit(report, draft.kind, editor_id)
        embed = report_embed(
            draft.kind,
            draft.details,
            status=report.status,
            note=report.note,
            reviewer=report.reviewer_name,
            ready=ready,
        )
        changed = dataclasses.replace(report, ready=ready)
        if report.ready and not ready:
            changed.todo_id = None  # its entry is about to be removed
        view = self.report_view(changed)
        moving = (draft.book, draft.exercise) != (post.book, post.exercise)
        if not moving or await self.rename(guild, post, draft):
            self.db.edit_report(
                report.id, kind=draft.kind, details=draft.details, editor_id=editor_id
            )
            self.db.set_ready(report.id, ready)
            if moving:
                self.db.rename_post(post, draft.book, draft.exercise)
            link = await self.change_message(post, report.message_id, embed=embed, view=view)
            await self.update_lists(report.id)  # last, since it can add a button to the report
            return link

        thread, message = await self.send(
            guild, draft, report.reporter_id, embed, view, is_open=report.status == "open"
        )
        self.db.edit_report(report.id, kind=draft.kind, details=draft.details, editor_id=editor_id)
        self.db.move_report(
            report.id,
            book=draft.book,
            exercise=draft.exercise,
            thread_id=thread.id,
            message_id=message.id,
        )
        self.db.set_ready(report.id, ready)
        await self.update_lists(report.id)
        text = messages.moved_text(draft.title, message.jump_url)
        try:
            await self.change_message(post, report.message_id, content=text, embed=None, view=None)
        except discord.NotFound:
            pass  # deleted by hand
        await self.update_post(post)
        if report.status != "open":
            moved = self.db.report(report.id)
            assert moved is not None
            await self.update_post(self.db.post(moved.post_id))
        return message.jump_url

    async def resolve(
        self, report: Report, status: str, note: str, reviewer: discord.abc.User
    ) -> None:
        """Accept, reject or reopen a report."""
        reviewer_id, name = (None, "") if status == "open" else (reviewer.id, reviewer.display_name)
        post = self.db.post(report.post_id)
        embed = report_embed(report.kind, report.details, status=status, note=note, reviewer=name)
        view = self.report_view(dataclasses.replace(report, status=status, ready=True))
        await self.change_message(post, report.message_id, embed=embed, view=view)
        self.db.set_result(report.id, status, note, reviewer_id, name)
        # No ping for a new note, or about the reviewer's own report.
        if status not in ("open", report.status) and report.reporter_id != reviewer.id:
            await self.notify(post, report, status, note)
        await self.update_post(post)
        await self.update_lists(report.id)

    async def notify(self, post: Post, report: Report, status: str, note: str) -> None:
        """Reply to a report with its result, and ping the reporter."""
        mentions = discord.AllowedMentions(
            users=[discord.Object(report.reporter_id)], replied_user=False
        )
        try:
            thread = await self.fetch_thread(post.thread_id)
            await thread.send(
                result_text(report.reporter_id, report.kind, status, note),
                reference=thread.get_partial_message(report.message_id),
                allowed_mentions=mentions,
            )
        except Exception as e:
            log.warning("Couldn't tell the reporter of report %s: %s", report.id, e)

    async def mark_ready(self, report: Report, details: str) -> None:
        """The reporter has finished writing, and may have changed the details."""
        post = self.db.post(report.post_id)
        embed = report_embed(report.kind, details)
        view = self.report_view(dataclasses.replace(report, ready=True))
        await self.change_message(post, report.message_id, embed=embed, view=view)
        if details != report.details:
            self.db.edit_report(
                report.id, kind=report.kind, details=details, editor_id=report.reporter_id
            )
        self.db.set_ready(report.id)
        await self.update_lists(report.id)

    async def send(
        self,
        guild: discord.Guild,
        draft: Draft,
        reporter_id: int,
        embed: discord.Embed,
        view: discord.ui.View,
        *,
        is_open: bool = True,
    ) -> tuple[discord.Thread, discord.Message]:
        """Post a report on Discord without saving it. An open one reopens its post."""
        forum = self.forum(guild)
        thread = await self.find_post(forum, draft)
        content = messages.reported_text(reporter_id)
        mentions = discord.AllowedMentions(users=[discord.Object(reporter_id)])
        wanted = {draft.book.lower(), "open" if is_open else "resolved"}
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
        if not is_open:
            if thread.archived:
                await thread.edit(archived=False)
        elif thread.archived or thread.locked or set(thread.applied_tags) != set(tags):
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

    async def update_post(self, post: Post) -> None:
        """Set a post's tags and lock from its reports: Open, or Resolved and locked.

        A post with no reports left is locked with only its book's tag.
        """
        reports = self.db.reports(post.book, post.exercise)
        is_open = any(r.status == "open" for r in reports)
        wanted = {post.book.lower()}
        if reports:
            wanted.add("open" if is_open else "resolved")
        try:
            thread = await self.fetch_thread(post.thread_id)
            forum = self.forum(thread.guild)
            tags = [t for t in forum.available_tags if t.name.lower() in wanted]
            if thread.locked == is_open or set(thread.applied_tags) != set(tags):
                await thread.edit(archived=False, locked=not is_open, applied_tags=tags)
        except discord.NotFound:
            pass  # deleted by hand
        except Exception as e:
            log.warning("Couldn't update the tags of %s %s: %s", post.book, post.exercise, e)
            self.outdated.add(post.id)
            return
        self.outdated.discard(post.id)

    def find_channel(self, name: str) -> discord.TextChannel | None:
        for channel in self.guild.text_channels if self.guild else ():
            if channel.name.lower() == name.lower():
                return channel
        return None

    def todo_channel(self) -> discord.TextChannel | None:
        return self.find_channel(self.config.todo)

    def log_channel(self) -> discord.TextChannel | None:
        return self.find_channel(self.config.log)

    def report_view(self, report: Report) -> ReportView:
        """The buttons a report should have now."""
        channel, link = self.todo_channel(), None
        if channel is not None and report.todo_id is not None:
            link = channel.get_partial_message(report.todo_id).jump_url
        finished = report.status != "open"
        return ReportView(self, ready=report.ready, finished=finished, todo_link=link)

    async def update_lists(self, changed: int | None = None) -> None:
        """Add or remove to-do and log entries as needed, and rewrite the changed report's."""
        await self.update_todo(changed)
        await self.update_log(changed)

    async def update_todo(self, changed: int | None) -> None:
        channel = self.todo_channel()
        if channel is None:  # the bot warns about this at startup
            return
        for report in self.db.todo_reports():
            age = dt.datetime.now(dt.UTC) - dt.datetime.fromisoformat(report.created_at)
            wanted = report.status == "open" and (report.ready or age >= READY_AFTER)
            listed = report.todo_id is not None
            if wanted == listed and report.id != changed:
                continue
            try:
                await self.update_entry(channel, report, wanted)
            except Exception as e:
                log.warning("Couldn't update the to-do entry of report %s: %s", report.id, e)

    async def update_log(self, changed: int | None) -> None:
        channel = self.log_channel()
        if channel is None:  # the bot warns about this at startup
            return
        for report in self.db.log_reports():
            wanted = report.status in RESULTS
            listed = report.log_id is not None
            if wanted == listed and report.id != changed:
                continue
            try:
                await self.update_log_entry(channel, report, wanted)
            except Exception as e:
                log.warning("Couldn't update the log entry of report %s: %s", report.id, e)

    async def update_log_entry(
        self, channel: discord.TextChannel, report: Report, wanted: bool
    ) -> None:
        text, embed = log_message(self.db.post(report.post_id), report, channel.guild.id)
        log_id = await self.sync_entry(channel, report.log_id, wanted, text, embed)
        self.db.set_log(report.id, log_id)

    async def sync_entry(
        self,
        channel: discord.TextChannel,
        entry_id: int | None,
        wanted: bool,
        text: str,
        embed: discord.Embed | None,
        view: discord.ui.View | None = None,
    ) -> int | None:
        """Post, rewrite or delete an entry. Returns its id, or None if there isn't one now."""
        if entry_id is not None:
            entry = channel.get_partial_message(entry_id)
            try:
                if wanted:
                    await entry.edit(content=text, embed=embed, view=view)
                    return entry_id
                await entry.delete()
            except discord.NotFound:
                pass  # deleted by hand
        if not wanted:
            return None
        entry = await channel.send(
            text,
            embed=embed or discord.utils.MISSING,
            view=view or discord.utils.MISSING,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return entry.id

    async def update_entry(
        self, channel: discord.TextChannel, report: Report, wanted: bool
    ) -> None:
        text, embed = todo_message(self.db.post(report.post_id), report, channel.guild.id)
        view = TodoView(self)
        new_id = await self.sync_entry(channel, report.todo_id, wanted, text, embed, view)
        self.db.set_todo(report.id, new_id)
        if new_id not in (None, report.todo_id):
            await self.link_entry(dataclasses.replace(report, todo_id=new_id))

    async def link_entry(self, report: Report) -> None:
        """Add the button that links a report to its new to-do entry."""
        try:
            await self.change_message(
                self.db.post(report.post_id), report.message_id, view=self.report_view(report)
            )
        except Exception as e:
            log.warning("Couldn't link report %s to its to-do entry: %s", report.id, e)

    async def catch_up(self) -> None:
        """Retry what failed, and list reports that have waited a day or aren't logged yet."""
        async with self.lock:
            for post_id in list(self.outdated):
                post = self.db.find_post(post_id)
                if post is None or not post.thread_id:  # renamed since
                    self.outdated.discard(post_id)
                else:
                    await self.update_post(post)
            await self.update_lists()

    async def message_deleted(self, message_id: int) -> None:
        """Handle a message deleted by hand, which may not be a report."""
        async with self.lock:
            report = self.db.report_at(message_id)
            if report is not None and report.status != "deleted":
                self.db.delete_report(report.id)
                await self.update_post(self.db.post(report.post_id))
                await self.update_lists()

    async def post_deleted(self, thread_id: int) -> None:
        """Handle a forum post deleted by hand."""
        async with self.lock:
            self.db.delete_reports_in(thread_id)
            await self.update_lists()
