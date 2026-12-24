#!/usr/bin/env python
"""Runs the big scrape one step at a time, each in a new Python process.

A step is one language, or several that share a Wiktionary category (the
Chinese varieties). Since each step starts ``scrape.py`` afresh, code changes
pulled in the middle of a run that takes weeks apply from the next step on.
All steps use the same cut-off date, and smaller languages go first.

To start a run (from ``data/scrape/``):

    uv run ./lib/big_scrape.py

Run the same command without options to resume after an interruption. It skips
the steps that are done, runs the rest, and then retries those that failed.
The state of a run is in `data/scrape/big_scrape_run/`: `plan.json` has the
cut-off date and the order of the steps, and ``log.tsv`` has each finished
step's outcome and the commit it ran on. Move or delete this directory to start
a new run.
"""

import argparse
import csv
import datetime
import json
import logging
import os
import re
import subprocess
import sys

from typing import Any

from wikipron.scrape import _language_name_for_scraping

LIB_DIRECTORY = os.path.dirname(os.path.realpath(__file__))
LANGUAGES_PATH = os.path.join(LIB_DIRECTORY, "languages.json")
SCRAPE_PATH = os.path.join(LIB_DIRECTORY, "scrape.py")
SCRAPE_DIRECTORY = os.path.dirname(LIB_DIRECTORY)
SUMMARY_PATH = os.path.join(SCRAPE_DIRECTORY, "summary.tsv")
# Shared with scrape.py, so that the log shows which step a message is from.
LOGGING_PATH = os.path.join(SCRAPE_DIRECTORY, "scraping.log")
RUN_DIRECTORY = os.path.join(SCRAPE_DIRECTORY, "big_scrape_run")
REPO_DIRECTORY = os.path.dirname(os.path.dirname(SCRAPE_DIRECTORY))

_LOG_FIELDS = ("step", "status", "commit", "started", "finished")
# What a step's output depends on, relative to the repo root.
_CODE_PATHS = ("src", "data/scrape/lib", "data/phones/phones")
# Failures in a row usually mean something is broken for every language
# (e.g., the network, or a bad pull), so going on would be pointless.
_MAX_FAILURES_IN_A_ROW = 3


def _read_sizes(summary_path: str) -> dict[str, int]:
    """Returns the number of entries in each language's largest TSV."""
    sizes: dict[str, int] = {}
    with open(summary_path, "r", encoding="utf-8") as source:
        for row in csv.reader(source, delimiter="\t"):
            code, size = row[1], int(row[-1])
            sizes[code] = max(size, sizes.get(code, 0))
    return sizes


def _plan_steps(
    languages: dict[str, dict[str, Any]],
    sizes: dict[str, int],
    exclude: frozenset[str] = frozenset(),
) -> list[str]:
    """Returns the steps, smallest first, each as comma-separated codes.

    Languages with no data yet count as empty, so they go first.
    """
    groups: dict[str, list[str]] = {}
    for code in sorted(languages.keys() - exclude):
        category = _language_name_for_scraping(
            languages[code]["wiktionary_name"]
        )
        groups.setdefault(category, []).append(code)
    return [
        ",".join(codes)
        for codes in sorted(
            groups.values(),
            key=lambda codes: (max(sizes.get(c, 0) for c in codes), codes),
        )
    ]


def _start_or_resume(
    run_directory: str, steps: list[str], cut_off_date: str
) -> dict[str, Any]:
    """Returns the plan of the run in progress, or else saves a new one."""
    plan_path = os.path.join(run_directory, "plan.json")
    if os.path.exists(run_directory):
        with open(plan_path, "r", encoding="utf-8") as source:
            return json.load(source)
    plan = {"cut_off_date": cut_off_date, "steps": steps}
    os.mkdir(run_directory)
    with open(plan_path, "w", encoding="utf-8") as sink:
        json.dump(plan, sink, indent=4)
        sink.write("\n")
    return plan


def _read_statuses(log_path: str) -> dict[str, str]:
    """Returns the latest status ("done" or "failed") of each logged step."""
    if not os.path.exists(log_path):
        return {}
    with open(log_path, "r", encoding="utf-8") as source:
        return {
            row["step"]: row["status"]
            for row in csv.DictReader(source, delimiter="\t")
        }


def _append_to_log(log_path: str, row: dict[str, str]) -> None:
    is_new = not os.path.exists(log_path)
    with open(log_path, "a", encoding="utf-8", newline="") as sink:
        writer = csv.DictWriter(
            sink, _LOG_FIELDS, delimiter="\t", lineterminator="\n"
        )
        if is_new:
            writer.writeheader()
        writer.writerow(row)


