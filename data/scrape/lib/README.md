# "Big scrape" scripts

[`scrape.py`](scrape.py) calls WikiPron's scraping functions on all Wiktionary
languages with over 100 entries. If a `.phones` file is present for a given
language, the process will generate an additional filtered file only containing
the permitted phones/phonemes. [`big_scrape.py`](big_scrape.py) runs
[`scrape.py`](scrape.py) on one language after another, for a scrape of all
languages that takes weeks.
[`generate_summary.py`](generate_summary.py) generates a
[README](../README.md) and a [TSV](../summary.tsv) with selected information
regarding the contents of the TSVs [`scrape.py`](scrape.py) generated and the
configuration settings that were passed to scrape.
[`postprocess`](../postprocess) sorts and removes entries in each TSV if they
have the same graphemic form and narrow/broad form as a previous entry. In
addition it splits TSVs containing multiple scripts (Arabic, Cyrillic, etc.)
into constituent TSVs containing a single script.
[`verify_scrape.py`](verify_scrape.py) compares a re-scraped TSV with its
previous version and flags signs of a partial scrape.
[`languages.json`](languages.json) provides [`scrape.py`](scrape.py) with a
dictionary containing the information it needs to call scrape on all Wiktionary
languages with over 100 entries and is also used to generate the previously
mentioned [README](../README.md). [`codes.py`](codes.py) is used to generate
[`languages.json`](languages.json). It queries Wiktionary for all languages with
over 100 entries. It also outputs
[`unmatched_languages.json`](unmatched_languages.json), a list of languages on
Wiktionary that have over 100 entries but that could not be matched with an ISO
639 language code.

All commands below are run from `data/scrape/`.

## Steps used to update the dataset

1.  Run `uv run ./lib/codes.py` to update [`languages.json`](languages.json).
    -   If there are new Wiktionary languages with over 100 entries, they will
        be added to [`languages.json`](languages.json). To find them, run
        `git diff lib/languages.json`.
    -   Commit the changes before scraping.
