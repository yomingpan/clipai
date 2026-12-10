from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Literal

from ClipAI.core.models import ComparisonLabels, InlineSpan, PresentationBlock, PresentationDocument

_HEADING = re.compile(r"^(#{1,6})\s+(.+)$")
_UNORDERED = re.compile(r"^([-+*])\s+(.+)$")
_ORDERED = re.compile(r"^(\d+)[.)]\s+(.+)$")
# A provider can hard-wrap a bold clause within the same text block.
_INLINE = re.compile(
    r"\*\*[^*]+\*\*|(?<!\w)__[^_]+__(?!\w)|(?<!~)~~[^~\n]+~~(?!~)|(?<!\*)\*[^*\n]+\*(?!\*)|(?<!\w)_[^_\n]+_(?!\w)"
)
_SCROLL_FOR_ANSWER = "[[SCROLL_FOR_ANSWER]]"
_SCROLL_BREAK = "[[SCROLL_BREAK]]"
_SCROLL_MARKERS = frozenset({_SCROLL_FOR_ANSWER, _SCROLL_BREAK})
_SCROLL_GAP_LINES = 8
_COMPARISON_TOKEN = re.compile(r"\w+(?:['’]\w+)*|[^\w\s]")


class MarkdownPresentationParser:
    """Parse the deliberately small Markdown subset supported by the popup."""

    def parse(self, text: str) -> PresentationDocument:
        blocks: list[PresentationBlock] = []
        paragraph: list[str] = []
        pending_list_item: tuple[Literal["unordered_item", "ordered_item"], int | None, list[str]] | None = None

        def flush_paragraph() -> None:
            if paragraph:
                blocks.append(PresentationBlock("paragraph", self._inline("\n".join(paragraph))))
                paragraph.clear()

        def flush_list_item() -> None:
            nonlocal pending_list_item
            if pending_list_item is None:
                return
            kind, ordinal, lines = pending_list_item
            prefix = "- " if kind == "unordered_item" else f"{ordinal or 1}. "
            blocks.append(PresentationBlock(
                kind,
                self._inline("\n".join(lines), continuation_indent="  "),
                ordinal=ordinal,
                canonical_prefix=prefix,
            ))
            pending_list_item = None

        for raw_line in text.splitlines():
            line = raw_line.rstrip()
            if not line.strip():
                flush_list_item()
                flush_paragraph()
                continue
            if line[:1].isspace():
                if pending_list_item is not None:
                    pending_list_item[2].append(line.strip())
                else:
                    paragraph.append(line.strip())
                continue
            if line.strip() in _SCROLL_MARKERS:
                flush_list_item()
                flush_paragraph()
                blocks.append(PresentationBlock(
                    "spacer",
                    (InlineSpan("\n" * _SCROLL_GAP_LINES, canonical_text=""),),
                ))
                continue
            heading = _HEADING.match(line)
            unordered = _UNORDERED.match(line)
            ordered = _ORDERED.match(line)
            if heading:
                flush_list_item()
                flush_paragraph()
                level = len(heading.group(1))
                blocks.append(PresentationBlock(
                    "heading",
                    self._inline(heading.group(2)),
                    level,
                    canonical_prefix=f"{'#' * level} ",
                ))
            elif unordered:
                flush_list_item()
                flush_paragraph()
                pending_list_item = ("unordered_item", None, [unordered.group(2)])
            elif ordered:
                flush_list_item()
                flush_paragraph()
                pending_list_item = ("ordered_item", int(ordered.group(1)), [ordered.group(2)])
            else:
                flush_list_item()
                paragraph.append(line)
        flush_list_item()
        flush_paragraph()
        if not blocks and text:
            blocks.append(PresentationBlock("paragraph", (InlineSpan(text),)))
        fallback_text = "\n".join(
            line for line in text.splitlines() if line.strip() not in _SCROLL_MARKERS
        )
        return PresentationDocument(tuple(blocks), fallback_text)

    @staticmethod
    def _inline(text: str, *, continuation_indent: str = "") -> tuple[InlineSpan, ...]:
        spans: list[InlineSpan] = []
        cursor = 0
        for match in _INLINE.finditer(text):
            if match.start() > cursor:
                plain = text[cursor : match.start()]
                canonical = plain.replace("\n", f"\n{continuation_indent}") if continuation_indent else None
                spans.append(InlineSpan(plain, canonical_text=canonical))
            token = match.group(0)
            if token.startswith(("**", "__")):
                spans.append(InlineSpan(token[2:-2], "bold", token))
            elif token.startswith("~~"):
                spans.append(InlineSpan(token[2:-2], "strikethrough", token))
            else:
                spans.append(InlineSpan(token[1:-1], "italic", token))
            cursor = match.end()
        if cursor < len(text):
            plain = text[cursor:]
            canonical = plain.replace("\n", f"\n{continuation_indent}") if continuation_indent else None
            spans.append(InlineSpan(plain, canonical_text=canonical))
        return tuple(spans) or (InlineSpan(""),)


def mark_comparisons(text: str, labels: ComparisonLabels) -> str:
    """Derive inline diff marks from paired excerpts before parsing Markdown."""
    lines = text.splitlines()
    first_comparison = None
    for index, line in enumerate(lines[:-1]):
        item = _ORDERED.match(line)
        revised_line = lines[index + 1].lstrip()
        if not item or not item[2].startswith(labels.original) or not revised_line.startswith(labels.revised):
            continue
        if first_comparison is None:
            first_comparison = index
        original = _visible_inline(item[2][len(labels.original):])
        revised = _visible_inline(revised_line[len(labels.revised):])
        original, revised = _mark_changes(original, revised)
        lines[index] = f"{line[:item.start(2)]}{labels.original}{original}"
        lines[index + 1] = f"  {labels.revised}{revised}"

    if first_comparison:
        rewrite = "\n".join(lines[:first_comparison])
        lines[:first_comparison] = _visible_inline(rewrite).split("\n")
    return "\n".join(lines)


def _visible_inline(text: str) -> str:
    return "".join(span.text for span in MarkdownPresentationParser._inline(text))


def _mark_changes(original: str, revised: str) -> tuple[str, str]:
    original_tokens = tuple(_COMPARISON_TOKEN.finditer(original))
    revised_tokens = tuple(_COMPARISON_TOKEN.finditer(revised))
    diff = SequenceMatcher(
        None,
        [token[0] for token in original_tokens],
        [token[0] for token in revised_tokens],
        autojunk=False,
    )
    for operation, first, last, revised_first, revised_last in reversed(diff.get_opcodes()):
        if operation == "equal":
            continue
        if first != last:
            original = _mark_range(original, original_tokens[first].start(), original_tokens[last - 1].end(), "~~")
        if revised_first != revised_last:
            revised = _mark_range(
                revised, revised_tokens[revised_first].start(), revised_tokens[revised_last - 1].end(), "**",
            )
    return original, revised


def _mark_range(text: str, start: int, end: int, marker: str) -> str:
    changed = text[start:end]
    if marker[0] in changed:
        return text
    return f"{text[:start]}{marker}{changed}{marker}{text[end:]}"
