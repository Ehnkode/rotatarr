<p align="center"><img src="rotatarr/static/icon.png" width="96" alt=""></p>

<h1 align="center">Rotatarr</h1>

<p align="center"><b>Keeps your home screen fresh, for Plex.</b></p>

Plex shows the same collection rows in the same order every day. Rotatarr turns your collections into a rotating program, a bit like a streaming service.

<p align="center"><img src="docs/screenshots/status.png" width="800" alt="Rotatarr status page"></p>

## What it does

- **Rotates rows:** shows a random selection of your collections in *Recommended*, on *your home screen* and on *your friends' home screens*, and hides the rest.
- **Shuffles:** the row order and the titles inside the rows. Built-in rows such as *Continue Watching* stay on top.
- **Follows your rules:** always, never, seasonal (e.g. *Halloween* only in October) or *leave alone* per collection, by title or by Plex label. Limits with a minimum and a maximum keep similar collections in check, and a minimum size keeps out tiny ones. Plex's automatic movie collections are recognised in any language, so you can limit them separately, also just for the home screens.
- **Fair if you like:** optionally every collection gets its turn once before any comes again, then a new round starts.
- **Runs when you want:** every few minutes, or at fixed times on chosen weekdays (e.g. Monday to Friday at 6:00, weekends at 9:00).
- **Shows any day in advance:** the preview shows what Plex would show on a date you pick, e.g. Halloween, with a year bar of your seasonal rules. It changes nothing in Plex.
- **Shows a collection on request:** *Show for…* puts a collection in every run for a few days, e.g. a new one.
- **Counts:** how often each collection was shown and which ones never came up.
- **Works with Kometa:** optionally puts a label of your choice on the collections that are shown right now, for an overlay or a smart filter.
- **Shows what's on air:** a countdown to the next rotation, the posters of the visible collections and a guide for each home screen.
- **Tells you when something goes wrong:** failed runs and warnings (e.g. Plex did not take the order, or Kometa keeps showing a row) appear in the log and, optionally, in Discord.
- **Works with any collections:** Kometa, Plex's automatic movie collections or your own.

Rotatarr only changes visibility and order. It never deletes or edits collections, and one button puts everything back.

| Collection rules | Settings |
|---|---|
| ![Collection rules](docs/screenshots/library.png) | ![Settings](docs/screenshots/settings.png) |

## Install

**Unraid:** search for *Rotatarr* in the *Apps* tab.

**Docker Compose:**

```yaml
services:
  rotatarr:
    image: ghcr.io/ehnkode/rotatarr:latest
    ports:
      - "7373:7373"
    volumes:
      - ./config:/config
    environment:
      - TZ=Europe/Berlin
    restart: unless-stopped
```

Then open `http://<server>:7373`, sign in with Plex and enable your libraries.

<details>
<summary>Environment variables</summary>

| Variable | Default | |
|---|---|---|
| `PORT` | `7373` | Port of the web UI |
| `TZ` | `Etc/UTC` | Time zone |
| `PUID` / `PGID` | `99` / `100` | User and group that own the files in `/config` |
| `ROTATARR_USERNAME` / `ROTATARR_PASSWORD` | empty | Protect the web UI with a login |
| `LOG_LEVEL` | `INFO` | |

</details>

## Good to know

- Visibility and order apply to all users of your server, Plex has no per-user setting for this.
- TV apps cache the home screen. Restart the app if the new order does not show yet.
- If Kometa sets `visible_home`, `visible_library` or `visible_shared`, it overwrites Rotatarr. Let Rotatarr handle visibility instead, or set those collections to *leave alone*.
- The timers carry on after a restart or an update. A rotation missed while Rotatarr was down follows a minute after the start.
- Smart collections cannot be sorted by hand. Set their sort to *random* in the smart filter instead.
- Anyone who can open the web UI can change what Plex shows. Set `ROTATARR_USERNAME` and `ROTATARR_PASSWORD` (the web UI warns while none is set). Without a password, a malicious website you visit could also reach Rotatarr through your browser (DNS rebinding). Do not expose Rotatarr to the internet without a reverse proxy with HTTPS.
- Scripts that call the API must send the header `X-Rotatarr: 1` with every change (POST/PUT); requests without it are refused as cross-site request forgery.

**Privacy:** Rotatarr runs entirely on your own server and only talks to your Plex server and plex.tv. No telemetry.

## Development

```bash
pip install -r requirements-dev.txt
pytest
ROTATARR_CONFIG_DIR=./config python -m rotatarr
```

The backend is Python (FastAPI), the web UI plain HTML and JavaScript without a build step. Texts for the UI live in `rotatarr/static/i18n.js`; translations are welcome.

## License

[MIT](LICENSE)

---

Rotatarr is a community project and is not affiliated with or endorsed by Plex Inc. "Plex" is a trademark of Plex, Inc.
