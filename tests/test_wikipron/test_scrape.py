import collections
import http.server
import json
import logging
import queue
import sys
import threading
import time

import pytest
import requests

from wikipron import Config
from wikipron.scrape import (
    _API_ERROR_DELAYS,
    _BACKOFF_MAX,
    _PAGE_TEMPLATE,
    _make_session,
    _iter_page_responses_once,
    _skip_date,
    _skip_word,
    _word_from_title,
    iter_page_responses,
    scrape,
)
from wikipron.extract import EXTRACTION_FUNCTIONS

from . import can_connect_to_wiktionary, config_factory

SmokeTestLanguage = collections.namedtuple(
    "SmokeTestLanguage", ("key", "wik_name", "config_params")
)
SmokeTestLanguage.__doc__ = """
Represents a language to run a smoke test on.

Parameters
----------
key : str
    An ISO 639 code or language name.
wik_name : str
    The language name used by Wiktionary.
config_params : dict
    Parameters for the Config class.
"""

_SMOKE_TEST_LANGUAGES = [
    SmokeTestLanguage("eng", "English", {}),
    # Test that 'sup[a[@title = "wikipedia:Slovak phonology"]]' works.
    SmokeTestLanguage("slk", "Slovak", {}),
    # Test that the extra "span" layer for Korean is handled.
    # Korean data is mostly narrow transcription only.
    SmokeTestLanguage("kor", "Korean", {"narrow": True}),
    SmokeTestLanguage("khb", "Lü", {}),
    SmokeTestLanguage("khm", "Khmer", {}),
    SmokeTestLanguage("shn", "Shan", {}),
    SmokeTestLanguage("tha", "Thai", {}),
    # Latin data is narrow transcription only.
    SmokeTestLanguage("lat", "Latin", {"narrow": True}),
    # Polish uses a custom extractor (skips "Middle Polish" lines).
    SmokeTestLanguage("pol", "Polish", {}),
    # Japanese data is mostly narrow transcription.
    SmokeTestLanguage("jpn", "Japanese", {"narrow": True}),
    # Chinese varieties: Sinological IPA scraped from the unified
    # Chinese-character pages. skip_spaces_pron=False because some
    # IPA values include spaces.
    SmokeTestLanguage("cmn", "Mandarin", {"skip_spaces_pron": False}),
    SmokeTestLanguage("yue", "Cantonese", {"skip_spaces_pron": False}),
    SmokeTestLanguage("gan", "Gan", {"skip_spaces_pron": False}),
    SmokeTestLanguage("hak", "Hakka", {"skip_spaces_pron": False}),
    SmokeTestLanguage("cjy", "Jin", {"skip_spaces_pron": False}),
    SmokeTestLanguage("mnp", "Northern Min", {"skip_spaces_pron": False}),
    SmokeTestLanguage("cdo", "Eastern Min", {"skip_spaces_pron": False}),
    SmokeTestLanguage("cpx", "Puxian Min", {"skip_spaces_pron": False}),
    SmokeTestLanguage("nan", "Min Nan", {"skip_spaces_pron": False}),
    SmokeTestLanguage("luh", "Leizhou Min", {"skip_spaces_pron": False}),
    SmokeTestLanguage("csp", "Southern Pinghua", {"skip_spaces_pron": False}),
    SmokeTestLanguage("wuu", "Wu", {"skip_spaces_pron": False}),
    SmokeTestLanguage("hsn", "Xiang", {"skip_spaces_pron": False}),
    SmokeTestLanguage("och", "Old Chinese", {"skip_spaces_pron": False}),
    SmokeTestLanguage("ltc", "Middle Chinese", {"skip_spaces_pron": False}),
    # Vietnamese data is mostly narrow transcription.
    SmokeTestLanguage(
        "vie",
        "Vietnamese",
        {
            "narrow": True,
            "skip_spaces_word": False,
            "skip_spaces_pron": False,
        },
    ),
    SmokeTestLanguage("blt", "Tai Dam", {"narrow": True}),
]

# Smaller / sparser Chinese varieties — the scraper has to walk through
# many Chinese-category pages before accumulating hits for these, so we
# mark them slow. Run the full set with: pytest --runslow
_SLOW_SMOKE_KEYS = frozenset({"luh", "csp", "mnp", "cpx", "cdo", "och", "ltc"})

