"""Core functionality for word and pron extraction."""

import itertools
import logging
import re
import typing
import unicodedata


from wikipron.html_utils import HTMLTree

if typing.TYPE_CHECKING:
    from wikipron.config import Config
    from wikipron.typing import Iterator


def sound_change_links(
    links_by_dialect: "dict[str, tuple[str, ...]]", dialect: str
) -> "tuple[str, ...]":
    """The links for all names in ``dialect`` (e.g., "US | General American"),
    from a language's SOUND_CHANGE_LINKS (see extract/__init__.py)."""
    links = [
        link
        for name in dialect.split("|")
        for link in links_by_dialect.get(name.strip(), ())
    ]
    return tuple(dict.fromkeys(links))


def linked_label(
    non_accent_links: "tuple[str, ...]" = (),
    sound_changes: "tuple[str, ...]" = (),
) -> str:
    """XPath step for a label that counts as linked, i.e., as naming an accent,
    for the dialect selector's "no accent" fallback (see config.py).

    A label (an ib-content span) counts if it has a link. With
    ``non_accent_links`` (substrings of the texts of links that name no
    accent) or ``sound_changes`` (whole texts of links that name a sound
    change of the dialect), it counts only if it has some other link, or a
    link and text of its own besides separators: "some accents, weak form", or
    an unlinked "Scotland" next to a linked "weak form", still counts.

    Sound changes are matched whole because one is often part of another that
    means the opposite ("rhotic", "non-rhotic"). A link's text can be split by
    tags ("<i>wine</i>–<i>whine</i> merger") and has an en dash or a hyphen.
    """
    label = 'span[contains(@class, "ib-content")]'
    non_accent = " or ".join(
        [f'contains(., "{t}")' for t in non_accent_links]
        + [
            f'translate(normalize-space(.), "–", "-") = "{t}"'
            for t in (link.replace("–", "-") for link in sound_changes)
        ]
    )
    if not non_accent:
        return f"{label}[.//a]"
    own_text = (
        ".//text()[not(ancestor::a)]"
        '[normalize-space(translate(., ",;", ""))]'
    )
    return f"{label}[.//a[not({non_accent})] or (.//a and {own_text})]"


def on_own_line(label: str) -> str:
    """XPath test, on a line, for ``label`` on the line itself, i.e., not in
    a sub-<li> or <dd> nested in it. Wiktionary indents a line in either way:
    "**" gives a sub-<li>, "*:" a <dd> (see config.py)."""
    return f"count(.//{label}) > count((.//li|.//dd)//{label})"


def on_enclosing_line(label: str) -> str:
    """XPath for an enclosing <li> or <dd> with ``label`` on its own line."""
    return f"ancestor::*[self::li or self::dd][{on_own_line(label)}]"


def _skip_pron(pron: str, skip_spaces: bool) -> bool:
    if "-" in pron:
        return True
    if skip_spaces and (" " in pron or "\u00a0" in pron):
        return True
    return False


def _skip_parens(pron: str) -> str:
    """Remove all parentheses from a pronunciation string."""
    return pron.replace("(", "").replace(")", "")


def _expand_parens(pron: str) -> list[str]:
    """Expand parenthesized groups into all variants.

    Each parenthesized group ``(X)`` generates two alternatives:
    the content ``X`` (included) and the empty string (excluded).
    Multiple groups produce a Cartesian product.
    """
    parts = re.split(r"(\([^()]+\))", pron)
    alternatives = []
    for part in parts:
        if part.startswith("(") and part.endswith(")"):
            alternatives.append([part[1:-1], ""])
        else:
            alternatives.append([part])
    return ["".join(combo) for combo in itertools.product(*alternatives)]


def yield_pron(
    request_html: HTMLTree,
    ipa_xpath_selector: str,
    config: "Config",
) -> "Iterator[str]":
    for ipa_element in request_html.xpath(ipa_xpath_selector):
        # Use findall (not search) so spans holding multiple bracketed
        # values (e.g. Sinological IPA "/d͡zi³⁵/, /d͡zi¹¹/, /no³⁵/")
        # yield every value, not just the first.
        for raw_pron in re.findall(config.ipa_regex, ipa_element.text):
            if config.parens == "skip":
                prons_to_process = [_skip_parens(raw_pron)]
            elif config.parens == "expand":
                prons_to_process = _expand_parens(raw_pron)
            else:  # "show"
                prons_to_process = [raw_pron]
            for pron in prons_to_process:
                if _skip_pron(pron, config.skip_spaces_pron):
                    continue
                try:
                    # All pronunciation processing is done in
                    # NFD-space.
                    pron = unicodedata.normalize("NFD", pron)
                    pron = config.process_pron(pron)
                except IndexError:
                    logging.info(
                        "IndexError processing %s in %s",
                        pron,
                        config.language,
                    )
                    continue
                if pron:
                    # The segments package inserts a # in-between
                    # spaces.
                    if not config.skip_spaces_pron:
                        pron = pron.replace(" #", "")
                    yield pron
