"""Word and pron extraction for English.

English uses the default selection of pronunciation lines, with two English-
only rewrites of the prons (``r`` -> ``ɹ``, final ``əɹ`` -> ``ɚ``) and one
filter for dialect scrapes: prons labeled "some accents" are skipped.
Wiktionary renders that label as plain text, with no link. The dialect
selector's "no accent" fallback (see ``config.py``) keeps any line without an
accent link (see ``NON_ACCENT_LINKS`` and ``SOUND_CHANGE_LINKS``), so it would
put these prons in every dialect's file. For ``me``, for example:

    <li>
        (<span class="ib-content qualifier-content">
            <span class="usage-label-accent">some accents</span>
        </span>)
        enPR: <span class="AHD enPR">mā</span>,
        IPA(key): <span class="IPA">/meɪ/</span>
    </li>

Without this filter, ``m e ɪ`` ends up in the US file next to ``m i``. The
label means the pron is not the dialect's general one.

The label covers the prons after it on its line. It usually starts the line
(``me``), so the whole line goes. It can also sit mid-line, before a second
template, e.g. ``scythe``: "/ˈsaɪð/, (some accents) /ˈsaɪθ/". Then the prons
before it are kept. A label on an enclosing ``<li>`` covers the whole line.
One on a nested sub-``<li>`` does not cover the outer line.

A line that also has an accent link (e.g., "US") or a plain-text label naming
the dialect, or sits under one, was kept because of that label, so all of it
is kept. Scrapes without a dialect keep every pron.
"""

import functools
import itertools
import re
import typing

from wikipron.html_utils import Element, HTMLResponse

from wikipron.extract.core import linked_label, sound_change_links
from wikipron.extract.default import IPA_XPATH_SELECTOR, yield_pron

if typing.TYPE_CHECKING:
    from wikipron.config import Config
    from wikipron.typing import Iterator, WordPronPair


# Matches both renderings: the qualifier ("(some accents) enPR: ..."), where
# the ib-content span wraps a usage-label-accent span, and the accent label
# ({{a|some accents}}), where the ib-content span holds the text itself.
_SOME_ACCENTS_LABEL = (
    'span[contains(@class, "ib-content")]'
    '[normalize-space() = "some accents"]'
)
# Substrings of the link texts of English labels that name a variant found in
# both UK and US English rather than an accent: a stressed/unstressed or
# strong/weak form, or the weak vowel merger/distinction. Wiktionary links
# these to Wikipedia just as it links accent names ("US" -> American
# English), with the same classes, so only the text tells them apart. A line
# whose only linked labels are these has no accent, so config.py's "no
# accent" fallback keeps it for every dialect: e.g. "be" has a "(stressed
# form) /ˈbiː/" line. A label that also links an accent ("Received
# Pronunciation, stressed form") still counts as an accent label.
#
# Labels that name a sound change are not neutral like these, because some
# imply a region. They are in SOUND_CHANGE_LINKS instead.
NON_ACCENT_LINKS = (
    "weak vowel",
    "stressed form",
    "strong form",
    "weak form",
)
# Whole link texts of labels that name a sound change, by the dialects whose
# standard form has it. Wiktionary often labels a line only with a sound
# change, and links it just like an accent: "when" has "(wine–whine merger)
# /wɛn/" and "(without the wine–whine merger) /hwɛn/", and no line for the US
# or the UK. A line is kept for a dialect if all its linked labels, and those
# of its enclosing <li>s, are listed here for the dialect or are in
# NON_ACCENT_LINKS. Any other one (e.g., "Scotland") still rules the line out.
#
# Left out on purpose, so that lines with only these labels are skipped:
# - "t-flapping" and "/æ/ raising": predictable variants of the phonemic form.
# - The opposites of the first group ("without the wine–whine merger").
# - Mergers that separate the dialects or are local ("cot–caught merger",
#   "pin–pen merger"). Such words usually have a US or UK line as well.
_US_UK_SOUND_CHANGES = (
    "wine–whine merger",
    "happy-tensing",
    "ng-coalescence",
    "foot–strut split",
    "horse–hoarse merger",
    "without t-flapping",
    "without /æ/ raising",
)
_US_SOUND_CHANGES = _US_UK_SOUND_CHANGES + (
    "rhotic",
    "without the trap–bath split",
)
_UK_SOUND_CHANGES = _US_UK_SOUND_CHANGES + (
    "non-rhotic",
    "trap–bath split",
)
SOUND_CHANGE_LINKS: dict[str, tuple[str, ...]] = {
    "US": _US_SOUND_CHANGES,
    "General American": _US_SOUND_CHANGES,
    "UK": _UK_SOUND_CHANGES,
    "Received Pronunciation": _UK_SOUND_CHANGES,
    "Standard Southern British": _UK_SOUND_CHANGES,
}


