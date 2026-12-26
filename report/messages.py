"""Everything the bot says: buttons, forms, replies and embeds."""

from dataclasses import dataclass

import discord

from config import Book
from db import Post, Report

# Buttons
REPORT = "Report Error"
READY = "Ready for review"
EDIT = "Edit"
RESOLVE = "Resolve"
CHANGE_RESULT = "Change result"
TODO = "To-do"
TRY_AGAIN = "Try again"
ADD_REPORT = "Add my report"
ALREADY_COVERED = "Already covered"

# Forms
EDIT_TITLE = "Edit Report"
BOOK = "Book"
EXERCISE = "Exercise Number"
KIND = "Submission Type"
SUMMARY_EXAMPLE = "e.g. “wrong sign in line 2” or “idea: use induction”"
SUMMARY = "Summary"
SUMMARY_HELP = "A sentence or two is enough, since the rest is in the post."
RESOLVE_TITLE = "Resolve Report"
RESULT = "Result"
RESULT_LABELS = {"accepted": "Accepted", "rejected": "Rejected", "open": "Reopen"}
REOPEN_HELP = "Undo the result"
NOTE = "Note"
NOTE_HELP = "Optional. Everyone can see it."

# Refusals
ONLY_BLANKET = "Only blanket can use this."
ONLY_REVIEWERS = "Only the review committee can use this."
ONLY_REPORTER_EDITS = "Only the person who reported this can edit it."
ONLY_REPORTER_READY = "Only the person who reported this can mark it ready."
NOT_FOUND = "I can't find this report anymore. Please tell blanket."
GONE = "I can't find this report anymore."
CHANGED_MEANWHILE = "Someone else just changed the result, so yours wasn't saved."
DELETED_MEANWHILE = "This report was deleted, so nothing was changed."

# Replies
NOTHING_POSTED = "Nothing was posted."
NOTHING_CHANGED = "Nothing was changed."
COVERED = "Okay, nothing was posted. Thanks for checking!"
TIMED_OUT = "This timed out, so nothing was posted."

# What went wrong, for rate_limit_text and failure_text
REPORT_FAILED = "your report may not have been posted"
EDIT_FAILED = "your edit may not have been saved"
RESULT_FAILED = "the result may not have been saved"
READY_FAILED = "your summary may not have been saved"
BUTTON_FAILED = "that may not have worked"

# The /setup command
SETUP_HELP = f"Post the {REPORT} button in this channel"
NOT_TEXT_CHANNEL = "Error: the button can only be posted in a text channel."

# The daily backup, sent privately to blanket
BACKUP = "Here's a backup of the reports. It has people's names in it, so keep it private."

# What people can report: name and explanation
KINDS = {
    "typo": ("Typos/Stylistic", "e.g. spelling or formatting"),
    "logic": ("Logical Error", "the reasoning has a flaw or gap that invalidates it"),
    "alternative": ("Alternative Proof", "different approach that can use ideas outside the scope"),
}
# What a finished report says, by status and then type.
RESULTS = {
    "accepted": {
        "typo": "Fixed in the manual",
        "logic": "Fixed in the manual",
        "alternative": "Added to the manual",
    },
    "rejected": {
        "typo": "No change needed",
        "logic": "No change needed",
        "alternative": "Not added to the manual",
    },
}
# The same colors as Discord's green and red buttons.
RESULT_COLORS = {"accepted": 0x248046, "rejected": 0xDA373C}
SHOWN_REPORTS = 5  # keeps the private reply short


@dataclass
class Draft:
    book: str
    exercise: str
    kind: str
    details: str = ""  # the summary, which isn't written yet on a new report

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
    what = "was deleted" if report.status == "deleted" else "has already been handled"
    return f"This report {what}, so it can't be edited."


def reported_text(reporter_id: int) -> str:
    return f"Reported by <@{reporter_id}>"


def moved_text(title: str, link: str) -> str:
    return f"Moved to [{title}]({link})."


def needs_ready_button(kind: str) -> bool:
    """Whether this type has a "Ready for review" button."""
    return kind != "typo"


def summary_text(report: Report) -> str:
    """A report's details for lists, or what to do if it has none."""
    if report.details:
        return shorten(report.details, 250)
    return "See the post." if report.ready else "Still being written."