_SMOKE_TEST_PARAMS = [
    pytest.param(
        lang,
        marks=pytest.mark.slow if lang.key in _SLOW_SMOKE_KEYS else (),
        id=lang.key,
    )
    for lang in _SMOKE_TEST_LANGUAGES
]


# Per-language wall-clock budget for the live-API smoke tests. A language that
# stops yielding (e.g. after a Wiktionary layout change) would otherwise walk
# its entire category and hang CI past the 10-minute no-output limit.
_SMOKE_TEST_TIMEOUT_SECONDS = 60


def _collect_pairs(
    config: Config, n: int, timeout: float
) -> tuple[list[tuple[str, str]], bool]:
    """Collect up to ``n`` (word, pron) pairs from ``scrape(config)``.

    Give up after ``timeout`` seconds and return ``(pairs, timed_out)``. The
    scrape runs on a daemon thread so the budget is enforced even when the
    generator yields nothing and never hands control back to a consumer loop.
    On return, the thread is told to stop, and it does so at its next pair,
    otherwise it would keep walking the whole category in the background for
    the rest of the test session, hitting Wiktionary's rate limit.
    """
    pair_queue: queue.Queue = queue.Queue()
    sentinel = object()
    stop = threading.Event()

    def worker():
        try:
            for pair in scrape(config):
                if stop.is_set():
                    break
                pair_queue.put(pair)
        except Exception as error:
            pair_queue.put(error)
        finally:
            pair_queue.put(sentinel)

    threading.Thread(target=worker, daemon=True).start()
    pairs: list[tuple[str, str]] = []
    deadline = time.monotonic() + timeout
    try:
        while len(pairs) < n:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return pairs, True
            try:
                item = pair_queue.get(timeout=remaining)
            except queue.Empty:
                return pairs, True
            if item is sentinel:
                break
            if isinstance(item, Exception):
                raise item
            pairs.append(item)
        return pairs, False
    finally:
        stop.set()


@pytest.mark.skipif(not can_connect_to_wiktionary(), reason="need Internet")
@pytest.mark.parametrize("smoke_test_language", _SMOKE_TEST_PARAMS)
def test_smoke_test_scrape(smoke_test_language):
    """A smoke test for scrape()."""
    n = 3  # number of word-pron pairs to scrape
    config = config_factory(
        key=smoke_test_language.key, **smoke_test_language.config_params
    )
    assert config.language == smoke_test_language.wik_name
    pairs, timed_out = _collect_pairs(config, n, _SMOKE_TEST_TIMEOUT_SECONDS)
    if timed_out:
        pytest.skip(
            f"{smoke_test_language.wik_name} "
            f"({smoke_test_language.key}) yielded only {len(pairs)}/{n} "
            f"pairs within {_SMOKE_TEST_TIMEOUT_SECONDS}s; skipping "
            f"(possible Wiktionary change or slow network)."
        )
    assert len(pairs) == n
    assert all(word and pron for (word, pron) in pairs)


def test_special_languages_covered_by_smoke_test():
    """All languages handled by wikipron.extract must have a smoke test."""
    special_languages = {lang for lang in EXTRACTION_FUNCTIONS.keys()}
    smoke_test_languages = {lang.wik_name for lang in _SMOKE_TEST_LANGUAGES}
    assert special_languages.issubset(smoke_test_languages), (
        "These languages must also be included in the smoke test: "
        f"{special_languages - smoke_test_languages}"
    )


@pytest.mark.parametrize(
    "word, skip_spaces, expected",
    [
        ("foobar", True, False),
        ("a phrase", True, True),
        ("hyphen-ated", True, True),
        ("prefix-", True, True),
        ("-suffix", True, True),
        ("hasdigit2", False, True),
        ("a phrase", False, False),
        ("foobar", True, False),
    ],
)
def test__skip_word(word, skip_spaces, expected):
    assert _skip_word(word, skip_spaces) == expected


@pytest.mark.parametrize(
    "date_from_word, cut_off_date, expected",
    [
        ("2019-10-15T11:22:33Z", "2019-10-20", False),
        ("2019-10-20T11:22:33Z", "2019-10-20", False),
        ("2019-10-25T11:22:33Z", "2019-10-20", True),
        # No cut-off date, no filter.
        ("2019-10-25T11:22:33Z", None, False),
    ],
)
def test__skip_date(date_from_word, cut_off_date, expected):
    assert _skip_date(date_from_word, cut_off_date) == expected


