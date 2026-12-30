"""Row rotation: pick which collections are visible, then shuffle the row order."""

from __future__ import annotations

import logging
import random
import re
import time
from dataclasses import dataclass, field, replace
from datetime import date

from . import state
from .config import LabelRule, LibrarySettings, Settings, pattern_of
from .plex import COLLECTION_HUB_PREFIX, Collection, Hub, PlexClient

log = logging.getLogger(__name__)


@dataclass
class Placement:
    recommended: bool
    home: bool
    shared: bool

    @property
    def visible(self) -> bool:
        return self.recommended or self.home or self.shared


@dataclass
class LibraryResult:
    title: str
    pool: int = 0
    visible: int = 0
    changed: int = 0
    moved: int = 0
    labeled: int = 0
    lines: list[str] = field(default_factory=list)
    # Problems that did not stop the run, as {"code": ..., "library": ..., more values}.
    warnings: list[dict] = field(default_factory=list)

    def warn(self, code: str, **values) -> None:
        self.warnings.append({"code": code, "library": self.title, **values})

    def summary(self) -> dict:
        return {"library": self.title, "visible": self.visible, "pool": self.pool,
                "changed": self.changed, "moved": self.moved, "labeled": self.labeled}


def _contains(title: str, words: list[str]) -> bool:
    t = title.lower()
    for w in words:
        pattern = pattern_of(w)
        if pattern is not None:
            if re.search(pattern, title, re.IGNORECASE):
                return True
        elif w.strip() and w.strip().lower() in t:
            return True
    return False


def _contains_exact(title: str, names: list[str]) -> bool:
    t = title.strip().lower()
    return any(n.strip().lower() == t for n in names if n.strip())


def _season(title: str, lib: LibrarySettings):
    t = title.strip().lower()
    return next((s for s in lib.seasonal if s.title.strip().lower() == t), None)


def label_rule(c: Collection, lib: LibrarySettings) -> LabelRule | None:
    """The first label rule that matches one of the collection's Plex labels."""
    return next((r for r in lib.label_rules if c.has_label(r.label)), None)


# Modes that put a collection into every selection (as long as it is in the pool).
FIXED = ("boost", "always", "seasonal")


def mode_of(c: Collection, lib: LibrarySettings, today: date | None = None) -> str:
    """What happens to a collection: "boost" (shown by hand for a few days), "untouched", "always",
    "never", "seasonal" or "random". A mode set for the title wins over a label rule."""
    today = today or date.today()
    t = c.title.strip().lower()
    if any(b.title.strip().lower() == t and b.until >= today for b in lib.boosts):
        return "boost"
    if _contains_exact(c.title, lib.untouched):
        return "untouched"
    if _contains_exact(c.title, lib.always_visible):
        return "always"
    if _contains_exact(c.title, lib.never):
        return "never"
    if _season(c.title, lib):
        return "seasonal"
    rule = label_rule(c, lib)
    return rule.mode if rule else "random"


def in_season(c: Collection, lib: LibrarySettings, today: date) -> bool:
    season = _season(c.title, lib) or label_rule(c, lib)
    return bool(season) and season.active(today)


def untouched_keys(collections: list[Collection], lib: LibrarySettings, today: date | None = None) -> set[str]:
    return {c.rating_key for c in collections if mode_of(c, lib, today) == "untouched"}


def build_pool(collections: list[Collection], lib: LibrarySettings, today: date | None = None) -> list[Collection]:
    """Collections that may be shown at all: enough items, not excluded and in season.
    A collection shown by hand for a few days is always in."""
    today = today or date.today()
    pool = []
    for c in collections:
        mode = mode_of(c, lib, today)
        if mode == "boost":
            pool.append(c)
            continue
        if mode in ("never", "untouched") or (mode == "seasonal" and not in_season(c, lib, today)):
            continue
        if c.child_count >= lib.min_items and not _contains(c.title, lib.exclude):
            pool.append(c)
    return pool


def quota_index(c: Collection, lib: LibrarySettings) -> int | None:
    """Index of the first limit that counts this collection."""
    for i, q in enumerate(lib.quotas):
        match = q.match.strip()
        if match and (c.has_label(match) if q.by == "label" else match.lower() in c.title.lower()):
            return i
    return None


