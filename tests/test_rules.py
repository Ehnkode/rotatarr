"""Label rules, "leave alone", minimum per limit, shown by hand, the visible label and the statistics."""

import random
from datetime import date, timedelta

import pytest

from rotatarr import rotation, state
from rotatarr.config import Boost, LabelRule, LibrarySettings, Quota, Settings
from rotatarr.plex import Collection, Hub
from rotatarr.rotation import build_pool, mode_of, order_hubs, rotate_library, select
from rotatarr.shuffle import shuffle_library

from .fakeplex import FakePlex, make_collections

TODAY = date(2026, 12, 9)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(rotation.time, "sleep", lambda s: None)


def labeled(key, title, *labels, items=10):
    return Collection(key, title, items, False, labels=labels)


# --- rules by label ------------------------------------------------------------

def test_label_rules_decide_like_title_modes():
    cols = [labeled("1", "Scream", "Halloween"), labeled("2", "Bad", "Trash"), labeled("3", "Plain"),
            labeled("4", "Award winners", "awards")]
    lib = LibrarySettings(recommended=2, label_rules=[
        LabelRule(label="halloween", mode="seasonal", start="10-01", end="10-31"),
        LabelRule(label="Trash", mode="never"),
        LabelRule(label="Awards", mode="always"),
    ])
    assert mode_of(cols[0], lib, TODAY) == "seasonal"
    assert [c.title for c in build_pool(cols, lib, TODAY)] == ["Plain", "Award winners"]
    assert [c.title for c in build_pool(cols, lib, date(2026, 10, 15))] == ["Scream", "Plain", "Award winners"]
    assert select(build_pool(cols, lib, TODAY), lib, random.Random(0), today=TODAY)[0].title == "Award winners"


def test_a_mode_for_the_title_wins_over_a_label_rule():
    c = labeled("1", "Scream", "Kometa")
    lib = LibrarySettings(never=["Scream"], label_rules=[LabelRule(label="Kometa", mode="always")])
    assert mode_of(c, lib, TODAY) == "never"


def test_without_label_rules_labels_change_nothing():
    cols = [labeled(str(i), f"C {i}", "Kometa") for i in range(5)]
    assert len(build_pool(cols, LibrarySettings(), TODAY)) == 5


# --- leave alone ---------------------------------------------------------------

def untouched_plex():
    plex = FakePlex(make_collections(10))
    # A row the user pinned by hand, visible on the home screen, and one hidden by hand.
    plex.hub_list.append(Hub("custom.collection.1.100", "Collection 0", True, True, False))
    plex.hub_list.append(Hub("custom.collection.1.101", "Collection 1", False, False, False))
    return plex


def test_untouched_collections_keep_their_visibility():
    plex = untouched_plex()
    lib = LibrarySettings(enabled=True, recommended=10, home=10, shared=10,
                          untouched=["Collection 0", "Collection 1"])
    for seed in range(3):
        res = rotate_library(plex, "1", "Movies", lib, Settings(), random.Random(seed))
        hubs = {h.identifier: h for h in plex.hub_list}
        assert (hubs["custom.collection.1.100"].recommended, hubs["custom.collection.1.100"].home,
                hubs["custom.collection.1.100"].shared) == (True, True, False)
        assert not hubs["custom.collection.1.101"].visible
        assert not res.warnings
    assert not [c for c in plex.calls if c[0] == "visibility" and c[1].endswith((".100", ".101"))]


def test_untouched_rows_keep_their_place_below_the_pinned_rows():
    hubs = [Hub("hub.movie.recentlyadded", "Recently added", True, True, True),
            Hub("custom.collection.1.1", "A", True, False, False),
            Hub("custom.collection.1.2", "Mine", True, True, True),
            Hub("custom.collection.1.3", "B", True, False, False),
            Hub("custom.collection.1.4", "C", True, False, False)]
    placed = {k: rotation.Placement(True, False, False) for k in ("1", "3", "4")}
    for seed in range(10):
        order = order_hubs(hubs, placed, ["recentlyadded"], random.Random(seed), keep={"custom.collection.1.2"})
        assert order[0] == "hub.movie.recentlyadded"
        assert order[2] == "custom.collection.1.2"
        assert len(order) == 5


def test_untouched_rows_are_not_shuffled_inside():
    plex = FakePlex(make_collections(3))
    for c in plex._collections:
        plex.hub_list.append(Hub(f"custom.collection.1.{c.rating_key}", c.title, True, True, True))
    settings = Settings(libraries={"1": LibrarySettings(untouched=["Collection 1"])})
    shuffle_library(plex, "1", "Movies", settings, random.Random(0))
    shuffled = {c[1] for c in plex.calls if c[0] == "move_item"}
    assert shuffled == {"100", "102"}


