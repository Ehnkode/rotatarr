import importlib

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ROTATARR_DISABLE_SCHEDULER", "1")
    from rotatarr import config, runner, web
    importlib.reload(config)
    importlib.reload(runner)
    importlib.reload(web)
    with TestClient(web.app) as c:
        yield c, config


def test_settings_roundtrip_hides_token(client):
    c, config = client
    s = config.load()
    s.plex_url, s.plex_token = "http://plex:32400", "secret"
    config.save(s)

    data = c.get("/api/settings").json()
    assert data["connected"] is True
    assert "plex_token" not in data

    data = c.put("/api/settings", json={"rotation_interval_minutes": 5, "language": "de"}).json()
    assert data["rotation_interval_minutes"] == 5
    assert config.load().plex_token == "secret"


def test_libraries_need_connection(client):
    c, _ = client
    assert c.get("/api/libraries").status_code == 409


def test_index_served(client):
    c, _ = client
    assert "Rotatarr" in c.get("/").text


def test_other_websites_cannot_change_anything(client):
    c, _ = client
    assert c.post("/api/reset", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.put("/api/settings", json={"dry_run": True}, headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200


def test_server_token_only_goes_to_listed_addresses(client):
    c, _ = client
    from rotatarr import web
    web._pins[7] = [{"name": "Home", "token": "t", "connections": [{"uri": "http://192.168.1.2:32400", "local": True}]}]
    r = c.post("/api/plex/server", json={"pin_id": 7, "server": 0, "uri": "http://evil.example"})
    assert r.status_code == 400


def test_settings_file_is_private(client):
    _, config = client
    config.save(config.load())
    assert config.SETTINGS_FILE.stat().st_mode & 0o077 == 0


def test_login_protects_ui_and_health_check_passes(monkeypatch, client):
    monkeypatch.setenv("ROTATARR_USERNAME", "admin")
    monkeypatch.setenv("ROTATARR_PASSWORD", "geheim")
    from rotatarr import healthcheck, web
    importlib.reload(web)
    with TestClient(web.app) as c:
        assert c.get("/api/state").status_code == 401
        assert c.get("/api/state", auth=("admin", "falsch")).status_code == 401
        req = healthcheck.request()
        assert c.get("/api/state", headers=dict(req.header_items())).status_code == 200


def test_boost_is_saved_and_survives_the_library_form(client):
    c, config = client
    from datetime import date, timedelta
    s = config.load()
    s.plex_url, s.plex_token = "http://plex:32400", "secret"
    s.libraries["1"] = config.LibrarySettings(boosts=[config.Boost(title="Old", until=date.today() - timedelta(days=1))])
    config.save(s)
    boosts = c.post("/api/libraries/1/boost", json={"title": "New", "days": 7}).json()
    assert boosts == [{"title": "New", "until": (date.today() + timedelta(days=6)).isoformat()}]
    # saving the form does not drop it
    assert c.put("/api/libraries/1", json={"enabled": True}).status_code == 200
    assert [b.title for b in config.load().libraries["1"].boosts] == ["New"]
    assert c.post("/api/libraries/1/boost", json={"title": "new", "days": 0}).json() == []


def test_label_setting_is_checked(client):
    c, _ = client
    assert c.put("/api/settings", json={"visible_label": "  On air "}).json()["visible_label"] == "On air"
    assert c.put("/api/settings", json={"visible_label": "a,b"}).status_code == 400


def test_timers_carry_on_after_a_restart(client, monkeypatch):
    _, config = client
    import time
    from rotatarr import runner, state
    s = config.load()
    s.rotation_interval_minutes, s.shuffle_interval_minutes = 60, 0
    config.save(s)
    later = time.time() + 1234
    state.save_schedule({"rotate": {"at": later, "minutes": 60}, "shuffle": {"at": 0, "minutes": 0}})
    sched = runner.Scheduler()
    sched.reschedule(starting=True)
    assert sched.next_run == {"rotate": later, "shuffle": 0}
    # a run missed while Rotatarr was down follows shortly after the start
    state.save_schedule({"rotate": {"at": time.time() - 999, "minutes": 60}})
    sched = runner.Scheduler()
    sched.reschedule(starting=True)
    assert 0 < sched.next_run["rotate"] - time.time() <= runner.Scheduler.STARTUP_DELAY + 1
    # saving other settings keeps the timer, a new interval starts it over
    due = sched.next_run["rotate"]
    sched.reschedule()
    assert sched.next_run["rotate"] == due
    s.rotation_interval_minutes = 30
    config.save(s)
    sched.reschedule()
    assert abs(sched.next_run["rotate"] - (time.time() + 1800)) < 5


def test_settings_are_saved_where_new_files_are_refused(client, monkeypatch):
    """Like an Unraid share whose minimum free space is reached: existing files can still be changed."""
    c, config = client
    from pathlib import Path
    config.save(config.load())
    real = Path.write_text

    def refuse_tmp(self, *args, **kwargs):
        if self.suffix == ".tmp":
            raise OSError(28, "No space left on device")
        return real(self, *args, **kwargs)
    monkeypatch.setattr(Path, "write_text", refuse_tmp)
    assert c.put("/api/settings", json={"dry_run": True}).status_code == 200
    assert config.load().dry_run is True
    assert not (config.CONFIG_DIR / "settings.tmp").exists()


def test_write_errors_get_a_clear_answer(client, monkeypatch):
    c, config = client

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(config, "write_file", full)
    r = c.put("/api/settings", json={"dry_run": True})
    assert r.status_code == 507
    assert r.json()["detail"].startswith("write_failed:")
