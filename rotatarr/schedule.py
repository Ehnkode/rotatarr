"""When the next run of a job is due: every N minutes, or at fixed times on fixed weekdays."""

from __future__ import annotations

from datetime import datetime, timedelta

from .config import ScheduleTime


def next_time(entries: list[ScheduleTime], after: datetime) -> datetime | None:
    """The first of the fixed times strictly after `after` (local, naive time), or None if there are none."""
    best = None
    for entry in entries:
        hour, minute = (int(x) for x in entry.time.split(":"))
        for offset in range(8):  # today and the next 7 days cover every weekday
            day = after.date() + timedelta(days=offset)
            if day.weekday() not in entry.days:
                continue
            at = datetime(day.year, day.month, day.day, hour, minute)
            if at > after:
                if best is None or at < best:
                    best = at
                break
    return best


def plan_key(mode: str, minutes: int, entries: list[ScheduleTime]) -> object:
    """Stands for the schedule as set, so a restart can tell whether it changed.
    The plain number of minutes keeps the timers of older versions."""
    if mode == "times":
        return "times " + "; ".join(f"{','.join(map(str, e.days))}@{e.time}" for e in entries)
    return minutes


def next_run(mode: str, minutes: int, entries: list[ScheduleTime], now: float) -> float:
    """Unix time of the next run after `now`, or 0 when the job only runs by hand."""
    if mode == "times":
        at = next_time(entries, datetime.fromtimestamp(now))
        return at.timestamp() if at else 0
    return now + minutes * 60 if minutes else 0