2.  Run `uv run ./lib/big_scrape.py`. As this takes weeks, see [Scraping on a
    remote server](#scraping-on-a-remote-server).
3.  For each language that has finished, [bring in its new
    data](#bringing-in-the-new-data). There is no need to wait for the whole run
    to finish.

## How the big scrape runs

[`big_scrape.py`](big_scrape.py) starts a new Python process for each step. A
step is one language, except that the Chinese varieties are a single step,
because they share a Wiktionary category. Smaller languages go first, starting
with those that have no data yet.

```bash
uv run ./lib/big_scrape.py --dry-run             # Print the steps in order.
uv run ./lib/big_scrape.py                       # Start or resume a run.
uv run ./lib/big_scrape.py --exclude='hun; pol'  # Start without some languages.
```

-   **Resuming:** if the run stops for any reason, run the script again without
    options. It skips the steps that are done, starts an interrupted step over,
    runs the rest, and then retries those that failed. The script stops by
    itself after three failures in a row.
-   **Stopping:** use `Ctrl-c`. Killing only the `big_scrape.py` process leaves
    the current step's `scrape.py` running, and resuming would then have two
    processes write to the same files.
-   **State:** `big_scrape_run/plan.json` has the steps in order.
    `big_scrape_run/log.tsv` has the outcome of each step, its start and finish
    times, and the commit it ran on (with `-dirty` if the code had uncommitted
    changes). To start a new run, move or delete `big_scrape_run/`.

### Changing the code during a run

Because each step is a new process, a fix for WikiPron or for a language's
settings in [`languages.json`](languages.json) doesn't have to wait for the run
to end:

1.  Run `git pull` where the big scrape is running. The current step carries on
    with the old code, and the next step uses the new code. If the change
    updates WikiPron's dependencies, run `uv sync` as well.
2.  Use the commits in `big_scrape_run/log.tsv` to see which languages ran on
    the old code, and work out which of them the change affects. The step that
    was running during the pull is one of the old ones.
3.  Re-scrape the affected languages after the run:

    ```bash
    uv run ./lib/scrape.py --fresh --restriction='eng; swe'
    ```

Changes to [`big_scrape.py`](big_scrape.py) itself only apply after it is
restarted. The same goes for the list of languages: to add or remove some, stop
the run, edit the steps in `big_scrape_run/plan.json`, and resume.

## Scraping on a remote server

A scrape can take hours for one large language, and weeks for all of them, so it
is best run on a remote machine. Any Linux server that you can `ssh` into will
do, even a small one, since the scraper spends most of its time waiting for
Wiktionary. The server gets the code from GitHub, and you copy the data straight
from it to your own machine. The commands below are for Debian or Ubuntu.

1.  Install the tools:

    ```bash
    apt update && apt install -y git tmux curl ca-certificates
    curl -LsSf https://astral.sh/uv/install.sh | sh
    source ~/.local/bin/env
    ```

2.  Get the code. The server only needs to read from the repository, so it
    needs no GitHub credentials.

    ```bash
    git clone https://github.com/CUNY-CL/wikipron.git
    cd wikipron
    git checkout <branch>  # If the run isn't on the main branch.
    ```

3.  Start the scrape inside `tmux`, so that it goes on after you log out. The
    first `uv run` also creates the virtual environment and installs WikiPron.
    For only some languages, run `scrape.py` instead of `big_scrape.py` (see
    [Scraping a subset of languages](#scraping-a-subset-of-languages)).

    ```bash
    tmux new -s scrape
    cd data/scrape
    uv run ./lib/big_scrape.py
    ```

    Detach with `Ctrl-b` and then `d`. Re-attach with `tmux attach -t scrape`.

4.  Check on the scrape from time to time, from `data/scrape/`:

    ```bash
    grep -v 'Bad phone' scraping.log | tail         # Recent messages.
    grep -E 'HTTP |No .* section' scraping.log      # Pages that were skipped.
    # For big_scrape.py only:
    grep big_scrape.py scraping.log | tail -1       # The current step.
    grep -c done big_scrape_run/log.tsv             # The number of steps done.
    grep failed big_scrape_run/log.tsv              # Failures, retried or not.
    ```

5.  When a language has finished, [bring in its new
    data](#bringing-in-the-new-data) on your own machine. The files of a
    language that is still running, or that failed, are incomplete. For
    `big_scrape.py`, take only the steps that `big_scrape_run/log.tsv` lists as
    `done`. A step can be `done` and still have skipped pages, if Wiktionary
    kept returning errors for them.

## Bringing in the new data

[`scrape.py`](scrape.py) names its files `tsv/<code>_*.tsv`, with no script in
the name (e.g., `tsv/swe_broad.tsv`). [`postprocess`](../postprocess) turns them
into the files that we keep (e.g., `tsv/swe_latn_broad.tsv`).

Don't do this in a checkout where a scrape is running, since
[`postprocess`](../postprocess) would also process and delete the files that are
still being written. If the scrape ran on a remote server, do it on your own
machine.

1.  Delete the language's old files, so that none stays that the new data no
    longer has a counterpart for. This deletes only files that are in git, not
    new ones:

    ```bash
    git ls-files 'tsv/swe_*.tsv' | xargs rm
    ```

2.  If the scrape ran on a remote server, copy the new files from it. This takes
    only files that are not in git there, since the server's `tsv/` has the old
    ones too:

    ```bash
    ssh <user>@<server> "cd wikipron/data/scrape && git ls-files --others tsv |
      grep '^tsv/swe_' | tar -czf - -T -" | tar -xzf -
    ```

3.  Run `uv run ./postprocess`.
4.  For a language that already had data, check each of its files against the
    committed version:

    ```bash
    uv run ./lib/verify_scrape.py tsv/swe_latn_broad.tsv
    ```

    If it reports a large loss, `--probe 20` checks a sample of the dropped
    words against the live Wiktionary pages, to tell a scraping problem from a
    change on Wiktionary.
5.  Commit the data, with the updated [README](../README.md) and
    [`summary.tsv`](../summary.tsv).

## Scraping a subset of languages

To scrape only some languages, run [`scrape.py`](scrape.py) directly with the
`--fresh` and `--restriction` flags. Languages must be in their ISO designation,
delimited with comma, semicolon, or space. E.g., to target only Lithuanian and
Spanish:

```bash
uv run ./lib/scrape.py --fresh --restriction='lit; spa'
```

-   To target all but one or more specific languages, use `--exclude` instead of
    `--restriction`. Only one of the two can be applied.
-   If the scrape is interrupted, run the same command *without* `--fresh` to
    scrape only the remaining languages. They are recorded in `unscraped.json`
    each time a language finishes, so if none has finished yet, or if there has
    been another scrape since, start over with `--fresh`.

For large languages, consider [a remote server](#scraping-on-a-remote-server).
Then [bring in the new data](#bringing-in-the-new-data).
