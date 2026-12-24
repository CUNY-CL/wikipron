import pytest

from wikipron.extract import EXTRACTION_FUNCTIONS
from wikipron.extract.core import (
    _expand_parens,
    _skip_parens,
    _skip_pron,
)
from wikipron.extract.default import extract_word_pron_default
from wikipron.extract.eng import extract_word_pron_eng
from wikipron.html_utils import HTMLResponse

from .. import _offline_response, config_factory


@pytest.mark.parametrize(
    "func",
    tuple(EXTRACTION_FUNCTIONS.values()) + (extract_word_pron_default,),
)
def test_extraction_functions_have_the_same_signature(func):
    expected_annotations = {
        "word": str,
        "request": HTMLResponse,
        "config": "Config",
        "return": "Iterator[WordPronPair]",
    }
    actual_annotations = func.__annotations__
    msg = f"{func.__qualname__}: unexpected function signature."
    assert expected_annotations == actual_annotations, msg


@pytest.mark.parametrize(
    "pron, iso639_key, skip_spaces, expected",
    [
        ("əbzɝvɚ", "eng", True, False),
        # GH-105: Dashed prons are skipped.
        ("ɑb-", "eng", True, True),
        # Spaces in Chinese prons are not skipped.
        ("ɕjɛ tu", "cmn", False, False),
        # Non-breaking spaces are not skipped.
        ("zinda ɡi", "per", False, False),
    ],
)
def test__skip_pron(pron, iso639_key, skip_spaces, expected):
    assert _skip_pron(pron, skip_spaces) == expected


@pytest.mark.parametrize(
    "pron, expected",
    [
        ("abc", "abc"),
        ("mɪskæɹəktəɹ(a)ɪzeɪʃən", "mɪskæɹəktəɹaɪzeɪʃən"),
        ("ən(d)iː", "əndiː"),
        ("a(b)c(d)e", "abcde"),
        ("(a)bc", "abc"),
        ("ab(c)", "abc"),
    ],
)
def test__skip_parens(pron, expected):
    assert _skip_parens(pron) == expected


@pytest.mark.parametrize(
    "pron, expected",
    [
        ("abc", ["abc"]),
        ("ən(d)iː", ["əndiː", "əniː"]),
        (
            "mɪskæɹəktəɹ(a)ɪzeɪʃən",
            [
                "mɪskæɹəktəɹaɪzeɪʃən",
                "mɪskæɹəktəɹɪzeɪʃən",
            ],
        ),
        (
            "a(b)c(d)e",
            ["abcde", "abce", "acde", "ace"],
        ),
        ("(a)bc", ["abc", "bc"]),
        ("ab(c)", ["abc", "ab"]),
        ("(a)(b)c", ["abc", "ac", "bc", "c"]),
    ],
)
def test__expand_parens(pron, expected):
    assert _expand_parens(pron) == expected


# A general pronunciation on an outer <li> with an accent variant nested in a
# sub-<li> (bus/cookie-type). The extractor must read only the line's own IPA
# (direct child), so the general /bʌs/ line does not also pull the nested
# /bʊs/. Under a US filter the nested non-US line is dropped entirely.
_GENERAL_OUTER_NESTED_ACCENT_HTML = """
<ul>
<li>
<sup><a title="Appendix:English pronunciation">key</a></sup>
<span class="IPA">/bʌs/</span>
<ul>
<li>
<span class="ib-content"><span class="usage-label-accent">
<a title="w:English language">Northern England</a>
</span></span>
<sup><a title="Appendix:English pronunciation">key</a></sup>
<span class="IPA">/bʊs/</span>
</li>
</ul>
</li>
</ul>
"""


@pytest.mark.parametrize(
    "extract_func", [extract_word_pron_default, extract_word_pron_eng]
)
def test_general_outer_extracts_own_ipa_only(extract_func):
    config = config_factory(key="en", dialect="US | General American")
    response = _offline_response(_GENERAL_OUTER_NESTED_ACCENT_HTML)
    prons = [pron for _, pron in extract_func("bus", response, config)]
    # Only the outer line's own IPA is read; the nested /bʊs/ (a non-US accent
    # variant) is neither pulled onto the general line nor selected on its own.
    assert prons == ["b ʌ s"]


def _ipa_key(language):
    return (
        '<a title="Wiktionary:International Phonetic Alphabet">IPA</a>'
        f'<sup>(<a title="Appendix:{language} pronunciation">key</a>)</sup>: '
    )