def select(pool: list[Collection], lib: LibrarySettings, rng: random.Random,
           recent: set[str] | None = None, today: date | None = None,
           avoid: set[str] | None = None) -> list[Collection]:
    """Return a random, ranked selection respecting quotas.

    Collections shown by hand, "always visible" and in-season collections come first. Then each
    limit with a minimum gets that many of its collections, the rest is filled at random.
    Collections in `recent` (shown in the last runs, or already in this round of the fair
    selection) are only used when nothing else is left, those also in `avoid` last of all.
    The length is the largest of the three targets, so callers can hand out places by rank
    (see `placements`).
    """
    wanted = max(lib.recommended, lib.home, lib.shared)
    recent = recent or set()
    avoid = avoid or set()
    today = today or date.today()
    fixed = [c for c in pool if mode_of(c, lib, today) in FIXED]
    fixed.sort(key=lambda c: mode_of(c, lib, today) != "boost")  # stable: boosts first
    fixed_keys = {c.rating_key for c in fixed}
    fresh = [c for c in pool if c.rating_key not in fixed_keys and c.rating_key not in recent]
    stale = [c for c in pool if c.rating_key not in fixed_keys and c.rating_key in recent
             and c.rating_key not in avoid]
    last = [c for c in pool if c.rating_key not in fixed_keys and c.rating_key in recent
            and c.rating_key in avoid]
    rng.shuffle(fresh)
    rng.shuffle(stale)
    rng.shuffle(last)
    rest = fresh + stale + last

    used = [0] * len(lib.quotas)
    fixed_in = [0] * len(lib.quotas)  # fixed collections count towards a minimum, not the maximum
    for c in fixed:
        qi = quota_index(c, lib)
        if qi is not None:
            fixed_in[qi] += 1
    automatic = 0
    chosen: list[Collection] = list(fixed)
    taken = set(fixed_keys)

    def take(c: Collection) -> bool:
        nonlocal automatic
        if c.automatic and lib.automatic_max is not None and automatic >= lib.automatic_max:
            return False
        qi = quota_index(c, lib)
        if qi is not None:
            if used[qi] >= lib.quotas[qi].max:
                return False
            used[qi] += 1
        automatic += c.automatic and lib.automatic_max is not None
        chosen.append(c)
        taken.add(c.rating_key)
        return True

    for qi, q in enumerate(lib.quotas):
        for c in rest:
            if used[qi] + fixed_in[qi] >= q.min or len(chosen) >= wanted:
                break
            if c.rating_key not in taken and quota_index(c, lib) == qi:
                take(c)
    for c in rest:
        if len(chosen) >= wanted:
            break
        if c.rating_key not in taken:
            take(c)

    # The minimum picks keep their random place among the others.
    place = {c.rating_key: i for i, c in enumerate(rest)}
    return fixed + sorted(chosen[len(fixed):], key=lambda c: place[c.rating_key])


def rank_for_home(selection: list[Collection], lib: LibrarySettings, today: date | None = None) -> list[Collection]:
    """Reorder the selection so the home screens get at most `automatic_max_home` automatic collections.

    The home screens take the first rows of the selection, so automatic collections over the limit
    move behind them; they stay in Recommended. Fixed rows (always, seasonal, shown by hand) are never moved.
    """
    limit = lib.automatic_max_home
    if limit is None:
        return selection
    head_len = max(lib.home, lib.shared)
    head: list[Collection] = []
    later: list[Collection] = []
    used = 0
    for c in selection:
        fixed = mode_of(c, lib, today) in FIXED
        if len(head) < head_len and (fixed or not c.automatic or used < limit):
            head.append(c)
            used += c.automatic
        else:
            later.append(c)
    return head + later


def placements(selection: list[Collection], lib: LibrarySettings) -> dict[str, Placement]:
    return {
        c.rating_key: Placement(
            recommended=i < lib.recommended,
            home=i < lib.home,
            shared=i < lib.shared,
        )
        for i, c in enumerate(selection)
    }


def builtin_key(identifier: str) -> str:
    """Short name of a built-in row, as shown in the settings: "movie.recentlyadded" -> "recentlyadded"."""
    return identifier.rsplit(".", 1)[-1].lower()


def pinned_hubs(hubs: list[Hub], pinned: list[str]) -> list[str]:
    """Identifiers of the pinned built-in rows this library has, in the pinned order."""
    builtin = [h.identifier for h in hubs if h.collection_key is None]
    top: list[str] = []
    for p in pinned:
        p = p.strip().lower()
        if not p:
            continue
        for i in builtin:
            # Same key as the list in the settings ("recentlyreleased" for "movie.recentlyreleased"),
            # plus the older match on part of the name for "hub.*" rows.
            if (builtin_key(i) == p or (i.startswith("hub.") and p in i.lower())) and i not in top:
                top.append(i)
    return top


