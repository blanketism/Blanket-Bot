"""Offline tests, with a stand-in for Discord. Run: python -m unittest"""

import logging
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord

import bot
from config import load_config
from db import Database
from report.editing import EditForm, EditView, PrivateEditButton, editable_fields
from report.form import ExistingPostView, ReportForm, TryAgainView, submit
from report.messages import Draft
from report.posting import Reporter


class FakeThread:
    def __init__(self, id, name, tags):
        self.id, self.name, self.applied_tags = id, name, tags
        self.archived = self.locked = False
        self.jump_url = f"https://discord.test/{id}"
        self.sent = 0

    async def edit(self, **changes):
        for key, value in changes.items():
            setattr(self, key, value)

    async def send(self, content, **kwargs):
        self.sent += 1
        return NS(id=self.id * 100 + self.sent, jump_url=self.jump_url)


class FakeForum:
    name = "errata"
    mention = "#errata"
    id = 1

    def __init__(self):
        self.threads = []
        self.available_tags = [
            Tag(n)
            for n in ("Axler", "Dummit & Foote", "Folland", "Open", "Resolved", "Rejected")
        ]

    async def archived_threads(self, limit=None):
        for t in ():
            yield t

    async def create_thread(self, *, name, applied_tags=(), **kwargs):
        thread = FakeThread(len(self.threads) + 10, name, list(applied_tags))
        self.threads.append(thread)
        return thread, NS(id=thread.id * 100, jump_url=thread.jump_url)


class Tag:
    def __init__(self, name):
        self.name = name


def user(id):
    return NS(id=id, mention=f"<@{id}>", display_name=f"user{id}")


def interaction(guild, who):
    i = MagicMock()
    i.guild, i.user = guild, who
    i.response = MagicMock(
        send_message=AsyncMock(), defer=AsyncMock(), edit_message=AsyncMock(), send_modal=AsyncMock()
    )
    i.edit_original_response = AsyncMock()
    return i


class FlowTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.forum = FakeForum()
        self.guild = NS(forums=[self.forum])
        self.reporter = Reporter(NS(fetch_channel=self.fetch), load_config(), self.db)

    async def fetch(self, id):
        for t in self.forum.threads:
            if t.id == id:
                return t
        raise discord.NotFound(NS(status=404, reason="gone"), "gone")

    async def send(self, exercise, who=1, details="wrong sign", book="Axler"):
        i = interaction(self.guild, user(who))
        await submit(self.reporter, i, Draft(book, exercise, "typo", details))
        return i

    async def test_new_exercise_gets_a_tagged_post(self):
        i = await self.send("2c17")
        [thread] = self.forum.threads
        self.assertEqual(thread.name, "Axler 2C17")
        self.assertEqual({t.name for t in thread.applied_tags}, {"Axler", "Open"})
        self.assertIn("Axler 2C17", i.edit_original_response.call_args.kwargs["content"])
        [saved] = self.db.reports("Axler", "2C17")
        self.assertEqual((saved.details, saved.reporter_id, saved.status), ("wrong sign", 1, "open"))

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
        thread.applied_tags = [t for t in self.forum.available_tags if t.name in ("Axler", "Resolved")]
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
        reporter, owner, stranger = 1, 2, 3
        await self.send("2C17", who=reporter)
        [report] = self.db.reports("Axler", "2C17")
        everything = {"book", "exercise", "kind", "details"}
        for status, reporter_fields in (("open", everything), ("resolved", set()), ("rejected", set())):
            report.status = status
            with self.subTest(status):
                self.assertEqual(editable_fields(report, reporter, owner), reporter_fields)
                self.assertEqual(editable_fields(report, owner, owner), everything - {"details"})
                self.assertEqual(editable_fields(report, stranger, owner), set())
        report.status = "open"
        self.assertEqual(editable_fields(report, reporter, owner_id=reporter), everything)

    def on_message(self, report, who):
        i = interaction(self.guild, user(who))
        i.message = NS(id=report.message_id)
        return i

    async def press_edit(self, report, who):
        i = self.on_message(report, who)
        await EditView(self.reporter).edit.callback(i)
        return i

    async def submit_edit(self, form, report, who, kind, details):
        form.kind._values, form.details._value = [kind], details
        i = self.on_message(report, who)
        await form.on_submit(i)
        return i

    async def test_reporter_edits_type_and_details(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        form = (await self.press_edit(report, who=1)).response.send_modal.call_args.args[0]
        self.assertEqual(form.details.default, "wrong sign")
        i = await self.submit_edit(form, report, 1, "logic", "wrong case")
        embed = i.response.edit_message.call_args.kwargs["embed"]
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

        public = NS(edit=AsyncMock(), jump_url="https://discord.test/public")
        channel = MagicMock()
        channel.get_partial_message.return_value = public
        self.reporter.client.get_partial_messageable = MagicMock(return_value=channel)
        form.kind._values, form.details._value = ["logic"], "wrong case"
        i = interaction(self.guild, user(1))
        i.message = NS(id=555)  # the private message
        await form.on_submit(i)

        opened = self.reporter.client.get_partial_messageable.call_args.args
        self.assertEqual(opened, (self.forum.threads[0].id,))
        channel.get_partial_message.assert_called_once_with(report.message_id)
        embed = public.edit.call_args.kwargs["embed"]
        self.assertEqual((embed.title, embed.description), ("Logical Error", "wrong case"))
        i.response.edit_message.assert_not_called()
        self.assertIn("Logical Error", i.edit_original_response.call_args.kwargs["content"])
        saved = self.db.report(report.id)
        self.assertEqual((saved.kind, saved.details), ("logic", "wrong case"))

    async def test_unchanged_edit_changes_nothing(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        form = EditForm(self.reporter, report, {"kind", "details"})
        i = await self.submit_edit(form, report, 1, "typo", "wrong sign")
        i.response.edit_message.assert_not_called()
        i.response.defer.assert_called_once()

    async def test_owner_edits_the_type_but_not_the_text(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        owner = self.reporter.config.owner_id
        form = (await self.press_edit(report, owner)).response.send_modal.call_args.args[0]
        self.assertEqual([f["label"] for f in form.to_dict()["components"]], ["Submission Type"])
        await self.submit_edit(form, report, owner, "logic", "")
        [report] = self.db.reports("Axler", "2C17")
        self.assertEqual((report.kind, report.details), ("logic", "wrong sign"))

    async def test_edit_refuses_strangers_and_finished_reports(self):
        await self.send("2C17")
        [report] = self.db.reports("Axler", "2C17")
        form = EditForm(self.reporter, report, {"kind", "details"})
        stranger = await self.press_edit(report, who=2)
        self.db.conn.execute("UPDATE reports SET status = 'resolved'")
        late = await self.submit_edit(form, report, 1, "logic", "too late")
        for i in (stranger, late):
            i.response.send_modal.assert_not_called()
            i.response.edit_message.assert_not_called()
            self.assertTrue(i.response.send_message.call_args.kwargs["ephemeral"])
        [report] = self.db.reports("Axler", "2C17")
        self.assertEqual((report.kind, report.details), ("typo", "wrong sign"))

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
        self.assertEqual([f["label"] for f in fields], ["Book", "Exercise Number", "Submission Type", "Details"])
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
        self.assertIn("#errata has no tag 'Open'.", client.problems(self.guild))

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


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    unittest.main()
