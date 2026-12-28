import logging
import random
import re
import time
import unicodedata
from importlib.metadata import version

from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import InvalidHeader
from urllib3.response import BaseHTTPResponse
from urllib3.util.retry import Retry

from wikipron.config import Config
from wikipron.html_utils import HTMLResponse
from wikipron.typing import Iterator, WordPronPair

# Queries for the MediaWiki backend.
# Documentation here: https://www.mediawiki.org/wiki/API:Categorymembers
_CATEGORY_TEMPLATE = "Category:{language} terms with IPA pronunciation"
# Selects the content on the page.
_PAGE_TEMPLATE = "https://en.wiktionary.org/wiki/{word}"
_API_URL = "https://en.wiktionary.org/w/api.php"
# Wiktionary gives a page 10 seconds to run its scripts. On a very large page
# (e.g., "de", "o"), that can run out partway. The sections after that point
# then have error messages instead of pronunciations, and the page drops out
# of their categories until a later rendering succeeds. Wiktionary lists such
# pages in _ERROR_CATEGORY. The sections are fine when rendered one by one
# (see _fetch_section).
_ERROR_CATEGORY = "Category:Pages with module errors"
# The class of the error messages in the page's HTML.
_ERROR_MARKER = b"scribunto-error"
# Titles of per-language subpages of a split page, e.g.,
# "a/languages A to L" (see _word_from_title).
_SPLIT_PAGE_REGEX = re.compile(r"(?P<word>.+)/languages [A-Z] to [A-Z]")
# Http headers for api call
HTTP_HEADERS = {
    "User-Agent": (
        f"WikiPron/{version('wikipron')} "
        "(https://github.com/CUNY-CL/wikipron) "
        f"requests/{requests.__version__}"
    ),
}

# Exponential backoff parameters. The category loop in iter_page_responses,
# which restarts after a request fails for good (e.g., retries ran out on
# connection errors), waits min(BASE * 2^retries + random(0, 1), MAX). For
# the per-request retries, see _RETRY.
_BACKOFF_BASE = 5  # seconds
_BACKOFF_MAX = 300  # seconds
# Waits after an API error (see _query_api).
_API_ERROR_DELAYS = (5, 30, 120)  # seconds


class _Retry(Retry):
    """Falls back to the backoff on an unparsable Retry-After header.

    Plain Retry raises InvalidHeader on such a header (e.g., "soon"), which
    the scrape loop does not catch, so the scrape would crash.
    """

    def get_retry_after(self, response: BaseHTTPResponse) -> float | None:
        try:
            return super().get_retry_after(response)
        except InvalidHeader:
            return None


# Retries for each HTTP request (page fetches and category queries) on
# connection errors, timeouts, rate limiting (429), and transient server
# errors (5xx). An error response (e.g., 429 when Wiktionary rate-limits the
# scraper) is an HTML page with no pronunciations, so without retrying, the
# word would be silently dropped. urllib3 retries the first time at once,
# then after about 5, 10, 20, ... seconds (plus up to 1 second of jitter),
# up to MAX. A Retry-After header replaces the backoff and is also capped at
# MAX. When retries run out on an error status, the error response is
# returned, not raised (see _iter_page_responses_once).
_RETRY = _Retry(
    total=10,
    status_forcelist=(429, 500, 502, 503, 504),
    backoff_factor=_BACKOFF_BASE / 2,
    backoff_jitter=1.0,
    backoff_max=_BACKOFF_MAX,
    retry_after_max=_BACKOFF_MAX,
    raise_on_status=False,
)


def _make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(HTTP_HEADERS)
    adapter = HTTPAdapter(max_retries=_RETRY)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _skip_word(word: str, skip_spaces: bool) -> bool:
    # Skips reconstructions.
    if word.startswith("*"):
        return True
    # Skips multiword examples.
    if skip_spaces and (" " in word or "\u00a0" in word):
        return True
    # Skips examples containing a dash.
    if "-" in word:
        return True
    # Skips examples containing digits.
    if re.search(r"\d", word):
        return True
    return False


def _skip_date(date_from_word: str, cut_off_date: str | None) -> bool:
    # The timestamp is of the category link, not of the page or its
    # pronunciation. Wiktionary can renew it at any time, and often does so
    # for very large pages (e.g., "de"), so there is no filter by default.
    if cut_off_date is None:
        return False
    # The timestamp carries a time, but we only care about the date from
    # YYYY-MM-DD (first 10 characters).
    return date_from_word[:10] > cut_off_date


