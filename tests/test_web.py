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
    with TestClient(web.app, headers={"X-Rotatarr": "1"}) as c:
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


def test_changes_need_the_ui_header(client):
    c, _ = client
    # A plain form post from another app on the same server (same-site) carries no X-Rotatarr header.
    del c.headers["X-Rotatarr"]
    assert c.post("/api/plex/disconnect", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert c.post("/api/run/rotate").status_code == 403
    assert c.get("/api/state").status_code == 200


def test_security_headers_and_no_api_docs(client):
    c, _ = client
    r = c.get("/")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert c.get(path).status_code == 404


def test_webhook_is_masked_and_kept(client):
    c, config = client
    hook = "https://discord.com/api/webhooks/123/very-secret"
    c.put("/api/settings", json={"discord_webhook": hook})
    shown = c.get("/api/settings").json()["discord_webhook"]
    assert "very-secret" not in shown and "123" in shown
    # Saving the form again sends the masked value back: the real webhook must stay.
    c.put("/api/settings", json={"discord_webhook": shown, "dry_run": True})
    assert config.load().discord_webhook == hook
    c.put("/api/settings", json={"discord_webhook": ""})
    assert config.load().discord_webhook == ""


def test_library_ids_must_be_numbers(client):
    c, _ = client
    assert c.get("/api/libraries/1%3Fx/collections").status_code == 422
    assert c.put("/api/libraries/abc", json={}).status_code == 422


def test_state_says_whether_login_is_on(client):
    c, _ = client
    assert c.get("/api/state").json()["login"] is False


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