def test_untouched_by_label():
    c = labeled("1", "Trending", "Pinned")
    lib = LibrarySettings(label_rules=[LabelRule(label="pinned", mode="untouched")])
    assert mode_of(c, lib, TODAY) == "untouched"
    assert build_pool([c], lib, TODAY) == []


# --- minimum per limit ----------------------------------------------------------

def test_minimum_per_limit_is_always_reached():
    cols = make_collections(40, "Genre") + make_collections(3, "Award", start=300)
    lib = LibrarySettings(recommended=6, home=0, shared=0, quotas=[Quota(match="award", min=2, max=3)])
    for seed in range(20):
        chosen = select(cols, lib, random.Random(seed), today=TODAY)
        awards = sum("Award" in c.title for c in chosen)
        assert 2 <= awards <= 3
        assert len(chosen) == 6


def test_minimum_by_label_and_fixed_rows_count_towards_it():
    cols = [labeled(str(i), f"Genre {i}") for i in range(30)]
    cols += [labeled(str(100 + i), f"Oscar {i}", "Awards") for i in range(5)]
    lib = LibrarySettings(recommended=5, always_visible=["Oscar 0"],
                          quotas=[Quota(match="Awards", by="label", min=2, max=1)])
    # min is capped at max
    assert lib.quotas[0].min == 1
    lib.quotas[0].max, lib.quotas[0].min = 3, 2
    for seed in range(20):
        chosen = select(cols, lib, random.Random(seed), today=TODAY)
        awards = [c for c in chosen if c.has_label("awards")]
        assert chosen[0].title == "Oscar 0"
        assert len(awards) >= 2


def test_minimum_picks_keep_a_random_place():
    cols = make_collections(40, "Genre") + make_collections(5, "Award", start=300)
    lib = LibrarySettings(recommended=10, quotas=[Quota(match="award", min=1, max=5)])
    places = {next(i for i, c in enumerate(select(cols, lib, random.Random(s), today=TODAY)) if "Award" in c.title)
              for s in range(30)}
    assert len(places) > 3


# --- shown by hand for a few days --------------------------------------------------

def test_boosted_collection_comes_first_even_when_excluded():
    cols = make_collections(20) + [Collection("900", "New thing", 1, False)]
    lib = LibrarySettings(recommended=5, home=2, min_items=3, never=["New thing"],
                          boosts=[Boost(title="new thing", until=TODAY)])
    chosen = select(build_pool(cols, lib, TODAY), lib, random.Random(0), today=TODAY)
    assert chosen[0].title == "New thing"
    # the day after it is over, the normal rules apply again
    tomorrow = TODAY + timedelta(days=1)
    assert "New thing" not in [c.title for c in build_pool(cols, lib, tomorrow)]


# --- label on the shown collections --------------------------------------------------

def test_visible_label_follows_the_shown_collections():
    plex = FakePlex([labeled(str(100 + i), f"C {i}", "Kometa") for i in range(12)])
    lib = LibrarySettings(enabled=True, recommended=4, home=2, shared=2)
    settings = Settings(visible_label="Rotatarr")
    for seed in range(3):
        rotate_library(plex, "1", "Movies", lib, settings, random.Random(seed))
        shown = {h.collection_key for h in plex.hub_list if h.collection_key and h.visible}
        tagged = {c.rating_key for c in plex._collections if c.has_label("rotatarr")}
        assert tagged == shown
        # other labels stay
        assert all(c.has_label("Kometa") for c in plex._collections)


def test_changed_or_cleared_label_is_taken_off():
    plex = FakePlex(make_collections(8))
    lib = LibrarySettings(enabled=True, recommended=3, home=3, shared=3)
    rotate_library(plex, "1", "Movies", lib, Settings(visible_label="Rotatarr"), random.Random(0))
    rotate_library(plex, "1", "Movies", lib, Settings(visible_label="On air"), random.Random(1))
    assert not any(c.has_label("Rotatarr") for c in plex._collections)
    assert sum(c.has_label("On air") for c in plex._collections) == 3
    rotate_library(plex, "1", "Movies", lib, Settings(), random.Random(2))
    assert not any(c.labels for c in plex._collections)


def test_reset_takes_the_label_off():
    plex = FakePlex(make_collections(8))
    lib = LibrarySettings(enabled=True, recommended=3, home=3, shared=3)
    rotate_library(plex, "1", "Movies", lib, Settings(visible_label="Rotatarr"), random.Random(0))
    assert rotation.remove_label(plex, "1") == 3
    assert not any(c.labels for c in plex._collections)


def test_dry_run_does_not_label():
    plex = FakePlex(make_collections(8))
    lib = LibrarySettings(enabled=True, recommended=3, home=3, shared=3)
    res = rotate_library(plex, "1", "Movies", lib, Settings(visible_label="Rotatarr", dry_run=True), random.Random(0))
    assert res.labeled == 3
    assert not any(c.labels for c in plex._collections)


