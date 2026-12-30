"""What a run on a given day would show, without changing anything in Plex or in the state."""

from __future__ import annotations

import random
from datetime import date

from .config import LibrarySettings, Settings
from .plex import Hub, PlexClient
from .rotation import (FIXED, _season, label_rule, mode_of, order_hubs, pinned_hubs, plan_selection,
                       untouched_keys)


def seasons(lib: LibrarySettings) -> list[dict]:
    """The seasonal rules of a library, by title and by label, for the year bar."""
    result = [{"title": s.title, "start": s.start, "end": s.end, "by": "title"} for s in lib.seasonal]
    result += [{"title": r.label, "start": r.start, "end": r.end, "by": "label"}
               for r in lib.label_rules if r.mode == "seasonal"]
    return result


def _fixed(selection, lib: LibrarySettings, day: date) -> dict[str, tuple]:
    """Fixed collections of a selection: rating key -> (collection, mode)."""
    return {c.rating_key: (c, mode_of(c, lib, day)) for c in selection if mode_of(c, lib, day) in FIXED}


def _dates(c, lib: LibrarySettings, mode: str, day: date) -> dict:
    """Start and end (MM-DD, or a date for one shown by hand) of a fixed collection."""
    if mode == "boost":
        t = c.title.strip().lower()
        until = max(b.until for b in lib.boosts if b.title.strip().lower() == t and b.until >= day)
        return {"until": until.isoformat()}
    if mode == "seasonal":
        season = _season(c.title, lib) or label_rule(c, lib)
        return {"start": season.start, "end": season.end}
    return {}


def preview_library(client: PlexClient, sid: str, lib: LibrarySettings, settings: Settings,
                    day: date, rng: random.Random, today: date | None = None) -> dict:
    today = today or date.today()
    collections = client.collections(sid)
    hubs = client.hubs(sid)
    automatic = {c.rating_key for c in collections if c.automatic}
    untouched = untouched_keys(collections, lib, day)
    pool, selection, placed = plan_selection(sid, collections, lib, settings, rng, day, use_recent=day == today)
    by_key = {c.rating_key: c for c in collections}

    # The rows Plex would have after the run: built-in rows as Plex has them (pinned ones switched
    # on as the run does), the collection rows left alone as they are, and the selection.
    pinned = set(pinned_hubs(hubs, settings.pinned_rows))
    rows: list[Hub] = []
    for h in hubs:
        if h.collection_key is None:
            if h.identifier in pinned:
                h = Hub(h.identifier, h.title, True, h.home or settings.pinned_home, h.shared or settings.pinned_shared)
            rows.append(h)
        elif h.collection_key in untouched:
            rows.append(h)
    for c in selection:
        p = placed[c.rating_key]
        rows.append(Hub(f"custom.collection.{sid}.{c.rating_key}", c.title, p.recommended, p.home, p.shared))
    keep = {h.identifier for h in rows if h.collection_key in untouched}
    if lib.shuffle_order:
        order = order_hubs(rows, placed, settings.pinned_rows, rng, automatic, trust_plex=False, keep=keep)
    else:
        # Without shuffling only the pinned rows move; the rest keeps an order the preview cannot know.
        top = pinned_hubs(rows, settings.pinned_rows)
        order = top + [h.identifier for h in rows if h.identifier not in top and h.visible]
    flags = {h.identifier: h for h in rows}

    result_rows = []
    for ident in order:
        h = flags[ident]
        key = h.collection_key
        c = by_key.get(key) if key else None
        if key is None:
            kind = "builtin"
        elif key in untouched:
            kind = "untouched"
        else:
            kind = mode_of(c, lib, day) if c else "random"
        result_rows.append({"title": h.title, "thumb": c.thumb if c else "", "collection": key is not None,
                            "kind": kind, "recommended": h.recommended, "home": h.home, "shared": h.shared})

    # What is fixed on that day and not today, and the other way round.
    then = _fixed(selection, lib, day)
    now_pool = plan_selection(sid, collections, lib, settings, random.Random(0), today, use_recent=False)[1]
    now = _fixed(now_pool, lib, today)
    added = [{"title": c.title, "mode": m, **_dates(c, lib, m, day)} for k, (c, m) in then.items() if k not in now]
    removed = [{"title": c.title, "mode": m, **_dates(c, lib, m, today)} for k, (c, m) in now.items() if k not in then]

    rotating = [c for c in pool if mode_of(c, lib, day) not in FIXED]
    random_slots = sum(1 for c in selection if mode_of(c, lib, day) not in FIXED)
    return {"date": day.isoformat(), "enabled": lib.enabled, "shuffle_order": lib.shuffle_order,
            "selection": settings.selection, "rows": result_rows, "seasons": seasons(lib),
            "random": {"picked": random_slots, "pool": len(rotating)},
            "added": added, "removed": removed}