def _on_line(label: str) -> str:
    """True of a <li>/<p> that has ``label`` outside its nested sub-<li>s."""
    return f"count(.//{label}) - count(.//li//{label}) > 0"


@functools.cache
def _selectors(dialect: str) -> tuple[str, str]:
    """XPath selectors, evaluated on a pronunciation <li>/<p> element, for
    a line with no linked label and no label naming the dialect, on itself
    or an enclosing <li>. The first selects the line if an enclosing <li>
    has a "some accents" label (skip it all), the second if the line itself
    has one (skip the prons after it).

    What counts as linked is as in config.py: a link in NON_ACCENT_LINKS, or
    in SOUND_CHANGE_LINKS for the dialect, does not. A "some accents" line
    with a linked label or one naming the dialect was kept for that label, not
    by the "no accent" fallback, so it stays."""
    linked = linked_label(
        NON_ACCENT_LINKS, sound_change_links(SOUND_CHANGE_LINKS, dialect)
    )
    dialects_text = " or ".join(
        f'contains(text(), "{d.strip()}")' for d in dialect.split("|")
    )
    kept = " or ".join(
        f"{_on_line(label)} or ancestor::li[{_on_line(label)}]"
        for label in (
            linked,
            f'span[contains(@class, "ib-content") and ({dialects_text})]',
        )
    )
    under = f"ancestor::li[{_on_line(_SOME_ACCENTS_LABEL)}]"
    return (
        f"self::*[{under} and not({kept})]",
        f"self::*[{_on_line(_SOME_ACCENTS_LABEL)} and not({kept})]",
    )


def _ipa_before_label(line: Element) -> "Iterator[Element]":
    """The line's IPA spans that come before its first "some accents" label,
    in document order. Labels in nested sub-<li>s do not count."""
    root = line._element
    order = {el: i for i, el in enumerate(root.iter())}

    def on_line(el) -> bool:
        # The line itself comes before any nested <li> going up.
        for ancestor in el.iterancestors():
            if ancestor is root:
                return True
            if ancestor.tag == "li":
                return False
        return False

    first = min(
        order[label._element]
        for label in line.xpath(f".//{_SOME_ACCENTS_LABEL}")
        if on_line(label._element)
    )
    for ipa in line.xpath(IPA_XPATH_SELECTOR):
        if order[ipa._element] < first:
            yield ipa


def yield_eng_pron(request: HTMLResponse, config: "Config") -> "Iterator[str]":
    under, has_label = (
        _selectors(config.dialect) if config.dialect else ("", "")
    )
    for li_container in request.html.xpath(config.pron_xpath_selector):
        if not config.dialect:
            prons = yield_pron(li_container, IPA_XPATH_SELECTOR, config)
        elif li_container.xpath(under):
            continue
        elif li_container.xpath(has_label):
            prons = (
                pron
                for ipa in _ipa_before_label(li_container)
                for pron in yield_pron(ipa, "self::*", config)
            )
        else:
            prons = yield_pron(li_container, IPA_XPATH_SELECTOR, config)
        for pron in prons:
            # Replaces the trilled /r/ with /ɹ/.
            pron = pron.replace("r", "ɹ")
            # Replaces word-final /əɹ/ with /ɚ/.
            pron = re.sub(r"ə ?ɹ$", "ɚ", pron)
            yield pron


def extract_word_pron_eng(
    word: str, request: HTMLResponse, config: "Config"
) -> "Iterator[WordPronPair]":
    words = itertools.repeat(word)
    prons = yield_eng_pron(request, config)
    yield from zip(words, prons)