def kind_of(hub: Hub, automatic: set[str]) -> str:
    """Rough kind of a row, so similar rows can be spread out: all of Plex's automatic
    collections are one kind, otherwise the first word ("Best of 1980s", "Best of 1990s")."""
    key = hub.collection_key
    if key is None:
        return "*builtin"
    if key in automatic:
        return "*automatic"
    words = re.findall(r"[^\W\d_]+", hub.title.lower())
    return words[0] if words else ""


def spread(ids: list[str], kinds: dict[str, str], rng: random.Random) -> list[str]:
    """Random order with rows of the same kind spread evenly over the whole list.

    Each kind's rows get evenly spaced, slightly jittered places (2 of 10 rows near 25 % and 75 %),
    then rows that still follow one of the same kind swap with the next row of another kind.
    If one kind is more than half of all rows, some of them have to follow each other.
    """
    groups: dict[str, list[str]] = {}
    for i in ids:
        groups.setdefault(kinds[i], []).append(i)
    placed: list[tuple[float, str]] = []
    for g in groups.values():
        rng.shuffle(g)
        placed += [((n + rng.random()) / len(g), i) for n, i in enumerate(g)]
    order = [i for _, i in sorted(placed)]
    if max((len(g) for g in groups.values()), default=0) * 2 > len(order) + 1:
        return order  # no order without neighbours of one kind; the even spacing is the best we can do
    for n in range(1, len(order)):
        if kinds[order[n]] == kinds[order[n - 1]]:
            swap = next((m for m in range(n + 1, len(order)) if kinds[order[m]] != kinds[order[n - 1]]), None)
            if swap is not None:
                order[n], order[swap] = order[swap], order[n]
    return order


def order_hubs(hubs: list[Hub], placed: dict[str, Placement], pinned: list[str], rng: random.Random,
               automatic: set[str] | None = None, trust_plex: bool = True,
               keep: set[str] | None = None) -> list[str]:
    """Target order for the visible rows: pinned built-in rows first, the rest shuffled with
    similar rows spread out. Visible rows in `keep` (collections Rotatarr leaves alone) stay
    at their place among the visible rows, but never above the pinned ones.

    Hidden rows are left alone; they end up below the visible ones.
    """
    top = pinned_hubs(hubs, pinned)
    keep = keep or set()

    def will_be_visible(h: Hub) -> bool:
        key = h.collection_key
        if key is not None:
            # A row Plex still shows although it was hidden (e.g. Kometa sets it visible again)
            # is shuffled with the rest instead of piling up at the bottom.
            return (key in placed and placed[key].visible) or (trust_plex and h.visible)
        return h.visible

    rest = [h for h in hubs if h.identifier not in top and h.identifier not in keep and will_be_visible(h)]
    kinds = {h.identifier: kind_of(h, automatic or set()) for h in rest}
    order = top + spread([h.identifier for h in rest], kinds, rng)
    now_visible = [h.identifier for h in hubs if h.visible]
    for ident in now_visible:
        if ident in keep:
            order.insert(min(max(now_visible.index(ident), len(top)), len(order)), ident)
    return order


# Seconds to give Plex after changing rows before ordering them, and between attempts.
SETTLE_SECONDS = 5
ORDER_ATTEMPTS = 3


def move_in_order(client: PlexClient, sid: str, target: list[str], before: list[str]) -> None:
    """Line the rows up behind the current first row, then move that row down.

    Plex often refuses to move a row to the very first place (a known Plex Web bug), so no
    row is ever moved to the top directly.
    """
    first = before[0]
    prev = first
    for ident in target:
        if ident != first:
            client.move_hub(sid, ident, prev)
            prev = ident
    if first != target[0]:
        # A hidden first row goes below the ordered ones.
        client.move_hub(sid, first, target[target.index(first) - 1] if first in target else target[-1])