def _current_commit() -> str:
    """Returns the checked-out commit, marked if the code has local changes."""
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=REPO_DIRECTORY,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    diff = subprocess.run(
        ["git", "diff", "--quiet", "HEAD", "--", *_CODE_PATHS],
        cwd=REPO_DIRECTORY,
    )
    return f"{commit}-dirty" if diff.returncode else commit


def _run_step(step: str, cut_off_date: str) -> bool:
    """Scrapes a step in a new Python process. Returns whether it worked."""
    process = subprocess.run(
        [
            sys.executable,
            SCRAPE_PATH,
            # Ignores unscraped.json, which is for scrape.py's own runs.
            "--fresh",
            f"--restriction={step}",
            f"--cut-off-date={cut_off_date}",
        ],
        stdin=subprocess.DEVNULL,
    )
    return process.returncode == 0


def _now() -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def _run(plan: dict[str, Any], log_path: str) -> bool:
    """Runs the steps not done yet. Returns whether all steps are now done."""
    steps = plan["steps"]
    statuses = _read_statuses(log_path)
    todo = [step for step in steps if statuses.get(step) != "done"]
    # Retries go last. Otherwise, languages that keep failing could stop
    # every resumed run before it gets to the steps not tried yet.
    todo.sort(key=lambda step: step in statuses)
    n_done = len(steps) - len(todo)
    failed: list[str] = []
    failures_in_a_row = 0
    for i, step in enumerate(todo, n_done + 1):
        commit = _current_commit()
        started = _now()
        logging.info("Step %d/%d: %s (%s)", i, len(steps), step, commit)
        success = _run_step(step, plan["cut_off_date"])
        _append_to_log(
            log_path,
            {
                "step": step,
                "status": "done" if success else "failed",
                "commit": commit,
                "started": started,
                "finished": _now(),
            },
        )
        if success:
            failures_in_a_row = 0
            continue
        logging.error("Step failed: %s", step)
        failed.append(step)
        failures_in_a_row += 1
        if failures_in_a_row == _MAX_FAILURES_IN_A_ROW:
            logging.error("Stopping: %d failures in a row", failures_in_a_row)
            return False
    if failed:
        logging.error("Failed steps, to retry: %s", " ".join(failed))
        return False
    logging.info("All %d steps are done", len(steps))
    return True


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--exclude",
        help="language(s) to leave out of a new run, e.g., 'hun; pol'",
    )
    parser.add_argument(
        "--cut-off-date",
        help="cut-off date of a new run, in ISO format (default: today)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the steps of a new run in order, without starting it",
    )
    args = parser.parse_args()
    is_new_option_used = args.exclude or args.cut_off_date or args.dry_run
    if os.path.exists(RUN_DIRECTORY) and is_new_option_used:
        parser.error(
            f"options are only for a new run, but {RUN_DIRECTORY} exists; "
            "run without options to resume it, or move it away"
        )

    today = datetime.date.today()
    try:
        cut_off_date = (
            datetime.date.fromisoformat(args.cut_off_date)
            if args.cut_off_date
            else today
        )
    except ValueError as e:
        parser.error(f"invalid cut-off date: {e}")
    if cut_off_date > today:
        parser.error(f"cut-off date is in the future: {cut_off_date}")

    with open(LANGUAGES_PATH, "r", encoding="utf-8") as source:
        languages = json.load(source)
    exclude = frozenset(re.findall(r"[^;,\s]+", args.exclude or ""))
    if unknown := exclude - languages.keys():
        parser.error(f"not in languages.json: {' '.join(sorted(unknown))}")
    steps = _plan_steps(languages, _read_sizes(SUMMARY_PATH), exclude)
    if args.dry_run:
        print("\n".join(steps))
        return

    plan = _start_or_resume(RUN_DIRECTORY, steps, cut_off_date.isoformat())
    logging.info("Cut-off date: %s", plan["cut_off_date"])
    if not _run(plan, os.path.join(RUN_DIRECTORY, "log.tsv")):
        sys.exit(1)


if __name__ == "__main__":
    logging.basicConfig(
        format="%(filename)s %(levelname)s: %(asctime)s - %(message)s",
        handlers=[
            logging.FileHandler(LOGGING_PATH, mode="a", encoding="utf-8"),
            logging.StreamHandler(),
        ],
        datefmt="%d-%b-%y %H:%M:%S",
        level="INFO",
    )
    main()
