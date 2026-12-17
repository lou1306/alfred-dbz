#!/usr/bin/env python3

import json
import math
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from sys import stderr, exit
from os import environ

from pyzotero import zotero, zotero_errors
import requests
import click

import localdb

VERSION = "0.1.0"  # keep in step with pyproject.toml

# Programs must use the API host; dblp.org is for people (Quick Look, links).
DBLP_API = "https://api.dblp.org/v1"
DBLP = "https://dblp.org"
# Identifies the workflow to dblp, which allows identified apps more requests.
APP_ID = f"alfred-dbz_{VERSION}"
USER_AGENT = f"alfred-dbz/{VERSION} (+https://github.com/lou1306/alfred-dbz)"

# (connect, read) seconds. Without these, a tarpitted or half-open DBLP
# connection blocks the process forever: Alfred then shows no result and no
# notification, and the wedged `uv run` process lingers for days.
_TIMEOUT = (5, 10)

_session = requests.Session()
_session.headers["User-Agent"] = USER_AGENT

_DEBOUNCE_FILE = os.path.join(tempfile.gettempdir(), "dblp_alfred_query")
_DEBOUNCE_DELAY = 0.4  # seconds


def _debounce(query: str) -> bool:
    """Write query to a shared file, wait, then check it's still current.
    Returns True if this invocation should proceed, False if a newer one arrived."""
    with open(_DEBOUNCE_FILE, "w") as f:
        f.write(query)
    time.sleep(_DEBOUNCE_DELAY)
    try:
        with open(_DEBOUNCE_FILE) as f:
            return f.read() == query
    except OSError:
        return True


class RateLimited(requests.HTTPError):
    """DBLP answered 429 Too Many Requests."""

    def __init__(self, response):
        self.retry_after = _retry_after(response.headers)
        super().__init__(
            f"DBLP rate limit reached, try again in {_wait(self.retry_after)}",
            response=response)


def _retry_after(headers):
    """Seconds to wait, from Retry-After or else the RateLimit header, or
    None if neither says."""
    value = headers.get("Retry-After", "").strip()
    if value.isdigit():
        return int(value)
    if value:
        try:
            when = parsedate_to_datetime(value)
            return max(0, math.ceil(
                (when - datetime.now(timezone.utc)).total_seconds()))
        except (TypeError, ValueError):
            pass
    # One item per window, e.g. '"10s";r=0;t=7, "day";r=590;t=49599': wait
    # until every used-up window (r=0, nothing remaining) resets (t seconds).
    waits = []
    for item in headers.get("RateLimit", "").split(","):
        fields = dict(re.findall(r"\b([rt])=(\d+)", item))
        if fields.get("r") == "0" and "t" in fields:
            waits.append(int(fields["t"]))
    return max(waits, default=None)


def _wait(seconds):
    if seconds is None:
        return "a few seconds"
    seconds = max(seconds, 1)
    if seconds < 90:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    if seconds < 90 * 60:
        return f"{round(seconds / 60)} minutes"
    return f"{round(seconds / 3600)} hours"


def fetch(path, params=None):
    """GET `path` from the DBLP API and return the 200 response.

    Raises RateLimited on 429, requests.HTTPError on any other error status,
    and requests.RequestException if DBLP cannot be reached. Never retries.
    """
    response = _session.get(
        f"{DBLP_API}{path}", params={**(params or {}), "app": APP_ID},
        timeout=_TIMEOUT)
    if response.status_code == 429:
        raise RateLimited(response)
    response.raise_for_status()
    return response


def extract_text(node, join=True):
    if isinstance(node, str):
        return node
    elif isinstance(node, dict):
        return node["#text"]
    elif isinstance(node, list):
        return "; ".join(
            extract_text(n) for n in node) if join else extract_text(node[0])
    else:
        raise KeyError(f"Cannot find text for {node}.")


def get(key):
    try:
        if localdb.available():
            found = localdb.get(key)
            if found is not None:
                return found
    except Exception as exc:
        print(f"Local lookup of {key} failed, trying DBLP: {exc}", file=stderr)
    print(f"Getting {key} from DBLP...", file=stderr)
    return localdb.parse_record(fetch(f"/rec/{key}.xml").text)


def query_dblp(qry_string):
    print(f"Querying DBLP for {qry_string}...", file=stderr)
    # h is the number of hits; c is the number of completions.
    response = fetch(
        "/search/publ/api", {"format": "json", "q": qry_string, "h": 10})
    hits = response.json()["result"]["hits"]
    total = int(hits["@total"])
    first = int(hits["@first"]) + 1
    last = first + int(hits["@sent"]) - 1
    return [x["info"] for x in hits.get("hit", [])], total, first, last


