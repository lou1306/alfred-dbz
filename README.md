# DBLP to Zotero

An Alfred workflow for lazy computer scientists.

## Usage

Type

    dbz [query]

and this workflow will search DBLP for papers that match the given query (by title or authors) and show them in Alfred. Several actions may then be performed:

* Return: Add selected paper to Zotero (needs some configuration: keep reading!)

* Quick look (left shift): Show DBLP record page of selected paper in a Quick Look window

* Cmd + Return: Open DBLP URL of selected paper in the default browser

* Alt + Return: Copy DBLP URL of selected paper to clipboard

### Offline search

Searches and Zotero imports use a local copy of DBLP when one is installed, and
only go online for what it cannot answer. To download the latest monthly DBLP
dump and build the local copy, open a terminal in the workflow folder
(right-click the workflow in Alfred, then *Open in Terminal*) and run:

    export UV_PROJECT_ENVIRONMENT="$HOME/Library/Application Support/Alfred/Workflow Data/com.github.lou1306.alfred-dbz/venv"
    uv run main.py update-db

The first line makes uv reuse the workflow's Python environment instead of
creating a second one in the workflow folder. Re-run the build whenever you
want a newer copy; `--release YYYY-MM-DD` picks a specific release. A build
takes about 6 minutes, uses up to half of your RAM, and needs about 25 GB of
free disk space while it runs; afterwards the download and temporary files are
deleted, and the local copy takes about 5.5 GB. The dump is published monthly by
[Schloss Dagstuhl](https://drops.dagstuhl.de/entities/collection/10.4230/dblp.xml)
under CC0. With a local copy installed:

* Results come from the local copy, followed by a *Search DBLP online* item.
* Queries with no local results are sent to DBLP automatically.
* End a query with `!` (e.g. `dbz model checking!`) to search DBLP online
  directly, for papers newer than your copy.

The copy lives in Alfred's workflow data folder
(`~/Library/Application Support/Alfred/Workflow Data/com.github.lou1306.alfred-dbz/`),
not in the workflow folder, so it is not synced with your Alfred preferences.
Set `DBZ_DATA_DIR` to put it elsewhere.

### Online access

Online searches and imports use dblp's API at `https://api.dblp.org/v1`,
where dblp asks programs to send their requests, and identify the workflow as
`alfred-dbz_<version>`. Quick Look and the open/copy actions still show the
dblp website. dblp limits API use: anonymous clients get 1 request per second
and 600 per day, identified apps 2 per second with no daily cap. When a limit
is reached, Alfred shows *DBLP rate limit reached* with how long to wait;
retype the query after that. A local copy keeps most lookups off the API.

## Installing

You need [uv](https://docs.astral.sh/uv/) and a Zotero account with an
[API key](https://www.zotero.org/settings/keys). uv installs Python 3.10 or
higher and the workflow's dependencies by itself.

1. Install uv, for example with `brew install uv`.
2. Install the workflow.
3. In Alfred, open the workflow and click *Configure workflow and variables*
   (the *[x]* in the top-right corner). Set these environment variables:
   * `UV_BIN`: the full path to uv, as printed by `which uv` in a terminal.
     Alfred does not use your shell's `PATH`.
   * `ZOTEROID`: your Zotero user ID, shown on the
     [Zotero API keys page](https://www.zotero.org/settings/keys).
   * `ZOTEROKEY`: a Zotero API key with write access to your library.
4. Optionally, build a local copy of DBLP (see *Offline search*).

The first search takes a little longer, because uv first sets up the workflow's
Python environment in Alfred's workflow data folder.

## Acknowledgements

This work would not exist if not for the incredible work of the Zotero and DBLP teams. If you enjoy using this workflow, please consider [a donation to CHNM](http://chnm.gmu.edu/donate/) (Zotero's home), or [a paid Zotero account](https://www.zotero.org/storage).

Also, kudos to the Alfred team for developing a great tool!

## That's all

Open an issue if you encounter problems while using this workflow.

Good luck with your research! :)