def _word_from_title(title: str) -> str:
    """Maps a category member's page title to the word it is an entry for.

    Wiktionary splits a few very large pages (e.g., "a", "i") by language
    into subpages titled "a/languages A to L", "a/languages M to Z", etc.,
    and the language categories list those subpage titles. For such a
    subpage, the word is the part before "/languages"; any other title is
    the word itself.
    """
    match = _SPLIT_PAGE_REGEX.fullmatch(title)
    return match.group("word") if match else title


class _APIError(requests.exceptions.RequestException):
    """An error that the API reports in the body of a 200 response."""


def _query_api(
    params: dict[str, str], session: requests.Session
) -> dict[str, Any]:
    # The session retries on an error status, but not on an API error (e.g.,
    # "ratelimited"), so this does.
    for delay in (*_API_ERROR_DELAYS, None):
        data = session.get(_API_URL, params=params, timeout=60).json()
        if "error" not in data:
            return data
        # The page is gone.
        if delay is None or data["error"].get("code") == "missingtitle":
            break
        time.sleep(delay)
    raise _APIError(data["error"])


def _error_page_titles(session: requests.Session) -> set[str]:
    """Titles of the entries that Wiktionary lists as having script errors."""
    data = _query_api(
        {
            "action": "query",
            "format": "json",
            "list": "categorymembers",
            "cmtitle": _ERROR_CATEGORY,
            "cmnamespace": "0",
            "cmlimit": "500",
        },
        session,
    )
    if "continue" in data:
        # Usually about ten pages. Far more means that a script used all over
        # Wiktionary is broken.
        logging.warning("Over 500 pages in %r", _ERROR_CATEGORY)
    return {member["title"] for member in data["query"]["categorymembers"]}


def _fetch_section(
    title: str, language: str, session: requests.Session
) -> HTMLResponse | None:
    """Fetches only the language's section of a page.

    Returns None if the page has no section for the language, or if the
    section has no IPA pronunciation, i.e., would not put the page in the
    language's category.
    """
    params = {
        "action": "parse",
        "format": "json",
        "formatversion": "2",
        "page": title,
    }
    data = _query_api({**params, "prop": "sections"}, session)
    indexes = [
        section["index"]
        for section in data["parse"]["sections"]
        if section["level"] == "2" and section["line"] == language
    ]
    if not indexes:
        return None
    data = _query_api(
        {**params, "prop": "text|categories", "section": indexes[0]}, session
    )
    section = data["parse"]
    category = _CATEGORY_TEMPLATE.format(language=language)
    if not any(
        f"Category:{c['category']}".replace("_", " ") == category
        for c in section["categories"]
    ):
        return None
    return HTMLResponse.from_text(section["text"])


def _section_of_error_page(
    title: str, session: requests.Session, config: Config
) -> HTMLResponse | None:
    """The config's language section of a page with script errors, or None.

    A failed request does not raise, because it has already been retried. It
    is logged, so that the possible drop of the word is visible.
    """
    language = _language_name_for_scraping(config.language)
    try:
        section = _fetch_section(title, language, session)
    except requests.exceptions.RequestException as e:
        logging.warning("No %s section for %s: %s", language, title, e)
        return None
    if section:
        logging.info("Page with script errors, by section: %s", title)
    return section


def _iter_missing_error_pages(
    titles: list[str], session: requests.Session, config: Config
) -> "Iterator[tuple[str, HTMLResponse]]":
    """Yields the entries that script errors keep out of the category."""
    for title in titles:
        word = _word_from_title(title)
        if _skip_word(word, config.skip_spaces_word):
            continue
        section = _section_of_error_page(title, session, config)
        if section:
            yield word, section


def _iter_page_responses_once(
    data, session: requests.Session, config: Config
) -> "Iterator[tuple[str, HTMLResponse]]":
    for member in data["query"]["categorymembers"]:
        title = member["title"]
        word = _word_from_title(title)
        timestamp = member["timestamp"]
        config.restart_key = member["sortkey"]
        if _skip_word(word, config.skip_spaces_word) or _skip_date(
            timestamp, config.cut_off_date
        ):
            continue
        # Fetches the page by its title (or the subpage, for a split page).
        url = _PAGE_TEMPLATE.format(word=title)
        response = session.get(url, timeout=10)
        # An error response (after retries, if retryable) has no
        # pronunciations, so the word is dropped; logs it so that the drop is
        # visible.
        if response.status_code >= 400:
            logging.warning("HTTP %d for %s", response.status_code, url)
        elif _ERROR_MARKER in (response.content or b""):
            section = _section_of_error_page(title, session, config)
            if section:
                yield word, section
                continue
        yield word, HTMLResponse(response)