def search_local(qry_string):
    """Hits from the local DBLP copy; [] when it is missing or fails, so the
    caller falls back to the DBLP API."""
    try:
        if localdb.available():
            return localdb.search(qry_string)
    except Exception as exc:
        print(f"Local search failed, trying DBLP: {exc}", file=stderr)
    return []


def make_creator(name, creator_type='author'):
    PREFIXES = ["di", "de", "della", "del", "von", "van", "der", "ter"]
    names = [n for n in name.split(" ") if not n.isdigit()]
    *first_names, last_name = names
    while first_names and first_names[-1].lower() in PREFIXES:
        last_name = f"{first_names.pop()} {last_name}"
    first_name = " ".join(first_names)

    return {
        'creatorType': creator_type,
        'firstName': first_name,
        'lastName': last_name
    }


def convert_type(dblp_type):
    return {
        "book": "book",
        "inproceedings": "conferencePaper",
        "article": "journalArticle",
        "incollection": "bookSection",
        "phdthesis": "thesis"
    }.get(dblp_type, "document")


@click.group()
def group():
    pass


@group.command()
@click.argument("qry_string", required=True)
def alfred_lookup(qry_string):
    def fmt(hit):
        author_node = hit.get("authors", {}).get("author", [])
        if not isinstance(author_node, list):
            author_node = [author_node]
        authors = [a.get("text", a) if isinstance(a, dict) else a for a in author_node]
        if len(authors) > 3:
            authors = authors[:3] + ["et al."]

        venue = f'{hit.get("venue", "<No venue>")}, {hit["year"]}'
        return {
            "uid": hit["key"],
            "title": hit["title"],
            "subtitle": f"{', '.join(authors)} ({venue})",
            "arg": hit["key"],
            # The human site, whichever source the hit came from.
            "quicklookurl": f"{DBLP}/rec/bibtex/{hit['key']}",
            "icon": {"path": "dblp-logo.png"},
        }

    # A trailing "!" skips the local copy, e.g. for papers newer than the dump.
    online = qry_string.rstrip().endswith("!")
    if online:
        qry_string = qry_string.rstrip()[:-1]
    else:
        hits = search_local(qry_string)
        if hits:
            query = qry_string.strip()
            items = [fmt(hit) for hit in hits]
            items.append({
                "title": f"Search DBLP online for “{query}”",
                "subtitle": f"Results above are from the local copy ({localdb.release()})",
                "valid": False,
                "autocomplete": f"{query}!",
                "icon": {"path": "dblp-logo.png"},
            })
            print(json.dumps({"items": items}))
            return

    # Only the network path needs debouncing: local searches are cheap.
    if not _debounce(qry_string):
        print(json.dumps({"items": []}))
        return

    try:
        infos, *_ = query_dblp(qry_string)
        print(json.dumps({"items": [fmt(hit) for hit in infos]}))
    except RateLimited as exc:
        print(json.dumps({"items": [{
            "title": str(exc),
            "subtitle": "dblp limits online requests; "
                        "searches answered by the local copy do not count",
            "valid": False,
            "icon": {"path": "dblp-logo.png"},
        }]}))
    except Exception as exc:
        print(json.dumps({"items": [{
            "uid": "0",
            "title": f"Lookup failed for {qry_string}",
            "subtitle": f"{type(exc).__name__}: {exc}",
        }]}))


@group.command()
@click.argument("key", required=True)
@click.option("--silent", default=False)
def add_to_zotero(key, silent):
    try:
        add_to_zotero_fn(key, silent)
    except SystemExit:
        raise
    except RateLimited as exc:
        print(f"Could not add {key} to Zotero: {exc}")
        exit(1)
    except Exception as exc:
        print(f"Failed to add {key} to Zotero: {type(exc).__name__}: {exc}")
        exit(1)


@group.command()
@click.option("--release", default=None,
              help="DBLP release date (YYYY-MM-DD). Default: the newest.")
@click.option("--keep-download", default=False, is_flag=True,
              help="Keep the downloaded XML dump after building.")
def update_db(release, keep_download):
    """Download a DBLP XML dump and rebuild the local copy from it."""
    try:
        info = localdb.build(release, keep_download)
    except Exception as exc:
        print(f"DBLP update failed: {type(exc).__name__}: {exc}")
        exit(1)
    print(
        f"DBLP {info['release']}: {info['records']:,} records, "
        f"{info['bytes'] / 1e9:.1f} GB, built in {info['seconds'] / 60:.0f} min")


