from __future__ import annotations

import re

from ClipAI.core.errors import InputError


class SpeechTextPreprocessor:
    """Convert display Markdown into concise, speakable text."""

    _LINK = re.compile(r"\[([^\]]+)\]\([^\s)]+\)")
    _BARE_URL = re.compile(r"https?://\S+")
    _LIST_PREFIX = re.compile(r"^\s*(?:[-*+] |\d+[.)]\s+)")
    _HEADING_PREFIX = re.compile(r"^\s{0,3}#{1,6}\s+")
    _EMPHASIS = re.compile(r"(?<!\w)(?:\*{1,3}|_{1,3})|(?:\*{1,3}|_{1,3})(?!\w)")
    _ENGLISH_LEARNING_LINE = re.compile(r"(?=.*[A-Za-z])[^\u3040-\u30ff\u3400-\u9fff\uff66-\uff9d]+")

    def segments(self, text: str, output_profile: str | None = None) -> tuple[str, ...]:
        prepared = self.prepare(text)
        if output_profile != "english_learning_compact":
            return (prepared,) if prepared else ()
        lines = prepared.splitlines()
        example_index = 1 if len(lines) == 2 else 2
        if len(lines) <= example_index:
            raise InputError("無法辨識要朗讀的英文詞語與例句。")
        word, example = lines[0], lines[example_index]
        if not all(self._ENGLISH_LEARNING_LINE.fullmatch(line) for line in (word, example)):
            raise InputError("無法辨識要朗讀的英文詞語與例句。")
        return word, example

    def sentences(self, segments: tuple[str, ...]) -> tuple[str, ...]:
        boundary = r"(?<=[。！？])|(?<=[.!?])\s+|\n+"
        return tuple(
            part for segment in segments
            for part in re.split(boundary, segment) if part.strip()
        )

    def prepare(self, text: str) -> str:
        lines: list[str] = []
        in_fence = False
        for raw_line in text.splitlines():
            stripped = raw_line.strip()
            if stripped.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            line = self._HEADING_PREFIX.sub("", raw_line)
            line = self._LIST_PREFIX.sub("", line)
            line = self._LINK.sub(r"\1", line)
            line = self._BARE_URL.sub("", line)
            line = self._EMPHASIS.sub("", line)
            line = re.sub(r"\s+", " ", line).strip()
            if line:
                lines.append(line)
        return "\n".join(lines)
