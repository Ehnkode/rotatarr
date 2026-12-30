"""HTTP API and static web UI."""

from __future__ import annotations

import base64
import os
import random
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path as PathParam, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from . import __version__, config, notify, plexauth, runner, state
from .config import Boost, LibrarySettings
from .plex import PlexClient
from .preview import preview_library
from .rotation import builtin_key

STATIC = Path(__file__).parent / "static"
SUPPORTED_TYPES = ("movie", "show")

scheduler = runner.Scheduler()
_running: set[str] = set()
_pins: dict[int, list[dict]] = {}  # pin id -> servers found for that sign-in


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if os.environ.get("ROTATARR_DISABLE_SCHEDULER") != "1":
        scheduler.start()
    yield
    scheduler.stop()


# No public API docs: they only help someone probing the instance.
app = FastAPI(title="Rotatarr", version=__version__, lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)

# Plex library keys are numbers; anything else never reaches a Plex URL.
Sid = Annotated[str, PathParam(pattern=r"^\d+$")]

# Sent by the web UI with every change. Other websites cannot add it without the browser
# asking Rotatarr first (CORS preflight), which Rotatarr never allows.
CSRF_HEADER = "x-rotatarr"

SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",  # no embedding in other pages (clickjacking)
    "Content-Security-Policy": "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


@app.exception_handler(OSError)
async def write_failed(_request: Request, exc: OSError):
    # Usually the config folder is full or read-only; say so instead of "Internal Server Error".
    return JSONResponse(status_code=507, content={"detail": f"write_failed: {exc}"})

USERNAME = os.environ.get("ROTATARR_USERNAME", "")
PASSWORD = os.environ.get("ROTATARR_PASSWORD", "")


@app.middleware("http")
async def same_origin_only(request: Request, call_next):
    """Refuse changes sent by other websites in the user's browser (cross-site request forgery)."""
    # Browsers mark such requests; checking the Origin against Host would break reverse proxies.
    changes = request.method not in ("GET", "HEAD", "OPTIONS")
    if changes and (request.headers.get("sec-fetch-site") == "cross-site" or request.headers.get(CSRF_HEADER) != "1"):
        return Response(status_code=403)
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    """Optional protection of the whole UI with HTTP basic auth."""
    if PASSWORD:
        ok = False
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            try:
                user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
                ok = secrets.compare_digest(user, USERNAME) and secrets.compare_digest(pw, PASSWORD)
            except ValueError:
                pass
        if not ok:
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Rotatarr"'})
    return await call_next(request)


def _client() -> PlexClient:
    settings = config.load()
    if not settings.connected:
        raise HTTPException(409, "not_connected")
    return runner.client_for(settings)


# --- settings ------------------------------------------------------------------

class SettingsIn(BaseModel):
    language: str | None = None
    rotation_interval_minutes: int | None = None
    shuffle_interval_minutes: int | None = None
    rotation_schedule: str | None = None
    shuffle_schedule: str | None = None
    rotation_times: list[dict] | None = None
    shuffle_times: list[dict] | None = None
    selection: str | None = None
    items_to_front: int | None = None
    pinned_rows: list[str] | None = None
    pinned_home: bool | None = None
    pinned_shared: bool | None = None
    dry_run: bool | None = None
    repeat_block_runs: int | None = None
    discord_webhook: str | None = None
    notify_success: bool | None = None
    visible_label: str | None = None


def _mask_webhook(url: str) -> str:
    """Show which webhook is set without its secret part (.../webhooks/<id>/<token>)."""
    if not url:
        return ""
    base, _, _secret = url.rstrip("/").rpartition("/")
    return f"{base}/••••••"


def _public_settings(s: config.Settings) -> dict:
    data = s.model_dump(exclude={"plex_token", "client_id", "libraries"})
    data["discord_webhook"] = _mask_webhook(s.discord_webhook)
    data["connected"] = s.connected
    return data


@app.get("/api/settings")
def get_settings():
    return _public_settings(config.load())


@app.put("/api/settings")
def put_settings(body: SettingsIn):
    s = config.load()
    changes = body.model_dump(exclude_none=True)
    if changes.get("discord_webhook") == _mask_webhook(s.discord_webhook):
        del changes["discord_webhook"]  # the UI sent back the masked value: keep the stored one
    try:
        s = config.Settings.model_validate(s.model_dump() | changes)
    except ValidationError as exc:
        raise HTTPException(400, "; ".join(e["msg"].removeprefix("Value error, ") for e in exc.errors())) from exc
    config.save(s)
    scheduler.reschedule()
    return _public_settings(s)


