import json
import re
from pathlib import Path

import pytest
import requests

import main


class FakeZotero:
    """Just enough of pyzotero for add_to_zotero_fn, with no network."""
    created = []

    def __init__(self, *args):
        pass

    def item_template(self, item_type):
        return {"itemType": item_type, "title": "", "creators": [],
                "proceedingsTitle": "", "publisher": "", "date": "",
                "pages": "", "series": "", "volume": "", "DOI": "",
                "ISBN": "", "citationKey": "", "url": "", "extra": ""}

    def create_items(self, items):
        FakeZotero.created.extend(items)
        return {"success": {"0": "ABCD1234"}, "unchanged": {}, "failed": {}}


@pytest.fixture
def offline(monkeypatch):
    """Make any DBLP network access fail the test."""
    def boom(*args, **kwargs):
        raise AssertionError("unexpected DBLP network access")
    monkeypatch.setattr(main, "fetch", boom)
    monkeypatch.setattr(main, "query_dblp", boom)
    monkeypatch.setattr(main, "_debounce", lambda q: True)


@pytest.fixture
def online(monkeypatch):
    """Record DBLP API queries and answer them with one canned hit."""
    queries = []

    def query_dblp(q):
        queries.append(q)
        hit = {"key": "journals/new/Paper26", "title": "A Paper Newer Than The Dump.",
               "year": "2026", "venue": "J. New",
               "authors": {"author": {"text": "Nora Newcomer"}}}
        return [hit], 1, 1, 1
    monkeypatch.setattr(main, "query_dblp", query_dblp)
    monkeypatch.setattr(main, "_debounce", lambda q: True)
    return queries


def response(status, body=b"", headers=None):
    r = requests.Response()
    r.status_code = status
    r._content = body
    r.headers.update(headers or {})
    r.url = "https://api.dblp.org/v1/test"
    return r


@pytest.fixture
def http(monkeypatch):
    """Stand in for the HTTP session: record each request and answer it
    with the next queued response."""
    calls, answers = [], []

    def get(url, params=None, timeout=None):
        calls.append({"url": url, "params": params, "timeout": timeout})
        return answers.pop(0)
    monkeypatch.setattr(main._session, "get", get)
    return calls, answers


def lookup(capsys, q):
    main.alfred_lookup.callback(q)
    return json.loads(capsys.readouterr().out)["items"]


def test_local_hit_never_touches_the_network(mini_db, offline, capsys):
    items = lookup(capsys, "Checking That Finite State Concurrent")
    assert items[0]["arg"] == "conf/popl/LichtensteinP85"
    assert items[0]["subtitle"] == "Orna Lichtenstein, Amir Pnueli (POPL, 1985)"
    assert items[-1]["autocomplete"] == "Checking That Finite State Concurrent!"
    assert items[-1]["valid"] is False
    assert "2000-01-01" in items[-1]["subtitle"]


def test_zero_local_hits_fall_back_to_dblp(mini_db, online, capsys):
    items = lookup(capsys, "newer than the dump")
    assert online == ["newer than the dump"]
    assert [i["arg"] for i in items] == ["journals/new/Paper26"]


def test_trailing_bang_forces_dblp(mini_db, online, capsys):
    items = lookup(capsys, "Checking That Finite State!")
    assert online == ["Checking That Finite State"]
    assert items[0]["arg"] == "journals/new/Paper26"


def test_missing_db_falls_back_to_dblp(no_db, online, capsys):
    lookup(capsys, "Checking That Finite State")
    assert online == ["Checking That Finite State"]


def test_broken_local_search_falls_back_to_dblp(mini_db, online, capsys, monkeypatch):
    def broken(q):
        raise RuntimeError("corrupt database")
    monkeypatch.setattr(main.localdb, "search", broken)
    items = lookup(capsys, "Checking That Finite State")
    assert online == ["Checking That Finite State"]
    assert items[0]["arg"] == "journals/new/Paper26"


def test_add_to_zotero_offline_resolves_crossref(mini_db, offline, monkeypatch, capsys):
    monkeypatch.setattr(main.zotero, "Zotero", FakeZotero)
    FakeZotero.created.clear()
    main.add_to_zotero.callback("conf/popl/LichtensteinP85", False)
    assert capsys.readouterr().out.strip() == "Added conf/popl/LichtensteinP85 to Zotero."
    [item] = FakeZotero.created
    assert item["title"] == ("Checking That Finite State Concurrent Programs "
                             "Satisfy Their Linear Specification")
    assert item["citationKey"] == "DBLP:conf/popl/LichtensteinP85"
    assert item["extra"] == "Citation Key: DBLP:conf/popl/LichtensteinP85"
    assert item["DOI"] == "10.1145/318593.318622"
    assert item["pages"] == "97-107"
    assert item["publisher"] == "ACM Press"
    assert item["proceedingsTitle"].startswith("Conference Record of the Twelfth")
    assert [(c["creatorType"], c["lastName"]) for c in item["creators"]] == [
        ("author", "Lichtenstein"), ("author", "Pnueli"),
        ("editor", "Van Deusen"), ("editor", "Galil"), ("editor", "Reid")]


def test_add_to_zotero_keeps_markup_text_in_title(mini_db, offline, monkeypatch):
    # xmltodict alone turns this <title> into {'i': ..., '#text': '... der  und ...'}.
    monkeypatch.setattr(main.zotero, "Zotero", FakeZotero)
    FakeZotero.created.clear()
    main.add_to_zotero_fn("journals/test/Godel31", True)
    [item] = FakeZotero.created
    assert item["title"] == ("Über formal unentscheidbare Sätze der Principia "
                             "Mathematica und verwandter Systeme I")


