"""What the report and edit forms share."""

import logging
import math

import discord

from report.forum import Reporter
from report.messages import KINDS, Draft, own_embed

log = logging.getLogger("errata")

REPLY_TIMEOUT = 14 * 60  # Discord has a 15 minute limit for its temp tokens


async def tell(
    interaction: discord.Interaction,
    text: str,
    details: str | None = None,
    view: discord.ui.View = discord.utils.MISSING,
) -> None:
    """Send a private message, with the person's own text if given so they don't lose it."""
    embed = own_embed(details) if details else discord.utils.MISSING
    if interaction.response.is_done():
        await interaction.followup.send(text, embed=embed, view=view, ephemeral=True)
    else:
        await interaction.response.send_message(text, embed=embed, view=view, ephemeral=True)


async def explain_failure(
    interaction: discord.Interaction,
    error: Exception,
    details: str | None = None,
    problem: str = "your report may not have been posted",
    retry: discord.ui.View = discord.utils.MISSING,
) -> None:
    """Log an error and privately say what happened. retry is only shown for rate limits."""
    if isinstance(error, discord.RateLimited):
        log.warning("Discord rate limit: %s", error)
        minutes = math.ceil(error.retry_after / 60)
        text = f"Discord is making me slow down, so {problem}. Try again in about {minutes} min."
        await tell(interaction, text, details, retry)
        return
    log.error("Report failed", exc_info=error)
    await tell(interaction, f"Something went wrong, and {problem}. Please tell blanket.", details)


class BaseForm(discord.ui.Modal):
    """The four fields, filled in from a draft if there is one."""

    def __init__(
        self, title: str, reporter: Reporter, draft: Draft | None, *, show_details: bool = True
    ):
        super().__init__(title=title)
        self.reporter = reporter
        books = reporter.config.books
        self.book = discord.ui.Select(
            options=[
                discord.SelectOption(label=b.tag, default=draft is not None and draft.book == b.tag)
                for b in books
            ]
        )
        self.exercise = discord.ui.TextInput(
            placeholder="e.g. " + ", ".join(f"{b.numbering} ({b.tag})" for b in books),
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
            max_length=500,  # Discord allows 4,000, but keep short for readability
        )
        self.add_item(discord.ui.Label(text="Book", component=self.book))
        self.add_item(discord.ui.Label(text="Exercise Number", component=self.exercise))
        self.add_item(discord.ui.Label(text="Submission Type", component=self.kind))
        if show_details:
            self.add_item(
                discord.ui.Label(
                    text="Details",
                    description="You can keep it brief, as longer ideas and screenshots "
                    "can be added in the post next.",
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
