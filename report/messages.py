"""What the bot says: submission types, embeds and wording."""

from dataclasses import dataclass

import discord

from config import Book
from db import Report

KINDS = {
    "typo": ("Typos/Stylistic", "e.g. spelling or formatting"),
    "logic": ("Logical Error", "the reasoning has a flaw or gap that invalidates it"),
    "alternative": ("Alternative Proof", "different approach that can use ideas outside the scope"),
}
# chose 5 because Discord has a 6,000 character limit for embeds
SHOWN_REPORTS = 5


@dataclass
class Draft:
    book: str
    exercise: str
    kind: str
    details: str


def report_embed(kind: str, details: str) -> discord.Embed:
    return discord.Embed(title=KINDS[kind][0], description=details)


def own_text_embed(details: str) -> discord.Embed:
    return discord.Embed(title="Your Report", description=details)


def shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def posted_text(book: Book, exercise: str, kind: str, message: discord.Message) -> str:
    return (
        f"Posted to **{book.tag} {exercise}** as **{KINDS[kind][0]}**. "
        f"Paste any extra details, screenshots, or long comments there: {message.jump_url}"
    )


def existing_reports_text(
    book: Book, exercise: str, thread: discord.Thread, reports: list[Report]
) -> str:
    text = f"### Wait! [{book.tag} {exercise}]({thread.jump_url}) already has some reports.\n\n"
    if len(reports) > SHOWN_REPORTS:
        text += f"Here are the latest {SHOWN_REPORTS}; there are currently {len(reports)} reports.\n\n"
    return text + "Has your issue already been reported? Nothing will be posted until you choose."


def existing_reports_embeds(reports: list[Report]) -> list[discord.Embed]:
    return [
        discord.Embed(
            title=f"{KINDS[r.kind][0]} from {shorten(r.reporter_name, 32)} ({r.status})",
            description=shorten(r.details, 250),
        )
        for r in reports[-SHOWN_REPORTS:]
    ]
