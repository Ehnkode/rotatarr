"""Runs jobs (rotation, item shuffle), keeps a short history and schedules them."""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone

from . import config, notify, schedule
from .plex import PlexClient
from . import state
from .rotation import remove_label, restore_library, rotate_library
from .shuffle import shuffle_library

log = logging.getLogger("rotatarr")

HISTORY_LIMIT = 50

ROTATE = "rotate"
SHUFFLE = "shuffle"
RESET = "reset"

_job_lock = threading.Lock()
_history_lock = threading.Lock()


def _history_file():
    return config.CONFIG_DIR / "history.json"


def load_history() -> list[dict]:
    with _history_lock:
        if not _history_file().exists():
            return []
        try:
            return json.loads(_history_file().read_text(encoding="utf-8"))
        except ValueError:
            return []


def _append_history(entry: dict) -> None:
    history = load_history()
    with _history_lock:
        history.insert(0, entry)
        config.write_file(_history_file(), json.dumps(history[:HISTORY_LIMIT], indent=2))


def client_for(settings: config.Settings) -> PlexClient:
    return PlexClient(settings.plex_url, settings.plex_token, settings.client_id)


def run_job(kind: str) -> dict:
    """Run one job over all enabled libraries. Only one job runs at a time."""
    settings = config.load()
    started = datetime.now(timezone.utc)
    entry = {"kind": kind, "started": started.isoformat(), "dry_run": settings.dry_run,
             "ok": True, "lines": [], "results": [], "warnings": []}

    if not settings.connected:
        entry.update(ok=False, lines=["Not connected to Plex"])
        return entry

    with _job_lock:
        client = client_for(settings)
        try:
            sections = {s["key"]: s for s in client.sections()}
            for sid, lib in settings.libraries.items():
                if not lib.enabled or sid not in sections:
                    continue
                title = sections[sid]["title"]
                try:
                    if kind == ROTATE:
                        result = rotate_library(client, sid, title, lib, settings)
                    elif lib.shuffle_items:
                        result = shuffle_library(client, sid, title, settings)
                    else:
                        continue
                    entry["lines"] += result.lines
                    entry["results"].append(result.summary())
                    entry["warnings"] += getattr(result, "warnings", [])
                except Exception as exc:  # keep going with the next library
                    log.exception("%s failed for %s", kind, title)
                    entry["ok"] = False
                    entry["lines"].append(f"{title}: {exc}")
                    entry["results"].append({"library": title, "error": str(exc)})
        except Exception as exc:
            log.exception("%s failed", kind)
            entry.update(ok=False)
            entry["lines"].append(str(exc))

    entry["seconds"] = round((datetime.now(timezone.utc) - started).total_seconds(), 1)
    for line in entry["lines"]:
        log.info("[%s] %s", kind, line)
    _append_history(entry)
    notify.report(settings, entry)
    return entry


def reset() -> dict:
    """Undo everything: restore rows and sort settings, then switch all libraries off."""
    settings = config.load()
    entry = {"kind": RESET, "started": datetime.now(timezone.utc).isoformat(), "dry_run": False,
             "ok": True, "lines": [], "results": []}
    with _job_lock:
        client = client_for(settings)
        sections = {s["key"]: s["title"] for s in client.sections()}
        for sid, snap in state.snapshot().items():
            title = sections.get(sid, sid)
            try:
                changed = restore_library(client, sid, snap)
                remove_label(client, sid)
                entry["lines"].append(f"{title}: restored, {changed} rows changed")
                entry["results"].append({"library": title, "changed": changed})
            except Exception as exc:
                log.exception("reset failed for %s", title)
                entry["ok"] = False
                entry["lines"].append(f"{title}: {exc}")
                entry["results"].append({"library": title, "error": str(exc)})
        if entry["ok"]:
            settings = config.load()
            for lib in settings.libraries.values():
                lib.enabled = False
            config.save(settings)
            state.clear_snapshot()
    _append_history(entry)
    notify.report(settings, entry)
    return entry


class Scheduler(threading.Thread):
    """Runs each job when its interval has passed. Interval 0 disables the schedule.

    The next runs are saved, so a restart or an update does not start the timers over.
    A run that was missed while Rotatarr was down follows shortly after the start.
    """

    STARTUP_DELAY = 60  # seconds; Plex may be starting at the same time

    def __init__(self):
        super().__init__(daemon=True, name="scheduler")
        self.next_run: dict[str, float] = {}
        self._stop = threading.Event()

    @staticmethod
    def _plan(kind: str) -> tuple[str, int, list]:
        s = config.load()
        if kind == ROTATE:
            return s.rotation_schedule, s.rotation_interval_minutes, s.rotation_times
        return s.shuffle_schedule, s.shuffle_interval_minutes, s.shuffle_times

    def _key(self, kind: str) -> object:
        return schedule.plan_key(*self._plan(kind))

    def _next(self, kind: str, now: float) -> float:
        return schedule.next_run(*self._plan(kind), now)

    def _save(self) -> None:
        try:
            state.save_schedule({kind: {"at": self.next_run.get(kind, 0), "minutes": self._key(kind)}
                                 for kind in (ROTATE, SHUFFLE)})
        except OSError as exc:  # the timers keep running; they only start over after a restart
            log.warning("Could not save the next runs: %s", exc)

    def reschedule(self, starting: bool = False) -> None:
        """Start the timer of each job whose schedule changed. On start, carry on with the saved runs."""
        now = time.time()
        saved = state.schedule()
        for kind in (ROTATE, SHUFFLE):
            key = self._key(kind)
            entry = saved.get(kind, {})
            same = entry.get("minutes") == key and entry.get("at")
            upcoming = self._next(kind, now)
            if not upcoming:
                self.next_run[kind] = 0
            elif same and starting:
                self.next_run[kind] = max(float(entry["at"]), now + self.STARTUP_DELAY)
            elif same and self.next_run.get(kind):
                pass  # schedule unchanged: keep the running timer
            else:
                self.next_run[kind] = upcoming
        self._save()

    def run(self) -> None:
        self.reschedule(starting=True)
        while not self._stop.wait(15):
            for kind in (ROTATE, SHUFFLE):
                due = self.next_run.get(kind, 0)
                if due and time.time() >= due:
                    self.next_run[kind] = self._next(kind, time.time())
                    self._save()
                    run_job(kind)

    def stop(self) -> None:
        self._stop.set()