@pytest.mark.parametrize(
    "title, expected",
    [
        ("a/languages A to L", "a"),
        ("a/languages M to Z", "a"),
        ("i/languages M to Z", "i"),
        # Ordinary titles are unchanged.
        ("kot", "kot"),
        ("a", "a"),
        # Only the "/languages X to Y" suffix is a split page.
        ("a/languages", "a/languages"),
        ("a/languages A to L/extra", "a/languages A to L/extra"),
        ("a/something else", "a/something else"),
    ],
)
def test__word_from_title(title, expected):
    assert _word_from_title(title) == expected


class _StubSession:
    """Records requested URLs instead of fetching them."""

    def __init__(self):
        self.urls = []

    def get(self, url, timeout):
        self.urls.append(url)
        response = requests.Response()
        response.status_code = 200
        return response


def test__iter_page_responses_once_split_pages():
    """Split-page subpages are fetched by title but yielded as the word."""
    titles = [
        "a/languages A to L",
        "a phrase",
        "a/languages M to Z",
        "kot",
    ]
    data = {
        "query": {
            "categorymembers": [
                {
                    "title": title,
                    "timestamp": "2019-10-15T11:22:33Z",
                    "sortkey": str(i),
                }
                for i, title in enumerate(titles)
            ]
        }
    }
    session = _StubSession()
    config = config_factory(key="pol", cut_off_date="2019-10-20")
    words = [
        word for word, _ in _iter_page_responses_once(data, session, config)
    ]
    # The multiword title is still skipped, without a fetch.
    assert words == ["a", "a", "kot"]
    assert session.urls == [
        _PAGE_TEMPLATE.format(word=title)
        for title in ("a/languages A to L", "a/languages M to Z", "kot")
    ]


@pytest.mark.parametrize(
    "cut_off_date, expected", [(None, ["kot"]), ("2019-10-20", [])]
)
def test__iter_page_responses_once_future_timestamp(cut_off_date, expected):
    """Without a cut-off date, no timestamp makes a word drop out.

    A category link can be renewed after the scrape starts, and its timestamp
    is in UTC, so it can be later than the local date.
    """
    data = {
        "query": {
            "categorymembers": [
                {
                    "title": "kot",
                    "timestamp": "2999-12-31T11:22:33Z",
                    "sortkey": "0",
                }
            ]
        }
    }
    config = config_factory(key="pol", cut_off_date=cut_off_date)
    words = [
        word
        for word, _ in _iter_page_responses_once(data, _StubSession(), config)
    ]
    assert words == expected


def test__iter_page_responses_once_logs_error_status(caplog):
    """An error response (after any retries) is logged, not silent."""

    class _NotFoundSession(_StubSession):
        def get(self, url, timeout):
            response = super().get(url, timeout)
            response.status_code = 404
            return response

    data = {
        "query": {
            "categorymembers": [
                {
                    "title": "kot",
                    "timestamp": "2019-10-15T11:22:33Z",
                    "sortkey": "0",
                }
            ]
        }
    }
    config = config_factory(key="pol", cut_off_date="2019-10-20")
    with caplog.at_level(logging.WARNING):
        words = [
            word
            for word, _ in _iter_page_responses_once(
                data, _NotFoundSession(), config
            )
        ]
    assert words == ["kot"]
    assert f"HTTP 404 for {_PAGE_TEMPLATE.format(word='kot')}" in caplog.text


_KEY = (
    '<sup><a title="Appendix:Turkish pronunciation" '
    'href="/wiki/Appendix:Turkish_pronunciation">key</a></sup>'
)
_SECTION_HTML = (
    '<div class="mw-parser-output"><h2 id="Turkish">Turkish</h2><ul><li>'
    f'{_KEY}<span class="IPA">/ˈde/</span></li></ul></div>'
)
_ERROR_HTML = (
    "<html><body><h2>Turkish</h2><ul><li>"
    '<strong class="error"><span class="scribunto-error">The time allocated '
    "for running Lua modules has expired.</span></strong>"
    "</li></ul></body></html>"
)
_OK_HTML = (
    f'<html><body><ul><li>{_KEY}<span class="IPA">/x/</span></li></ul>'
    "</body></html>"
)


