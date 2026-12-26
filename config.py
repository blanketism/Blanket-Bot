"""Read config.toml, and the bot's token from the environment or .env."""

import os
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

from exercise_ids import NUMBERINGS

ROOT = Path(__file__).parent


@dataclass(frozen=True)
class Book:
    tag: str
    numbering: str


@dataclass(frozen=True)
class Config:
    guild_id: int
    owner_id: int
    review_role: int
    forum: str
    todo: str
    log: str
    books: list[Book]

    def book(self, tag: str) -> Book:
        return next(b for b in self.books if b.tag == tag)


def load_config(path: Path = ROOT / "config.toml") -> Config:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    books = [Book(**b) for b in raw["books"]]
    for book in books:
        if not book.tag or book.numbering not in NUMBERINGS:
            sys.exit(f"Invalid book configuration: {book}")
    return Config(
        raw["guild_id"],
        raw["owner_id"],
        raw["review_role"],
        raw["forum"],
        raw["todo"],
        raw["log"],
        books,
    )


def load_token() -> str:
    token = os.environ.get("DISCORD_TOKEN")
    env = ROOT / ".env"
    if not token and env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "DISCORD_TOKEN":
                token = value.strip().strip("\"'")
    if not token:
        sys.exit("No token: put DISCORD_TOKEN=... in .env.")
    return token
