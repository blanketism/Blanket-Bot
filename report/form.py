"""The "Report Error" button, its form, and the buttons that follow it."""

import discord

from exercise_ids import single_id
from report.editing import EditView, confirm
from report.forum import Reporter
from report.inputs import REPLY_TIMEOUT, BaseForm, explain_failure, tell
from report.messages import (
    Draft,
    existing_embeds,
    existing_text,
    own_embed,
    unreadable_text,
)

PANEL_TITLE = "Report Error"


async def submit(reporter: Reporter, interaction: discord.Interaction, draft: Draft) -> None:
    guild = interaction.guild
    assert guild is not None
    book = reporter.config.book(draft.book)
    exercise = single_id(book.numbering, draft.exercise)
    if exercise is None:
        text = f"{unreadable_text(book, draft.exercise)} Nothing was posted."
        await tell(interaction, text, draft.details, TryAgainView(reporter, draft))
        return
    draft.exercise = exercise

    await interaction.response.defer(ephemeral=True, thinking=True)
    posted = None
    async with reporter.lock:
        thread, reports = await reporter.find_existing(guild, draft)
        if thread is None:
            posted = await reporter.add(guild, interaction.user, draft, EditView(reporter))
    if posted is not None:
        await confirm(interaction, draft, *posted)
        return
    assert thread is not None

    await interaction.edit_original_response(
        content=existing_text(draft, thread, reports),
        embeds=existing_embeds(reports, draft),
        view=ExistingPostView(reporter, draft, interaction),
    )


class ReportForm(BaseForm):
    def __init__(self, reporter: Reporter, draft: Draft | None = None):
        super().__init__(PANEL_TITLE, reporter, draft)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await submit(self.reporter, interaction, self.draft())

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        draft = self.draft()
        retry = TryAgainView(self.reporter, draft)
        await explain_failure(interaction, error, draft.details, retry=retry)


class PanelView(discord.ui.View):
    def __init__(self, reporter: Reporter):
        super().__init__(timeout=None)
        self.reporter = reporter

    # Don't change custom_id: buttons already posted use it.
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
    def __init__(self, reporter: Reporter, draft: Draft, source: discord.Interaction):
        super().__init__(timeout=REPLY_TIMEOUT)
        self.reporter = reporter
        self.draft = draft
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
            posted = await self.reporter.add(
                guild, interaction.user, self.draft, EditView(self.reporter)
            )
        await confirm(interaction, self.draft, *posted)

    @discord.ui.button(label="Already covered", style=discord.ButtonStyle.secondary)
    async def covered(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(
            content="Okay, nothing was posted. Thanks for checking!", embeds=[], view=None
        )

    async def on_timeout(self) -> None:
        try:
            await self.source.edit_original_response(
                content="This timed out, so nothing was posted. "
                "Your text is below if you want to resend it.",
                embeds=[own_embed(self.draft.details)],
                view=None,
            )
        except discord.HTTPException:
            pass  # dismissed

    async def on_error(
        self, interaction: discord.Interaction, error: Exception, _: discord.ui.Item
    ) -> None:
        retry = TryAgainView(self.reporter, self.draft)
        await explain_failure(interaction, error, self.draft.details, retry=retry)