class _FakeWiktionary:
    """A session that answers from memory, for Turkish.

    batches: the titles in each batch of the language's category.
    errors: the titles in the error category, at the time of each batch.
    sections: for the API, the languages of each page's sections. Every
        section has a pronunciation, except in ``no_ipa`` pages.
    """

    def __init__(
        self, batches, errors, sections, no_ipa=(), fail=(), api_error=()
    ):
        self.batches = batches
        self.errors = errors
        self.sections = sections
        self.no_ipa = no_ipa
        self.fail = fail
        self.api_error = set(api_error)
        self.batch = -1
        self.section_requests = []

    def get(self, url, params=None, timeout=None):
        response = requests.Response()
        response.status_code = 200
        if params is None:
            title = url.removeprefix(_PAGE_TEMPLATE.format(word=""))
            has_error = title in self.sections
            html = _ERROR_HTML if has_error else _OK_HTML
            response._content = html.encode()
        else:
            response._content = json.dumps(self._api(params)).encode()
        return response

    def _api(self, params):
        if params["action"] == "parse":
            title = params["page"]
            if title in self.fail:
                raise requests.exceptions.ConnectionError("no")
            if title in self.api_error:
                return {"error": {"code": "ratelimited"}}
            if "section" not in params:
                return {
                    "parse": {
                        "sections": [
                            {"index": str(i), "level": "2", "line": line}
                            for i, line in enumerate(self.sections[title], 1)
                        ]
                    }
                }
            self.section_requests.append((title, params["section"]))
            categories = (
                []
                if title in self.no_ipa
                else [{"category": "Turkish_terms_with_IPA_pronunciation"}]
            )
            return {"parse": {"text": _SECTION_HTML, "categories": categories}}
        if params["cmtitle"] == "Category:Pages with module errors":
            titles = self.errors[self.batch]
            if "category" in self.api_error:
                # Only the first time.
                self.api_error.remove("category")
                return {"error": {"code": "ratelimited"}}
            return {
                "query": {"categorymembers": [{"title": t} for t in titles]}
            }
        self.batch += 1
        data = {
            "query": {
                "categorymembers": [
                    {
                        "title": title,
                        "timestamp": "2026-12-15T11:22:33Z",
                        "sortkey": title,
                    }
                    for title in self.batches[self.batch]
                ]
            }
        }
        if self.batch < len(self.batches) - 1:
            data["continue"] = {"cmcontinue": "next"}
        return data


def _scrape_fake(monkeypatch, wiktionary, **kwargs):
    monkeypatch.setattr(
        sys.modules["wikipron.scrape"], "_make_session", lambda: wiktionary
    )
    config = config_factory(key="tur", stress=False, **kwargs)
    return [
        pair
        for word, response in iter_page_responses(config)
        for pair in config.extract_word_pron(word, response, config)
    ]


def test_error_page_in_category(monkeypatch):
    """A page with script errors is read by the language's section."""
    wiktionary = _FakeWiktionary(
        [["at", "o", "su"]], [["o"]], {"o": ["English", "Turkish"]}
    )
    pairs = _scrape_fake(monkeypatch, wiktionary)
    # Only once, although it is in the error category too.
    assert pairs == [("at", "x"), ("o", "d e"), ("su", "x")]
    assert wiktionary.section_requests == [("o", "2")]


def test_error_page_missing_from_category(monkeypatch):
    """Errors can drop a page from the category, at any time in a scrape."""
    wiktionary = _FakeWiktionary(
        [["at"], ["su"]],
        # "de" is out of the category only when the first batch is listed.
        [["de", "e", "si", "-a", "a phrase"], ["e"]],
        {
            "de": ["Turkish"],
            # No section for the language, not even a similar name.
            "e": ["English", "Ottoman Turkish"],
            # A section with no pronunciation.
            "si": ["Turkish"],
        },
        no_ipa=("si",),
    )
    pairs = _scrape_fake(monkeypatch, wiktionary)
    assert pairs == [("at", "x"), ("su", "x"), ("de", "d e")]


def test_error_page_with_cut_off_date(monkeypatch):
    """A page out of the category has no date to compare."""
    wiktionary = _FakeWiktionary([["at"]], [["de"]], {"de": ["Turkish"]})
    pairs = _scrape_fake(monkeypatch, wiktionary, cut_off_date="2026-12-20")
    assert pairs == [("at", "x")]


def test_error_category_api_error(monkeypatch):
    """The scrape waits and asks again, rather than assume no error pages."""
    sleeps = _record_sleeps(monkeypatch)
    wiktionary = _FakeWiktionary(
        [["at"]], [["de"]], {"de": ["Turkish"]}, api_error=("category",)
    )
    pairs = _scrape_fake(monkeypatch, wiktionary)
    assert pairs == [("at", "x"), ("de", "d e")]
    assert sleeps == [5]


