"""The buttons on a report, and the edit form."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

import discord

from db import Report
from exercise_ids import single_id
from report import messages
from report.inputs import REPLY_TIMEOUT, BaseForm, explain_failure, tell
from report.messages import Draft, needs_ready_button, posted_text, report_embed, unreadable_text
from report.resolving import open_ready_form, open_resolve_form

if TYPE_CHECKING:  # forum.py imports this file
    from report.forum import Reporter

log = logging.getLogger("errata")

# Add 1 when the buttons or look of reports or entries change, so update_buttons runs again.
BUTTONS_VERSION = 6


def editable_fields(report: Report, user_id: int, *, is_reviewer: bool) -> set[str]:
    fields = set()
    if report.status == "deleted":
        return fields
    if user_id == report.reporter_id and report.status == "open":
        fields |= {"book", "exercise", "kind", "details"}
    if is_reviewer:
        fields |= {"book", "exercise", "kind"}
    return fields


def ready_after_edit(report: Report, kind: str, editor_id: int) -> bool:
    """Whether a report is ready once its type is changed to kind.

    If the reporter changes a typo to another type, it still needs a summary.
    """
    if not needs_ready_button(kind):
        return True
    needs_summary = report.kind != kind and report.status == "open" and not report.details
    return report.ready and not (needs_summary and editor_id == report.reporter_id)


async def check_edit(
    reporter: Reporter, interaction: discord.Interaction, report: Report | None
) -> tuple[Report, set[str]] | None:
    """The report and the fields this user can edit. Refuses if there are none."""
    if report is None:
        refusal = messages.NOT_FOUND
    else:
        is_reviewer = reporter.is_reviewer(interaction.user)
        fields = editable_fields(report, interaction.user.id, is_reviewer=is_reviewer)
        if fields:
            return report, fields
        if interaction.user.id == report.reporter_id:
            refusal = messages.not_editable_text(report)
        else:
            refusal = messages.ONLY_REPORTER_EDITS
    await tell(interaction, refusal)
    return None


class EditForm(BaseForm):
    def __init__(
        self, reporter: Reporter, report: Report, fields: set[str], draft: Draft | None = None
    ):
        if draft is None:
            post = reporter.db.post(report.post_id)
            draft = Draft(post.book, post.exercise, report.kind, report.details)
        # Without a summary yet, Ready for review asks for it instead.
        self.show_details = "details" in fields and report.details != ""
        super().__init__(
            messages.EDIT_TITLE,
            reporter,
            draft,
            show_details=self.show_details,
        )
        self.report_id = report.id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        async with self.reporter.lock:
            await self.save(interaction)

    async def save(self, interaction: discord.Interaction) -> None:
        reporter = self.reporter
        # The report may have been handled or edited while the form was open.
        found = await check_edit(reporter, interaction, reporter.db.report(self.report_id))
        if found is None:
            return
        report, fields = found
        post = reporter.db.post(report.post_id)
        new = self.draft()
        typed = new.details if self.show_details else None
        if typed is None or "details" not in fields:
            new.details = report.details

        book = reporter.config.book(new.book)
        exercise = single_id(book.numbering, new.exercise)
        if exercise is None:
            text = f"{unreadable_text(book, new.exercise)} {messages.NOTHING_CHANGED}"
            await tell(interaction, text, typed)
            return
        new.exercise = exercise
        if new == Draft(post.book, post.exercise, report.kind, report.details):
            return

        # Both are set, since the form is opened by a button on a message in the server.
        assert interaction.guild is not None and interaction.message is not None
        ready = ready_after_edit(report, new.kind, interaction.user.id)
        link = await reporter.edit(interaction.guild, report, new, interaction.user.id)
        if interaction.message.id != report.message_id:  # opened from a private message
            await confirm(interaction, new, report.id, link, ready=ready)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        details = self.details.value if self.show_details else None
        retry = RetryEditView(self.reporter, self.report_id, self.draft())
        problem = messages.EDIT_FAILED
        await explain_failure(interaction, error, details, problem, retry)


class ReportView(discord.ui.View):
    """The buttons on a public report.

    Ready for review goes away once it's ready. A finished report only has Change result.
    A listed report links to its to-do entry.
    """

    def __init__(
        self,
        reporter: Reporter,
        *,
        ready: bool,
        finished: bool = False,
        todo_link: str | None = None,
    ):
        super().__init__(timeout=None)
        self.reporter = reporter
        if ready or finished:
            self.remove_item(self.mark_ready)
        if finished:
            self.remove_item(self.edit)
            self.resolve.label = messages.CHANGE_RESULT
            self.resolve.style = discord.ButtonStyle.secondary
        elif todo_link is not None:
            self.add_item(discord.ui.Button(label=messages.TODO, url=todo_link))

    def find_report(self, interaction: discord.Interaction) -> Report | None:
        assert interaction.message is not None
        return self.reporter.db.report_at(interaction.message.id)

    # Don't change any custom_id: buttons already posted use them.
    @discord.ui.button(
        label=messages.READY, style=discord.ButtonStyle.primary, custom_id="errata:ready"
    )
    async def mark_ready(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await open_ready_form(self.reporter, interaction, self.find_report(interaction))

    @discord.ui.button(
        label=messages.EDIT, style=discord.ButtonStyle.secondary, custom_id="errata:edit"
    )
    async def edit(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await open_edit_form(self.reporter, interaction, self.find_report(interaction))

    @discord.ui.button(
        label=messages.RESOLVE, style=discord.ButtonStyle.success, custom_id="errata:resolve"
    )
    async def resolve(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await open_resolve_form(self.reporter, interaction, self.find_report(interaction))

    async def on_error(
        self, interaction: discord.Interaction, error: Exception, _: discord.ui.Item
    ) -> None:
        await explain_failure(interaction, error, problem=messages.BUTTON_FAILED)


class TodoView(discord.ui.View):
    """The Resolve button on a to-do entry."""

    def __init__(self, reporter: Reporter):
        super().__init__(timeout=None)
        self.reporter = reporter

    # Don't change custom_id: entries already posted use it.
    @discord.ui.button(
        label=messages.RESOLVE,
        style=discord.ButtonStyle.success,
        custom_id="errata:todo:resolve",
    )
    async def resolve(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        assert interaction.message is not None
        report = self.reporter.db.report_listed_at(interaction.message.id)
        await open_resolve_form(self.reporter, interaction, report)

    async def on_error(
        self, interaction: discord.Interaction, error: Exception, _: discord.ui.Item
    ) -> None:
        await explain_failure(interaction, error, problem=messages.BUTTON_FAILED)


async def update_buttons(reporter: Reporter) -> None:
    """Give older reports and entries their current look, until that has worked once."""
    if reporter.db.buttons_version() >= BUTTONS_VERSION:
        return
    failed = False
    async with reporter.lock:
        for report in reporter.db.all_reports():
            try:
                await reporter.change_message(
                    reporter.db.post(report.post_id),
                    report.message_id,
                    embed=report_embed(
                        report.kind,
                        report.details,
                        status=report.status,
                        note=report.note,
                        reviewer=report.reviewer_name,
                        ready=report.ready,
                    ),
                    view=reporter.report_view(report),
                )
                channel = reporter.todo_channel()
                if channel is not None and report.todo_id is not None:
                    await reporter.update_entry(channel, report, report.status == "open")
                channel = reporter.log_channel()
                if channel is not None and report.log_id is not None:
                    await reporter.update_log_entry(channel, report, report.status != "open")
            except discord.NotFound:
                pass  # deleted by hand
            except Exception as e:
                log.warning("Couldn't update the buttons of report %s: %s", report.id, e)
                failed = True  # try again at the next start
        if not failed:
            reporter.db.set_buttons_version(BUTTONS_VERSION)


async def open_edit_form(
    reporter: Reporter,
    interaction: discord.Interaction,
    report: Report | None,
    draft: Draft | None = None,
) -> None:
    found = await check_edit(reporter, interaction, report)
    if found is not None:
        await interaction.response.send_modal(EditForm(reporter, *found, draft))


class RetryEditView(discord.ui.View):
    def __init__(self, reporter: Reporter, report_id: int, draft: Draft):
        super().__init__(timeout=REPLY_TIMEOUT)
        self.reporter = reporter
        self.report_id = report_id
        self.draft = draft

    @discord.ui.button(label=messages.TRY_AGAIN, style=discord.ButtonStyle.primary)
    async def again(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        report = self.reporter.db.report(self.report_id)
        await open_edit_form(self.reporter, interaction, report, self.draft)


# Don't change the template: buttons already posted use it.
class PrivateEditButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"errata:edit:(?P<report_id>\d+)"
):
    """Edit, for the private confirmation.

    That isn't the report's message, so the report's id is in the button.
    """

    def __init__(self, report_id: int):
        self.report_id = report_id
        super().__init__(
            discord.ui.Button(
                label=messages.EDIT,
                style=discord.ButtonStyle.secondary,
                custom_id=f"errata:edit:{report_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Item, match: re.Match[str]
    ) -> PrivateEditButton:
        return cls(int(match["report_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        reporter: Reporter = interaction.client.reporter  # type: ignore[attr-defined]
        await open_edit_form(reporter, interaction, reporter.db.report(self.report_id))


async def confirm(
    interaction: discord.Interaction, draft: Draft, report_id: int, link: str, *, ready: bool
) -> None:
    """Turn the private reply into "Posted to ...", with an Edit button."""
    view = discord.ui.View(timeout=None)
    view.add_item(PrivateEditButton(report_id))
    await interaction.edit_original_response(
        content=posted_text(draft, link, ready), embeds=[], view=view
    )