@app.post("/api/notify/test")
def notify_test():
    s = config.load()
    if not s.discord_webhook:
        raise HTTPException(400, "no_webhook")
    try:
        notify.test(s)
    except Exception as exc:
        raise HTTPException(400, f"notify_failed: {exc}") from exc
    return {"ok": True}


# --- Plex connection -------------------------------------------------------------

class ManualConnection(BaseModel):
    url: str
    token: str


class ServerChoice(BaseModel):
    pin_id: int
    server: int
    uri: str


def _connect(url: str, token: str) -> dict:
    s = config.load()
    try:
        name = PlexClient(url, token, s.client_id, timeout=10).server_name()
    except Exception as exc:
        raise HTTPException(400, f"connection_failed: {exc}") from exc
    s.plex_url, s.plex_token = url.rstrip("/"), token
    config.save(s)
    return {"server": name}


@app.post("/api/plex/manual")
def connect_manual(body: ManualConnection):
    return _connect(body.url, body.token)


@app.post("/api/plex/pin")
def start_pin():
    return plexauth.create_pin(config.load().client_id)


@app.get("/api/plex/pin/{pin_id}")
def poll_pin(pin_id: int):
    client_id = config.load().client_id
    token = plexauth.check_pin(client_id, pin_id)
    if not token:
        return {"done": False}
    servers = plexauth.servers(client_id, token)
    _pins[pin_id] = servers
    return {"done": True, "servers": [
        {"name": srv["name"], "connections": srv["connections"]} for srv in servers
    ]}


@app.post("/api/plex/server")
def choose_server(body: ServerChoice):
    servers = _pins.get(body.pin_id)
    if not servers or not 0 <= body.server < len(servers):
        raise HTTPException(404, "unknown_server")
    server = servers[body.server]
    # Only send the server's token to an address Plex listed for that server.
    if body.uri not in {c["uri"] for c in server["connections"]}:
        raise HTTPException(400, "unknown_address")
    result = _connect(body.uri, server["token"])
    _pins.pop(body.pin_id, None)
    return result


@app.post("/api/plex/disconnect")
def disconnect():
    s = config.load()
    s.plex_url = s.plex_token = ""
    config.save(s)
    return {"ok": True}


# --- libraries -------------------------------------------------------------------

@app.get("/api/libraries")
def libraries():
    s = config.load()
    client = _client()
    result = []
    for sec in client.sections():
        if sec["type"] not in SUPPORTED_TYPES:
            continue
        lib = s.libraries.get(sec["key"], LibrarySettings())
        result.append(sec | {"settings": lib.model_dump()})
    return result


@app.put("/api/libraries/{sid}")
def put_library(sid: Sid, body: LibrarySettings):
    s = config.load()
    # Collections shown by hand have their own endpoint; the form never changes them.
    body.boosts = s.libraries[sid].boosts if sid in s.libraries else []
    s.libraries[sid] = body
    config.save(s)
    return body


@app.get("/api/libraries/{sid}/collections")
def library_collections(sid: Sid):
    """All collections with their labels and how often Rotatarr has shown them."""
    shown, since = state.stats(sid)
    return {"since": since, "collections": [
        {"key": c.rating_key, "title": c.title, "items": c.child_count, "smart": c.smart,
         "automatic": c.automatic, "labels": list(c.labels),
         "shown": shown.get(c.rating_key, {}).get("shown", 0), "last": shown.get(c.rating_key, {}).get("last")}
        for c in sorted(_client().collections(sid), key=lambda c: c.title.lower())
    ]}


class BoostIn(BaseModel):
    title: str = Field(min_length=1)
    days: int = Field(ge=0, le=365)  # 0 = stop showing it by hand


@app.post("/api/libraries/{sid}/boost")
def boost(sid: Sid, body: BoostIn):
    """Show a collection in every run for the next days (today counts as the first day)."""
    s = config.load()
    lib = s.libraries.setdefault(sid, LibrarySettings())
    today = date.today()
    key = body.title.strip().lower()
    lib.boosts = [b for b in lib.boosts if b.until >= today and b.title.strip().lower() != key]
    if body.days:
        lib.boosts.append(Boost(title=body.title, until=today + timedelta(days=body.days - 1)))
    config.save(s)
    return [b.model_dump(mode="json") for b in lib.boosts]