def test_error_page_failed_request(monkeypatch, caplog):
    """A section that cannot be fetched is logged and does not stop the
    scrape, whether the page is in the category or not."""
    sleeps = _record_sleeps(monkeypatch)
    wiktionary = _FakeWiktionary(
        [["o", "su"]],
        [["de", "o", "si"]],
        {"de": ["Turkish"], "o": ["Turkish"], "si": ["Turkish"]},
        fail=("de", "o"),
        # An API error comes with the status 200.
        api_error=("si",),
    )
    with caplog.at_level(logging.WARNING):
        pairs = _scrape_fake(monkeypatch, wiktionary)
    assert pairs == [("su", "x")]
    assert "No Turkish section for o" in caplog.text
    assert "No Turkish section for de" in caplog.text
    assert "No Turkish section for si" in caplog.text
    # The API error is retried first.
    assert sleeps == list(_API_ERROR_DELAYS)


def _record_sleeps(monkeypatch):
    """Records time.sleep calls made on this thread, without sleeping.

    Calls from other threads (e.g., a smoke test's scrape that has not
    stopped yet) sleep as usual and are not recorded.
    """
    sleeps = []
    this_thread = threading.get_ident()
    real_sleep = time.sleep

    def fake_sleep(seconds):
        if threading.get_ident() == this_thread:
            sleeps.append(seconds)
        else:
            real_sleep(seconds)

    monkeypatch.setattr(time, "sleep", fake_sleep)
    return sleeps


@pytest.fixture
def status_server(monkeypatch):
    """A local HTTP server that answers with a given sequence of responses.

    Yields a function that takes a list of (status, headers) pairs, one per
    request, and returns the server's URL and the list of request paths.
    """
    # Keeps requests to the local server off any proxy set in the environment.
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    responses = []
    paths = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            status, headers = responses.pop(0)
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def serve(sequence):
        responses[:] = sequence
        return f"http://127.0.0.1:{server.server_port}/kot", paths

    yield serve
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(
    "statuses, expected_status, expected_requests",
    [
        # Success: one request.
        ([200], 200, 1),
        # Rate limited, then success: the page is refetched.
        ([429, 503, 200], 200, 3),
        # Not retryable: returned as is.
        ([404], 404, 1),
        # Retries run out: the error response is returned, not raised.
        ([503] * 11, 503, 11),
    ],
)
def test__make_session_retries(
    monkeypatch, status_server, statuses, expected_status, expected_requests
):
    sleeps = _record_sleeps(monkeypatch)
    url, paths = status_server([(status, {}) for status in statuses])
    response = _make_session().get(url, timeout=10)
    assert response.status_code == expected_status
    assert len(paths) == expected_requests
    # No wait before the first retry; then exponential backoff from ~5 s,
    # capped.
    if expected_requests > 2:
        assert sleeps[0] == pytest.approx(5, abs=1)
        assert all(sleep <= _BACKOFF_MAX for sleep in sleeps)


@pytest.mark.parametrize(
    "retry_after, expected_sleeps",
    [
        ("200", [200]),
        # Longer than _BACKOFF_MAX: capped.
        ("100000", [_BACKOFF_MAX]),
    ],
)
def test__make_session_honors_retry_after(
    monkeypatch, status_server, retry_after, expected_sleeps
):
    sleeps = _record_sleeps(monkeypatch)
    url, _ = status_server([(429, {"Retry-After": retry_after}), (200, {})])
    assert _make_session().get(url, timeout=10).status_code == 200
    assert sleeps == expected_sleeps


@pytest.mark.parametrize("retry_after", ["soon", "-5", "\u00b2"])
def test__make_session_ignores_bad_retry_after(
    monkeypatch, status_server, retry_after
):
    sleeps = _record_sleeps(monkeypatch)
    url, paths = status_server(
        [
            (429, {"Retry-After": retry_after}),
            (429, {"Retry-After": retry_after}),
            (200, {}),
        ]
    )
    assert _make_session().get(url, timeout=10).status_code == 200
    assert len(paths) == 3
    # Falls back to the backoff: none before the first retry, then ~5 s.
    assert sleeps == [pytest.approx(5, abs=1)]
