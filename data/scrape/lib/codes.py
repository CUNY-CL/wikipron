#!/usr/bin/env python
"""Identifies all languages with over 100 IPA entries on Wiktionary.

This is a tool for scraping all languages with over 100 entries from:

https://en.wiktionary.org/wiki/Category:Terms_with_IPA_pronunciation_by_language

For each language it grabs the language name and ISO 639 language code
that Wiktionary uses in order to determine the appropriate ISO 639-3 code.
A dictionary containing this data is created and converted
to a JSON file (languages.json). Config settings for languages already in
languages.json are transferred to the new languages dictionary being created.

New languages that are added through this process and output to languages.json
require further processing before being imported by scrape_and_write.py:

* Casefolding must be specified
* Dialect or script information may also be specified
"""

import collections
import logging
import json
import os
import random
import re
import time
from typing import Any


import iso639
import requests

import wikipron
from wikipron.html_utils import HTMLResponse
from wikipron.scrape import HTTP_HEADERS, _language_name_for_scraping

LIB_DIRECTORY = os.path.dirname(os.path.realpath(__file__))
LANGUAGES_PATH = os.path.join(LIB_DIRECTORY, "languages.json")
COMMON_CHARS_PATH = os.path.join(LIB_DIRECTORY, "common_chars.json")
GLOBAL_COMMON_CHARS_PATH = os.path.join(
    LIB_DIRECTORY, "global_common_chars.json"
)
UNMATCHED_LANGUAGES_PATH = os.path.join(
    LIB_DIRECTORY, "unmatched_languages.json"
)
SCRAPE_DIRECTORY = os.path.dirname(LIB_DIRECTORY)
LANGUAGES_SUMMARY_PATH = os.path.join(SCRAPE_DIRECTORY, "summary.tsv")
LOGGING_PATH = os.path.join(SCRAPE_DIRECTORY, "scraping.log")
PHONES_DIRECTORY = os.path.join(
    os.path.dirname(SCRAPE_DIRECTORY), "phones/phones"
)
URL = "https://en.wiktionary.org/w/api.php"

# Wiktionary languages deliberately left out of languages.json.
_EXCLUDED_LANGUAGES = frozenset(
    {
        "Translingual",
        # Constructed languages.
        "Esperanto",
        "Ido",
        "Interlingua",
        "Klingon",
        "Lingua Franca Nova",
        "Lojban",
        "Quenya",
        "Toki Pona",
        "Volapük",
    }
)

# Bounded exponential backoff for transient Wiktionary API errors.
# Delay formula: min(BASE * 2^retries + random(0, 1), MAX).
_MAX_RETRIES = 5
_BACKOFF_BASE = 1  # seconds
_BACKOFF_MAX = 30  # seconds


def _get_json(
    session: requests.Session, params: dict[str, str]
) -> dict[str, Any]:
    """GET the MediaWiki API and return decoded JSON, with retries.

    Wiktionary occasionally responds with an empty body or a non-JSON
    error page (e.g. when momentarily rate-limited), which makes
    ``.json()`` raise ``JSONDecodeError``. Retry a bounded number of
    times with exponential backoff; on the final attempt any error
    propagates to the caller.
    """
    for retry in range(_MAX_RETRIES):
        try:
            return session.get(URL, params=params, timeout=30).json()
        except (
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
            requests.exceptions.JSONDecodeError,
        ):
            delay = min(
                _BACKOFF_BASE * (2**retry) + random.uniform(0, 1),
                _BACKOFF_MAX,
            )
            time.sleep(delay)
    return session.get(URL, params=params, timeout=30).json()


def _get_language_categories() -> list[str]:
    """Get the list of language categories from Wiktionary.

    A category looks like "Category:Bengali terms with IPA pronunciation".

    Reference:
    https://en.wiktionary.org/w/index.php?title=Category:Terms_with_IPA_pronunciation_by_language
    """
    requests_params = {
        "action": "query",
        "format": "json",
        "list": "categorymembers",
        "cmtitle": "Category:Terms with IPA pronunciation by language",
        "cmlimit": "500",
    }
    session = requests.Session()
    session.headers.update(HTTP_HEADERS)
    language_categories = []
    while True:
        data = _get_json(session, requests_params)
        for member in data["query"]["categorymembers"]:
            category = member["title"]
            language_categories.append(category)
        if "continue" not in data:
            break
        continue_code = data["continue"]["cmcontinue"]
        requests_params.update({"cmcontinue": continue_code})
    return language_categories


def _get_language_sizes(categories: list[str]) -> dict[str, int]:
    """Get the map from a language to its number of pronunciation entries."""
    session = requests.Session()
    session.headers.update(HTTP_HEADERS)
    language_sizes = {}
    # MediaWiki API can retrieve sizes for multiple categories at a time,
    # but would complain about too many language categories for each API call.
    chunk_size = 50
    for start in range(0, len(categories), chunk_size):
        end = start + chunk_size
        requests_params = {
            "action": "query",
            "format": "json",
            "prop": "categoryinfo",
            "titles": "|".join(categories[start:end]),
        }
        data = _get_json(session, requests_params)
        for page in data["query"]["pages"].values():
            size = page["categoryinfo"]["size"]
            language_search = re.search(
                r"Category:(.+?) terms with IPA pronunciation", page["title"]
            )
            if not language_search:
                logging.warning(
                    "Could not extract language from title: %s", page["title"]
                )
                continue
            language = language_search.group(1)
            language_sizes[language] = size
    return language_sizes