def apply_order(client: PlexClient, sid: str, target: list[str], keep: set[str] | None = None) -> dict | None:
    """Move the rows into the target order and check that Plex really took it.
    Returns None when it did, otherwise what went wrong: `rows` (the first rows Plex shows),
    `ignored` (Plex did not move a single row in any attempt) and the first `place` where
    Plex shows the row `found` instead of `expected`.

    Plex sometimes answers moves with OK but keeps the old order, e.g. while Kometa or a
    change of row visibility is still being processed. Then Rotatarr waits and tries again.
    """
    ignored = True
    for attempt in range(1, ORDER_ATTEMPTS + 1):
        before = [h.identifier for h in client.hubs(sid)]
        if not before:
            return None
        move_in_order(client, sid, target, before)
        ids = [h.identifier for h in client.hubs(sid)]
        if order_taken(ids, target):
            if attempt > 1:
                log.info("Plex took the row order on attempt %d", attempt)
            return None
        ignored = ignored and ids == before
        if attempt < ORDER_ATTEMPTS:
            log.info("Plex did not keep the row order (attempt %d%s), trying again in %ds", attempt,
                     ", no row moved" if ids == before else "", SETTLE_SECONDS)
            time.sleep(SETTLE_SECONDS)
    if recreate_in_order(client, sid, target, keep or set()):
        return None
    ids = [h.identifier for h in client.hubs(sid)]
    place, expected, found = first_difference(ids, checked_rows(target))
    if ignored:
        log.warning("Plex did not move a single row in %d attempts although it answered every move "
                    "with OK. The first rows are still: %s. Expected first rows: %s",
                    ORDER_ATTEMPTS, ", ".join(ids[:5]), ", ".join(target[:5]))
    else:
        log.warning("Plex took the row order only partly after %d attempts: place %d shows %s instead of %s. "
                    "The first rows are now: %s. Expected first rows: %s", ORDER_ATTEMPTS, place, found,
                    expected, ", ".join(ids[:5]), ", ".join(target[:5]))
    log.debug("Row order wanted: %s", ", ".join(target))
    log.debug("Row order Plex shows: %s", ", ".join(ids))
    return {"rows": ids[:5], "ignored": ignored, "place": place, "expected": expected, "found": found}


def recreate_in_order(client: PlexClient, sid: str, target: list[str], keep: set[str]) -> bool:
    """Second way to order the collection rows, for when Plex refuses every move (dragging in
    Plex Web springs back too): take the rows off and add them again in the target order.
    Plex puts a new row at the very bottom, so they end up in order below the built-in rows
    (and below the rows left alone). Returns True if Plex then shows them in order.
    """
    flags = {h.identifier: h for h in client.hubs(sid)}
    rows = [i for i in target if i.startswith(COLLECTION_HUB_PREFIX) and i not in keep and i in flags]
    if not rows:
        return False
    log.info("Plex refuses to move rows; adding %d collection rows again in the wanted order", len(rows))
    for ident in rows:
        h = flags[ident]
        client.remove_hub(sid, ident)
        client.create_collection_hub(sid, h.collection_key, h.recommended, h.home, h.shared)
    ids = [h.identifier for h in client.hubs(sid)]
    if follows(ids, rows):
        log.info("Plex took the row order after adding the rows again")
        return True
    return False


def checked_rows(target: list[str]) -> list[str]:
    """The target rows whose order can be checked: the collection rows. Plex lists its built-in
    rows (Recently Added, Library Playlists, ...) in /manage in its own default order, even where
    Plex Web shows them elsewhere, so their place says nothing. Only when no collection row is
    ordered (shuffling is off) are the pinned built-in rows checked."""
    rows = [i for i in target if i.startswith(COLLECTION_HUB_PREFIX)]
    return rows or target


def order_taken(ids: list[str], target: list[str]) -> bool:
    rows = checked_rows(target)
    if rows is target:
        return follows(ids, target) and ids[0] == target[0]
    return follows(ids, rows)


def first_difference(ids: list[str], target: list[str]) -> tuple[int, str, str]:
    """First place (from 1) where Plex's order of the target rows differs from the target."""
    shown = [i for i in ids if i in set(target)]
    wanted = [i for i in target if i in set(ids)]
    for n, (a, b) in enumerate(zip(shown, wanted), 1):
        if a != b:
            return n, b, a
    return 1, target[0], ids[0] if ids else ""


def follows(ids: list[str], target: list[str]) -> bool:
    """True if the target rows appear in this order (other rows may sit between them)."""
    wanted = set(target)
    return [i for i in ids if i in wanted] == [i for i in target if i in set(ids)]


