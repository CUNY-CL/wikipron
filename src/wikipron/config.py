import datetime
import functools
import logging
import re

from collections.abc import Callable

import iso639
import segments  # type: ignore[import-untyped]

from wikipron.extract import (
    EXTRACTION_FUNCTIONS,
    NON_ACCENT_LINKS,
    SOUND_CHANGE_LINKS,
)
from wikipron.extract.core import linked_label, sound_change_links
from wikipron.extract.default import extract_word_pron_default
from wikipron.languagecodes import LANGUAGE_CODES
from wikipron.typing import ExtractFunc

# GH-49: Estonian and Slovak use @title = "wikipedia:{language} phonology".
# GH-50: Korean has an extra "span" layer (for fonts) in //li[span[sup[a.
# Some (but not all) Moksha pronunciations reside in //p[sup[a.
_PRON_XPATH_SELECTOR_TEMPLATE = """
(//li|//p)[
  (.|span)[sup[a[
    @title = "Appendix:{language} pronunciation"
    or
    @title = "wikipedia:{language} phonology"
    or
    @title = "w:{language} language"
  ]]]
  and
  span[contains(@class, "IPA")]
  {dialect_selector}
]
"""
# A pronunciation <li>/<p> is kept for a dialect if a matching accent label
# (an <a> link, e.g. "US" -> American English, or plain text naming the
# dialect) sits on the line itself or on an enclosing <li> (Wiktionary nests
# accent-specific prons under an accent header), or -- the "no accent"
# fallback -- if neither the line nor any enclosing <li> carries a linked
# label. That fallback keeps general prons whose only labels are non-accent
# qualifiers. Most are plain text ("colloquial"), but some languages link
# them just like accents: English links "stressed form" and "weak vowel
# merger" to Wikipedia. A language's NON_ACCENT_LINKS (see
# extract/__init__.py) lists them, and a label whose only links are among
# them, with no text of its own, does not count as linked (see
# extract/core.py's linked_label). The same goes for labels that name a sound
# change of the dialect, in SOUND_CHANGE_LINKS: English "when" has its standard
# US and UK pron on a line labeled only "wine–whine merger".
# See https://github.com/CUNY-CL/wikipron/issues/591
# for the descendant-axis (.//) requirement.
#
# Every check counts only labels on a line's own line, never those in its
# nested sub-<li>s. A sub-<li> is a variant, audio line or accent group of its
# own, so its label says nothing about the line it is nested in. For example,
# "horror" nests "(UK)" and "(US, Canada)" headers, each with regional lines,
# under one "enPR: hŏr-ər" line: a search of that line's whole subtree would
# find "US" for the "(Wales)" line under "(UK)".
_IB_CONTENT = 'span[contains(@class, "ib-content")]'
_LINKED_DIALECT_LABEL = _IB_CONTENT + "//a[{dialects_text}]"
_TEXT_DIALECT_LABEL = (
    'span[contains(@class, "ib-content") and ({dialects_text})]'
)
_LINKED_LABEL = "{linked_label}"


def _on_own_line(label: str) -> str:
    """XPath test, on an <li>/<p>, for ``label`` on its own line."""
    return f"count(.//{label}) > count(.//li//{label})"


def _on_enclosing_li(label: str) -> str:
    """XPath for an enclosing <li> that has ``label`` on its own line."""
    return f"ancestor::li[{_on_own_line(label)}]"


_DIALECT_XPATH_SELECTOR_TEMPLATE = (
    "and\n"
    f"  ({_on_own_line(_LINKED_DIALECT_LABEL)}\n"
    f"   or {_on_own_line(_TEXT_DIALECT_LABEL)}\n"
    f"   or {_on_enclosing_li(_LINKED_DIALECT_LABEL)}\n"
    f"   or {_on_enclosing_li(_TEXT_DIALECT_LABEL)}\n"
    f"   or (not({_on_own_line(_LINKED_LABEL)})\n"
    f"       and not({_on_enclosing_li(_LINKED_LABEL)})))"
)
_PHONEMES_REGEX = r"/(.+?)/"
_PHONES_REGEX = r"\[(.+?)\]"

_TONES_REGEX = r"[˥˦˧˨˩⁰¹²³⁴⁵⁶⁷⁸⁹⁻◌̋ ◌̌ ◌̏ ◌̀ ◌́ ◌̂ ◌̄ ◌᷄◌᷅◌᷆◌᷇◌᷈◌᷉↑↓↗↘]"
_PARENS_REGEX = rf"⁽{_TONES_REGEX}+⁾"