def _scrape_wiktionary_language_code(lang_title: str) -> str:
    """Extracts Wiktionary language code from language page."""
    # Perhaps a bit overdetermined.
    lang_code_selector = """
    //tbody
        /tr[@class = "language-category-data"]
            /following-sibling::tr[
                th
                    /a[@title = "Wiktionary:Languages"]
            ]//td
                /code
    """
    session = requests.Session()
    session.headers.update(HTTP_HEADERS)
    response = session.get(
        f"https://en.wiktionary.org/wiki/Category:{lang_title}_language",
        timeout=10,
    )
    page = HTMLResponse(response)
    return page.html.xpath(lang_code_selector)[0].text


def _check_language_code_against_wiki(
    language_code: str, language: str
) -> None:
    """Checks if WikiPron can handle the assigned ISO language code."""
    try:
        language_inferred = wikipron.Config(key=language_code).language
    except ValueError:
        logging.warning("WikiPron cannot handle %r", language)
    else:
        if language_inferred != language:
            logging.warning(
                "WikiPron resolves the key %r to %r "
                "listed as %r on Wiktionary",
                language_code,
                language_inferred,
                language,
            )


def _merge_languages(
    prev_languages: dict[str, dict[str, Any]],
    sizes: dict[str, int],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, str]]]:
    """Builds the new languages.json and unmatched_languages.json contents."""
    new_languages: dict[str, dict[str, Any]] = {}
    unmatched_languages: dict[str, dict[str, str]] = {}
    prev_code_by_name = {
        settings["wiktionary_name"]: code
        for code, settings in prev_languages.items()
    }
    # Entries scraped from another language's category, e.g., the Chinese
    # varieties, which Wiktionary files under "Chinese".
    varieties_by_category = collections.defaultdict(list)
    for code, settings in prev_languages.items():
        category = _language_name_for_scraping(settings["wiktionary_name"])
        if category != settings["wiktionary_name"]:
            varieties_by_category[category].append(code)
    for wiktionary_name, size in sizes.items():
        if wiktionary_name in _EXCLUDED_LANGUAGES:
            continue
        if size >= 100:
            if wiktionary_name in varieties_by_category:
                # Keeps the varieties, instead of adding the category itself
                # as a language (e.g., "zho" for "Chinese").
                for code in varieties_by_category[wiktionary_name]:
                    new_languages.setdefault(code, prev_languages[code])
                continue
            wiktionary_code = _scrape_wiktionary_language_code(
                wiktionary_name.replace(" ", "_")
            )
            try:
                iso639_lang = iso639.Language.match(wiktionary_code)
            except iso639.language.LanguageNotFoundError:
                iso639_lang = None
            if iso639_lang is None:
                prev_code = prev_code_by_name.get(wiktionary_name)
                if prev_code is not None:
                    # Wiktionary has moved this language to a code with no
                    # ISO 639 match (e.g., "yrk-tun" for Tundra Nenets), but
                    # we still handle it under its ISO 639 code.
                    new_languages[prev_code] = {
                        **prev_languages[prev_code],
                        "wiktionary_code": wiktionary_code,
                    }
                    continue
                unmatched_languages[wiktionary_code] = {
                    "wiktionary_name": wiktionary_name
                }
                logging.warning(
                    "Could not find language with code %s", wiktionary_code
                )
                continue
            iso639_code = iso639_lang.part3
            iso639_name = iso639_lang.name
            core_settings = {
                "iso639_name": iso639_name,
                "wiktionary_name": wiktionary_name,
                "wiktionary_code": wiktionary_code,
            }
            if iso639_code in prev_languages:
                # Imposes the potentially updated values on old values.
                # Retains previous non-core settings.
                new_languages[iso639_code] = {
                    **prev_languages[iso639_code],
                    **core_settings,
                }
            else:
                # Adds previously unseen language.
                new_languages[iso639_code] = {
                    **core_settings,
                }
            _check_language_code_against_wiki(iso639_code, wiktionary_name)
    for code in sorted(set(prev_languages) - set(new_languages)):
        logging.warning(
            "Dropping %r (%s)", code, prev_languages[code]["wiktionary_name"]
        )
    return new_languages, unmatched_languages


def main() -> None:
    with open(LANGUAGES_PATH, "r", encoding="utf-8") as lang_source:
        prev_languages = json.load(lang_source)
    categories = _get_language_categories()
    sizes = _get_language_sizes(categories)
    new_languages, unmatched_languages = _merge_languages(
        prev_languages, sizes
    )
    dump_kwargs = {"indent": 4, "ensure_ascii": False, "sort_keys": True}
    with open(LANGUAGES_PATH, "w", encoding="utf-8") as sink:
        json.dump(new_languages, sink, **dump_kwargs)  # type: ignore[arg-type]
        sink.write("\n")
    with open(UNMATCHED_LANGUAGES_PATH, "w", encoding="utf-8") as sink:
        json.dump(unmatched_languages, sink, **dump_kwargs)  # type: ignore[arg-type]  # noqa: E501
        sink.write("\n")


if __name__ == "__main__":
    logging.basicConfig(
        format="%(filename)s %(levelname)s: %(message)s", level="WARNING"
    )
    main()
