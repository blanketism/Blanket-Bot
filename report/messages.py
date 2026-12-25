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
# 5 keeps the private reply short
SHOWN_REPORTS = 5


@dataclass
class Draft:
    book: str
    exercise: str
    kind: str
    details: str

    @property
    def title(self) -> str:
        return f"{self.book} {self.exercise}"


def report_embed(draft: Draft) -> discord.Embed:
    return discord.Embed(title=KINDS[draft.kind][0], description=draft.details)


def own_embed(details: str) -> discord.Embed:
    return discord.Embed(title="Your Report", description=details)


def shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def unreadable_text(book: Book, exercise: str) -> str:
    return (
        f"I can't read “{shorten(exercise, 100)}” as one {book.tag} exercise number. "
        f"Write it like {book.numbering}."
    )


def posted_text(draft: Draft, link: str) -> str:
    return (
        f"Posted to **{draft.title}** as **{KINDS[draft.kind][0]}**. "
        f"Paste any extra details, screenshots, or long comments there: {link}"
    )


def existing_text(
    draft: Draft, thread: discord.Thread, reports: list[Report]
) -> str:
    text = f"### Wait! [{draft.title}]({thread.jump_url}) already has some reports.\n\n"
    if len(reports) > SHOWN_REPORTS:
        text += (
            f"Here are the latest {SHOWN_REPORTS}; "
            f"there are currently {len(reports)} reports.\n\n"
        )
    return text + "Has your issue already been reported? Nothing will be posted until you choose."


def existing_embeds(reports: list[Report], draft: Draft) -> list[discord.Embed]:
    embeds = [
        discord.Embed(
            title=f"{KINDS[r.kind][0]} from {shorten(r.reporter_name, 32)} ({r.status})",
            description=shorten(r.details, 250),
        )
        for r in reports[-SHOWN_REPORTS:]
    ]
    yours = discord.Embed(
        title=f"{KINDS[draft.kind][0]} from you (not posted yet)", description=draft.details
    )
    return [*embeds, yours]
