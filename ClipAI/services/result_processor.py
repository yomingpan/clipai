from __future__ import annotations

import logging
from dataclasses import replace

from ClipAI.core.models import InlineSpan, PresentationBlock, PresentationDocument, ProcessedResult, SourceExcerptLabels
from ClipAI.services.output_profiles import OutputProfileCatalog
from ClipAI.services.presentation import MarkdownPresentationParser, mark_comparisons

_DEBUG_PREFIXES = ("Input:", "Role:", "Goal:", "Constraints:", "Structure:")
logger = logging.getLogger("clipai.result_processor")


class ResultProcessor:
    def __init__(self, output_profiles: OutputProfileCatalog | None = None, parser: MarkdownPresentationParser | None = None) -> None:
        self._output_profiles = output_profiles or OutputProfileCatalog([])
        self._parser = parser or MarkdownPresentationParser()

    def process(self, text: str, output_profile: str = "plain_text", *, source_text: str = "") -> ProcessedResult:
        profile = self._output_profiles.get(output_profile)
        lines = [line.rstrip() for line in text.strip().splitlines()]
        cleaned = [line for line in lines if not line.lstrip("# -*").startswith(_DEBUG_PREFIXES)]
        compact: list[str] = []
        previous_blank = False
        for line in cleaned:
            blank = not line.strip()
            if blank and previous_blank:
                continue
            compact.append(line)
            previous_blank = blank
        excerpt = None
        if profile.source_excerpt and compact:
            compact, excerpt = _locate_excerpt(compact, source_text, profile.source_excerpt)
        result = "\n".join(compact).strip()
        if profile.comparison_labels is not None:
            result = mark_comparisons(result, profile.comparison_labels)
        missing = [marker for marker in profile.required_markers if marker not in result]
        if missing:
            logger.warning("Output profile %s is missing markers: %s", profile.id, ", ".join(missing))
        document = self._parser.parse(result)
        if profile.comparison_labels is not None:
            document = replace(document, rewrite_text=_rewrite_text(document, profile.required_markers))
        if excerpt:
            # A source line is literal text, even when it contains Markdown.
            document = replace(
                document,
                blocks=(*document.blocks, PresentationBlock("paragraph", (InlineSpan(excerpt),))),
                fallback_text=f"{document.fallback_text}\n\n{excerpt}".strip(),
            )
        heading_count = sum(block.kind == "heading" for block in document.blocks)
        if heading_count > 4:
            logger.warning("Output profile %s exceeds four top-level sections: %s", profile.id, heading_count)
        if any(line.startswith(("  - ", "  * ", "  + ")) for line in result.splitlines()):
            logger.warning("Output profile %s contains unsupported nested list structure", profile.id)
        return ProcessedResult(
            text=document.fallback_text,
            output_profile=profile.id,
            presentation=profile.presentation,
            document=document,
        )


def _locate_excerpt(
    lines: list[str], source: str, labels: SourceExcerptLabels,
) -> tuple[list[str], str]:
    """Only the local frozen input can supply a line number and literal excerpt."""
    body: list[str] = []
    candidates: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(labels.prefix):
            candidates.append(stripped.removeprefix(labels.prefix).strip())
        else:
            body.append(line)
    if len(candidates) == 1 and 0 < len(candidates[0]) <= 160:
        quote = candidates[0]
        for number, line in enumerate(source.splitlines(), 1):
            if quote in line:
                return body, f"{labels.prefix}L{number} · {quote}"
    return body, labels.prefix + labels.unmatched


def _rewrite_text(document: PresentationDocument, headings: tuple[str, ...]) -> str | None:
    """Offer a separate copy only for an unambiguous, complete comparison."""
    blocks = document.blocks
    titles = [
        (i, block.canonical_prefix + "".join(span.text for span in block.spans))
        for i, block in enumerate(blocks) if block.kind == "heading"
    ]
    if len(headings) != 3 or tuple(title for _, title in titles) != headings or titles[0][0] != 0:
        return None
    paragraphs = blocks[1:titles[1][0]]
    if not paragraphs or any(block.kind != "paragraph" for block in paragraphs):
        return None
    # A deletion in the purported final text could reverse a commitment when copied.
    if any(span.style == "strikethrough" for block in paragraphs for span in block.spans):
        return None
    text = "\n\n".join("".join(span.text for span in block.spans) for block in paragraphs)
    return text.strip() or None