def _qualifier(content):
    return (
        '<span class="ib-brac qualifier-brac">(</span>'
        f'<span class="ib-content qualifier-content">{content}</span>'
        '<span class="ib-brac qualifier-brac">)</span> '
    )


# Modeled on the live Wiktionary page for Old Irish "Ulod" (2026-12-06): the
# narrow variants sit in nested sub-<li>s with a plain-text qualifier but no
# "key" link, so they are never matched on their own line and must be read
# with the enclosing line.
_OLD_IRISH_NESTED_NARROW_HTML = f"""
<ul><li>{_ipa_key("Old Irish")}<span class="IPA nowrap">/ˈu.luð/</span>
<ul>
<li>{_qualifier("McCone 1996")}<span class="IPA nowrap">[ˈu.luð]</span></li>
<li>{_qualifier("Griffith 2016")}<span class="IPA nowrap">[ˈu.løð]</span></li>
</ul></li></ul>
"""


def test_nested_sub_li_without_key_is_extracted():
    config = config_factory(key="sga", narrow=True)
    response = _offline_response(_OLD_IRISH_NESTED_NARROW_HTML)
    prons = [p for _, p in extract_word_pron_default("Ulod", response, config)]
    assert prons == ["ˈu . l u ð", "ˈu . l ø ð"]


# Modeled on the live Wiktionary page for Egyptian "ꜥꜣ" (2026-12-06): a
# second pron on the same line, inside a qualifier span.
_EGYPTIAN_INLINE_QUALIFIER_HTML = f"""
<ul><li>{_ipa_key("Egyptian")}<span class="IPA nowrap">/ʕaʔ/</span>
<span class="qualifier-content">, later dialectally {_ipa_key("Egyptian")}
<span class="IPA nowrap">/ʕoʔ/</span></span></li></ul>
"""


def test_ipa_inside_span_on_the_line_is_extracted():
    config = config_factory(key="egy")
    response = _offline_response(_EGYPTIAN_INLINE_QUALIFIER_HTML)
    prons = [p for _, p in extract_word_pron_default("ꜥꜣ", response, config)]
    assert prons == ["ʕ a ʔ", "ʕ o ʔ"]


# Modeled on the live Wiktionary page for English "plant" (2026-12-06): IPA
# inside an accent label ("without /æ/ raising") is not a pron of the word.
# Likewise for IPA in a plain qualifier, as in Sicilian "jiri" ("when
# preceded by /n/").
_IPA_IN_LABELS_HTML = f"""
<ul>
<li><span class="ib-brac qualifier-brac">(</span><span
class="ib-content qualifier-content"><span class="usage-label-accent"><a
title="w:American English">US</a>, <a title="w:/æ/ raising">without
<span class="IPA nowrap">/æ/</span> raising</a></span></span><span
class="ib-brac qualifier-brac">)</span> {_ipa_key("English")}<span
class="IPA nowrap">/plænt/</span></li>
<li>{_ipa_key("English")}<span class="IPA nowrap">/plant/</span>,
{_qualifier('when preceded by <span class="IPA nowrap">/n/</span>')}
<span class="IPA nowrap">/blant/</span></li>
</ul>
"""


@pytest.mark.parametrize(
    "extract_func", [extract_word_pron_default, extract_word_pron_eng]
)
def test_ipa_inside_labels_is_not_extracted(extract_func):
    config = config_factory(key="en")
    response = _offline_response(_IPA_IN_LABELS_HTML)
    prons = [p for _, p in extract_func("plant", response, config)]
    assert prons == ["p l æ n t", "p l a n t", "b l a n t"]


# A nested sub-<li> with a linked accent label but no "key" link is a
# variant for another accent, so it is not read with the enclosing line.
_NESTED_ACCENT_WITHOUT_KEY_HTML = f"""
<ul><li>{_ipa_key("English")}<span class="IPA nowrap">/bʌs/</span>
<ul><li><span class="ib-content"><span class="usage-label-accent"><a
title="w:English language">Northern England</a></span></span>
<span class="IPA nowrap">/bʊs/</span></li></ul></li></ul>
"""


@pytest.mark.parametrize(
    "extract_func", [extract_word_pron_default, extract_word_pron_eng]
)
def test_nested_accent_sub_li_without_key_is_not_extracted(extract_func):
    config = config_factory(key="en")
    response = _offline_response(_NESTED_ACCENT_WITHOUT_KEY_HTML)
    prons = [p for _, p in extract_func("bus", response, config)]
    assert prons == ["b ʌ s"]
