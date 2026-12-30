import json
import random
from datetime import date

from rotatarr import config, state
from rotatarr.config import Boost, LabelRule, LibrarySettings, Seasonal, Settings
from rotatarr.plex import Collection
from rotatarr.preview import preview_library
from tests.fakeplex import FakePlex, make_collections

TODAY = date(2026, 12, 30)


def library():
    cols = make_collections(10) + [Collection("300", "Halloween", 10, False), Collection("301", "Christmas", 10, False),
                                   Collection("302", "Slasher", 10, False, labels=("spooky",))]
    lib = LibrarySettings(enabled=True, recommended=6, home=4, shared=3, always_visible=["Collection 0"],
                          seasonal=[Seasonal(title="Halloween", start="10-01", end="10-31"),
                                    Seasonal(title="Christmas", start="12-01", end="01-06")],
                          label_rules=[LabelRule(label="spooky", mode="seasonal", start="10-15", end="10-31")])
    return FakePlex(cols), lib


def test_preview_shows_the_season_of_that_day_and_changes_nothing(config_dir):
    plex, lib = library()
    settings = Settings(pinned_rows=["recentlyadded"])
    before = [(h.identifier, h.visible) for h in plex.hub_list]
    p = preview_library(plex, "1", lib, settings, date(2027, 10, 31), random.Random(1), today=TODAY)
    assert plex.calls == [] and [(h.identifier, h.visible) for h in plex.hub_list] == before
    assert not (config_dir / "state.json").exists()

    rows = p["rows"]
    assert rows[0]["title"] == "hub.movie.recentlyadded" and rows[0]["kind"] == "builtin"
    kinds = {r["title"]: r["kind"] for r in rows}
    assert kinds["Halloween"] == kinds["Slasher"] == "seasonal"
    assert kinds["Collection 0"] == "always"
    assert "Christmas" not in kinds
    collections = [r for r in rows if r["collection"]]
    assert sum(r["recommended"] for r in collections) == 6
    assert sum(r["home"] for r in collections) == 4
    assert p["random"] == {"picked": 3, "pool": 9}

    assert {a["title"] for a in p["added"]} == {"Halloween", "Slasher"}
    assert p["removed"] == [{"title": "Christmas", "mode": "seasonal", "start": "12-01", "end": "01-06"}]
    assert {s["title"] for s in p["seasons"]} == {"Halloween", "Christmas", "spooky"}
    json.dumps(p)


def test_same_seed_same_draw_other_seed_other_draw():
    plex, lib = library()
    draw = lambda seed: [r["title"] for r in preview_library(plex, "1", lib, Settings(), date(2027, 3, 1),
                                                             random.Random(seed), today=TODAY)["rows"]]
    assert draw(5) == draw(5)
    assert any(draw(5) != draw(s) for s in range(6, 12))


def test_shown_by_hand_only_while_it_lasts():
    plex, lib = library()
    lib.boosts = [Boost(title="Collection 5", until=date(2027, 1, 3))]
    kinds = lambda day: {r["title"]: r["kind"] for r in preview_library(plex, "1", lib, Settings(), day,
                                                                        random.Random(0), today=TODAY)["rows"]}
    assert kinds(date(2027, 1, 3))["Collection 5"] == "boost"
    assert kinds(date(2027, 1, 4)).get("Collection 5", "random") == "random"