def test_label_errors_become_a_warning():
    plex = FakePlex(make_collections(8))

    def boom(*args):
        raise OSError("Plex said no")
    plex.add_label = boom
    lib = LibrarySettings(enabled=True, recommended=3, home=3, shared=3)
    res = rotate_library(plex, "1", "Movies", lib, Settings(visible_label="Rotatarr"), random.Random(0))
    assert [w["code"] for w in res.warnings] == ["label_failed"]
    assert len([h for h in plex.hub_list if h.collection_key and h.visible]) == 3


# --- warnings ------------------------------------------------------------------

class MovesIgnored(FakePlex):
    def move_hub(self, sid, ident, after):
        self.calls.append(("move", ident))


class KometaPlex(FakePlex):
    """Shows one row again right after Rotatarr hid it, as Kometa does with visible_home."""

    def set_visibility(self, sid, ident, rec, home, shared):
        super().set_visibility(sid, ident, rec, home, shared)
        if ident == "custom.collection.1.100":
            self._hub(ident).home = True


class NothingTaken(MovesIgnored):
    """Ignores moves and puts re-added rows back where they were."""

    def remove_hub(self, sid, ident):
        self.calls.append(("remove", ident))

    def create_collection_hub(self, sid, key, rec, home, shared):
        if any(h.collection_key == key for h in self.hub_list):
            self.calls.append(("create", key))
        else:
            super().create_collection_hub(sid, key, rec, home, shared)


def test_rows_are_added_again_in_order_when_plex_refuses_every_move():
    plex = MovesIgnored(make_collections(10))
    res = rotate_library(plex, "1", "Movies", LibrarySettings(enabled=True, recommended=5, home=5, shared=5),
                         Settings(pinned_rows=["recentlyadded"]), random.Random(0))
    assert res.warnings == []
    assert any(c[0] == "remove" for c in plex.calls)
    shown = [h for h in plex.hub_list if h.collection_key and h.visible]
    assert len(shown) == 5 and all(h.recommended and h.home and h.shared for h in shown)
    assert plex.hub_list[-5:] == shown  # the re-added rows are the last ones


def test_order_refused_by_plex_is_a_warning():
    res = rotate_library(NothingTaken(make_collections(10)), "1", "Movies",
                         LibrarySettings(enabled=True, recommended=5, home=5, shared=5),
                         Settings(pinned_rows=["recentlyadded"]), random.Random(0))
    assert [w["code"] for w in res.warnings] == ["order_ignored"]
    assert res.warnings[0]["library"] == "Movies"


class EveryOtherMoveLost(NothingTaken):
    """Loses every other move; adding rows again does not help either."""
    def __init__(self, collections):
        super().__init__(collections)
        self.moves = 0

    def move_hub(self, sid, ident, after):
        self.moves += 1
        if self.moves % 2:
            FakePlex.move_hub(self, sid, ident, after)


def test_order_taken_only_partly_names_the_first_wrong_place():
    res = rotate_library(EveryOtherMoveLost(make_collections(10)), "1", "Movies",
                         LibrarySettings(enabled=True, recommended=10, home=10, shared=10),
                         Settings(pinned_rows=["recentlyadded"]), random.Random(0))
    assert [w["code"] for w in res.warnings] == ["order_partly"]
    w = res.warnings[0]
    assert w["place"] >= 1 and w["expected"] != w["found"]


class BuiltInRowsListedFirst(FakePlex):
    """Lists the built-in rows first in their default order, wherever they really are."""

    def hubs(self, sid):
        rows = super().hubs(sid)
        builtin = sorted((h for h in rows if h.collection_key is None), key=lambda h: h.identifier)
        return builtin + [h for h in rows if h.collection_key is not None]


def test_place_of_built_in_rows_is_not_checked():
    res = rotate_library(BuiltInRowsListedFirst(make_collections(10)), "1", "Movies",
                         LibrarySettings(enabled=True, recommended=10, home=10, shared=10),
                         Settings(pinned_rows=["recentlyadded"]), random.Random(0))
    assert res.warnings == []


# --- statistics ------------------------------------------------------------------

def test_shown_collections_are_counted():
    plex = FakePlex(make_collections(6))
    lib = LibrarySettings(enabled=True, recommended=3, home=3, shared=3)
    for seed in range(4):
        rotate_library(plex, "1", "Movies", lib, Settings(), random.Random(seed))
    rotate_library(plex, "1", "Movies", lib, Settings(dry_run=True), random.Random(9))
    counts, since = state.stats("1")
    assert since
    assert sum(e["shown"] for e in counts.values()) == 12
    assert all(e["title"].startswith("Collection") and e["last"] for e in counts.values())
