"""Tests for the English extractor's dialect handling.

The HTML is modeled on the live Wiktionary pages, trimmed to the pronunciation
lines: "me" and "scythe" as of 2026-12-09, the rest as of 2026-12-24.
"""

import pytest

from wikipron.extract.eng import extract_word_pron_eng

from .. import _offline_response, config_factory

_ENGLISH_IPA_KEY = (
    '<a href="/wiki/Wiktionary:International_Phonetic_Alphabet" '
    'title="Wiktionary:International Phonetic Alphabet">IPA</a>'
    '<sup>(<a href="/wiki/Appendix:English_pronunciation" '
    'title="Appendix:English pronunciation">key</a>)</sup>: '
)
_US = "US | General American"
_UK = "UK | Received Pronunciation"

# "me": a general line, then a line-initial "(some accents)" qualifier.
_ME_HTML = f"""
<ul>
  <li>{_ENGLISH_IPA_KEY}<span class="IPA nowrap">/miː/</span></li>
  <li><span class="ib-brac qualifier-brac">(</span><span
    class="ib-content qualifier-content"><span
    class="usage-label-accent">some accents</span></span><span
    class="ib-brac qualifier-brac">)</span>
    <a href="/wiki/Appendix:English_pronunciation"
    title="Appendix:English pronunciation">enPR</a>:
    <span class="AHD enPR">mā</span>,
    {_ENGLISH_IPA_KEY}<span class="IPA nowrap">/meɪ/</span></li>
</ul>
"""

# "scythe": one line, with the qualifier between the two prons.
_SCYTHE_HTML = f"""
<ul>
  <li>{_ENGLISH_IPA_KEY}<span class="IPA nowrap">/ˈsaɪð/</span>,
    <span class="ib-brac qualifier-brac">(</span><span
    class="ib-content qualifier-content">some accents</span><span
    class="ib-brac qualifier-brac">)</span>
    {_ENGLISH_IPA_KEY}<span class="IPA nowrap">/ˈsaɪθ/</span></li>
</ul>
"""


def _prons(html, word, dialect):
    config = config_factory(
        key="eng", stress=False, syllable_boundaries=False, dialect=dialect
    )
    response = _offline_response(html)
    return {p for _, p in extract_word_pron_eng(word, response, config)}


def test_me_skips_some_accents_in_dialect_scrapes():
    for dialect in (_US, _UK):
        prons = _prons(_ME_HTML, "me", dialect)
        assert "m e ɪ" not in prons
        assert "m iː" in prons
    # Without a dialect, every pron is kept.
    assert "m e ɪ" in _prons(_ME_HTML, "me", None)


def test_scythe_keeps_the_pron_before_a_mid_line_label():
    # The label covers only the prons after it on the line.
    for dialect in (_US, _UK):
        prons = _prons(_SCYTHE_HTML, "scythe", dialect)
        assert "s a ɪ ð" in prons
        assert "s a ɪ θ" not in prons


def _label(*links):
    """A label with one link for each of the given texts (or HTML)."""
    text = ", ".join(f'<a class="extiw" title="w:x">{t}</a>' for t in links)
    return (
        '<span class="ib-brac qualifier-brac">(</span>'
        '<span class="ib-content qualifier-content">'
        f'<span class="usage-label-accent">{text}</span></span>'
        '<span class="ib-brac qualifier-brac">)</span> '
    )


def _ipa(*prons):
    spans = ", ".join(f'<span class="IPA nowrap">{p}</span>' for p in prons)
    return _ENGLISH_IPA_KEY + spans


def _li(content, *nested):
    sub_list = f"<ul>{''.join(nested)}</ul>" if nested else ""
    return f"<li>{content}{sub_list}</li>"


# As on the live pages, the words of a lexical set are in <i> tags, and the
# "/æ/" of a label is an IPA span.
_WINE_WHINE = "<i>wine</i>–<i>whine</i> merger"
_TRAP_BATH = "<i>trap</i>–<i>bath</i> split"
_AE_RAISING = '<span class="IPA nowrap">/æ/</span> raising'

