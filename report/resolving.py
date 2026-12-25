"""What the Resolve and Ready for review buttons do."""

from collections.abc import Callable

import discord

from db import Report
from report import messages
from report.forum import Reporter
from report.inputs import explain_failure, tell
from report.messages import RESULTS


async def open_resolve_form(
    reporter: Reporter,
    interaction: discord.Interaction,
    report: Report | None,
    view_for: Callable[[str], discord.ui.View],
) -> None:
    if interaction.user.id != reporter.config.owner_id:
        await tell(interaction, messages.ONLY_BLANKET)
    elif report is None or report.status == "deleted":
        await tell(interaction, messages.GONE)
    else:
        await interaction.response.send_modal(ResolveForm(reporter, report, view_for))


class ResolveForm(discord.ui.Modal):
    """The result and an optional note. A finished report can also be reopened."""

    def __init__(
        self, reporter: Reporter, report: Report, view_for: Callable[[str], discord.ui.View]
    ):
        super().__init__(title=messages.RESOLVE_TITLE)
        self.reporter = reporter
        self.report_id = report.id
        self.view_for = view_for  # the report's buttons, given its new status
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
            await self.reporter.resolve(report, status, note, self.view_for(status))

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await explain_failure(interaction, error, self.note.value, messages.RESULT_FAILED)


async def mark_ready(
    reporter: Reporter,
    interaction: discord.Interaction,
    report: Report | None,
    view: discord.ui.View,
) -> None:
    if report is None:
        await tell(interaction, messages.NOT_FOUND)
        return
    if interaction.user.id not in (report.reporter_id, reporter.config.owner_id):
        await tell(interaction, messages.ONLY_REPORTER_READY)
        return
    await interaction.response.defer()
    async with reporter.lock:
        report = reporter.db.report(report.id)  # it may have changed
        if report is not None and report.status == "open" and not report.ready:
            await reporter.mark_ready(report, view)
