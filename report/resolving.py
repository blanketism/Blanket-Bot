"""What the Resolve and Ready for review buttons do."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from db import Report
from report import messages
from report.inputs import explain_failure, tell
from report.messages import RESULTS

if TYPE_CHECKING:  # forum.py imports this file
    from report.forum import Reporter


async def open_resolve_form(
    reporter: Reporter,
    interaction: discord.Interaction,
    report: Report | None,
) -> None:
    if not reporter.is_reviewer(interaction.user):
        await tell(interaction, messages.ONLY_REVIEWERS)
    elif report is None or report.status == "deleted":
        await tell(interaction, messages.GONE)
    else:
        await interaction.response.send_modal(ResolveForm(reporter, report))


class ResolveForm(discord.ui.Modal):
    """The result and an optional note. A finished report can also be reopened."""

    def __init__(self, reporter: Reporter, report: Report):
        super().__init__(title=messages.RESOLVE_TITLE)
        self.reporter = reporter
        self.report_id = report.id
        self.old_result = (report.status, report.note)
        options = [
            discord.SelectOption(
                label=messages.RESULT_LABELS[status],
                value=status,
                description=results[report.kind],
                default=report.status == status,
            )
            for status, results in RESULTS.items()
        ]
        if report.status != "open":
            options.append(
                discord.SelectOption(
                    label=messages.RESULT_LABELS["open"],
                    value="open",
                    description=messages.REOPEN_HELP,
                )
            )
        self.result = discord.ui.Select(options=options)
        self.note = discord.ui.TextInput(
            style=discord.TextStyle.long,
            default=report.note or None,
            required=False,
            max_length=500,
        )
        self.add_item(discord.ui.Label(text=messages.RESULT, component=self.result))
        self.add_item(
            discord.ui.Label(
                text=messages.NOTE, description=messages.NOTE_HELP, component=self.note
            )
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        status = self.result.values[0]
        note = "" if status == "open" else self.note.value.strip()
        async with self.reporter.lock:
            report = self.reporter.db.report(self.report_id)  # it may have changed
            if report is None or report.status == "deleted":
                await tell(interaction, messages.DELETED_MEANWHILE)
                return
            if (report.status, report.note) != self.old_result:
                await tell(interaction, messages.CHANGED_MEANWHILE, note)
                return
            await self.reporter.resolve(report, status, note, interaction.user)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await explain_failure(interaction, error, self.note.value, messages.RESULT_FAILED)


async def open_ready_form(
    reporter: Reporter, interaction: discord.Interaction, report: Report | None
) -> None:
    user_id = interaction.user.id
    if report is None:
        await tell(interaction, messages.NOT_FOUND)
    elif user_id != report.reporter_id and not reporter.is_reviewer(interaction.user):
        await tell(interaction, messages.ONLY_REPORTER_READY)
    elif report.status != "open":
        await tell(interaction, messages.not_editable_text(report))
    elif user_id == report.reporter_id:
        await interaction.response.send_modal(ReadyForm(reporter, report))
    else:  # reviewers can't change someone else's text, so there's no form
        await interaction.response.defer()
        await mark_ready(reporter, interaction, report.id, None)


class ReadyForm(discord.ui.Modal):
    """The summary, filled in with any details from before."""

    def __init__(self, reporter: Reporter, report: Report):
        super().__init__(title=messages.READY)
        self.reporter = reporter
        self.report_id = report.id
        self.summary = discord.ui.TextInput(
            style=discord.TextStyle.long,
            placeholder=messages.SUMMARY_EXAMPLE,
            default=report.details or None,
            max_length=500,
        )
        self.add_item(
            discord.ui.Label(
                text=messages.SUMMARY, description=messages.SUMMARY_HELP, component=self.summary
            )
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        summary = self.summary.value.strip()
        await mark_ready(self.reporter, interaction, self.report_id, summary)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await explain_failure(interaction, error, self.summary.value, messages.READY_FAILED)


async def mark_ready(
    reporter: Reporter,
    interaction: discord.Interaction,
    report_id: int,
    summary: str | None,
) -> None:
    """Mark a report ready. A summary of None keeps the details it has."""
    async with reporter.lock:
        report = reporter.db.report(report_id)  # it may have changed
        if report is None:
            await tell(interaction, messages.NOT_FOUND, summary)
        elif report.status != "open":
            await tell(interaction, messages.not_editable_text(report), summary)
        else:
            details = report.details if summary is None else summary
            await reporter.mark_ready(report, details)