_SOUND_CHANGE_LINES = {
    "when": [
        _li(_label(_WINE_WHINE) + _ipa("/wɛn/")),
        _li(_label(f"without the {_WINE_WHINE}") + _ipa("/hwɛn/", "[ʍɛn]")),
        _li(_label("<i>pin</i>–<i>pen</i> merger") + _ipa("/-ɪn/")),
    ],
    "why": [
        _li(
            _label(_WINE_WHINE),
            _li(_ipa("/waɪ̯/", "[waɪ̯]")),
            _li(
                _label("/aɪ̯/-ungliding"),
                _li(_label("General South African") + _ipa("/waː/")),
                _li(_label("MLE") + _ipa("/wa̝ː/")),
            ),
        ),
        _li(
            _label(f"without the {_WINE_WHINE}"),
            _li(_ipa("/hwaɪ̯/", "[ʍaɪ̯]")),
            _li(_label("Scotland") + _ipa("/hwae̯/")),
        ),
    ],
    "white": [
        _li(_label(_WINE_WHINE) + _ipa("/ˈwaɪt/", "[ˈwaɪ̯t]")),
        _li(
            _label(f"without the {_WINE_WHINE}"),
            _li(_ipa("/ˈʍaɪt/")),
            _li(_label("Scotland") + _ipa("/ˈʍʌɪt/")),
        ),
    ],
    "better": [
        _li(
            _label("non-rhotic") + _ipa("/ˈbɛt.ə/"),
            _li(_label("Received Pronunciation") + _ipa("[ˈbɛtʰ.ə]")),
            _li(_label("Australia") + _ipa("[ˈbeɾ.ə]")),
        ),
        _li(
            _label("rhotic") + _ipa("/ˈbɛt.ɚ/"),
            _li(_label("General American", "Canada") + _ipa("[ˈbɛɾ.ɚ]")),
            _li(_label("Scotland") + _ipa("[ˈbɛʔ.ɚ]")),
        ),
    ],
    "easy": [
        _li(_label("happy-tensing") + _ipa("/ˈiːzi/", "[ˈɪi̯zɪi̯]")),
        _li(
            _label("without happy-tensing"),
            _li(
                _label("Scotland", "Northern Ireland")
                + _ipa("/ˈi.ze/", "/ˈiː.ze/")
            ),
        ),
    ],
    "singing": [
        _li(_label("ng-coalescence"), _li(_ipa("/ˈsɪŋɪŋ/", "[ˈsɪŋɪŋ]"))),
        _li(
            _label("without the ng-coalescence"),
            _li(_label("Northern England", "Midlands") + _ipa("/ˈsɪŋɡɪŋɡ/")),
        ),
    ],
    "cattle": [
        _li(_label("without t-flapping") + _ipa("/ˈkætəl/", "[ˈkʰætʰəl]")),
        _li(_label("t-flapping") + _ipa("/ˈkæɾəl/", "[ˈkʰæɾəl]")),
    ],
    "fancy": [
        _li(_label(f"without {_AE_RAISING}") + _ipa("/ˈfæn.si/")),
        _li(_label(_AE_RAISING) + _ipa("/ˈfeə̯n.si/", "/ˈfɛə̯n.si/")),
    ],
    # The raised variant is nested under the general line.
    "candle": [
        _li(
            _label(f"without {_AE_RAISING}") + _ipa("/ˈkæn.dəl/"),
            _li(_label(_AE_RAISING) + _ipa("/ˈkeə̯n.dəl/")),
        ),
    ],
    "path": [
        _li(
            _label(_TRAP_BATH) + _ipa("/pɑːθ/"),
            _li(_label("Received Pronunciation") + _ipa("[pʰɑːθ]")),
            _li(_label("South Asia") + _ipa("/pɑt̪ʰ/")),
        ),
        _li(
            _label(f"without the {_TRAP_BATH}") + _ipa("/pæθ/"),
            _li(_label("General American", "Canada") + _ipa("[pʰæθ]")),
        ),
        # "phonemic" is not part of the link.
        _li(
            _label(_AE_RAISING).replace("<a ", "phonemic <a ", 1)
            + _ipa("/pɛəθ/")
        ),
    ],
}


@pytest.mark.parametrize(
    "word, us, uk",
    [
        ("when", {"w ɛ n"}, {"w ɛ n"}),
        ("why", {"w a ɪ̯"}, {"w a ɪ̯"}),
        ("white", {"w a ɪ t"}, {"w a ɪ t"}),
        ("better", {"b ɛ t ɚ"}, {"b ɛ t ə"}),
        ("easy", {"iː z i"}, {"iː z i"}),
        ("singing", {"s ɪ ŋ ɪ ŋ"}, {"s ɪ ŋ ɪ ŋ"}),
        ("cattle", {"k æ t ə l"}, {"k æ t ə l"}),
        ("fancy", {"f æ n s i"}, {"f æ n s i"}),
        ("candle", {"k æ n d ə l"}, {"k æ n d ə l"}),
        ("path", {"p æ θ"}, {"p ɑː θ"}),
    ],
)
def test_sound_change_labels(word, us, uk):
    html = f"<ul>{''.join(_SOUND_CHANGE_LINES[word])}</ul>"
    assert _prons(html, word, _US) == us
    assert _prons(html, word, _UK) == uk


@pytest.mark.parametrize(
    "links, in_us, in_uk",
    [
        # Each link of a label counts.
        (("rhotic", _WINE_WHINE), True, False),
        ((_WINE_WHINE, "weak vowel merger"), True, True),
        ((_WINE_WHINE, "Scotland"), False, False),
        (("rhotic", "non-rhotic"), False, False),
        # A hyphen instead of the en dash.
        (("wine-whine merger",), True, True),
        # Not in the table.
        (("cot–caught merger",), False, False),
        (("t-flapping",), False, False),
        # A label naming the dialect keeps the line, as ever.
        (("US", "t-flapping"), True, False),
    ],
)
def test_sound_change_label_combinations(links, in_us, in_uk):
    html = f"<ul>{_li(_label(*links) + _ipa('/x/'))}</ul>"
    assert _prons(html, "x", _US) == ({"x"} if in_us else set())
    assert _prons(html, "x", _UK) == ({"x"} if in_uk else set())


def test_some_accents_with_sound_change_label():
    """A sound change does not exempt a line from the "some accents" filter,
    but a label naming the dialect does."""
    some_accents = '<span class="ib-content">some accents</span> '
    html = (
        "<ul>"
        + _li(_label(_WINE_WHINE), _li(some_accents + _ipa("/x/")))
        + _li(_label("US", "rhotic") + some_accents + _ipa("/y/"))
        + "</ul>"
    )
    assert _prons(html, "x", _US) == {"y"}
    assert _prons(html, "x", _UK) == set()


def test_labels_nested_in_dd():
    """A "some accents" label in a <dd> under a line does not cover the line,
    and an accent label there (e.g., of an audio clip) does not exempt the
    line from the "some accents" filter."""
    some_accents = '<span class="ib-content">some accents</span> '

    def dd(label):
        return f"<dl><dd>{label}Audio</dd></dl>"

    html = (
        "<ul>"
        + _li(_ipa("/x/") + dd(some_accents))
        + _li(
            _ipa("/y/") + f", {some_accents}" + _ipa("/z/") + dd(_label("US"))
        )
        + "</ul>"
    )
    for dialect in (_US, _UK):
        assert _prons(html, "x", dialect) == {"x", "y"}
