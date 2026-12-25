import argparse
import json

import pytest

from data.scrape.lib import big_scrape, scrape


def test_read_sizes(tmp_path):
    summary = tmp_path / "summary.tsv"
    summary.write_text(
        "a_latn_broad.tsv\taaa\tA\tA\tLatin\t\tFalse\tBroad\t120\n"
        "a_latn_narrow.tsv\taaa\tA\tA\tLatin\t\tFalse\tNarrow\t300\n"
        "b_latn_broad.tsv\tbbb\tB\tB\tLatin\t\tFalse\tBroad\t150\n",
        encoding="utf-8",
    )
    assert big_scrape._read_sizes(summary) == {"aaa": 300, "bbb": 150}


def test_plan_steps():
    languages = {
        "cmn": {"wiktionary_name": "Mandarin"},
        "eng": {"wiktionary_name": "English"},
        "hun": {"wiktionary_name": "Hungarian"},
        "new": {"wiktionary_name": "New Language"},
        "swe": {"wiktionary_name": "Swedish"},
        "yue": {"wiktionary_name": "Cantonese"},
    }
    sizes = {"cmn": 10, "eng": 400, "hun": 500, "swe": 100, "yue": 300}
    steps = big_scrape._plan_steps(languages, sizes, frozenset(["hun"]))
    # The Chinese varieties are one step, placed by the largest of them.
    assert steps == ["new", "swe", "cmn,yue", "eng"]


def test_resumed_run_keeps_its_plan(tmp_path):
    run_directory = str(tmp_path / "run")
    plan = big_scrape._start_or_resume(run_directory, ["aaa"])
    assert plan == {"steps": ["aaa"]}
    resumed = big_scrape._start_or_resume(run_directory, ["bbb", "aaa"])
    assert resumed == plan


@pytest.fixture
def fake_steps(monkeypatch):
    """Records the steps run, and fails those in the returned set."""
    calls = []
    failing = set()

    def run_step(step):
        calls.append(step)
        return step not in failing

    monkeypatch.setattr(big_scrape, "_run_step", run_step)
    # A new commit for each step, as if code changes were pulled in between.
    monkeypatch.setattr(
        big_scrape, "_current_commit", lambda: f"commit{len(calls)}"
    )
    return calls, failing


def test_run_retries_only_failed_steps(tmp_path, fake_steps):
    calls, failing = fake_steps
    log_path = str(tmp_path / "log.tsv")
    plan = {"steps": ["aaa", "bbb,ccc", "ddd"]}

    failing.add("bbb,ccc")
    assert not big_scrape._run(plan, log_path)
    assert calls == plan["steps"]

    failing.clear()
    assert big_scrape._run(plan, log_path)
    assert calls[3:] == ["bbb,ccc"]

    with open(log_path, encoding="utf-8") as source:
        header, *rows = [line.rstrip("\n").split("\t") for line in source]
    assert header == ["step", "status", "commit", "started", "finished"]
    assert [row[:3] for row in rows] == [
        ["aaa", "done", "commit0"],
        ["bbb,ccc", "failed", "commit1"],
        ["ddd", "done", "commit2"],
        ["bbb,ccc", "done", "commit3"],
    ]


def test_run_stops_after_failures_in_a_row(tmp_path, fake_steps):
    calls, failing = fake_steps
    failing.update(["aaa", "ccc", "ddd", "eee"])
    steps = ["aaa", "bbb", "ccc", "ddd", "eee", "fff"]
    plan = {"steps": steps}
    log_path = str(tmp_path / "log.tsv")
    assert not big_scrape._run(plan, log_path)
    assert calls == steps[:-1]

    # When resumed, the step not tried yet goes before the retries.
    calls.clear()
    assert not big_scrape._run(plan, log_path)
    assert calls == ["fff", "aaa", "ccc", "ddd"]


def test_resume_plan_with_cut_off_date(tmp_path, fake_steps):
    """A plan.json from when runs had a cut-off date still works."""
    calls, _ = fake_steps
    run_directory = tmp_path / "run"
    run_directory.mkdir()
    (run_directory / "plan.json").write_text(
        json.dumps({"cut_off_date": "2026-12-05", "steps": ["aaa"]}),
        encoding="utf-8",
    )
    plan = big_scrape._start_or_resume(str(run_directory), ["bbb"])
    assert big_scrape._run(plan, str(run_directory / "log.tsv"))
    assert calls == ["aaa"]


def test_scrape_resumes_unscraped_with_cut_off_date(tmp_path, monkeypatch):
    """An unscraped.json from when it had a cut-off date still works."""
    unscraped = tmp_path / "unscraped.json"
    unscraped.write_text(
        json.dumps({"cut_off_date": "2026-06-30", "unscraped": ["swe"]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(scrape, "UNSCRAPED_JSON_FILENAME", str(unscraped))
    scraped = []
    monkeypatch.setattr(
        scrape,
        "_call_scrape_multi",
        lambda configs, _: scraped.extend(configs),
    )
    scrape.main(
        argparse.Namespace(restriction="swe; tur", exclude=None, fresh=False)
    )
    # Only Swedish is left to scrape, broad and narrow, with no date filter.
    assert [(c.language, c.cut_off_date) for c in scraped] == [
        ("Swedish", None)
    ] * 2
    assert json.loads(unscraped.read_text(encoding="utf-8")) == {
        "unscraped": []
    }