class Config:
    """Configuration for a scraping run.

    A configuration digests the settings for a scraping run and exposes
    various utilities. An important purpose is to create processing functions
    (e.g., cleaning pronunciations) that would otherwise require the
    inefficient checking of conditionals (e.g., whether to remove stress marks
    and syllable boundaries) at the inner for loops.
    """

    def __init__(
        self,
        *,
        key: str,
        casefold: bool = False,
        stress: bool = True,
        syllable_boundaries: bool = True,
        cut_off_date: str | None = None,
        narrow: bool = False,
        dialect: str | None = None,
        segment: bool = True,
        tone: bool = True,
        skip_spaces_word: bool = True,
        skip_spaces_pron: bool = True,
        parens: str = "expand",
    ):
        if parens not in ("skip", "show", "expand"):
            raise ValueError(
                f"parens must be 'skip', 'show', or 'expand': {parens!r}"
            )
        self.language: str = self._get_language(key)
        self.casefold: Callable[[str], str] = self._get_casefold(casefold)
        self.process_pron: Callable[[str], str] = self._get_process_pron(
            stress, syllable_boundaries, segment, tone
        )
        self.cut_off_date: str | None = self._get_cut_off_date(cut_off_date)
        self.narrow: bool = narrow
        self.ipa_regex: str = _PHONES_REGEX if narrow else _PHONEMES_REGEX
        self.pron_xpath_selector: str = self._get_pron_xpath_selector(
            self.language, dialect
        )
        self.dialect = dialect
        self.extract_word_pron: ExtractFunc = self._get_extract_word_pron(
            self.language
        )
        self.skip_spaces_word: bool = skip_spaces_word
        self.skip_spaces_pron: bool = skip_spaces_pron
        self.parens: str = parens
        self.restart_key = None

    def _get_language(self, key: str) -> str:
        key = key.strip()
        if key.lower().startswith("proto-"):
            language = "-".join(x.title() for x in key.split("-"))
        else:
            try:
                language = LANGUAGE_CODES[key.lower()]
            except KeyError:
                func = iso639.Language.match
                try:
                    language = (
                        func(key) or func(key.lower()) or func(key.title())
                    ).name
                except iso639.LanguageNotFoundError:
                    raise ValueError(
                        f"Unrecognized language code or name: {key}"
                    )
        logging.info("Language: %r", language)
        return language

    def _get_cut_off_date(self, cut_off_date_str: str | None) -> str | None:
        if not cut_off_date_str:
            logging.info("No cut-off date specified")
            return None
        today = datetime.date.today()
        try:
            cut_off_date = datetime.date.fromisoformat(cut_off_date_str)
        except ValueError as e:
            msg = (
                "Cut-off date must be in ISO format (e.g., 2019-10-23): "
                f"{cut_off_date_str}"
            )
            raise ValueError(msg) from e
        if cut_off_date > today:
            msg = (
                "Cut-off date cannot be later than today's date: "
                f"{cut_off_date_str}"
            )
            raise ValueError(msg)

        logging.info("Cut-off date: %r", cut_off_date_str)
        return cut_off_date_str

    def _get_casefold(self, casefold: bool) -> Callable[[str], str]:
        default_func: Callable[[str], str] = lambda word: word  # noqa: E731
        return self._casefold_word if casefold else default_func

    def _casefold_word(self, word: str) -> str:
        return str.casefold(word)

    def _get_process_pron(
        self,
        stress: bool,
        syllable_boundaries: bool,
        segment: bool,
        tone: bool,
    ) -> Callable[[str], str]:
        processors = []
        if not stress:
            processors.append(functools.partial(re.sub, r"[ˈˌ]", ""))
        if not syllable_boundaries:
            processors.append(functools.partial(re.sub, r"\.", ""))
        if not tone:
            processors.append(functools.partial(re.sub, _PARENS_REGEX, ""))
            processors.append(functools.partial(re.sub, _TONES_REGEX, ""))
        if segment:
            processors.append(
                functools.partial(segments.Tokenizer(), ipa=True)
            )
        prosodic_markers = frozenset(["ˈ", "ˌ", "."])

        def wrapper(pron: str):
            for processor in processors:
                pron = processor(pron)
            # GH-59: Skip prons that are empty, or have only stress marks or
            # syllable boundaries.
            if any(ch not in prosodic_markers for ch in pron):
                return pron

        return wrapper

    def _get_pron_xpath_selector(
        self, language: str, dialect: str | None
    ) -> str:
        if not dialect:
            dialect_selector = ""
        else:
            dialect_selector = _DIALECT_XPATH_SELECTOR_TEMPLATE.format(
                dialects_text=" or ".join(
                    f'contains(text(), "{d.strip()}")'
                    for d in dialect.split("|")
                ),
                linked_label=linked_label(
                    NON_ACCENT_LINKS.get(language, ()),
                    sound_change_links(
                        SOUND_CHANGE_LINKS.get(language, {}), dialect
                    ),
                ),
            )
            logging.info("Dialect(s): %r", dialect)

        return _PRON_XPATH_SELECTOR_TEMPLATE.format(
            language=language, dialect_selector=dialect_selector
        )

    def _get_extract_word_pron(self, language: str) -> ExtractFunc:
        try:
            extraction_function = EXTRACTION_FUNCTIONS[language]
            if self.dialect:
                logging.info(
                    "%r requires custom logic to handle its data from "
                    "Wiktionary. The dialect parameter, specified for "
                    "%r, may or may not work as desired. "
                    "If you notice any issues, please report them at "
                    "https://github.com/CUNY-CL/wikipron/issues.",
                    language,
                    self.dialect,
                )
        except KeyError:
            extraction_function = extract_word_pron_default

        def extract_word_pron_with_casefolding(*args, **kwargs):
            for word, pron in extraction_function(*args, **kwargs):
                yield self.casefold(word), pron

        return extract_word_pron_with_casefolding