def test_get_online_keeps_markup_text_in_title(no_db, monkeypatch):
    class Resp:
        status_code = 200
        # As /rec/{key}.xml serves it: an encoding declaration and numeric
        # character references.
        text = ('<?xml version="1.0" encoding="US-ASCII"?>\n<dblp>\n'
                '<article key="journals/test/Chemist20"><author>Ann Chemist</author>'
                '<title>On H<sub>2</sub>O and <i>Lin&#233;arit&#233;</i>.</title>'
                '</article>\n</dblp>\n')
    monkeypatch.setattr(main, "fetch", lambda path, params=None: Resp())
    info, dblp_type = main.get("journals/test/Chemist20")
    assert (dblp_type, info["title"]) == ("article", "On H2O and Linéarité.")


def test_get_falls_back_to_dblp_for_unknown_keys(mini_db, monkeypatch):
    class Resp:
        status_code = 200
        text = ('<?xml version="1.0"?><dblp><article key="journals/new/Paper26">'
                '<title>New.</title></article></dblp>')
    monkeypatch.setattr(main, "fetch", lambda path, params=None: Resp())
    info, dblp_type = main.get("journals/new/Paper26")
    assert (dblp_type, info["title"]) == ("article", "New.")


def test_version_matches_pyproject():
    pyproject = (Path(main.__file__).parent / "pyproject.toml").read_text()
    assert re.search(r'^version = "(.*)"', pyproject, re.M)[1] == main.VERSION


def test_session_names_the_workflow():
    ua = main._session.headers["User-Agent"]
    assert ua.startswith(f"alfred-dbz/{main.VERSION} ")
    assert "Mozilla" not in ua


def test_fetch_uses_the_api_host_and_identifies_the_app(http):
    calls, answers = http
    answers.append(response(200, b"<dblp/>"))
    assert main.fetch("/rec/journals/cacm/Codd70.xml").text == "<dblp/>"
    assert calls == [{"url": "https://api.dblp.org/v1/rec/journals/cacm/Codd70.xml",
                      "params": {"app": f"alfred-dbz_{main.VERSION}"},
                      "timeout": (5, 10)}]


def test_fetch_raises_on_error_status(http):
    calls, answers = http
    answers.append(response(404))
    with pytest.raises(requests.HTTPError) as exc:
        main.fetch("/rec/no/such/key.xml")
    assert not isinstance(exc.value, main.RateLimited)


def test_query_dblp_asks_for_ten_hits(http):
    calls, answers = http
    answers.append(response(200, json.dumps({"result": {"hits": {
        "@total": "42", "@first": "0", "@sent": "1",
        "hit": [{"info": {"key": "journals/new/Paper26"}}]}}}).encode()))
    infos, total, first, last = main.query_dblp("model checking")
    assert (infos, total, first, last) == (
        [{"key": "journals/new/Paper26"}], 42, 1, 1)
    [call] = calls
    assert call["url"] == "https://api.dblp.org/v1/search/publ/api"
    assert call["params"] == {"format": "json", "q": "model checking", "h": 10,
                              "app": main.APP_ID}


@pytest.mark.parametrize("headers, wait, text", [
    ({"Retry-After": "3"}, 3, "try again in 3 seconds"),
    ({"Retry-After": "1"}, 1, "try again in 1 second"),
    ({"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}, 0,
     "try again in 1 second"),
    # As api.dblp.org sends it, one item per window.
    ({"RateLimit": '"10s";r=0;t=7, "60s";r=50;t=60, "day";r=590;t=49599'},
     7, "try again in 7 seconds"),
    ({"RateLimit": '"10s";r=0;t=7, "60s";r=0;t=40, "day";r=0;t=7200'},
     7200, "try again in 2 hours"),
    ({"RateLimit": '"10s";r=3;t=7'}, None, "try again in a few seconds"),
    ({}, None, "try again in a few seconds"),
])
def test_fetch_reports_rate_limit_without_retrying(http, headers, wait, text):
    calls, answers = http
    answers.append(response(429, headers=headers))
    with pytest.raises(main.RateLimited) as exc:
        main.fetch("/search/publ/api", {"q": "x"})
    assert len(calls) == 1
    assert exc.value.retry_after == wait
    assert str(exc.value) == f"DBLP rate limit reached, {text}"


def test_rate_limit_shows_an_alfred_item(no_db, monkeypatch, capsys):
    def limited(q):
        raise main.RateLimited(response(429, headers={"Retry-After": "2"}))
    monkeypatch.setattr(main, "query_dblp", limited)
    monkeypatch.setattr(main, "_debounce", lambda q: True)
    [item] = lookup(capsys, "model checking!")
    assert item["title"] == "DBLP rate limit reached, try again in 2 seconds"
    assert item["valid"] is False


def test_add_to_zotero_reports_rate_limit(no_db, monkeypatch, capsys):
    def limited(path, params=None):
        raise main.RateLimited(response(429, headers={"Retry-After": "2"}))
    monkeypatch.setattr(main, "fetch", limited)
    monkeypatch.setattr(main.zotero, "Zotero", FakeZotero)
    with pytest.raises(SystemExit) as exc:
        main.add_to_zotero.callback("journals/new/Paper26", False)
    assert exc.value.code == 1
    assert capsys.readouterr().out.strip() == (
        "Could not add journals/new/Paper26 to Zotero: "
        "DBLP rate limit reached, try again in 2 seconds")


def test_quick_look_stays_on_dblp_org(mini_db, online, capsys):
    online_items = lookup(capsys, "newer than the dump")
    local_items = lookup(capsys, "Checking That Finite State Concurrent")
    assert online_items[0]["quicklookurl"] == (
        "https://dblp.org/rec/bibtex/journals/new/Paper26")
    assert local_items[0]["quicklookurl"] == (
        "https://dblp.org/rec/bibtex/conf/popl/LichtensteinP85")
