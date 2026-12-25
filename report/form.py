"""The "Report an error" button, its form, and the buttons that follow it."""

import logging

import discord

from exercise_ids import single_id
from report.messages import (
    KINDS,
    Draft,
    existing_reports_embeds,
    existing_reports_text,
    own_text_embed,
    posted_text,
    shorten,
)
from report.posting import Reporter

log = logging.getLogger("errata")

PANEL_TITLE = "Report Error"

REPLY_TIMEOUT = 14 * 60 # Discord has a 15 minute limit for its temp tokens


async def submit(
    reporter: Reporter, interaction: discord.Interaction, draft: Draft
) -> None:
    guild = interaction.guild
    assert guild is not None
    book = reporter.config.book(draft.book)
    exercise = single_id(book.numbering, draft.exercise)
    if exercise is None:
        await interaction.response.send_message(
            f"I can't read “{shorten(draft.exercise, 100)}” as one {book.tag} exercise number. "
            f"Write it like {book.numbering}. Nothing was posted.",
            embed=own_text_embed(draft.details),
            view=TryAgainView(reporter, draft),
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    async with reporter.lock:
        thread, reports = await reporter.existing(guild, book, exercise)
        message = None
        if thread is None:
            message = await reporter.add(guild, interaction.user, draft, exercise)
    if thread is None:
        assert message is not None
        await interaction.edit_original_response(
            content=posted_text(book, exercise, draft.kind, message)
        )
        return

    view = ExistingPostView(reporter, draft, exercise, interaction)
    await interaction.edit_original_response(
        content=existing_reports_text(book, exercise, thread, reports),
        embeds=existing_reports_embeds(reports) + [own_text_embed(draft.details)],
        view=view,
    )


async def explain_failure(
    interaction: discord.Interaction, error: Exception, details: str | None = None
) -> None:
    log.error("Report failed", exc_info=error)
    embed = own_text_embed(details) if details else discord.utils.MISSING
    text = "Something went wrong, and your report may not have been posted. Please tell blanket."
    if interaction.response.is_done():
        await interaction.followup.send(text, embed=embed, ephemeral=True)
    else:
        await interaction.response.send_message(text, embed=embed, ephemeral=True)


class ReportForm(discord.ui.Modal):
    def __init__(self, reporter: Reporter, draft: Draft | None = None):
        super().__init__(title=PANEL_TITLE)
        self.reporter = reporter
        self.book = discord.ui.Select(
            options=[
                discord.SelectOption(label=b.tag, default=draft is not None and draft.book == b.tag)
                for b in reporter.config.books
            ]
        )
        self.exercise = discord.ui.TextInput(
            placeholder="e.g. " + ", ".join(
                f"{b.numbering} ({b.tag})" for b in reporter.config.books
            ),
            default=draft.exercise if draft else None,
            max_length=30,
        )
        self.kind = discord.ui.Select(
            options=[
                discord.SelectOption(
                    label=name,
                    value=kind,
                    description=meaning,
                    default=draft is not None and draft.kind == kind,
                )
                for kind, (name, meaning) in KINDS.items()
            ]
        )
        self.details = discord.ui.TextInput(
            style=discord.TextStyle.long,
            placeholder="e.g. “wrong sign in line 2” or “idea: use induction”",
            default=draft.details if draft else None,
            max_length=500, # embeds usually have 4,000, but keep short for readability
        )
        self.add_item(discord.ui.Label(text="Book", component=self.book))
        self.add_item(discord.ui.Label(text="Exercise Number", component=self.exercise))
        self.add_item(discord.ui.Label(text="Submission Type", component=self.kind))
        self.add_item(
            discord.ui.Label(
                text="Details",
                description="You can keep it brief, as longer ideas and screenshots can be added in the post next.",
                component=self.details,
            )
        )

    def draft(self) -> Draft:
        return Draft(
            book=self.book.values[0],
            exercise=self.exercise.value.strip(),
            kind=self.kind.values[0],
            details=self.details.value.strip(),
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await submit(self.reporter, interaction, self.draft())

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await explain_failure(interaction, error, self.details.value)


class PanelView(discord.ui.View):
    def __init__(self, reporter: Reporter):
        super().__init__(timeout=None)
        self.reporter = reporter

    @discord.ui.button(
        label=PANEL_TITLE, style=discord.ButtonStyle.primary, custom_id="errata:report"
    )
    async def report(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(ReportForm(self.reporter))


class TryAgainView(discord.ui.View):
    def __init__(self, reporter: Reporter, draft: Draft):
        super().__init__(timeout=REPLY_TIMEOUT)
        self.reporter = reporter
        self.draft = draft

    @discord.ui.button(label="Try again", style=discord.ButtonStyle.primary)
    async def again(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(ReportForm(self.reporter, self.draft))


class ExistingPostView(discord.ui.View):
    def __init__(
        self, reporter: Reporter, draft: Draft, exercise: str, source: discord.Interaction
    ):
        super().__init__(timeout=REPLY_TIMEOUT)
        self.reporter = reporter
        self.draft = draft
        self.exercise = exercise
        self.source = source  # the form's interaction, which owns the private reply

    @discord.ui.button(label="Add my report", style=discord.ButtonStyle.primary)
    async def add(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if self.is_finished():  # pressed twice
            await interaction.response.defer()
            return
        guild = interaction.guild
        assert guild is not None  # the button is only in a server
        self.stop()
        await interaction.response.edit_message(view=None)
        async with self.reporter.lock:
            message = await self.reporter.add(
                guild, interaction.user, self.draft, self.exercise
            )
        book = self.reporter.config.book(self.draft.book)
        await interaction.edit_original_response(
            content=posted_text(book, self.exercise, self.draft.kind, message), embeds=[]
        )

    @discord.ui.button(label="Already covered", style=discord.ButtonStyle.secondary)
    async def covered(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(
            content="Okay, nothing was posted. Thanks for checking!", embeds=[], view=None
        )

    async def on_timeout(self) -> None:
        try:
            await self.source.edit_original_response(
                content="This timed out, so nothing was posted. Your text is below if you want to resend it.",
                embeds=[own_text_embed(self.draft.details)],
                view=None,
            )
        except discord.HTTPException:
            pass  # dismissed

    async def on_error(
        self, interaction: discord.Interaction, error: Exception, _: discord.ui.Item
    ) -> None:
        await explain_failure(interaction, error, self.draft.details)