def plan_selection(sid: str, collections: list[Collection], lib: LibrarySettings, settings: Settings,
                   rng: random.Random, today: date, use_recent: bool = True
                   ) -> tuple[list[Collection], list[Collection], dict[str, Placement]]:
    """Which collections a run shows and where: (pool, ranked selection, placements).
    Reads the state (recent picks, the fair round) but never changes it, so the preview uses it too.
    Without `use_recent` (a preview of another day) the picks of the last runs are ignored."""
    pool = build_pool(collections, lib, today)
    recent = state.recent(sid, settings.repeat_block_runs) if use_recent else set()
    if settings.selection == "fair":
        shown = state.round_keys(sid) if use_recent else set()
        selection = select(pool, lib, rng, shown, today, avoid=recent)
    else:
        selection = select(pool, lib, rng, recent, today)
    selection = rank_for_home(selection, lib, today)
    return pool, selection, placements(selection, lib)


def next_round(pool: list[Collection], selection: list[Collection], shown: set[str],
               lib: LibrarySettings, today: date) -> set[str]:
    """The fair round after a run. A collection counts as shown wherever it was visible
    (Recommended or a home screen). Fixed collections (always, seasonal, shown by hand) are
    not part of the round. Once every collection of the pool had its turn, or the run had to
    repeat one, a new round starts with this run's picks, so they do not come back right away.
    Collections that left the pool drop out of the round."""
    rotating = {c.rating_key for c in pool if mode_of(c, lib, today) not in FIXED}
    shown = shown & rotating
    picks = {c.rating_key for c in selection} & rotating
    if picks & shown or rotating <= shown | picks:
        return picks
    return shown | picks


def rotate_library(client: PlexClient, sid: str, title: str, lib: LibrarySettings, settings: Settings,
                   rng: random.Random | None = None, today: date | None = None) -> LibraryResult:
    rng = rng or random.Random()
    today = today or date.today()
    dry = settings.dry_run
    res = LibraryResult(title=title)

    collections = client.collections(sid)
    automatic = {c.rating_key for c in collections if c.automatic}
    untouched = untouched_keys(collections, lib, today)
    pool, selection, placed = plan_selection(sid, collections, lib, settings, rng, today)
    res.pool, res.visible = len(pool), len(selection)

    hubs = client.hubs(sid)
    existing = {h.collection_key: h for h in hubs if h.collection_key}
    shown = [c for c in selection if placed[c.rating_key].visible]
    if not dry:
        state.remember_hubs(sid, [
            {"identifier": h.identifier, "recommended": h.recommended, "home": h.home, "shared": h.shared}
            for h in hubs
        ])
        state.add_recent(sid, [c.rating_key for c in selection])
        if settings.selection == "fair":
            state.set_round(sid, next_round(pool, selection, state.round_keys(sid), lib, today))
        state.count_shown(sid, [(c.rating_key, c.title) for c in shown])

    # 1) Visibility. Every collection row that is not selected gets hidden, except the ones left alone.
    for key, hub in existing.items():
        if key in untouched:
            continue
        want = placed.get(key, Placement(False, False, False))
        if (hub.recommended, hub.home, hub.shared) != (want.recommended, want.home, want.shared):
            res.changed += 1
            if not dry:
                client.set_visibility(sid, hub.identifier, want.recommended, want.home, want.shared)
    for key, want in placed.items():
        if key not in existing and want.visible:
            res.changed += 1
            if not dry:
                client.create_collection_hub(sid, key, want.recommended, want.home, want.shared)

    # Pinned built-in rows: Plex often shows them only in Recommended. Switch on the home screens
    # chosen in the settings; a switch that is off leaves Plex's setting alone.
    by_id = {h.identifier: h for h in hubs}
    for ident in pinned_hubs(hubs, settings.pinned_rows):
        h = by_id[ident]
        home, shared = h.home or settings.pinned_home, h.shared or settings.pinned_shared
        # A pinned row always belongs in Recommended; this also repairs a row Plex switched off there.
        if (h.recommended, h.home, h.shared) != (True, home, shared):
            res.changed += 1
            if not dry:
                client.set_visibility(sid, ident, True, home, shared)

    # 2) Labels on the collections that are shown now, for Kometa overlays or smart filters.
    try:
        res.labeled = update_labels(client, sid, collections, {c.rating_key for c in shown}, untouched,
                                    settings.visible_label, dry)
    except Exception as exc:  # labels are an extra; the rows matter more
        log.warning("%s: could not update the label: %s", title, exc)
        res.warn("label_failed", error=str(exc))

    # 3) Order. Pinned rows go on top even when the order is not shuffled.
    if not dry:
        if res.changed:
            # Plex may still be busy with the visibility changes and drop moves meanwhile.
            time.sleep(SETTLE_SECONDS)
        hubs = client.hubs(sid)
    keep = {h.identifier for h in hubs if h.collection_key in untouched}
    if lib.shuffle_order:
        if not dry:
            stuck = [h.title for h in hubs if h.collection_key and h.visible and h.collection_key not in untouched
                     and not (h.collection_key in placed and placed[h.collection_key].visible)]
            if stuck:
                log.warning("%s: %d rows are still visible although Rotatarr hid them, e.g. %s. "
                            "Does Kometa set visible_* for them?", title, len(stuck), ", ".join(stuck[:5]))
                res.warn("still_visible", count=len(stuck), rows=", ".join(stuck[:5]))
        # A dry run did not hide anything, so Plex's flags still show the old selection.
        target = order_hubs(hubs, placed, settings.pinned_rows, rng, automatic, trust_plex=not dry, keep=keep)
        if dry:
            # Newly created rows are not in `hubs` yet during a dry run.
            known = {h.identifier for h in hubs}
            target += [f"custom.collection.{sid}.{k}" for k, p in placed.items()
                       if p.visible and f"custom.collection.{sid}.{k}" not in known]
    else:
        target = pinned_hubs(hubs, settings.pinned_rows)
    if target and not dry:
        refused = apply_order(client, sid, target, keep)
        if refused is not None:
            titles = {h.identifier: h.title for h in hubs}
            rows = ", ".join(titles.get(i, i) for i in refused["rows"])
            if refused["ignored"]:
                res.warn("order_ignored", rows=rows)
            else:
                res.warn("order_partly", rows=rows, place=refused["place"],
                         expected=titles.get(refused["expected"], refused["expected"]),
                         found=titles.get(refused["found"], refused["found"]))
    res.moved = len(target)

    res.lines.append(f"{title}: {res.visible} of {res.pool} collections visible, "
                     f"{res.changed} rows changed, {res.moved} rows ordered")
    return res


