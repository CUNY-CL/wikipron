import logging

import pytest

from data.scrape.lib import codes

# Wiktionary language name -> Wiktionary language code, standing in for
# scraping each language's category page.
_WIKTIONARY_CODES = {
    "Chinese": "zh",
    "Cantonese": "yue",
    "Hokkien": "nan-hbl",
    "Klingon": "tlh",
    "Tundra Nenets": "yrk-tun",
    "Udmurt": "udm",
    "Welsh": "cy",
}


@pytest.fixture(autouse=True)
def fake_wiktionary_codes(monkeypatch):
    monkeypatch.setattr(
        codes,
        "_scrape_wiktionary_language_code",
        lambda title: _WIKTIONARY_CODES[title.replace("_", " ")],
    )


def _entry(wiktionary_name, wiktionary_code, **settings):
    return {
        "iso639_name": wiktionary_name,
        "wiktionary_code": wiktionary_code,
        "wiktionary_name": wiktionary_name,
        **settings,
    }


def test_adds_new_language():
    new, unmatched = codes._merge_languages({}, {"Udmurt": 1263})
    assert new == {
        "udm": {
            "iso639_name": "Udmurt",
            "wiktionary_code": "udm",
            "wiktionary_name": "Udmurt",
        }
    }
    assert unmatched == {}


def test_keeps_settings_of_existing_language():
    prev = {"cym": _entry("Welsh", "cy", dialect={"nw": "North Wales"})}
    new, _ = codes._merge_languages(prev, {"Welsh": 5000})
    assert new["cym"]["dialect"] == {"nw": "North Wales"}


def test_skips_small_and_excluded_languages():
    sizes = {"Udmurt": 99, "Klingon": 2137, "Translingual": 9999}
    new, unmatched = codes._merge_languages({}, sizes)
    assert new == {}
    assert unmatched == {}


def test_drops_existing_excluded_language():
    prev = {"epo": _entry("Esperanto", "eo"), "udm": _entry("Udmurt", "udm")}
    new, _ = codes._merge_languages(prev, {"Esperanto": 42460, "Udmurt": 1263})
    assert set(new) == {"udm"}


def test_keeps_varieties_sharing_a_category():
    prev = {
        "cmn": _entry("Mandarin", "cmn", dialect={"standard": "Standard"}),
        "nan": _entry("Min Nan", "nan", dialect={"hokkien": "Hokkien"}),
        "yue": _entry("Cantonese", "yue", dialect={"standard": "Standard"}),
    }
    # The per-variety categories are tiny or missing on Wiktionary; the
    # varieties are all scraped from "Chinese".
    sizes = {"Chinese": 183546, "Cantonese": 1515, "Mandarin": 32}
    new, unmatched = codes._merge_languages(prev, sizes)
    assert set(new) == {"cmn", "nan", "yue"}
    assert new["cmn"] == prev["cmn"]
    assert new["nan"] == prev["nan"]
    # Cantonese also has a category of its own, so its core settings are
    # refreshed, as for any other language.
    assert new["yue"] == {
        **prev["yue"],
        "iso639_name": "Yue Chinese",
    }
    assert unmatched == {}


def test_keeps_language_whose_wiktionary_code_has_no_iso639_match():
    prev = {"yrk": _entry("Tundra Nenets", "yrk", script={"cyrl": "C"})}
    new, unmatched = codes._merge_languages(prev, {"Tundra Nenets": 416})
    assert new == {
        "yrk": _entry("Tundra Nenets", "yrk-tun", script={"cyrl": "C"})
    }
    assert unmatched == {}


def test_lists_unhandled_language_as_unmatched():
    new, unmatched = codes._merge_languages({}, {"Hokkien": 159})
    assert new == {}
    assert unmatched == {"nan-hbl": {"wiktionary_name": "Hokkien"}}


def test_logs_dropped_language(caplog):
    prev = {"grn": _entry("Guaraní", "gn")}
    with caplog.at_level(logging.WARNING):
        new, _ = codes._merge_languages(prev, {})
    assert new == {}
    assert "Dropping 'grn' (Guaraní)" in caplog.text
