import random
from datetime import date

import pytest

from rotatarr import rotation, state
from rotatarr.config import LibrarySettings, Quota, Seasonal, Settings
from rotatarr.rotation import rotate_library
from tests.fakeplex import FakePlex, make_collections

FAIR = Settings(selection="fair", repeat_block_runs=0)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(rotation.time, "sleep", lambda s: None)


def shown_now(plex):
    return {h.collection_key for h in plex.hub_list if h.collection_key and h.visible}


def test_every_collection_comes_once_before_any_repeats():
    plex = FakePlex(make_collections(12))
    lib = LibrarySettings(enabled=True, recommended=4, home=2, shared=2)
    seen = []
    for run in range(3):
        rotate_library(plex, "1", "Movies", lib, FAIR, random.Random(run))
        seen += sorted(shown_now(plex))
    assert sorted(seen) == sorted(c.rating_key for c in plex.collections("1"))


def test_a_new_round_does_not_start_with_the_last_picks():
    plex = FakePlex(make_collections(10))
    lib = LibrarySettings(enabled=True, recommended=4, home=4, shared=4)
    rounds = []
    for run in range(8):
        rotate_library(plex, "1", "Movies", lib, FAIR, random.Random(run))
        rounds.append(shown_now(plex))
    for before, after in zip(rounds, rounds[1:]):
        # 10 collections, 4 places: a repeat only happens at the turn of a round, never of all 4
        assert len(before & after) < 4
    # over 5 runs (20 places) every collection was shown at least once
    assert set().union(*rounds[:5]) == {c.rating_key for c in plex.collections("1")}


def test_fair_round_keeps_limits_and_fixed_collections():
    cols = make_collections(6, "Horror") + make_collections(6, "Drama", start=200)
    plex = FakePlex(cols)
    lib = LibrarySettings(enabled=True, recommended=4, home=4, shared=4,
                          quotas=[Quota(match="Horror", max=1)], always_visible=["Drama 0"])
    titles = {c.rating_key: c.title for c in cols}
    for run in range(6):
        rotate_library(plex, "1", "Movies", lib, FAIR, random.Random(run))
        shown = [titles[k] for k in shown_now(plex)]
        assert "Drama 0" in shown
        assert sum(t.startswith("Horror") for t in shown) <= 1
    assert "200" not in state.round_keys("1")


def test_new_and_deleted_collections_in_a_running_round():
    cols = make_collections(8)
    plex = FakePlex(cols)
    lib = LibrarySettings(enabled=True, recommended=3, home=3, shared=3)
    rotate_library(plex, "1", "Movies", lib, FAIR, random.Random(0))
    first = shown_now(plex)
    gone = next(iter(first))
    plex._collections = [c for c in cols if c.rating_key != gone] + make_collections(1, "New", start=500)
    plex.items["500"] = ["500-0", "500-1", "500-2"]
    rotate_library(plex, "1", "Movies", lib, FAIR, random.Random(1))
    assert gone not in state.round_keys("1")
    assert not shown_now(plex) & (first - {gone})


def test_seasonal_collections_stay_fixed_in_fair_mode():
    cols = make_collections(6) + make_collections(1, "Halloween", start=300)
    plex = FakePlex(cols)
    lib = LibrarySettings(enabled=True, recommended=3, home=3, shared=3,
                          seasonal=[Seasonal(title="Halloween 0", start="10-01", end="10-31")])
    rotate_library(plex, "1", "Movies", lib, FAIR, random.Random(0), today=date(2027, 10, 31))
    assert "300" in shown_now(plex)
    rotate_library(plex, "1", "Movies", lib, FAIR, random.Random(0), today=date(2027, 11, 1))
    assert "300" not in shown_now(plex)