def add_to_zotero_fn(key, silent):
    ID, KEY = environ.get("ZOTEROID", ""), environ.get("ZOTEROKEY", "")
    try:
        zot = zotero.Zotero(ID, "user", KEY)
    except zotero_errors.MissingCredentials:
        print(
            "There was an error with Zotero API authentication. "
            "Please check your Zotero ID and API key."
            )
        exit(1)
    try:
        info, dblp_type = get(key)
    except RateLimited:
        raise  # add_to_zotero reports it
    except Exception as e:
        print(f"Could not fetch {key} from DBLP: {type(e).__name__}: {e}")
        exit(1)
    author = info.get("author", [])
    if isinstance(author, str) or isinstance(author, dict):
        author = [extract_text(author)]

    creators = [make_creator(extract_text(i)) for i in author]
    zot_type = convert_type(dblp_type)
    template = zot.item_template(zot_type)

    mapping = {
        "citationKey": "@key",
        "date": "year",
        "DOI": "ee",
        "extra": "@key",
        "ISBN": "isbn",
        "issue": "number",
        "pages": "pages",
        "publicationTitle": "journal",
        "publisher": "publisher",
        "title": "title",
        "university": "school",
        "url": "ee",
        "volume": "volume"
    }

    post_process = {
        # Zotero's native field: Better BibTeX keeps a key found here instead
        # of generating its own. Before Zotero 8, it read the key from a
        # "Citation Key:" line in Extra instead, so write both.
        "citationKey": lambda x: f"DBLP:{x}",
        "DOI": lambda x: x[16:] if "https://doi.org/" in x else "",
        "extra": lambda x: f"Citation Key: DBLP:{x}",
        "title": lambda x: x.rstrip("."),
    }

    for k1, k2 in mapping.items():
        if k1 in template:
            join = k1 not in ("DOI", "url")
            template[k1] = extract_text(info.get(k2, template[k1]), join)
    for k, f in post_process.items():
        if k in template:
            template[k] = f(template[k])

    editors = info.get("editor", [])
    if isinstance(editors, str) or isinstance(editors, dict):
        editors = [extract_text(editors)]
    creators.extend(make_creator(extract_text(i), "editor") for i in editors)

    if "crossref" in info.keys():
        crf, _ = get(info["crossref"])
        editors = crf.get("editor", [])
        if not isinstance(editors, list):
            editors = [editors]
        creators.extend(make_creator(
            extract_text(i), "editor") for i in editors)

        crf_mapping = {
            "bookTitle": "title",
            "proceedingsTitle": "title",
            "publisher": "publisher",
            "series": "series",
            "volume": "volume"
        }
        for k1, k2 in crf_mapping.items():
            if k1 in template:
                template[k1] = extract_text(crf.get(k2, template[k1]))

    template["creators"] = creators

    # The API answers 200 even when it rejects an item: the rejection lands in
    # resp["failed"] and pyzotero does not raise. Reporting success off the bare
    # call would claim "Added ..." for an item that never reached the library.
    resp = zot.create_items([template]) or {}
    failed = resp.get("failed") or {}
    if failed:
        reasons = "; ".join(
            f"{d.get('code', '?')} {d.get('message', d)}" if isinstance(d, dict) else str(d)
            for d in failed.values())
        raise Exception(f"Zotero rejected {key}: {reasons}")
    if not silent:
        unchanged = resp.get("unchanged") or {}
        print(
            f"{key} already in Zotero (unchanged)." if unchanged
            else f"Added {key} to Zotero.")
    return template


@group.command()
@click.argument("qry_string", required=False)
@click.option("--key", default=None)
@click.option("--skip-zotero", default=False, is_flag=True)
def cli(qry_string, skip_zotero, key):
    def fmt(hit):
        if not isinstance(hit["authors"]["author"], list):
            authors = [hit["authors"]["author"]["text"]]
        else:
            authors = (i["text"] for i in hit["authors"]["author"])
        venue = f'{hit.get("venue", "<No venue>")}, {hit["year"]}'
        return f'\t{", ".join(authors)}\n\t{hit["title"]}\n\t({venue})'

    if not key:
        if not qry_string:
            qry_string = click.prompt("DBLP query")
        infos, total, first, last = query_dblp(qry_string)
        if infos:
            print(
                "## DBLP search result ##",
                f'Showing hits {first}-{last} of {total}',
                "\n".join(
                    f"[{i}]{fmt(x)}"
                    for i, x in enumerate(infos, start=1)),
                sep="\n"
            )
            choices = click.Choice([str(i) for i in range(1, len(infos) + 1)])
            PROMPT = "Choose an item"
            index = click.prompt(PROMPT, type=choices, show_choices=False)
            key = infos[int(index) - 1]["key"]
        else:
            print("No matches found.")
            exit(0)

    template = add_to_zotero_fn(key, True)
    print("----------", file=stderr)
    print(
        "\n".join(f"{k}:\t\t {v}" for k, v in template.items() if v),
        file=stderr)
    print("----------", file=stderr)


if __name__ == '__main__':
    group()
