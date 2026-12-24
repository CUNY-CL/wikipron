"""Tests for the English extractor's "some accents" filter.

The HTML is modeled on the live Wiktionary pages for "me" and "scythe"
(2026-12-09), trimmed to the pronunciation lines.
"""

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
