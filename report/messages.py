"""Everything the bot says: buttons, forms, replies and embeds."""

from dataclasses import dataclass

import discord

from config import Book
from db import Report

# Buttons
REPORT = "Report Error"
EDIT = "Edit"
TRY_AGAIN = "Try again"
ADD_REPORT = "Add my report"
ALREADY_COVERED = "Already covered"

# Forms
EDIT_TITLE = "Edit Report"
BOOK = "Book"
EXERCISE = "Exercise Number"
KIND = "Submission Type"
DETAILS = "Details"
DETAILS_HELP = (
    "You can keep it brief, as longer ideas and screenshots can be added in the post next."
)
DETAILS_EXAMPLE = "e.g. “wrong sign in line 2” or “idea: use induction”"

# Refusals
ONLY_BLANKET = "Only blanket can use this."
ONLY_REPORTER_EDITS = "Only the person who reported this can edit it."
NOT_FOUND = "I can't find this report anymore. Please tell blanket."

# Replies
NOTHING_POSTED = "Nothing was posted."
NOTHING_CHANGED = "Nothing was changed."
COVERED = "Okay, nothing was posted. Thanks for checking!"
TIMED_OUT = "This timed out, so nothing was posted. Your text is below if you want to resend it."

# What went wrong, for rate_limit_text and failure_text
REPORT_FAILED = "your report may not have been posted"
EDIT_FAILED = "your edit may not have been saved"

# The /setup command
SETUP_HELP = f"Post the {REPORT} button in this channel"
NOT_TEXT_CHANNEL = "Error: the button can only be posted in a text channel."

# What people can report: name and explanation
KINDS = {
    "typo": ("Typos/Stylistic", "e.g. spelling or formatting"),
    "logic": ("Logical Error", "the reasoning has a flaw or gap that invalidates it"),
    "alternative": ("Alternative Proof", "different approach that can use ideas outside the scope"),
}
SHOWN_REPORTS = 5  # keeps the private reply short


@dataclass
class Draft:
    book: str
    exercise: str
    kind: str
    details: str

    @property
    def title(self) -> str:
        return f"{self.book} {self.exercise}"


def panel_text(forum: str) -> str:
    """The message above the Report Error button."""
    return (
        "## Found a typo, a mistake, or a different proof?\n"
        f"Press the button to start (or add to) a post of the exercise in {forum}!\n"
        "Every exercise gets their own discussion thread, where further discussion can occur."
    )


def button_posted_text(link: str) -> str:
    return f"Posted the button: {link}"


def discord_refused_text(reason: str) -> str:
    return f"Discord refused: {reason}"


def exercise_example(books: list[Book]) -> str:
    return "e.g. " + ", ".join(f"{b.numbering} ({b.tag})" for b in books)


def rate_limit_text(problem: str, minutes: int) -> str:
    return f"Discord is making me slow down, so {problem}. Try again in about {minutes} min."


def failure_text(problem: str) -> str:
    return f"Something went wrong, and {problem}. Please tell blanket."


def not_editable_text(report: Report) -> str:
    return f"This report is already {report.status}, so it can't be edited."


def reported_text(reporter_id: int) -> str:
    return f"Reported by <@{reporter_id}>"


def moved_text(title: str, link: str) -> str:
    return f"Moved to [{title}]({link})."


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


def existing_text(draft: Draft, thread: discord.Thread, reports: list[Report]) -> str:
    text = f"### Wait! [{draft.title}]({thread.jump_url}) already has some reports.\n\n"
    if len(reports) > SHOWN_REPORTS:
        text += (
            f"Here are the latest {SHOWN_REPORTS}; there are currently {len(reports)} reports.\n\n"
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
