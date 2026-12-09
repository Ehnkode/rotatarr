import requests

from rotatarr import plex
from rotatarr.plex import PlexClient


class Response:
    def raise_for_status(self):
        pass

    def json(self):
        return {"MediaContainer": {"friendlyName": "Home"}}


def test_retries_after_timeout(monkeypatch):
    monkeypatch.setattr(plex.time, "sleep", lambda s: None)
    client = PlexClient("http://plex", "token", "id")
    calls = []

    def request(method, url, **kw):
        calls.append(method)
        if len(calls) < 3:
            raise requests.Timeout("slow")
        return Response()

    monkeypatch.setattr(client.session, "request", request)
    assert client.server_name() == "Home"
    assert len(calls) == 3


def test_post_is_not_retried(monkeypatch):
    monkeypatch.setattr(plex.time, "sleep", lambda s: None)
    client = PlexClient("http://plex", "token", "id")
    calls = []

    def request(method, url, **kw):
        calls.append(method)
        raise requests.Timeout("slow")

    monkeypatch.setattr(client.session, "request", request)
    try:
        client.create_collection_hub("1", "42", True, True, True)
    except requests.Timeout:
        pass
    assert calls == ["POST"]


def test_detects_automatic_collections(monkeypatch):
    client = PlexClient("http://plex", "token", "id")
    data = {"Metadata": [
        {"ratingKey": 1, "title": "Harry Potter Filmreihe", "guid": "plex://collection/5d9f", "childCount": 8},
        {"ratingKey": 2, "title": "IMDb Top 250", "guid": "collection://41a2", "childCount": 96},
    ]}
    monkeypatch.setattr(client, "_get", lambda path, **params: data)
    assert [c.automatic for c in client.collections("1")] == [True, False]


def test_reads_labels(monkeypatch):
    client = PlexClient("http://plex", "token", "id")
    seen = {}
    data = {"Metadata": [{"ratingKey": 1, "title": "A", "Label": [{"tag": "Kometa"}, {"tag": "Awards"}]},
                         {"ratingKey": 2, "title": "B"}]}
    monkeypatch.setattr(client, "_get", lambda path, **params: seen.update(params) or data)
    cols = client.collections("1")
    assert seen == {"includeLabels": 1}
    assert cols[0].labels == ("Kometa", "Awards") and cols[0].has_label("awards")
    assert cols[1].labels == () and not cols[1].has_label("")


def test_adding_a_label_keeps_the_others(monkeypatch):
    client = PlexClient("http://plex", "token", "id")
    sent = []
    monkeypatch.setattr(client, "_send", lambda method, path, **params: sent.append((method, path, params)))
    c = plex.Collection("42", "A", 5, False, labels=("Kometa",))
    client.add_label("3", c, "Rotatarr")
    client.remove_label("3", c, "On air")
    assert sent[0] == ("PUT", "/library/sections/3/all", {
        "type": 18, "id": "42", "label.locked": 1, "label[0].tag.tag": "Kometa", "label[1].tag.tag": "Rotatarr"})
    assert sent[1][2]["label[].tag.tag-"] == "On%20air"