def reviewed_by_text(name: str) -> str:
    return f"Reviewed by {name}"


def report_embed(
    kind: str,
    details: str,
    *,
    status: str = "open",
    note: str = "",
    reviewer: str = "",
    ready: bool = True,
) -> discord.Embed:
    embed = discord.Embed(
        title=KINDS[kind][0], description=details or None, color=RESULT_COLORS.get(status)
    )
    if status in RESULTS:
        embed.add_field(name=f"{RESULTS[status][kind]}.", value=note or "Thanks for the report!")
        if reviewer:  # older results don't have one
            embed.set_footer(text=reviewed_by_text(reviewer))
    elif needs_ready_button(kind):
        embed.set_footer(text=READY if ready else "Still being written")
    return embed


def result_text(reporter_id: int, kind: str, status: str, note: str) -> str:
    """The reply that tells someone their report was resolved."""
    text = f"<@{reporter_id}> Your report was reviewed: **{RESULTS[status][kind]}**."
    text += f"\n{note}" if note else " Thanks for the report!"
    if status == "rejected":  # the post may be locked, so they can't just reply
        text += f"\n-# Have more to add? Press {REPORT} again for this exercise."
    return text


def entry_text(post: Post, report: Report, guild_id: int) -> str:
    """The first line of a to-do or log entry, which links to the report."""
    link = f"https://discord.com/channels/{guild_id}/{post.thread_id}/{report.message_id}"
    name = discord.utils.escape_markdown(report.reporter_name)
    return f"**[{post.book} {post.exercise}]({link})**: {KINDS[report.kind][0]} from {name}"


def todo_message(post: Post, report: Report, guild_id: int) -> tuple[str, discord.Embed | None]:
    """A report's entry in the to-do channel. Without a summary, it's only a line of text."""
    if report.ready and not report.details:
        return entry_text(post, report, guild_id), None
    embed = discord.Embed(description=summary_text(report))
    if not report.ready:
        embed.set_footer(text="Not marked ready, but it's been a day")
    return entry_text(post, report, guild_id), embed


def log_message(post: Post, report: Report, guild_id: int) -> tuple[str, discord.Embed]:
    """A finished report's entry in the log channel."""
    embed = discord.Embed(
        title=status_text(report),
        description=report.note or None,
        color=RESULT_COLORS.get(report.status),
    )
    if report.reviewer_name:  # older results don't have one
        embed.set_footer(text=reviewed_by_text(report.reviewer_name))
    return entry_text(post, report, guild_id), embed


def own_embed(details: str) -> discord.Embed:
    return discord.Embed(title="Your Report", description=details)


def shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def unreadable_text(book: Book, exercise: str) -> str:
    return (
        f"I can't read “{shorten(exercise, 100)}” as one {book.tag} exercise number. "
        f"Write it like {book.numbering}."
    )


def posted_text(draft: Draft, link: str, ready: bool) -> str:
    text = (
        f"Posted to **{draft.title}** as **{KINDS[draft.kind][0]}**. "
        f"Add your details and screenshots there: {link}"
    )
    if not ready:
        text += f"\nWhen you're done, press **{READY}** on your report and add a short summary."
    return text


def existing_text(draft: Draft, thread: discord.Thread, reports: list[Report]) -> str:
    text = f"### Wait! [{draft.title}]({thread.jump_url}) already has some reports.\n\n"
    if len(reports) > SHOWN_REPORTS:
        text += (
            f"Here are the latest {SHOWN_REPORTS}; there are currently {len(reports)} reports.\n\n"
        )
    return text + "Has your issue already been reported? Nothing will be posted until you choose."


def status_text(report: Report) -> str:
    return RESULTS[report.status][report.kind] if report.status in RESULTS else report.status


def existing_embeds(reports: list[Report], draft: Draft) -> list[discord.Embed]:
    embeds = [
        discord.Embed(
            title=f"{KINDS[r.kind][0]} from {shorten(r.reporter_name, 32)} ({status_text(r)})",
            description=summary_text(r),
        )
        for r in reports[-SHOWN_REPORTS:]
    ]
    yours = discord.Embed(
        title=f"{KINDS[draft.kind][0]} from you (not posted yet)",
        description=draft.details or None,
    )
    return [*embeds, yours]
