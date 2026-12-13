"""Run reports to a Discord webhook."""

from __future__ import annotations

import logging

import requests

from . import config

log = logging.getLogger(__name__)

TITLES = {
    "en": {"rotate": "Row rotation", "shuffle": "Title shuffle", "reset": "Reset", "test": "Test message",
           "failed": "failed", "dry": "test mode", "warnings": "with warnings"},
    "de": {"rotate": "Reihenwechsel", "shuffle": "Titel mischen", "reset": "Zurücksetzen", "test": "Testnachricht",
           "failed": "fehlgeschlagen", "dry": "Testmodus", "warnings": "mit Hinweisen"},
}

# Same texts as in the web UI (i18n.js, keys warn_*).
WARNINGS = {
    "en": {
        "order_ignored": '{library}: Plex did not move a single row, although it answered every move with OK, and adding the rows again did not help either. The order is unchanged; the first rows are still: {rows}. Plex does this while Kometa or another tool changes the rows. If it happens every time, try dragging a row in Plex Web: does it spring back?',
        "order_partly": '{library}: Plex took the row order only partly. At place {place} it shows "{found}" instead of "{expected}". The first rows are now: {rows}.',
        "order_not_taken": "{library}: Plex did not take the row order. The first rows are now: {rows}. "
                           "Was Kometa running at the same time?",
        "still_visible": "{library}: {count} rows are still visible although Rotatarr hid them, e.g. {rows}. "
                         "Does Kometa set visible_home, visible_library or visible_shared for them?",
        "label_failed": "{library}: the label could not be updated ({error}).",
    },
    "de": {
        "order_ignored": '{library}: Plex hat keine einzige Reihe verschoben, obwohl es jede Verschiebung mit OK beantwortet hat, und auch das Neuanlegen der Reihen half nicht. Die Reihenfolge ist unverändert, oben stehen weiter: {rows}. Das macht Plex, während Kometa oder ein anderes Tool die Reihen ändert. Passiert es jedes Mal, zieh in Plex Web eine Reihe an eine andere Stelle: Springt sie zurück?',
        "order_partly": '{library}: Plex hat die Reihenfolge nur teilweise übernommen. An Platz {place} steht „{found}“ statt „{expected}“. Oben stehen jetzt: {rows}.',
        "order_not_taken": "{library}: Plex hat die Reihenfolge nicht übernommen. Oben stehen jetzt: {rows}. "
                           "Lief Kometa gerade?",
        "still_visible": "{library}: {count} Reihen sind noch sichtbar, obwohl Rotatarr sie ausgeblendet hat, "
                         "z. B. {rows}. Setzt Kometa für sie visible_home, visible_library oder visible_shared?",
        "label_failed": "{library}: Das Label ließ sich nicht aktualisieren ({error}).",
    },
}


def warning_text(warning: dict, language: str) -> str:
    texts = WARNINGS.get(language, WARNINGS["en"])
    template = texts.get(warning.get("code", ""), "{library}: {code}")
    return template.format_map({k: str(v) for k, v in warning.items()} | {"code": warning.get("code", "")})


def send(url: str, text: str) -> None:
    r = requests.post(url, json={"username": "Rotatarr", "content": text[:1900]}, timeout=10)
    r.raise_for_status()


def report(settings: config.Settings, entry: dict) -> None:
    """Send a finished job to Discord: always on failure or warnings, on success only if wanted."""
    warnings = entry.get("warnings") or []
    if not settings.discord_webhook or (entry.get("ok") and not warnings and not settings.notify_success):
        return
    words = TITLES.get(settings.language, TITLES["en"])
    clean = entry.get("ok") and not warnings
    head = ("✅ " if clean else "⚠️ ") + "Rotatarr · " + words.get(entry.get("kind"), entry.get("kind", ""))
    if not entry.get("ok"):
        head += f" {words['failed']}"
    elif warnings:
        head += f" {words['warnings']}"
    if entry.get("dry_run"):
        head += f" ({words['dry']})"
    notes = [f"⚠️ {warning_text(w, settings.language)}" for w in warnings]
    try:
        send(settings.discord_webhook, "\n".join([f"**{head}**", *entry.get("lines", []), *notes]))
    except Exception as exc:  # a broken webhook must never break a run
        log.warning("Discord notification failed: %s", exc)


def test(settings: config.Settings) -> None:
    words = TITLES.get(settings.language, TITLES["en"])
    send(settings.discord_webhook, f"**🔔 Rotatarr · {words['test']}**")
