"""Settings model and persistence (a single JSON file in the config directory)."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

CONFIG_DIR = Path(os.environ.get("ROTATARR_CONFIG_DIR", "/config"))
SETTINGS_FILE = CONFIG_DIR / "settings.json"

DEFAULT_PINNED_ROWS = ["inprogress", "ondeck", "recentlyreleased", "recentlyadded"]


def pattern_of(word: str) -> str | None:
    """A line written as /.../ is a regular expression; anything else is plain text."""
    w = word.strip()
    if len(w) > 2 and w.startswith("/") and w.endswith("/"):
        return w[1:-1]
    return None


DISCORD_PREFIXES = ("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/",
                    "https://ptb.discord.com/api/webhooks/", "https://canary.discord.com/api/webhooks/")


def in_season(start: str, end: str, today: date) -> bool:
    """True if today lies between start and end (MM-DD); the range may wrap over New Year."""
    now = today.strftime("%m-%d")
    if start <= end:
        return start <= now <= end
    return now >= start or now <= end


class Quota(BaseModel):
    # Collections whose title contains `match` (case-insensitive), or that carry the label `match`
    # when `by` is "label", share this limit per run. `min` of them are picked first, if there are enough.
    match: str = Field(min_length=1)
    max: int = Field(ge=0)
    min: int = Field(default=0, ge=0)
    by: Literal["title", "label"] = "title"

    @model_validator(mode="after")
    def _min_not_above_max(self):
        self.min = min(self.min, self.max)
        return self


class Seasonal(BaseModel):
    # Shown every run between start and end (MM-DD, the range may wrap over New Year),
    # hidden the rest of the year.
    title: str = Field(min_length=1)
    start: str = Field(pattern=r"^\d{2}-\d{2}$")
    end: str = Field(pattern=r"^\d{2}-\d{2}$")

    def active(self, today: date) -> bool:
        return in_season(self.start, self.end, today)


# What happens to a collection: "random" takes part in the rotation, "always" is shown every run,
# "seasonal" every run within its dates, "never" is always hidden and "untouched" is left exactly
# as it is in Plex (visibility, place and title order).
LabelMode = Literal["always", "seasonal", "never", "untouched"]


class LabelRule(BaseModel):
    # Applies to every collection with this Plex label, unless the collection has its own mode.
    label: str = Field(min_length=1)
    mode: LabelMode
    start: str = Field(default="12-01", pattern=r"^\d{2}-\d{2}$")
    end: str = Field(default="12-31", pattern=r"^\d{2}-\d{2}$")

    def active(self, today: date) -> bool:
        return in_season(self.start, self.end, today)


class Boost(BaseModel):
    # Shown every run up to and including `until`, picked by hand in the collection list.
    title: str = Field(min_length=1)
    until: date


class LibrarySettings(BaseModel):
    enabled: bool = False
    # How many collection rows are visible at once in each place.
    # The rows are picked once per run and nested: the first `home` rows of the random
    # selection go to the home screen, the first `recommended` rows to Recommended, and so on.
    recommended: int = Field(default=20, ge=0)
    home: int = Field(default=10, ge=0)
    shared: int = Field(default=10, ge=0)
    min_items: int = Field(default=3, ge=0)
    exclude: list[str] = Field(default_factory=list)
    always_visible: list[str] = Field(default_factory=list)
    never: list[str] = Field(default_factory=list)  # exact titles
    untouched: list[str] = Field(default_factory=list)  # exact titles Rotatarr leaves alone
    seasonal: list[Seasonal] = Field(default_factory=list)
    label_rules: list[LabelRule] = Field(default_factory=list)
    boosts: list[Boost] = Field(default_factory=list)
    quotas: list[Quota] = Field(default_factory=list)
    # At most this many of Plex's automatic movie collections per run; None = no limit.
    automatic_max: int | None = Field(default=None, ge=0)
    # Of those, at most this many on the home screens (yours and friends'); None = no own limit.
    automatic_max_home: int | None = Field(default=None, ge=0)
    shuffle_order: bool = True
    shuffle_items: bool = True

    @field_validator("exclude")
    @classmethod
    def _check_patterns(cls, words: list[str]) -> list[str]:
        for w in words:
            if pattern_of(w) is not None:
                try:
                    re.compile(pattern_of(w))
                except re.error as exc:
                    raise ValueError(f"invalid pattern {w}: {exc}") from exc
        return words

    @field_validator("quotas")
    @classmethod
    def _drop_broken_quotas(cls, quotas: list[Quota]) -> list[Quota]:
        # Early versions saved a bare number typed into the old quota field as a name with limit 0.
        return [q for q in quotas if not (q.match.strip().isdigit() and q.max == 0)]


class ScheduleTime(BaseModel):
    # A fixed time on some days of the week, in the time zone of the container (TZ).
    days: list[int] = Field(default_factory=lambda: list(range(7)), min_length=1)  # 0 = Monday
    time: str = Field(default="04:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")

    @field_validator("days")
    @classmethod
    def _check_days(cls, days: list[int]) -> list[int]:
        if any(d < 0 or d > 6 for d in days):
            raise ValueError("invalid_day")
        return sorted(set(days))


# How a job is scheduled: every N minutes, or at fixed times on fixed days of the week.
ScheduleMode = Literal["interval", "times"]


class Settings(BaseModel):
    plex_url: str = ""
    plex_token: str = ""
    client_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    language: str = "en"
    rotation_interval_minutes: int = Field(default=60, ge=0)  # 0 = only manual runs
    shuffle_interval_minutes: int = Field(default=180, ge=0)
    rotation_schedule: ScheduleMode = "interval"
    shuffle_schedule: ScheduleMode = "interval"
    rotation_times: list[ScheduleTime] = Field(default_factory=lambda: [ScheduleTime()])
    shuffle_times: list[ScheduleTime] = Field(default_factory=lambda: [ScheduleTime(time="05:00")])
    # "random" picks at random, avoiding the last runs; "fair" shows every collection once
    # before any of them comes again (a round), then starts a new round.
    selection: Literal["random", "fair"] = "random"
    items_to_front: int = Field(default=20, ge=1)
    pinned_rows: list[str] = Field(default_factory=lambda: list(DEFAULT_PINNED_ROWS))
    # Also show the pinned rows on your own / your friends' home screens, not only in Recommended.
    pinned_home: bool = True
    pinned_shared: bool = True
    dry_run: bool = False
    # Collections shown in one of the last N runs are only picked again when nothing else is left.
    repeat_block_runs: int = Field(default=2, ge=0)
    # Discord webhook for run reports; empty = off. Failures are always reported.
    discord_webhook: str = ""
    notify_success: bool = False
    # Plex label put on the collections Rotatarr currently shows; empty = off.
    visible_label: str = ""
    # Keyed by Plex section key (as a string).
    libraries: dict[str, LibrarySettings] = Field(default_factory=dict)

    @field_validator("discord_webhook")
    @classmethod
    def _check_webhook(cls, url: str) -> str:
        url = url.strip()
        if url and not url.startswith(DISCORD_PREFIXES):
            raise ValueError("invalid_webhook")
        return url

    @field_validator("visible_label")
    @classmethod
    def _check_label(cls, label: str) -> str:
        label = label.strip()
        if any(ch in label for ch in ",;&=/"):
            raise ValueError("invalid_label")
        return label

    @property
    def connected(self) -> bool:
        return bool(self.plex_url and self.plex_token)


_lock = threading.Lock()


def write_file(path: Path, text: str, private: bool = False) -> None:
    """Write a file in the config folder, safely if possible.

    Normally the text goes to a temporary file that then replaces the old one, so a crash never
    leaves half a file. Some storage refuses new files although it can still change existing
    ones (e.g. an Unraid share whose "minimum free space" is reached). Then the file is
    overwritten in place.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        if private:
            tmp.chmod(0o600)  # holds the Plex token
        tmp.replace(path)
        return
    except OSError:
        tmp.unlink(missing_ok=True)
        if not path.exists():
            raise
    with open(path, "r+", encoding="utf-8") as f:
        f.write(text)
        f.truncate()


def load() -> Settings:
    with _lock:
        if SETTINGS_FILE.exists():
            return Settings.model_validate_json(SETTINGS_FILE.read_text(encoding="utf-8"))
        settings = Settings()
    save(settings)
    return settings


def save(settings: Settings) -> None:
    with _lock:
        write_file(SETTINGS_FILE, json.dumps(settings.model_dump(mode="json"), indent=2), private=True)
