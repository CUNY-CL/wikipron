"""Default word and pron extraction."""

import itertools
import typing

from wikipron.html_utils import HTMLResponse

from wikipron.extract.core import yield_pron

if typing.TYPE_CHECKING:
    from wikipron.config import Config
    from wikipron.typing import Iterator, WordPronPair


# Evaluated on a pronunciation <li>/<p>. Not a plain descendant search, so a
# general-outer <li> does not also scoop the IPA of accent variants nested in
# sub-<li>s. Those carry their own "key" link or accent label and are matched
# on their own line. Selects:
#   1. IPA spans on the line itself, including ones inside other spans, e.g.,
#      Egyptian "/ʕaʔ/ <span>, later dialectally /ʕoʔ/</span>", but not ones
#      inside a label or link, e.g., English "(US, without /æ/ raising)".
#   2. The same in a nested sub-<li> with no "key" link and no linked accent
#      label. Such a line is never matched on its own, e.g., the Old Irish
#      narrow variants "(McCone 1996) [ˈu.luð]" under "/ˈu.luð/".
_IPA = 'span[contains(@class, "IPA")]'
_NESTED_IPA = (
    f"span//{_IPA}"
    '[not(ancestor::a or ancestor::span[contains(@class, "ib-content")])]'
)
_UNMATCHED_SUB_LI = (
    "ul/li[not((.|span)/sup/a)"
    ' and not(.//span[contains(@class, "ib-content")]//a)]'
)
IPA_XPATH_SELECTOR = (
    f"{_IPA} | {_NESTED_IPA}"
    f" | {_UNMATCHED_SUB_LI}/{_IPA} | {_UNMATCHED_SUB_LI}/{_NESTED_IPA}"
)


def _yield_phn(request: HTMLResponse, config: "Config") -> "Iterator[str]":
    for pron_element in request.html.xpath(config.pron_xpath_selector):
        yield from yield_pron(pron_element, IPA_XPATH_SELECTOR, config)


def extract_word_pron_default(
    word: str, request: HTMLResponse, config: "Config"
) -> "Iterator[WordPronPair]":
    words = itertools.repeat(word)
    prons = _yield_phn(request, config)
    yield from zip(words, prons)
