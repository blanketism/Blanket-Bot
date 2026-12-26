"""Offline tests, with a stand-in for Discord. Run: python -m unittest"""

import datetime as dt
import logging
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord

import bot
from config import load_config
from db import Database
from report.editing import (
    EditForm,
    PrivateEditButton,
    ReportView,
    TodoView,
    editable_fields,
    update_buttons,
)
from report.form import ExistingPostView, ReportForm, TryAgainView, submit
from report.forum import Reporter
from report.messages import Draft


class FakeThread:
    def __init__(self, id, name, tags):
        self.id, self.name, self.applied_tags = id, name, tags
        self.archived = self.locked = False
        self.jump_url = f"https://discord.test/{id}"
        self.sent = 0
        self.messages = {}  # what each message was last edited to

    def get_partial_message(self, id):
        async def edit(**changes):
            self.messages.setdefault(id, {}).update(changes)

        return NS(edit=edit, jump_url=self.jump_url)

    async def edit(self, **changes):
        for key, value in changes.items():
            setattr(self, key, value)

    async def send(self, content, **kwargs):
        self.sent += 1
        self.last = (content, kwargs)
        return NS(id=self.id * 100 + self.sent, jump_url=self.jump_url)


class FakeForum:
    name = "errata"
    mention = "#errata"
    id = 1

    def __init__(self):
        self.threads = []
        self.available_tags = [
            Tag(n) for n in ("Axler", "Dummit & Foote", "Folland", "Open", "Resolved")
        ]

    async def archived_threads(self, limit=None):
        for t in ():
            yield t

    async def create_thread(self, *, name, applied_tags=(), **kwargs):
        thread = FakeThread(len(self.threads) + 10, name, list(applied_tags))
        self.threads.append(thread)
        return thread, NS(id=thread.id * 100, jump_url=thread.jump_url)


class FakeChannel:
    """The to-do or log channel: entries holds what's listed now."""

    guild = NS(id=7)

    def __init__(self, name):
        self.name = name
        self.entries = {}
        self.next_id = 1

    async def send(self, content, **kwargs):
        self.next_id += 1
        self.entries[self.next_id] = {"content": content, **kwargs}
        return NS(id=self.next_id)

    def get_partial_message(self, id):
        def check():
            if id not in self.entries:
                raise discord.NotFound(NS(status=404, reason="gone"), "gone")

        async def edit(**changes):
            check()
            self.entries[id] = changes

        async def delete():
            check()
            del self.entries[id]

        return NS(edit=edit, delete=delete, jump_url=f"https://discord.test/todo/{id}")

    def texts(self):
        return [e["content"] for e in self.entries.values()]


class Tag:
    def __init__(self, name):
        self.name = name


COMMITTEE = load_config().review_role


def user(id, *roles):
    return NS(
        id=id,
        mention=f"<@{id}>",
        display_name=f"user{id}",
        roles=[NS(id=r) for r in roles],
    )


def interaction(guild, who):
    i = MagicMock()
    i.guild, i.user = guild, who
    i.response = MagicMock(
        send_message=AsyncMock(),
        defer=AsyncMock(),
        edit_message=AsyncMock(),
        send_modal=AsyncMock(),
    )
    i.edit_original_response = AsyncMock()
    i.followup.send = AsyncMock()
    i.response.is_done = lambda: i.response.defer.called or i.response.send_message.called
    return i


class FlowTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.forum = FakeForum()
        self.todo = FakeChannel("errata-todo")
        self.log = FakeChannel("errata-log")
        self.guild = NS(forums=[self.forum], text_channels=[self.todo, self.log])
        self.guild.get_role = lambda id: None
        self.reporter = Reporter(NS(fetch_channel=self.fetch), load_config(), self.db)
        self.reporter.guild = self.guild

    async def fetch(self, id):
        for t in self.forum.threads:
            if t.id == id:
                t.guild = self.guild
                return t
        raise discord.NotFound(NS(status=404, reason="gone"), "gone")

    async def send(self, exercise, who=1, details="wrong sign", book="Axler", kind="typo"):
        i = interaction(self.guild, user(who))
        await submit(self.reporter, i, Draft(book, exercise, kind, details))
        for thread in self.forum.threads:
            thread.messages.clear()  # only later changes matter
        return i

    async def test_new_exercise_gets_a_tagged_post(self):
        i = await self.send("2c17")
        [thread] = self.forum.threads
        self.assertEqual(thread.name, "Axler 2C17")
        self.assertEqual({t.name for t in thread.applied_tags}, {"Axler", "Open"})
        self.assertIn("Axler 2C17", i.edit_original_response.call_args.kwargs["content"])
        [saved] = self.db.reports("Axler", "2C17")
        self.assertEqual(
            (saved.details, saved.reporter_id, saved.status), ("wrong sign", 1, "open")
        )

    async def test_spellings_share_a_post_and_ask_first(self):
        await self.send("2C17")
        for spelling in ("2c17", "2.C.17"):
            i = await self.send(spelling, who=2)
            view = i.edit_original_response.call_args.kwargs["view"]
            self.assertIsInstance(view, ExistingPostView)
        self.assertEqual(len(self.forum.threads), 1)
        self.assertEqual(len(self.db.reports("Axler", "2C17")), 1)

    async def test_add_my_report_reopens_a_finished_post_once(self):
        await self.send("2C17")
        [thread] = self.forum.threads
        thread.locked = thread.archived = True
        thread.applied_tags = [
            t for t in self.forum.available_tags if t.name in ("Axler", "Resolved")
        ]
        i = await self.send("2C17", who=2)
        view = i.edit_original_response.call_args.kwargs["view"]
        for _ in range(2):  # a double press
            await view.add.callback(interaction(self.guild, user(2)))
        self.assertFalse(thread.locked or thread.archived)
        self.assertEqual({t.name for t in thread.applied_tags}, {"Axler", "Open"})
        self.assertEqual(thread.sent, 1)
        self.assertEqual(len(self.db.reports("Axler", "2C17")), 2)

    async def test_editing_keeps_every_old_version(self):
        await self.send("2C17", details="first")
        await self.send("2C18", details="someone else's")
        [report] = self.db.reports("Axler", "2C17")
        self.db.edit_report(report.id, kind="logic", details="second", editor_id=1)
        self.db.edit_report(report.id, kind="logic", details="third", editor_id=1)
        [report] = self.db.reports("Axler", "2C17")
        self.assertEqual((report.kind, report.details), ("logic", "third"))
        old = self.db.conn.execute("SELECT old_kind, old_details FROM edits ORDER BY id")
        self.assertEqual([tuple(row) for row in old], [("typo", "first"), ("logic", "second")])
        [other] = self.db.reports("Axler", "2C18")
        self.assertEqual((other.kind, other.details), ("typo", "someone else's"))

    async def test_report_is_found_by_its_message(self):
        await self.send("2C17")
        await self.send("2C18")
        for saved in self.db.reports("Axler", "2C17") + self.db.reports("Axler", "2C18"):
            self.assertEqual(self.db.report_at(saved.message_id), saved)
        self.assertIsNone(self.db.report_at(12345))

    async def test_who_can_edit_what(self):
        reporter, reviewer, stranger = 1, 2, 3
        await self.send("2C17", who=reporter)
        [report] = self.db.reports("Axler", "2C17")
        everything = {"book", "exercise", "kind", "details"}
        for status, reporter_fields in (
            ("open", everything),
            ("accepted", set()),
            ("rejected", set()),
        ):
            report.status = status
            with self.subTest(status):
                for who, is_reviewer, fields in (
                    (reporter, False, reporter_fields),
                    (reviewer, True, everything - {"details"}),
                    (stranger, False, set()),
                ):
                    self.assertEqual(editable_fields(report, who, is_reviewer=is_reviewer), fields)
        report.status = "open"
        self.assertEqual(editable_fields(report, reporter, is_reviewer=True), everything)

    def on_message(self, report, who):
        i = interaction(self.guild, user(who))
        i.message = NS(id=report.message_id)
        return i

    async def press_edit(self, report, who):
        i = self.on_message(report, who)
        await ReportView(self.reporter, ready=False).edit.callback(i)
        return i

    async def submit_edit(self, form, report, who, kind, details, book="Axler", exercise="2C17"):
        form.book._values, form.exercise._value = [book], exercise
        form.kind._values, form.details._value = [kind], details
        i = self.on_message(report, who)
        await form.on_submit(i)
        return i

    async def test_reporter_edits_type_and_details(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        form = (await self.press_edit(report, who=1)).response.send_modal.call_args.args[0]
        self.assertEqual(form.details.default, "wrong sign")
        await self.submit_edit(form, report, 1, "logic", "wrong case")
        embed = self.forum.threads[0].messages[report.message_id]["embed"]
        self.assertEqual((embed.title, embed.description), ("Logical Error", "wrong case"))
        [report] = self.db.reports("Axler", "2C17")
        self.assertEqual((report.kind, report.details), ("logic", "wrong case"))

    async def test_editing_from_the_private_confirmation(self):
        sent = await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        [button] = sent.edit_original_response.call_args.kwargs["view"].children
        match = PrivateEditButton.__discord_ui_compiled_template__.fullmatch(button.custom_id)
        button = await PrivateEditButton.from_custom_id(MagicMock(), MagicMock(), match)

        press = interaction(self.guild, user(1))
        press.client = NS(reporter=self.reporter)
        await button.callback(press)
        form = press.response.send_modal.call_args.args[0]

        form.book._values, form.exercise._value = ["Axler"], "2C17"
        form.kind._values, form.details._value = ["logic"], "wrong case"
        i = interaction(self.guild, user(1))
        i.message = NS(id=555)  # the private message
        await form.on_submit(i)

        embed = self.forum.threads[0].messages[report.message_id]["embed"]
        self.assertEqual((embed.title, embed.description), ("Logical Error", "wrong case"))
        self.assertIn("Logical Error", i.edit_original_response.call_args.kwargs["content"])
        saved = self.db.report(report.id)
        self.assertEqual((saved.kind, saved.details), ("logic", "wrong case"))

    async def test_unchanged_edit_changes_nothing(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        form = EditForm(self.reporter, report, {"kind", "details"})
        i = await self.submit_edit(form, report, 1, "typo", "wrong sign")
        i.edit_original_response.assert_not_called()
        self.assertEqual((self.edits(), self.forum.threads[0].messages), ([], {}))

    async def test_owner_edits_the_type_but_not_the_text(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        owner = self.reporter.config.owner_id
        form = (await self.press_edit(report, owner)).response.send_modal.call_args.args[0]
        self.assertEqual(
            [f["label"] for f in form.to_dict()["components"]],
            ["Book", "Exercise Number", "Submission Type"],
        )
        await self.submit_edit(form, report, owner, "logic", "")
        [report] = self.db.reports("Axler", "2C17")
        self.assertEqual((report.kind, report.details), ("logic", "wrong sign"))

    async def test_edit_refuses_strangers_and_finished_reports(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        form = EditForm(self.reporter, report, {"kind", "details"})
        stranger = await self.press_edit(report, who=2)
        self.db.conn.execute("UPDATE reports SET status = 'accepted'")
        late = await self.submit_edit(form, report, 1, "logic", "too late")
        stranger.response.send_modal.assert_not_called()
        late.edit_original_response.assert_not_called()
        for refusal in (stranger.response.send_message, late.followup.send):
            self.assertTrue(refusal.call_args.kwargs["ephemeral"])
        [report] = self.db.reports("Axler", "2C17")
        self.assertEqual((report.kind, report.details), ("typo", "wrong sign"))

    def edits(self):
        return [tuple(r) for r in self.db.conn.execute("SELECT old_book, old_exercise FROM edits")]

    async def edit_exercise(self, exercise, book="Axler"):
        """The reporter of the first report on Axler 2C17 changes its exercise."""
        report = self.db.reports("Axler", "2C17")[0]
        form = (await self.press_edit(report, who=1)).response.send_modal.call_args.args[0]
        return await self.submit_edit(form, report, 1, "typo", "wrong sign", book, exercise)

    async def test_only_report_with_wrong_exercise_renames_the_post(self):
        await self.send("2C17")
        [thread] = self.forum.threads
        thread.archived = True
        await self.edit_exercise("1.2.3", book="Dummit & Foote")
        self.assertEqual(thread.name, "Dummit & Foote 1.2.3")
        self.assertEqual({t.name for t in thread.applied_tags}, {"Dummit & Foote", "Open"})
        self.assertFalse(thread.archived)
        [moved] = self.db.reports("Dummit & Foote", "1.2.3")
        self.assertEqual(moved.details, "wrong sign")
        self.assertEqual(self.edits(), [("Axler", "2C17")])
        # The old exercise starts fresh: its next report must not land in the renamed post.
        await self.send("2C17", who=2)
        self.assertEqual(
            [t.name for t in self.forum.threads], ["Dummit & Foote 1.2.3", "Axler 2C17"]
        )

    async def test_deleted_reports_stay_with_their_exercise(self):
        await self.send("2C17", details="old")
        [old] = self.db.reports("Axler", "2C17")
        await self.reporter.message_deleted(old.message_id)
        await self.send("2C17")
        await self.edit_exercise("2C18")
        [thread] = self.forum.threads
        self.assertEqual(thread.name, "Axler 2C18")
        self.assertEqual(self.db.post(self.db.report(old.id).post_id).exercise, "2C17")
        # The old exercise must not lead to the renamed post.
        self.assertIsNone(self.db.thread_id("Axler", "2C17"))
        await self.send("2C17", who=2)
        self.assertEqual([t.name for t in self.forum.threads], ["Axler 2C18", "Axler 2C17"])
        self.assertEqual(len(self.db.reports("Axler", "2C17")), 1)

    async def test_rename_onto_an_exercise_whose_post_was_deleted(self):
        await self.send("2C18", who=2)
        self.forum.threads[0] = FakeThread(99, "something else", [])
        await self.send("2C17")
        thread = self.forum.threads[-1]
        await self.edit_exercise("2C18")
        self.assertEqual(self.db.thread_id("Axler", "2C18"), thread.id)
        [report] = self.db.reports("Axler", "2C18")
        self.assertEqual(report.reporter_id, 1)

    async def test_reports_of_a_deleted_post_no_longer_count(self):
        await self.send("2C17", details="old")
        [old] = self.db.reports("Axler", "2C17")
        self.forum.threads[0] = FakeThread(99, "something else", [])
        await self.send("2C17", details="new")
        await self.send("2C18", who=2)
        [new] = self.db.reports("Axler", "2C17")
        self.assertEqual(new.details, "new")
        await self.edit_exercise("2C18")
        self.assertTrue(self.forum.threads[1].locked)
        # The old text is kept, but nobody can edit it.
        old = self.db.report(old.id)
        self.assertEqual((old.details, old.status), ("old", "deleted"))
        self.assertEqual(editable_fields(old, user_id=1, is_reviewer=True), set())

    async def test_deleting_messages_by_hand(self):
        client = bot.ErrataBot(load_config(), self.db)
        client.fetch_channel = self.fetch
        await self.send("2C17")
        i = await self.send("2C17", who=2)
        view = i.edit_original_response.call_args.kwargs["view"]
        await view.add.callback(interaction(self.guild, user(2)))
        [thread] = self.forum.threads
        first, second = self.db.reports("Axler", "2C17")
        await client.on_raw_message_delete(NS(message_id=12345))  # not a report
        await client.on_raw_message_delete(NS(message_id=first.message_id))
        self.assertEqual(self.db.reports("Axler", "2C17"), [second])
        self.assertFalse(thread.locked)
        await client.on_raw_bulk_message_delete(NS(message_ids={second.message_id}))
        self.assertTrue(thread.locked)
        self.assertEqual({t.name for t in thread.applied_tags}, {"Axler"})
        # With nothing left to show, the next report is posted right away.
        await self.send("2C17", who=3)
        self.assertFalse(thread.locked)
        self.assertEqual(len(self.db.reports("Axler", "2C17")), 1)

    async def test_deleting_a_post_by_hand(self):
        client = bot.ErrataBot(load_config(), self.db)
        await self.send("2C17")
        await self.send("2C18")
        gone = self.forum.threads.pop(0)
        await client.on_raw_thread_delete(NS(thread_id=gone.id))
        self.assertEqual(self.db.reports("Axler", "2C17"), [])
        self.assertEqual(len(self.db.reports("Axler", "2C18")), 1)

    async def test_unreadable_new_exercise_changes_nothing(self):
        await self.send("2C17")
        i = await self.edit_exercise("chapter 2")
        self.assertIn("Nothing was changed", i.followup.send.call_args.args[0])
        self.assertEqual(i.followup.send.call_args.kwargs["embed"].description, "wrong sign")
        self.assertEqual([t.name for t in self.forum.threads], ["Axler 2C17"])
        self.assertEqual(self.edits(), [])

    async def test_report_moves_out_of_a_shared_post(self):
        await self.send("2C17")
        i = await self.send("2C17", who=2, details="stays")
        view = i.edit_original_response.call_args.kwargs["view"]
        await view.add.callback(interaction(self.guild, user(2)))
        [before, _] = self.db.reports("Axler", "2C17")
        await self.edit_exercise("2C18")
        old, new = self.forum.threads
        self.assertEqual((old.name, new.name), ("Axler 2C17", "Axler 2C18"))
        self.assertFalse(old.locked)
        [stayed] = self.db.reports("Axler", "2C17")
        self.assertEqual(stayed.details, "stays")
        [moved] = self.db.reports("Axler", "2C18")
        self.assertEqual((moved.id, moved.reporter_id), (before.id, 1))
        self.assertNotEqual(moved.message_id, before.message_id)
        self.assertEqual(self.db.report_at(moved.message_id), moved)
        note = old.messages[before.message_id]
        self.assertIn("Moved to [Axler 2C18]", note["content"])
        self.assertEqual((note["embed"], note["view"]), (None, None))
        self.assertEqual(self.edits(), [("Axler", "2C17")])

    async def test_last_report_moving_out_locks_the_post(self):
        await self.send("2C17")
        await self.send("2C18", who=2)
        await self.edit_exercise("2C18")
        old, new = self.forum.threads
        self.assertTrue(old.locked)
        self.assertEqual({t.name for t in old.applied_tags}, {"Axler"})
        self.assertEqual(new.sent, 1)
        self.assertEqual(len(self.db.reports("Axler", "2C18")), 2)
        # A new report on the old exercise reuses and unlocks its post.
        await self.send("2C17", who=3)
        self.assertEqual((len(self.forum.threads), old.locked), (2, False))
        self.assertEqual({t.name for t in old.applied_tags}, {"Axler", "Open"})

    async def test_rate_limited_edit_can_be_retried(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        form = EditForm(self.reporter, report, {"details"})
        form.book._values, form.exercise._value = ["Axler"], "2C18"
        form.kind._values, form.details._value = ["logic"], "new text"
        i = self.on_message(report, 1)
        await i.response.defer()
        await form.on_error(i, discord.RateLimited(209.5))
        press = self.on_message(report, 1)
        await i.followup.send.call_args.kwargs["view"].again.callback(press)
        reopened = press.response.send_modal.call_args.args[0]
        self.assertEqual(
            (reopened.exercise.default, reopened.details.default), ("2C18", "new text")
        )
        # Sent from the private message, which then turns into the usual confirmation.
        i = await self.submit_edit(
            reopened, NS(message_id=555), 1, "logic", "new text", exercise="2C18"
        )
        self.assertEqual(self.forum.threads[0].name, "Axler 2C18")
        reply = i.edit_original_response.call_args.kwargs
        self.assertIn("Posted to **Axler 2C18**", reply["content"])
        self.assertEqual(reply["embeds"], [])
        self.assertIsInstance(reply["view"].children[0], PrivateEditButton)

    async def test_failed_repost_saves_nothing(self):
        await self.send("2C17")
        await self.send("2C18", who=2)
        self.forum.threads[1].send = AsyncMock(side_effect=discord.RateLimited(500))
        with self.assertRaises(discord.RateLimited):
            await self.edit_exercise("2C18")
        self.assertEqual(len(self.db.reports("Axler", "2C17")), 1)
        self.assertEqual((self.edits(), self.forum.threads[0].messages), ([], {}))

    async def test_your_own_report_is_labeled_like_the_others(self):
        await self.send("2C17")
        i = await self.send("2C17", who=2)
        titles = [e.title for e in i.edit_original_response.call_args.kwargs["embeds"]]
        self.assertEqual(
            titles,
            ["Typos/Stylistic from user1 (open)", "Typos/Stylistic from you (not posted yet)"],
        )

    async def test_rate_limit_says_when_to_try_again(self):
        draft = Draft("Axler", "2C17", "typo", "wrong sign")
        form = ReportForm(self.reporter)
        form.book._values, form.exercise._value = [draft.book], draft.exercise
        form.kind._values = [draft.kind]
        i = interaction(self.guild, user(1))
        await i.response.defer()
        await form.on_error(i, discord.RateLimited(209.5))
        self.assertIn("Try again in about 4 min", i.followup.send.call_args.args[0])
        sent = i.followup.send.call_args.kwargs
        press = interaction(self.guild, user(1))
        await sent["view"].again.callback(press)
        reopened = press.response.send_modal.call_args.args[0]
        self.assertEqual(reopened.exercise.default, "2C17")
        # Other errors get no button, since the report may have been posted after all.
        await form.on_error(i, ValueError())
        self.assertIs(i.followup.send.call_args.kwargs["view"], discord.utils.MISSING)

    async def test_failed_rename_saves_nothing(self):
        await self.send("2C17")
        self.forum.threads[0].edit = AsyncMock(side_effect=discord.RateLimited(500))
        with self.assertRaises(discord.RateLimited):
            await self.edit_exercise("2C18")
        self.assertEqual(len(self.db.reports("Axler", "2C17")), 1)
        self.assertEqual(self.edits(), [])

    async def test_already_covered_posts_nothing(self):
        await self.send("2C17")
        i = await self.send("2C17", who=2)
        view = i.edit_original_response.call_args.kwargs["view"]
        await view.covered.callback(interaction(self.guild, user(2)))
        self.assertEqual(self.forum.threads[0].sent, 0)

    async def test_bad_input_posts_nothing_and_keeps_the_text(self):
        for exercise, details in (("chapter 2", "wrong sign"), ("2C17, 2C18", "x")):
            i = await self.send(exercise, details=details)
            sent = i.response.send_message.call_args.kwargs
            self.assertIsInstance(sent["view"], TryAgainView)
            self.assertEqual(sent["view"].draft.details, details)
        self.assertEqual(self.forum.threads, [])

    async def test_deleted_post_is_replaced(self):
        await self.send("2C17")
        self.forum.threads[0] = FakeThread(99, "something else", [])
        await self.send("2C17", who=2)
        self.assertEqual(self.forum.threads[-1].name, "Axler 2C17")
        self.assertEqual(self.db.thread_id("Axler", "2C17"), self.forum.threads[-1].id)

    async def test_hand_made_post_is_reused(self):
        self.forum.threads.append(FakeThread(50, "Dummit & Foote 1.2.3", []))
        await self.send("1.2.3", book="Dummit & Foote")
        self.assertEqual(len(self.forum.threads), 1)
        self.assertEqual(self.db.thread_id("Dummit & Foote", "1.2.3"), 50)

    async def test_private_reply_fits_discords_limits(self):
        await self.send("2C17", details="x" * 4000)
        for n in range(7):
            i = await self.send("2C17", who=n, details="x" * 4000)
            view = i.edit_original_response.call_args.kwargs["view"]
            await view.add.callback(interaction(self.guild, user(n)))
        i = await self.send("2C17", details="x" * 4000)
        sent = i.edit_original_response.call_args.kwargs
        self.assertLessEqual(sum(len(e) for e in sent["embeds"]), 6000)
        self.assertLessEqual(len(sent["content"]), 2000)

    async def test_form_fits_discords_limits(self):
        form = ReportForm(self.reporter, Draft("Axler", "2C", "typo", "text"))
        fields = form.to_dict()["components"]
        self.assertEqual(
            [f["label"] for f in fields],
            ["Book", "Exercise Number", "Submission Type"],
        )
        for f in fields:
            self.assertLessEqual(len(f["label"]), 45)
            self.assertLessEqual(len(f.get("description") or ""), 100)
            self.assertLessEqual(len(f["component"].get("placeholder") or ""), 100)
            self.assertTrue(f["component"]["required"])
        self.assertEqual(fields[1]["component"]["value"], "2C")

    async def test_bot_builds_and_finds_setup_problems(self):
        client = bot.ErrataBot(load_config(), self.db)
        await client.setup_hook()
        self.forum.available_tags = [t for t in self.forum.available_tags if t.name != "Open"]
        self.guild.text_channels = []
        problems = client.problems(self.guild)
        self.assertIn("#errata has no tag 'Open'.", problems)
        self.assertTrue(any("review_role" in p for p in problems))
        for name in ("errata-todo", "errata-log"):
            self.assertIn(f"No text channel named #{name} that the bot can see.", problems)

    async def run_setup(self, channel, who=None):
        client = bot.ErrataBot(load_config(), self.db)
        i = interaction(self.guild, user(who or client.config.owner_id))
        i.client, i.channel = client, channel
        await bot.setup.callback(i)
        return i

    async def test_setup_posts_the_button_where_it_is_run(self):
        channel = MagicMock(spec=discord.TextChannel)
        channel.send = AsyncMock(return_value=NS(jump_url="https://discord.test/button"))
        i = await self.run_setup(channel)
        self.assertIsInstance(channel.send.call_args.kwargs["view"], bot.PanelView)
        self.assertIn("discord.test/button", i.edit_original_response.call_args.kwargs["content"])

    async def test_setup_refuses_other_people_threads_and_a_missing_forum(self):
        channel = MagicMock(spec=discord.TextChannel)
        channel.send = AsyncMock()
        await self.run_setup(channel, who=1)
        await self.run_setup(MagicMock(spec=discord.Thread))
        self.guild.forums = []
        i = await self.run_setup(channel)
        channel.send.assert_not_called()
        self.assertIn("No forum named", i.edit_original_response.call_args.kwargs["content"])

    async def test_rate_limit_only_refuses_when_nothing_is_left(self):
        bot.ErrataBot(load_config(), self.db)  # installs the fix
        limit = discord.http.Ratelimit(30)
        limit.limit, limit.remaining = 5, 2
        limit.reset_after = 300
        limit.expires = limit._loop.time() + 300
        await limit.acquire()
        await limit.acquire()
        self.assertEqual(limit.remaining, 0)
        with self.assertRaises(discord.RateLimited):
            await limit.acquire()

    # Resolving

    async def add_second(self, who=2, kind="typo"):
        i = await self.send("2C17", who=who, kind=kind)
        view = i.edit_original_response.call_args.kwargs["view"]
        await view.add.callback(interaction(self.guild, user(who)))

    async def resolve(self, report, status, note="", who=None):
        who = who or self.reporter.config.owner_id
        press = self.on_message(report, who)
        await ReportView(self.reporter, ready=False).resolve.callback(press)
        if not press.response.send_modal.called:
            return press
        form = press.response.send_modal.call_args.args[0]
        form.result._values, form.note._value = [status], note
        i = self.on_message(report, who)
        await form.on_submit(i)
        return i

    def tags(self, thread):
        return {t.name for t in thread.applied_tags}

    async def test_post_is_resolved_once_every_report_is(self):
        await self.send("2C17")
        await self.add_second()
        [thread] = self.forum.threads
        first, second = self.db.reports("Axler", "2C17")
        await self.resolve(first, "accepted")
        self.assertEqual((self.tags(thread), thread.locked), ({"Axler", "Open"}, False))
        await self.resolve(second, "rejected", "It's fine as is.")
        self.assertEqual((self.tags(thread), thread.locked), ({"Axler", "Resolved"}, True))
        shown = [thread.messages[r.message_id]["embed"].fields[0] for r in (first, second)]
        self.assertEqual(shown[0].name, "Fixed in the manual.")
        self.assertEqual((shown[1].name, shown[1].value), ("No change needed.", "It's fine as is."))
        # Reopening undoes the result.
        await self.resolve(second, "open")
        self.assertEqual((self.tags(thread), thread.locked), ({"Axler", "Open"}, False))
        self.assertEqual(thread.messages[second.message_id]["embed"].fields, [])

    async def test_reporter_is_pinged_with_the_result(self):
        await self.send("2C17")
        [thread], [report] = self.forum.threads, self.db.reports("Axler", "2C17")
        await self.resolve(report, "rejected", "It's fine as is.")
        content, sent = thread.last
        self.assertEqual(
            content,
            "<@1> Your report was reviewed: **No change needed**.\nIt's fine as is."
            "\n-# Have more to add? Press Report Error again for this exercise.",
        )
        self.assertEqual([u.id for u in sent["allowed_mentions"].users], [1])
        await self.resolve(report, "rejected", "A better note.")
        await self.resolve(report, "open")
        self.assertEqual(thread.sent, 1)  # no ping for a new note or for reopening
        thread.send = AsyncMock(side_effect=discord.RateLimited(500))
        await self.resolve(report, "accepted")  # a failed ping doesn't undo the result
        self.assertEqual(self.db.report(report.id).status, "accepted")
        self.assertTrue(thread.locked)

    async def test_accepted_reports_are_not_asked_for_more(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        await self.resolve(report, "accepted")
        self.assertEqual(
            self.forum.threads[0].last[0],
            "<@1> Your report was reviewed: **Fixed in the manual**. Thanks for the report!",
        )

    async def test_owner_is_not_pinged_about_their_own_report(self):
        await self.send("2C17", who=self.reporter.config.owner_id)
        [report] = self.db.reports("Axler", "2C17")
        await self.resolve(report, "accepted")
        self.assertEqual(self.forum.threads[0].sent, 0)

    async def test_entry_without_a_summary_is_only_text(self):
        await self.send("2C17", details="")
        [entry] = self.todo.entries.values()
        self.assertFalse(entry["embed"])
        self.assertIsInstance(entry["view"], TodoView)

    # The log

    async def test_colors_and_refresh(self):
        def report_color():
            embed = self.forum.threads[0].messages[report.message_id]["embed"]
            return embed.color and embed.color.value

        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        for status, color in (("accepted", 0x248046), ("rejected", 0xDA373C)):
            await self.resolve(self.db.report(report.id), status)
            [log_id] = self.log.entries
            self.assertEqual(self.log.entries[log_id]["embed"].color.value, color)
            self.assertEqual(report_color(), color)
        # Messages posted before a change of look are rewritten at startup.
        self.log.entries[log_id] = {}
        self.forum.threads[0].messages.clear()
        await update_buttons(self.reporter)
        self.assertEqual(self.log.entries[log_id]["embed"].color.value, 0xDA373C)
        self.assertEqual(report_color(), 0xDA373C)
        embed = self.forum.threads[0].messages[report.message_id]["embed"]
        self.assertIn("Reviewed by", embed.footer.text)
        await self.resolve(self.db.report(report.id), "open")
        self.assertIsNone(report_color())

    async def test_log_follows_the_result(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        self.assertEqual(self.log.entries, {})
        await self.resolve(report, "rejected", "It's fine as is.")
        [(log_id, entry)] = self.log.entries.items()
        link = f"https://discord.com/channels/7/{self.forum.threads[0].id}/{report.message_id}"
        self.assertEqual(entry["content"], f"**[Axler 2C17]({link})**: Typos/Stylistic from user1")
        embed = entry["embed"]
        owner = self.reporter.config.owner_id
        self.assertEqual(
            (embed.title, embed.description, embed.footer.text),
            ("No change needed", "It's fine as is.", f"Reviewed by user{owner}"),
        )
        # Changing the result rewrites the same entry.
        await self.resolve(self.db.report(report.id), "accepted")
        [(same_id, entry)] = self.log.entries.items()
        self.assertEqual((same_id, entry["embed"].title), (log_id, "Fixed in the manual"))
        self.assertIsNone(entry["embed"].description)
        await self.resolve(self.db.report(report.id), "open")
        self.assertEqual((self.log.entries, len(self.todo.entries)), ({}, 1))

    async def test_log_entry_follows_edits_and_deletion(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        await self.resolve(report, "accepted")
        owner = self.reporter.config.owner_id
        form = (await self.press_edit(report, owner)).response.send_modal.call_args.args[0]
        await self.submit_edit(form, report, owner, "typo", "", exercise="2C18")
        [text] = self.log.texts()
        self.assertIn("[Axler 2C18]", text)
        await self.reporter.message_deleted(report.message_id)
        self.assertEqual(self.log.entries, {})

    async def test_results_missing_from_the_log_are_added_once(self):
        real, self.log.send = self.log.send, AsyncMock(side_effect=discord.RateLimited(500))
        for exercise in ("2C17", "2C18"):
            await self.send(exercise)
            await self.resolve(self.db.reports("Axler", exercise)[0], "accepted")
        self.assertEqual((self.log.entries, self.todo.entries), ({}, {}))
        self.log.send = real
        self.db.conn.execute("UPDATE reports SET reviewer_id = NULL, reviewer_name = ''")
        await self.reporter.catch_up()
        await self.reporter.catch_up()
        self.assertEqual(len(self.log.entries), 2)
        self.assertIsNone(next(iter(self.log.entries.values()))["embed"].footer.text)

    # The review committee

    async def open_as(self, who, report):
        """Press Resolve as a committee member. Returns the form."""
        press = self.on_message(report, who.id)
        press.user = who
        await ReportView(self.reporter, ready=True).resolve.callback(press)
        return press.response.send_modal.call_args.args[0]

    async def submit_as(self, who, form, report, status, note=""):
        form.result._values, form.note._value = [status], note
        i = self.on_message(report, who.id)
        i.user = who
        await form.on_submit(i)
        return i

    async def test_committee_can_resolve_even_their_own_report(self):
        await self.send("2C17")
        await self.add_second()
        [thread] = self.forum.threads
        member = user(2, COMMITTEE)
        for report in self.db.reports("Axler", "2C17"):
            form = await self.open_as(member, report)
            await self.submit_as(member, form, report, "accepted")
            saved = self.db.report(report.id)
            self.assertEqual((saved.status, saved.reviewer_id), ("accepted", 2))
            embed = thread.messages[report.message_id]["embed"]
            self.assertEqual(embed.footer.text, "Reviewed by user2")
        self.assertEqual(thread.sent, 2)  # the second report, and one ping to the first reporter

    async def test_reviewer_is_kept_by_edits_and_cleared_by_reopening(self):
        await self.send("2C17")
        [thread], [report] = self.forum.threads, self.db.reports("Axler", "2C17")
        owner = self.reporter.config.owner_id
        await self.resolve(report, "accepted")
        form = (await self.press_edit(report, owner)).response.send_modal.call_args.args[0]
        await self.submit_edit(form, report, owner, "logic", "")
        embed = thread.messages[report.message_id]["embed"]
        self.assertEqual(embed.footer.text, f"Reviewed by user{owner}")
        await self.resolve(self.db.report(report.id), "open")
        saved = self.db.report(report.id)
        self.assertEqual((saved.reviewer_id, saved.reviewer_name), (None, ""))

    async def test_reviewers_do_not_overwrite_each_other(self):
        await self.send("2C17")
        [thread], [report] = self.forum.threads, self.db.reports("Axler", "2C17")
        first, second = user(2, COMMITTEE), user(3, COMMITTEE)
        forms = [await self.open_as(who, report) for who in (first, second)]
        await self.submit_as(first, forms[0], report, "accepted")
        late = await self.submit_as(second, forms[1], report, "rejected", "my note")
        self.assertEqual(late.followup.send.call_args.kwargs["embed"].description, "my note")
        saved = self.db.report(report.id)
        self.assertEqual((saved.status, saved.reviewer_id), ("accepted", 2))
        self.assertEqual(thread.sent, 1)

    async def test_committee_can_not_run_setup(self):
        channel = MagicMock(spec=discord.TextChannel)
        channel.send = AsyncMock()
        i = interaction(self.guild, user(2, COMMITTEE))
        i.client, i.channel = bot.ErrataBot(load_config(), self.db), channel
        await bot.setup.callback(i)
        channel.send.assert_not_called()

    async def test_wording_depends_on_the_type(self):
        await self.send("2C17", kind="alternative")
        [report] = self.db.reports("Axler", "2C17")
        for status, text in (
            ("accepted", "Added to the manual."),
            ("rejected", "Not added to the manual."),
        ):
            await self.resolve(report, status)
            embed = self.forum.threads[0].messages[report.message_id]["embed"]
            self.assertEqual(embed.fields[0].name, text)

    async def test_finished_reports_only_have_change_result(self):
        await self.send("2C17")
        [thread], [report] = self.forum.threads, self.db.reports("Axler", "2C17")

        for status in ("accepted", "rejected"):
            await self.resolve(report, status)
            self.assertEqual(self.buttons(report), ["Change result"])
        thread.messages.clear()
        await update_buttons(self.reporter)
        self.assertEqual(self.buttons(report), ["Change result"])
        await self.resolve(report, "open")
        self.assertEqual(self.buttons(report), ["Edit", "Resolve", "To-do"])

    async def test_only_the_owner_can_resolve(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        i = await self.resolve(report, "accepted", who=1)
        self.assertTrue(i.response.send_message.call_args.kwargs["ephemeral"])
        self.assertEqual(self.db.report(report.id).status, "open")

    async def test_failed_resolve_saves_nothing(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        self.reporter.change_message = AsyncMock(side_effect=discord.RateLimited(500))
        with self.assertRaises(discord.RateLimited):
            await self.resolve(report, "accepted")
        self.assertEqual(self.db.report(report.id).status, "open")

    async def test_tags_that_could_not_be_set_are_retried(self):
        await self.send("2C17")
        [thread], [report] = self.forum.threads, self.db.reports("Axler", "2C17")
        real, thread.edit = thread.edit, AsyncMock(side_effect=discord.RateLimited(500))
        await self.resolve(report, "accepted")
        self.assertEqual(self.db.report(report.id).status, "accepted")
        self.assertFalse(thread.locked)
        thread.edit = real
        await self.reporter.catch_up()
        self.assertEqual((self.tags(thread), thread.locked), ({"Axler", "Resolved"}, True))
        self.assertEqual(self.reporter.outdated, set())

    async def test_deleting_the_last_open_report_resolves_the_post(self):
        await self.send("2C17")
        await self.add_second()
        [thread] = self.forum.threads
        first, second = self.db.reports("Axler", "2C17")
        await self.resolve(first, "accepted")
        await self.reporter.message_deleted(second.message_id)
        self.assertEqual((self.tags(thread), thread.locked), ({"Axler", "Resolved"}, True))

    async def test_moving_a_finished_report_does_not_open_its_new_post(self):
        await self.send("2C17")
        await self.add_second()
        first = self.db.reports("Axler", "2C17")[0]
        await self.resolve(first, "accepted")
        owner = self.reporter.config.owner_id
        for exercise in ("2C18", "2C19"):
            if exercise == "2C19":  # this time, onto a post with an open report
                await self.send("2C19", who=3)
                await self.send("2C18", who=3)
                draft = Draft("Axler", "2C18", "typo", "another")
                await self.reporter.add(self.guild, user(3), draft)
            report = self.db.report(first.id)
            form = (await self.press_edit(report, owner)).response.send_modal.call_args.args[0]
            await self.submit_edit(form, report, owner, "typo", "", exercise=exercise)
            self.assertEqual(self.db.report(first.id).status, "accepted")
            thread = next(t for t in self.forum.threads if t.name == f"Axler {exercise}")
            if exercise == "2C18":
                self.assertEqual((self.tags(thread), thread.locked), ({"Axler", "Resolved"}, True))
            else:
                self.assertEqual((self.tags(thread), thread.locked), ({"Axler", "Open"}, False))

    # The to-do channel and Ready for review

    async def press_ready(self, report, who=1, summary="wrong sign"):
        press = self.on_message(report, who)
        await ReportView(self.reporter, ready=False).mark_ready.callback(press)
        if not press.response.send_modal.called:
            return press
        form = press.response.send_modal.call_args.args[0]
        form.summary._value = summary
        i = self.on_message(report, who)
        await form.on_submit(i)
        return i

    async def test_ready_form_saves_the_summary(self):
        await self.send("2C17", kind="logic", details="")
        [thread], [report] = self.forum.threads, self.db.reports("Axler", "2C17")
        i = await self.send("2C17", who=2)
        shown = i.edit_original_response.call_args.kwargs["embeds"][0]
        self.assertEqual(shown.description, "Still being written.")
        await self.press_ready(report, summary="wrong case")
        saved = self.db.report(report.id)
        self.assertEqual((saved.details, saved.ready), ("wrong case", 1))
        self.assertEqual(thread.messages[report.message_id]["embed"].description, "wrong case")
        [entry] = self.todo.entries.values()
        self.assertEqual(entry["embed"].description, "wrong case")

    async def test_ready_form_starts_with_the_details(self):
        await self.send("2C17", kind="logic", details="idea")
        [report] = self.db.reports("Axler", "2C17")
        press = self.on_message(report, 1)
        await ReportView(self.reporter, ready=False).mark_ready.callback(press)
        form = press.response.send_modal.call_args.args[0]
        self.assertEqual(form.summary.default, "idea")
        [field] = form.to_dict()["components"]
        self.assertTrue(field["component"]["required"])
        self.assertLessEqual(len(field["description"]), 100)
        # If it's resolved while the form is open, the person gets their text back.
        await self.resolve(report, "accepted")
        form.summary._value = "too late"
        i = self.on_message(report, 1)
        await form.on_submit(i)
        self.assertEqual(i.followup.send.call_args.kwargs["embed"].description, "too late")
        self.assertEqual(self.db.report(report.id).details, "idea")

    async def test_owner_marks_ready_without_changing_the_text(self):
        await self.send("2C17", kind="logic", details="idea")
        [report] = self.db.reports("Axler", "2C17")
        i = await self.press_ready(report, who=self.reporter.config.owner_id)
        i.response.send_modal.assert_not_called()
        saved = self.db.report(report.id)
        self.assertEqual((saved.details, saved.ready), ("idea", 1))

    def buttons(self, report):
        """The buttons a report was last given."""
        [view] = [
            t.messages[report.message_id]["view"]
            for t in self.forum.threads
            if report.message_id in t.messages
        ]
        return [b.label for b in view.children]

    async def press_entry(self, who):
        """Press Resolve on the only to-do entry."""
        [todo_id] = self.todo.entries
        i = interaction(self.guild, user(who))
        i.message = NS(id=todo_id)
        await TodoView(self.reporter).resolve.callback(i)
        return i

    async def test_resolving_from_the_todo_list(self):
        await self.send("2C17")
        [thread], [report] = self.forum.threads, self.db.reports("Axler", "2C17")
        stranger = await self.press_entry(who=1)
        stranger.response.send_modal.assert_not_called()
        owner = self.reporter.config.owner_id
        form = (await self.press_entry(owner)).response.send_modal.call_args.args[0]
        form.result._values, form.note._value = ["accepted"], ""
        await form.on_submit(interaction(self.guild, user(owner)))
        self.assertEqual(self.db.report(report.id).status, "accepted")
        self.assertEqual((self.todo.entries, thread.locked, thread.sent), ({}, True, 1))
        self.assertEqual(self.buttons(report), ["Change result"])

    async def test_reports_link_to_their_entry(self):
        i = interaction(self.guild, user(1))
        await submit(self.reporter, i, Draft("Axler", "2C17", "typo"))
        [thread], [report] = self.forum.threads, self.db.reports("Axler", "2C17")

        def link():
            return thread.messages[report.message_id]["view"].children[-1].url

        [todo_id] = self.todo.entries
        self.assertEqual(link(), f"https://discord.test/todo/{todo_id}")
        # An entry deleted by hand is posted again when the report changes.
        self.todo.entries.clear()
        await self.edit_exercise("2C18")
        [new_id] = self.todo.entries
        self.assertNotEqual(new_id, todo_id)
        self.assertEqual(link(), f"https://discord.test/todo/{new_id}")

    async def test_failed_link_keeps_the_entry(self):
        self.reporter.change_message = AsyncMock(side_effect=discord.RateLimited(500))
        await self.send("2C17")
        await self.reporter.catch_up()
        self.assertEqual(len(self.todo.entries), 1)

    async def test_typos_are_listed_until_resolved(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        [text] = self.todo.texts()
        link = f"https://discord.com/channels/7/{self.forum.threads[0].id}/{report.message_id}"
        self.assertEqual(text, f"**[Axler 2C17]({link})**: Typos/Stylistic from user1")
        await self.edit_exercise("2C18")
        [text] = self.todo.texts()
        self.assertIn("[Axler 2C18]", text)
        await self.resolve(report, "accepted")
        self.assertEqual(self.todo.texts(), [])
        await self.resolve(report, "open")
        self.assertEqual(len(self.todo.texts()), 1)
        await self.reporter.message_deleted(report.message_id)
        self.assertEqual(self.todo.texts(), [])

    async def test_other_reports_wait_until_ready(self):
        i = await self.send("2C17", kind="logic")
        self.assertIn("Ready for review", i.edit_original_response.call_args.kwargs["content"])
        [report] = self.db.reports("Axler", "2C17")
        await self.reporter.catch_up()
        await self.press_ready(report, who=2)  # a stranger
        self.assertEqual(self.todo.texts(), [])
        await self.press_ready(report)
        self.assertEqual(len(self.todo.texts()), 1)
        changes = self.forum.threads[0].messages[report.message_id]
        self.assertEqual(changes["embed"].footer.text, "Ready for review")
        self.assertEqual(self.buttons(report), ["Edit", "Resolve", "To-do"])

    async def test_forgotten_reports_are_listed_after_a_day(self):
        await self.send("2C17", kind="logic")
        [report] = self.db.reports("Axler", "2C17")
        old = dt.datetime.now(dt.UTC) - dt.timedelta(hours=25)
        self.db.conn.execute("UPDATE reports SET created_at = ?", (old.isoformat(),))
        await self.reporter.catch_up()
        await self.reporter.catch_up()  # listed once, not every time
        [entry] = self.todo.entries.values()
        self.assertIn("Not marked ready", entry["embed"].footer.text)
        await self.press_ready(report)
        [entry] = self.todo.entries.values()
        self.assertIsNone(entry["embed"].footer.text)
        self.assertEqual(self.buttons(report), ["Edit", "Resolve", "To-do"])

    async def test_edit_form_only_asks_for_a_summary_there_is(self):
        for n, details in enumerate(("", "wrong sign")):
            await self.send(f"2C{n + 1}", kind="logic", details=details)
            [report] = self.db.reports("Axler", f"2C{n + 1}")
            form = (await self.press_edit(report, 1)).response.send_modal.call_args.args[0]
            labels = [f["label"] for f in form.to_dict()["components"]]
            self.assertEqual("Summary" in labels, details != "")

    async def test_typo_changed_to_another_type_needs_a_summary(self):
        await self.send("2C17", details="")
        [report] = self.db.reports("Axler", "2C17")
        owner = self.reporter.config.owner_id
        # If blanket changes it, it stays listed.
        for who, kind, listed in ((owner, "logic", 1), (owner, "typo", 1), (1, "logic", 0)):
            form = (await self.press_edit(report, who)).response.send_modal.call_args.args[0]
            await self.submit_edit(form, report, who, kind, "")
            self.assertEqual(len(self.todo.entries), listed)
        self.assertEqual(self.buttons(report), ["Ready for review", "Edit", "Resolve"])
        await self.press_ready(report, summary="wrong case")
        self.assertEqual(self.buttons(report), ["Edit", "Resolve", "To-do"])
        self.assertEqual(self.db.report(report.id).details, "wrong case")

    async def test_changing_the_type_to_a_typo_makes_it_ready(self):
        await self.send("2C17", kind="logic")
        [report] = self.db.reports("Axler", "2C17")
        form = (await self.press_edit(report, 1)).response.send_modal.call_args.args[0]
        await self.submit_edit(form, report, 1, "typo", "wrong sign")
        self.assertEqual(len(self.todo.texts()), 1)

    async def test_todo_problems_do_not_fail_a_report(self):
        real, self.todo.send = self.todo.send, AsyncMock(side_effect=discord.RateLimited(500))
        await self.send("2C17")
        self.assertEqual(len(self.db.reports("Axler", "2C17")), 1)
        self.todo.send = real
        await self.reporter.catch_up()
        self.assertEqual(len(self.todo.texts()), 1)

    async def test_resolve_form_fits_discords_limits(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        form = (await self.press_resolve(report)).response.send_modal.call_args.args[0]
        for f in form.to_dict()["components"]:
            self.assertLessEqual(len(f["label"]), 45)
            self.assertLessEqual(len(f.get("description") or ""), 100)

    async def press_resolve(self, report):
        i = self.on_message(report, self.reporter.config.owner_id)
        await ReportView(self.reporter, ready=False).resolve.callback(i)
        return i

    async def test_old_reports_get_the_current_buttons_once(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        await update_buttons(self.reporter)
        messages = self.forum.threads[0].messages
        self.assertEqual(self.buttons(report), ["Edit", "Resolve", "To-do"])
        [entry] = self.todo.entries.values()
        self.assertIsInstance(entry["view"], TodoView)
        messages.clear()
        await update_buttons(self.reporter)
        self.assertEqual(messages, {})

    async def test_backup_is_sent_daily_if_something_changed(self):
        with tempfile.TemporaryDirectory() as folder:
            client = bot.ErrataBot(load_config(), self.db)
            client.last_backup = last = Path(folder) / "last_backup.db"
            sent = []

            async def send(content, file):
                sent.append(file.fp.read())

            client.fetch_user = AsyncMock(return_value=NS(send=send))

            def a_day_passes():
                os.utime(last, (0, 0))

            await client.back_up()
            await self.send("2C17")
            await client.back_up()  # changed, but it hasn't been a day
            self.assertEqual(len(sent), 1)
            a_day_passes()
            await client.back_up()
            a_day_passes()
            await client.back_up()  # nothing changed
            self.assertEqual(len(sent), 2)
            client.fetch_user.assert_called_with(client.config.owner_id)

            path = Path(folder) / "restored.db"
            path.write_bytes(sent[-1])
            restored = Database(path)
            self.assertEqual(restored.all_reports(), self.db.all_reports())
            self.assertEqual(len(restored.all_reports()), 1)
            restored.close()

    async def test_failed_backup_is_tried_again(self):
        with tempfile.TemporaryDirectory() as folder:
            client = bot.ErrataBot(load_config(), self.db)
            client.last_backup = Path(folder) / "last_backup.db"
            refused = discord.Forbidden(NS(status=403, reason="no"), "DMs are closed")
            send = AsyncMock(side_effect=refused)
            client.fetch_user = AsyncMock(return_value=NS(send=send))
            await client.back_up()
            self.assertFalse(client.last_backup.exists())
            send.side_effect = None
            await client.back_up()
            self.assertTrue(client.last_backup.exists())

    async def test_old_database_is_upgraded(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old.db"
            old = sqlite3.connect(path)
            old.executescript(
                "CREATE TABLE reports (id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL,"
                " message_id INTEGER NOT NULL, kind TEXT NOT NULL, details TEXT NOT NULL,"
                " reporter_id INTEGER NOT NULL, reporter_name TEXT NOT NULL,"
                " status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL);"
                "INSERT INTO reports VALUES (1, 1, 2, 'logic', 'x', 3, 'y', 'open', 'z');"
            )
            old.close()
            for _ in range(2):  # the second time, there's nothing to add
                db = Database(path)
                report = db.report(1)
                db.close()
                self.assertEqual((report.note, report.ready, report.todo_id), ("", 1, None))


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    unittest.main()
