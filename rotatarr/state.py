"""Small runtime state kept next to the settings: the snapshot for "reset", recent picks,
how often each collection was shown, the label in use and the next scheduled runs."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone

from . import config

_lock = threading.Lock()


def _file():
    return config.CONFIG_DIR / "state.json"


def _load() -> dict:
    if not _file().exists():
        return {}
    try:
        return json.loads(_file().read_text(encoding="utf-8"))
    except ValueError:
        return {}


def _save(data: dict) -> None:
    config.write_file(_file(), json.dumps(data, indent=2))


# --- snapshot of the state before Rotatarr changed anything ------------------------

def snapshot() -> dict:
    with _lock:
        return _load().get("snapshot", {})


def has_snapshot() -> bool:
    return bool(snapshot())


def remember_hubs(sid: str, hubs: list[dict]) -> None:
    """Store the original rows of a library, only the first time."""
    with _lock:
        data = _load()
        lib = data.setdefault("snapshot", {}).setdefault(sid, {})
        if "hubs" not in lib:
            lib["hubs"] = hubs
            _save(data)


def remember_sort(sid: str, rating_key: str, sort: str) -> None:
    """Store the original sort setting of a collection, only the first time."""
    with _lock:
        data = _load()
        sorts = data.setdefault("snapshot", {}).setdefault(sid, {}).setdefault("sorts", {})
        if rating_key not in sorts:
            sorts[rating_key] = sort
            _save(data)


def clear_snapshot() -> None:
    with _lock:
        data = _load()
        data.pop("snapshot", None)
        data.pop("recent", None)
        data.pop("round", None)
        _save(data)


# --- recent picks for the repeat block --------------------------------------------

def recent(sid: str, runs: int) -> set[str]:
    if runs <= 0:
        return set()
    with _lock:
        history = _load().get("recent", {}).get(sid, [])
    return {key for picks in history[:runs] for key in picks}


def add_recent(sid: str, picks: list[str], keep: int = 20) -> None:
    with _lock:
        data = _load()
        history = data.setdefault("recent", {}).setdefault(sid, [])
        history.insert(0, picks)
        del history[keep:]
        _save(data)


# --- the round of the fair selection ----------------------------------------------

def round_keys(sid: str) -> set[str]:
    """Collections already shown in the current round of the fair selection."""
    with _lock:
        return set(_load().get("round", {}).get(sid, []))


def set_round(sid: str, keys: set[str]) -> None:
    with _lock:
        data = _load()
        data.setdefault("round", {})[sid] = sorted(keys)
        _save(data)


# --- how often each collection was shown -------------------------------------------

def count_shown(sid: str, shown: list[tuple[str, str]]) -> None:
    """Count one more showing for each (rating key, title)."""
    now = datetime.now(timezone.utc).isoformat()
    with _lock:
        data = _load()
        data.setdefault("stats_since", now)
        lib = data.setdefault("stats", {}).setdefault(sid, {})
        for key, title in shown:
            entry = lib.setdefault(key, {"shown": 0})
            entry.update(title=title, shown=entry["shown"] + 1, last=now)
        _save(data)


def stats(sid: str) -> tuple[dict, str | None]:
    """Per rating key {"title", "shown", "last"}, and since when Rotatarr counts."""
    with _lock:
        data = _load()
    return data.get("stats", {}).get(sid, {}), data.get("stats_since")


# --- the label Rotatarr puts on shown collections ----------------------------------

def label_name(sid: str) -> str:
    with _lock:
        return _load().get("labels", {}).get(sid, "")


def set_label_name(sid: str, label: str) -> None:
    with _lock:
        data = _load()
        if data.get("labels", {}).get(sid, "") != label:
            data.setdefault("labels", {})[sid] = label
            _save(data)


# --- next scheduled runs, so a restart does not start the timers over ---------------

def schedule() -> dict:
    with _lock:
        return _load().get("schedule", {})


def save_schedule(entries: dict) -> None:
    with _lock:
        data = _load()
        if data.get("schedule") != entries:
            data["schedule"] = entries
            _save(data)