@app.get("/api/libraries/{sid}/diagnostics")
def library_diagnostics(sid: Sid):
    """What Plex reports about the collections, without image paths. Helps with bug reports."""
    drop = {"thumb", "art", "composite", "key", "librarySectionKey", "Image"}
    return [{k: v for k, v in c.items() if k not in drop} for c in _client().raw_collections(sid)]


@app.get("/api/libraries/{sid}/rows")
def library_rows(sid: Sid):
    """Current row order and visibility as Plex reports it."""
    client = _client()
    thumbs = {c.rating_key: c.thumb for c in client.collections(sid)}
    return [
        {"title": h.title, "identifier": h.identifier, "collection": h.collection_key is not None,
         "thumb": thumbs.get(h.collection_key or "", ""),
         "recommended": h.recommended, "home": h.home, "shared": h.shared}
        for h in client.hubs(sid)
    ]


@app.get("/api/libraries/{sid}/preview")
def library_preview(sid: Sid, day: date | None = None, seed: int | None = None):
    """What a run on `day` would show, with a random draw from `seed`. Changes nothing."""
    s = config.load()
    lib = s.libraries.get(sid, LibrarySettings())
    return preview_library(_client(), sid, lib, s, day or date.today(), random.Random(seed))


@app.get("/api/thumb")
def thumb(path: str):
    """Small poster from Plex, so the browser never needs the Plex token."""
    if not path.startswith("/library/"):
        raise HTTPException(400)
    try:
        content, media_type = _client().image(path, 120, 180)
    except Exception as exc:
        raise HTTPException(404) from exc
    if not media_type.startswith("image/"):
        raise HTTPException(404)
    return Response(content, media_type=media_type,
                    headers={"Cache-Control": "max-age=86400", "X-Content-Type-Options": "nosniff"})


@app.get("/api/overview")
def overview():
    """Per library: is rotation on and how many collection rows are visible where."""
    s = config.load()
    client = _client()
    result = []
    for sec in client.sections():
        if sec["type"] not in SUPPORTED_TYPES:
            continue
        rows = [h for h in client.hubs(sec["key"]) if h.collection_key]
        lib = s.libraries.get(sec["key"], LibrarySettings())
        result.append({
            "key": sec["key"], "title": sec["title"], "enabled": lib.enabled,
            # What the settings ask for; the counts below are what Plex shows right now.
            "target": {"recommended": lib.recommended, "home": lib.home, "shared": lib.shared},
            "recommended": sum(h.recommended for h in rows),
            "home": sum(h.home for h in rows),
            "shared": sum(h.shared for h in rows),
        })
    return result


@app.get("/api/builtin-rows")
def builtin_rows():
    """Rows built into Plex (Continue Watching, Recently Added, ...), merged across libraries."""
    client = _client()
    rows: dict[str, str] = {}
    for sec in client.sections():
        if sec["type"] not in SUPPORTED_TYPES:
            continue
        for h in client.hubs(sec["key"]):
            if h.collection_key is not None:
                continue
            key = builtin_key(h.identifier)
            if key and not key.isdigit():
                rows.setdefault(key, h.title)
    return [{"key": k, "title": t} for k, t in rows.items()]


# --- jobs ------------------------------------------------------------------------

@app.post("/api/run/{kind}")
def run_now(kind: str):
    if kind not in (runner.ROTATE, runner.SHUFFLE):
        raise HTTPException(404)
    if kind in _running:
        return {"started": False}

    def work():
        _running.add(kind)
        try:
            runner.run_job(kind)
        finally:
            _running.discard(kind)

    threading.Thread(target=work, daemon=True).start()
    return {"started": True}


@app.post("/api/reset")
def reset():
    _client()
    if _running:
        raise HTTPException(409, "busy")
    _running.add(runner.RESET)
    try:
        return runner.reset()
    finally:
        _running.discard(runner.RESET)


@app.get("/api/state")
def app_state():
    return {"version": __version__, "running": sorted(_running), "next_run": scheduler.next_run,
            "can_reset": state.has_snapshot(), "login": bool(PASSWORD)}


@app.get("/api/history")
def history():
    return runner.load_history()


# --- UI --------------------------------------------------------------------------

app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")
