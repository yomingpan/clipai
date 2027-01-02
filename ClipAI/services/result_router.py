from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from ClipAI.core.models import ProcessedResult, ResultRoute
from ClipAI.core.state import CancellationToken


class SpeechResultSink(Protocol):
    async def speak_result(
        self, text: str, workflow_id: str, cancellation: CancellationToken, *, output_profile: str | None = None,
    ) -> None: ...


class ResultRouter:
    def __init__(self, speech_sink: SpeechResultSink | None = None) -> None:
        self._speech_sink = speech_sink

    async def route(
        self,
        route: ResultRoute,
        result: ProcessedResult,
        *,
        popup_sink: Callable[[ProcessedResult], None],
        workflow_id: str = "sequence",
        cancellation: CancellationToken | None = None,
    ) -> None:
        if route != "speech":
            popup_sink(result)
            return
        if self._speech_sink is None:
            raise RuntimeError("speech result route is not configured")
        await self._speech_sink.speak_result(
            result.text, workflow_id, cancellation or CancellationToken(), output_profile=result.output_profile,
        )