def update_labels(client: PlexClient, sid: str, collections: list[Collection], shown: set[str],
                  untouched: set[str], label: str, dry: bool) -> int:
    """Put `label` on the shown collections and take it off the others. A label used before
    (the setting was changed or cleared) is taken off everywhere. Returns the number of changes."""
    changes = 0
    previous = state.label_name(sid)
    if previous and previous.lower() != label.lower():
        cleaned = []
        for c in collections:
            if c.has_label(previous) and c.rating_key not in untouched:
                changes += 1
                if not dry:
                    client.remove_label(sid, c, previous)
                # Adding a label sends the whole list, so the old one must not be in it any more.
                c = replace(c, labels=tuple(l for l in c.labels if l.lower() != previous.lower()))
            cleaned.append(c)
        collections = cleaned
    if label:
        for c in collections:
            if c.rating_key in untouched:
                continue
            if c.rating_key in shown and not c.has_label(label):
                changes += 1
                if not dry:
                    client.add_label(sid, c, label)
            elif c.rating_key not in shown and c.has_label(label):
                changes += 1
                if not dry:
                    client.remove_label(sid, c, label)
    if not dry:
        state.set_label_name(sid, label)
    return changes


def remove_label(client: PlexClient, sid: str) -> int:
    """Take Rotatarr's label off every collection of a library (used by "reset")."""
    label = state.label_name(sid)
    if not label:
        return 0
    removed = 0
    for c in client.collections(sid):
        if c.has_label(label):
            client.remove_label(sid, c, label)
            removed += 1
    state.set_label_name(sid, "")
    return removed


def restore_library(client: PlexClient, sid: str, snap: dict) -> int:
    """Put a library back the way it was before Rotatarr's first run. Returns changed rows."""
    original = {h["identifier"]: h for h in snap.get("hubs", [])}
    changed = 0
    for hub in client.hubs(sid):
        want = original.get(hub.identifier, {"recommended": False, "home": False, "shared": False})
        if (hub.recommended, hub.home, hub.shared) != (want["recommended"], want["home"], want["shared"]):
            client.set_visibility(sid, hub.identifier, want["recommended"], want["home"], want["shared"])
            changed += 1
    current = {h.identifier for h in client.hubs(sid)}
    prev = None
    for ident in original:
        if ident in current:
            client.move_hub(sid, ident, prev)
            prev = ident
    for rating_key, sort in snap.get("sorts", {}).items():
        try:
            client.set_sort(rating_key, sort)
        except Exception:  # the collection may have been deleted since
            pass
    return changed
