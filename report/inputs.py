"""What the report and edit forms share."""

import logging

import discord

from report.messages import KINDS, own_embed

log = logging.getLogger("errata")


async def explain_failure(
    interaction: discord.Interaction,
    error: Exception,
    details: str | None = None,
    problem: str = "your report may not have been posted",
) -> None:
    log.error("Report failed", exc_info=error)
    embed = own_embed(details) if details else discord.utils.MISSING
    text = f"Something went wrong, and {problem}. Please tell blanket."
    if interaction.response.is_done():
        await interaction.followup.send(text, embed=embed, ephemeral=True)
    else:
        await interaction.response.send_message(text, embed=embed, ephemeral=True)


def kind_select(chosen: str | None) -> discord.ui.Select:
    return discord.ui.Select(
        options=[
            discord.SelectOption(
                label=name, value=kind, description=meaning, default=kind == chosen
            )
            for kind, (name, meaning) in KINDS.items()
        ]
    )


def details_input(text: str | None) -> discord.ui.TextInput:
    return discord.ui.TextInput(
        style=discord.TextStyle.long,
        placeholder="e.g. “wrong sign in line 2” or “idea: use induction”",
        default=text,
        max_length=500,  # Discord allows 4,000, but keep short for readability
    )