# All living + dead Chinese varieties whose pronunciations are scraped
# from the unified Chinese-character pages, and whose Wiktionary
# category for scraping is therefore "Chinese terms with IPA
# pronunciation" (the macrolanguage). One walk over that category feeds
# every variety's TSV.
_CHINESE_VARIETY_NAMES = frozenset(
    {
        "Cantonese",
        "Eastern Min",
        "Gan",
        "Hakka",
        "Jin",
        "Leizhou Min",
        "Mandarin",
        "Middle Chinese",
        "Min Nan",
        "Northern Min",
        "Old Chinese",
        "Puxian Min",
        "Southern Pinghua",
        "Wu",
        "Xiang",
    }
)


def _language_name_for_scraping(language):
    """Handle cases where X is under a "macrolanguage" on Wiktionary.

    So far, only the Chinese languages necessitate this helper function.
    We'll keep this function as simple as possible, until it becomes too
    complicated and requires refactoring.
    """
    if language in _CHINESE_VARIETY_NAMES:
        return "Chinese"
    return language


def iter_page_responses(
    config: Config,
) -> "Iterator[tuple[str, HTMLResponse]]":
    """Yield (word, HTMLResponse) for each candidate word.

    The word is normally the page title, but for a per-language subpage of a
    split page (e.g., "a/languages A to L"), it is the entry word ("a"),
    while the response is the subpage's.

    For a page with script errors, the response is of the language's section
    alone. If the errors keep the page out of the language's category, it
    comes after all the others (see _ERROR_CATEGORY). With a cut-off date, such
    a page is left out, since it has no category link to tell the date from.

    Handles MediaWiki category pagination, exponential backoff on
    transient errors, per-word skip filters, and ``restart_key``
    bookkeeping. Does NOT run any extractor — callers convert each
    HTMLResponse into (word, pron) pairs themselves (typically by
    calling ``config.extract_word_pron``).

    Only the language/cut-off-date/skip-spaces-word settings
    on ``config`` are consulted; ``narrow``, ``dialect``, and
    ``ipa_regex`` are not.
    """
    category = _CATEGORY_TEMPLATE.format(
        language=_language_name_for_scraping(config.language)
    )
    requests_params: dict[str, Any] = {
        "action": "query",
        "format": "json",
        "list": "categorymembers",
        "cmtitle": category,
        "cmlimit": "500",
        "cmprop": "ids|title|timestamp|sortkey",
    }
    session = _make_session()
    retries = 0
    seen: set[str] = set()
    error_titles: set[str] = set()
    while True:
        try:
            data = session.get(
                _API_URL,
                params=requests_params,
                timeout=30,
            ).json()
            # A page can drop out of the category, and come back, at any time
            # during a scrape. So this checks for error pages along with each
            # batch, not just once.
            if config.cut_off_date is None:
                error_titles |= _error_page_titles(session)
            seen.update(m["title"] for m in data["query"]["categorymembers"])
            yield from _iter_page_responses_once(data, session, config)
            retries = 0
            if "continue" not in data:
                break
            continue_code = data["continue"]["cmcontinue"]
            # "cmstarthexsortkey" reset so as to avoid competition
            # with "continue_code".
            requests_params.update(
                {"cmcontinue": continue_code, "cmstarthexsortkey": None}
            )
        except (
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
            requests.exceptions.JSONDecodeError,
            _APIError,
        ):
            requests_params.update({"cmstarthexsortkey": config.restart_key})
            delay = min(
                _BACKOFF_BASE * (2**retries) + random.uniform(0, 1),
                _BACKOFF_MAX,
            )
            time.sleep(delay)
            retries += 1
    yield from _iter_missing_error_pages(
        sorted(error_titles - seen), session, config
    )


def scrape(config: Config) -> Iterator[WordPronPair]:
    """Scrapes with a given configuration."""
    for title, request in iter_page_responses(config):
        for word, pron in config.extract_word_pron(title, request, config):
            # Pronunciation processing is done in NFD-space;
            # we convert back to NFC afterwards.
            yield word, unicodedata.normalize("NFC", pron)
