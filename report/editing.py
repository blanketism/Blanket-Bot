"""The Edit buttons, their form, and who can use them."""

import re

import discord

from db import Report
from report.inputs import details_input, explain_failure, kind_select
from report.messages import posted_text, report_embed
from report.posting import Reporter


def editable_fields(report: Report, user_id: int, owner_id: int) -> set[str]:
    fields = set()
    if user_id == report.reporter_id and report.status == "open":
        fields |= {"book", "exercise", "kind", "details"}
    if user_id == owner_id:
        fields |= {"book", "exercise", "kind"}
    return fields


async def check_edit(
    reporter: Reporter, interaction: discord.Interaction, report: Report | None
) -> tuple[Report, set[str]] | None:
    """The report and the fields this user can edit. Refuses if there are none."""
    if report is None:
        refusal = "I can't find this report anymore. Please tell blanket."
    else:
        fields = editable_fields(report, interaction.user.id, reporter.config.owner_id)
        if fields:
            return report, fields
        if interaction.user.id == report.reporter_id:
            refusal = f"This report is already {report.status}, so it can't be edited."
        else:
            refusal = "Only the person who reported this can edit it."
    await interaction.response.send_message(refusal, ephemeral=True)
    return None


class EditForm(discord.ui.Modal):
    def __init__(self, reporter: Reporter, report: Report, fields: set[str]):
        super().__init__(title="Edit Report")
        self.reporter = reporter
        self.report_id = report.id
        self.kind = kind_select(report.kind)
        self.details = details_input(report.details)
        self.add_item(discord.ui.Label(text="Submission Type", component=self.kind))
        self.shows_details = "details" in fields
        if self.shows_details:
            self.add_item(discord.ui.Label(text="Details", component=self.details))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        # The report may have been resolved or edited while the form was open.
        report = self.reporter.db.report(self.report_id)
        found = await check_edit(self.reporter, interaction, report)
        if found is None:
            return
        report, fields = found
        kind = self.kind.values[0]
        details = report.details
        if self.shows_details and "details" in fields:
            details = self.details.value.strip()
        if (kind, details) == (report.kind, report.details):
            await interaction.response.defer()
            return
        self.reporter.db.edit_report(
            report.id, kind=kind, details=details, editor_id=interaction.user.id
        )
        embed = report_embed(kind, details)
        assert interaction.message is not None  # the form is opened by a button on a message
        if interaction.message.id == report.message_id:
            await interaction.response.edit_message(embed=embed)
            return

        # Opened from the private confirmation, so the public message is a different one.
        await interaction.response.defer()
        post = self.reporter.db.post(report.post_id)
        thread = self.reporter.client.get_partial_messageable(
            post.thread_id, guild_id=interaction.guild_id
        )
        message = thread.get_partial_message(report.message_id)
        await message.edit(embed=embed)
        book = self.reporter.config.book(post.book)
        await interaction.edit_original_response(
            content=posted_text(book, post.exercise, kind, message.jump_url)
        )

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        details = self.details.value if self.shows_details else None
        await explain_failure(interaction, error, details, "your edit may not have been saved")


class EditView(discord.ui.View):
    def __init__(self, reporter: Reporter):
        super().__init__(timeout=None)
        self.reporter = reporter

    # Don't change custom_id: buttons already posted use it.
    @discord.ui.button(
        label="Edit", style=discord.ButtonStyle.secondary, custom_id="errata:edit"
    )
    async def edit(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        assert interaction.message is not None
        report = self.reporter.db.report_at(interaction.message.id)
        await open_form(self.reporter, interaction, report)


async def open_form(
    reporter: Reporter, interaction: discord.Interaction, report: Report | None
) -> None:
    found = await check_edit(reporter, interaction, report)
    if found is not None:
        await interaction.response.send_modal(EditForm(reporter, *found))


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
                label="Edit",
                style=discord.ButtonStyle.secondary,
                custom_id=f"errata:edit:{report_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Item, match: re.Match[str]
    ) -> "PrivateEditButton":
        return cls(int(match["report_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        reporter: Reporter = interaction.client.reporter  # type: ignore[attr-defined]
        await open_form(reporter, interaction, reporter.db.report(self.report_id))


def private_edit_view(reporter: Reporter, message: discord.Message) -> discord.ui.View:
    report = reporter.db.report_at(message.id)
    assert report is not None  # it was just saved
    view = discord.ui.View(timeout=None)
    view.add_item(PrivateEditButton(report.id))
    return view
