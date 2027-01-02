"""Pure display-only line-break hints for Tk's limited word wrapper."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable

# Tk's ``word`` wrapping on Windows only treats ASCII whitespace as a reliable
# break. Invisible separators make that space reversible in canonical text.
DISPLAY_BREAK_HINT = "\u2063 \u2063"
LATIN_ISLAND_MAX_CHARS = 12
_ASCII_TOKEN = frozenset("._-:/?&=#%@+~")
_OPENING_PUNCTUATION = frozenset("([{<（〔［｛〈《「『【〖")
_CLOSING_PUNCTUATION = frozenset(")]}>）〕］｝〉》」』、】【〗、，。！？；：")
_LATIN_ISLAND = re.compile(r"[A-Za-z0-9]+(?:[ \t]+[A-Za-z0-9]+)*")
_ASCII_OPENING = re.escape("".join(sorted(char for char in _OPENING_PUNCTUATION if char.isascii())) + "\n")
_ASCII_CLOSING = re.escape("".join(sorted(char for char in _CLOSING_PUNCTUATION if char.isascii())) + "\n")
_ASCII_TOKEN_CLASS = "A-Za-z0-9" + re.escape("".join(sorted(_ASCII_TOKEN)))
# An interior ASCII boundary may break unless it touches prohibited
# punctuation, a newline, or the interior of a token.
_ASCII_BREAK = re.compile(
    rf"(?<=[^{_ASCII_OPENING}])(?=[^{_ASCII_CLOSING}])"
    rf"(?!(?<=[{_ASCII_TOKEN_CLASS}])(?=[{_ASCII_TOKEN_CLASS}]))"
)


def fit_tile_title(text: str, *, width: float, measure: Callable[[str], float]) -> str:
    """Fit display copy into two measured lines without changing canonical text."""
    clusters: list[str] = []
    for char in text.replace("\n", " ").strip():
        if clusters and _joins_grapheme(clusters[-1][-1], char):
            clusters[-1] += char
        else:
            clusters.append(char)
    if not clusters:
        return ""
    full_title = "".join(clusters)
    full_width = measure(full_title)
    if full_width <= width:
        return full_title

    balanced_lines: list[tuple[float, str, str]] = []
    if full_width <= width * 2 + measure(" "):
        for index in range(1, len(clusters)):
            left_edge, right_edge = clusters[index - 1][-1], clusters[index][0]
            if _is_ascii_token_char(left_edge) and _is_ascii_token_char(right_edge):
                continue
            first = "".join(clusters[:index]).rstrip()
            second = "".join(clusters[index:]).lstrip()
            if not first or not second:
                continue
            first_width, second_width = measure(first), measure(second)
            if first_width <= width and second_width <= width:
                balanced_lines.append((abs(first_width - second_width), first, second))
    if balanced_lines:
        _, first, second = min(balanced_lines, key=lambda candidate: candidate[0])
        return f"{first}\n{second}"

    lines = []
    for index in range(2):
        remaining = "".join(clusters)
        if measure(remaining) <= width:
            lines.append(remaining)
            break
        suffix = "…" if index else ""
        count = 0
        while count < len(clusters) and measure("".join(clusters[:count+1])+suffix) <= width:
            count += 1
        lines.append("".join(clusters[:count]).rstrip()+suffix)
        clusters = clusters[count:]
    return "\n".join(lines)


def fit_single_line_text(text: str, *, width: float, measure: Callable[[str], float]) -> str:
    """Keep a display-only preview within one measured line."""
    single_line = " ".join(text.split())
    if measure(single_line) <= width:
        return single_line
    if measure("…") > width:
        return ""

    clusters: list[str] = []
    for char in single_line:
        if clusters and _joins_grapheme(clusters[-1][-1], char):
            clusters[-1] += char
        else:
            clusters.append(char)
    low, high = 0, len(clusters)
    while low < high:
        middle = (low + high + 1) // 2
        if measure("".join(clusters[:middle]) + "…") <= width:
            low = middle
        else:
            high = middle - 1
    return "".join(clusters[:low]).rstrip() + "…"


def strip_display_break_hints(text: str) -> str:
    """Return canonical text from a display-only representation."""
    return text.replace(DISPLAY_BREAK_HINT, "")


def strip_display_break_hint_boundaries(
    text: str,
    *,
    leading: bool = False,
    trailing: bool = False,
) -> str:
    """Remove complete hints plus fragments cut by a Tk selection boundary."""
    text = strip_display_break_hints(text)
    if leading and not text.startswith(DISPLAY_BREAK_HINT):
        for start in range(1, len(DISPLAY_BREAK_HINT)):
            fragment = DISPLAY_BREAK_HINT[start:]
            if text.startswith(fragment):
                text = text[len(fragment):]
                break
    if trailing and not text.endswith(DISPLAY_BREAK_HINT):
        for end in range(len(DISPLAY_BREAK_HINT) - 1, 0, -1):
            fragment = DISPLAY_BREAK_HINT[:end]
            if text.endswith(fragment):
                text = text[:-len(fragment)]
                break
    return text


def add_display_break_hints(text: str) -> str:
    """Add reversible Tk break opportunities without changing semantic text."""
    if text.isascii():
        return _ASCII_BREAK.sub(DISPLAY_BREAK_HINT, text)
    canonical = strip_display_break_hints(text)
    protected_spaces = _embedded_latin_space_boundaries(canonical)
    rendered: list[str] = []
    for index, char in enumerate(canonical):
        rendered.append(char)
        if index + 1 < len(canonical) and display_break_opportunity(
            char, canonical[index + 1], index=index, protected_spaces=protected_spaces
        ):
            rendered.append(DISPLAY_BREAK_HINT)
    return "".join(rendered)


def display_break_opportunity(left: str, right: str, *, index: int = -1, protected_spaces: frozenset[int] = frozenset()) -> bool:
    """Whether a display hint may sit between adjacent canonical characters."""
    if left == "\n" or right == "\n" or index in protected_spaces:
        return False
    if _joins_grapheme(left, right):
        return False
    if left in _OPENING_PUNCTUATION or right in _CLOSING_PUNCTUATION:
        return False
    return not (_is_ascii_token_char(left) and _is_ascii_token_char(right))


def _is_ascii_token_char(char: str) -> bool:
    return char.isascii() and (char.isalnum() or char in _ASCII_TOKEN)


def _joins_grapheme(left: str, right: str) -> bool:
    return (left == "\u200d" or right == "\u200d" or unicodedata.combining(right) != 0
            or "VARIATION SELECTOR" in unicodedata.name(right, "")
            or "VARIATION SELECTOR" in unicodedata.name(left, ""))


def _embedded_latin_space_boundaries(text: str) -> frozenset[int]:
    protected: set[int] = set()
    for match in _LATIN_ISLAND.finditer(text):
        island = match.group(0)
        if len(island) > LATIN_ISLAND_MAX_CHARS or not any(char.isspace() for char in island):
            continue
        before = text[match.start() - 1] if match.start() else ""
        after = text[match.end()] if match.end() < len(text) else ""
        if _is_cjk(before) and _is_cjk(after):
            for offset, char in enumerate(island):
                if char.isspace():
                    boundary = match.start() + offset
                    protected.update((boundary - 1, boundary))
    return frozenset(protected)


def _is_cjk(char: str) -> bool:
    codepoint = ord(char) if char else 0
    return 0x3400 <= codepoint <= 0x4DBF or 0x4E00 <= codepoint <= 0x9FFF or 0xF900 <= codepoint <= 0xFAFF
