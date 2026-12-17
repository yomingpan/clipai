from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable
import threading
import uuid

from ClipAI.core.errors import CancelledError, SpeechUnavailableError
from ClipAI.core.models import SpeechRequest, SpeechTarget
from ClipAI.core.ports import ClipboardReader, OperationHandle, OperationTracker, SelectionReader, SpeechOutput
from ClipAI.core.state import CancellationToken
from ClipAI.services.speech_text import SpeechTextPreprocessor
from ClipAI.services.input_resolver import InputResolver


class SpeechVoiceSelector:
    _JAPANESE_RANGES = (
        ("\u3040", "\u309f"),  # Hiragana
        ("\u30a0", "\u30ff"),  # Katakana
        ("\u31f0", "\u31ff"),  # Katakana phonetic extensions
        ("\uff66", "\uff9d"),  # Half-width Katakana
    )

    def __init__(self, english_voice: str, *, japanese_voice: str = "ja-JP-NanamiNeural") -> None:
        self._english_voice = english_voice
        self._japanese_voice = japanese_voice

    def select(self, text: str) -> str | None:
        if any(start <= char <= end for char in text for start, end in self._JAPANESE_RANGES):
            return self._japanese_voice
        if any("\u4e00" <= char <= "\u9fff" for char in text):
            return None
        return self._english_voice


@dataclass(frozen=True)
class SpeechJob:
    operation_id: str
    workflow_id: str
    text: str
    run: Callable[[], None]


class SpeechCoordinator:
    def __init__(
        self,
        *,
        clipboard: ClipboardReader,
        selection_reader: SelectionReader,
        speech: SpeechOutput,
        voice_selector: SpeechVoiceSelector,
        operation_tracker: OperationTracker | None = None,
        speech_text: SpeechTextPreprocessor | None = None,
        learning_rate: Callable[[], str] | None = None,
        speech_rate: Callable[[], str] | None = None,
        rate_limit_backoff: Callable[[CancellationToken], object] = lambda token: token.wait(1.5),
    ) -> None:
        self._clipboard = clipboard
        self._selection_reader = selection_reader
        self._speech = speech
        self._voice_selector = voice_selector
        self._operation_tracker = operation_tracker
        self._speech_text = speech_text or SpeechTextPreprocessor()
        self._speech_rate = speech_rate or (lambda: "+0%")
        self._learning_rate = learning_rate or self._speech_rate
        self._rate_limit_backoff = rate_limit_backoff
        self._segments: tuple[str, ...] = ()
        self._segment_index = 0
        self._popup_step_id: str | None = None
        self._lock = threading.RLock()
        self._automatic_paused = False
        self._automatic_generation = 0
        self._current_is_automatic = False
        self._current: tuple[str, str, CancellationToken, OperationHandle | None] | None = None

    @property
    def automatic_speech_generation(self) -> int | None:
        """Freeze at Action admission. A pause invalidates outstanding automatic requests."""
        with self._lock:
            return None if self._automatic_paused else self._automatic_generation

    @property
    def automatic_operation_id(self) -> str | None:
        with self._lock:
            return self._current[0] if self._current and self._current_is_automatic else None

    def set_automatic_speech_paused(self, paused: bool) -> str | None:
        """Return only the automatic operation eligible for scoped cancellation."""
        with self._lock:
            if paused and not self._automatic_paused:
                self._automatic_generation += 1
            self._automatic_paused = paused
            return self.automatic_operation_id if paused else None

    def create_job(self, *, clipboard_only: bool) -> SpeechJob:
        source = "clipboard" if clipboard_only else "selection"
        operation_id = f"tts:{source}:{uuid.uuid4().hex}"
        resolver = InputResolver(self._clipboard, self._selection_reader)
        # Bind the source at admission; UIA/copy work belongs to the worker.
        request = None if clipboard_only else resolver.begin_selection()
        text = self._clipboard.read_text() if clipboard_only else ""
        return self._create_job(
            operation_id=operation_id,
            workflow_id="global",
            text=text,
            track=False,
            resolve_text=(
                None if clipboard_only
                else lambda token: resolver.resolve_text(token, request=request).text
            ),
        )

    def create_text_job(
        self, *, operation_id: str, workflow_id: str, text: str, output_profile: str | None = None,
        target: SpeechTarget = "default", remaining: tuple[str, ...] = (), rate_override: str | None = None,
        step_id: str | None = None, automatic: bool = False,
    ) -> SpeechJob:
        return self._create_job(
            operation_id=operation_id, workflow_id=workflow_id, text=text, track=False, output_profile=output_profile,
            target=target, remaining=remaining, rate_override=rate_override, popup=True, step_id=step_id, automatic=automatic,
        )

    def try_create_text_job(
        self, *, operation_id: str, workflow_id: str, text: str, automatic_speech_generation: int,
        output_profile: str | None = None,
        rate_override: str | None = None, step_id: str | None = None,
    ) -> SpeechJob | None:
        with self._lock:
            if (
                self._current is not None
                or self._automatic_paused
                or self._automatic_generation != automatic_speech_generation
            ):
                return None
            return self.create_text_job(
                operation_id=operation_id, workflow_id=workflow_id, text=text, output_profile=output_profile,
                rate_override=rate_override, step_id=step_id, automatic=True,
            )

    def create_result_job(
        self,
        *,
        text: str,
        workflow_id: str,
        cancellation: CancellationToken,
        output_profile: str | None = None,
    ) -> SpeechJob:
        operation_id = f"tts:sequence:{uuid.uuid4().hex}"
        return self._create_job(
            operation_id=operation_id,
            workflow_id=workflow_id,
            text=text,
            track=True,
            token=cancellation,
            output_profile=output_profile,
            target="full",
        )

    def _create_job(
        self,
        *,
        operation_id: str,
        workflow_id: str,
        text: str,
        track: bool,
        token: CancellationToken | None = None,
        target: SpeechTarget = "default", remaining: tuple[str, ...] = (), rate_override: str | None = None,
        popup: bool = False,
        automatic: bool = False,
        resolve_text: Callable[[CancellationToken], str] | None = None,
        output_profile: str | None = None,
        step_id: str | None = None,
    ) -> SpeechJob:
        token = token or CancellationToken()
        with self._lock:
            self.cancel_current()
            operation = self._operation_tracker.start(operation_id, "tts") if track and self._operation_tracker else None
            self._segments = remaining
            self._segment_index = 0
            self._popup_step_id = step_id
            self._current_is_automatic = automatic
            self._current = (operation_id, workflow_id, token, operation)

        def run() -> None:
            try:
                if token.is_cancelled:
                    raise CancelledError("speech was cancelled")
                resolved = resolve_text(token) if resolve_text is not None else text
                if token.is_cancelled:
                    raise CancelledError("speech was cancelled")
                segments = remaining or self._speech_text.segments(resolved, None if target == "full" else output_profile)
                if not remaining and target in {"word", "example"}:
                    segments = (segments[0 if target == "word" else 1],)
                if popup and not remaining and (target == "full" or output_profile != "english_learning_compact"):
                    segments = self._speech_text.sentences(segments)
                rate_source = self._learning_rate if output_profile == "english_learning_compact" else self._speech_rate
                rate = rate_override or (rate_source() if segments else None)
                for index, segment in enumerate(segments):
                    with self._lock:
                        if token.is_cancelled:
                            raise CancelledError("speech was cancelled")
                        self._segments = segments
                        self._segment_index = index
                    request = SpeechRequest(segment, self._voice_selector.select(segment), token, rate_override=rate)
                    self._speak_with_retry(request)
                if token.is_cancelled:
                    raise CancelledError("speech was cancelled")
                if operation is not None:
                    operation.succeed()
            except CancelledError:
                if operation is not None:
                    operation.cancel()
                raise
            except BaseException:
                if operation is not None:
                    if not token.is_cancelled:
                        operation.fail()
                raise
            finally:
                with self._lock:
                    if self._current is not None and self._current[2] is token:
                        self._current = None
                        self._segments = ()

        return SpeechJob(operation_id, workflow_id, text, run)

    def _speak_with_retry(self, request: SpeechRequest) -> None:
        for attempt in range(2):
            if request.cancellation.is_cancelled:
                raise CancelledError("speech was cancelled")
            try:
                self._speech.speak(request)
                return
            except CancelledError:
                raise
            except Exception as error:
                if request.cancellation.is_cancelled:
                    raise CancelledError("speech was cancelled") from error
                if attempt == 1:
                    raise
                if isinstance(error, SpeechUnavailableError) and error.reason == "rate_limited":
                    self._rate_limit_backoff(request.cancellation)

    def playback_position(self, workflow_id: str, *, step_id: str | None = None) -> tuple[str, tuple[str, ...]] | None:
        with self._lock:
            if (
                self._current
                and self._current[1] == workflow_id
                and (step_id is None or self._popup_step_id == step_id)
                and self._segments
            ):
                return self._current[0], self._segments[self._segment_index:]
            return None

    def is_active_for(self, workflow_id: str) -> bool:
        with self._lock:
            return self._current is not None and self._current[1] == workflow_id

    def operation_for(self, workflow_id: str) -> str | None:
        with self._lock:
            return self._current[0] if self._current is not None and self._current[1] == workflow_id else None

    @property
    def current_identity(self) -> tuple[str, str] | None:
        with self._lock:
            return (self._current[0], self._current[1]) if self._current is not None else None

    def cancel_operation(self, operation_id: str) -> bool:
        with self._lock:
            if self._current is None or self._current[0] != operation_id:
                return False
            current = self._current
            self._current = None
            self._cancel_owned(current)
        return True

    def cancel_workflow(self, workflow_id: str) -> bool:
        with self._lock:
            if self._current is None or self._current[1] != workflow_id:
                return False
            current = self._current
            self._current = None
            self._cancel_owned(current)
        return True

    def cancel_current(self) -> None:
        with self._lock:
            current = self._current
            self._current = None
            if current is not None:
                self._cancel_owned(current)

    def _cancel_owned(self, current: tuple[str, str, CancellationToken, OperationHandle | None]) -> None:
        self._segments = ()
        _operation_id, _workflow_id, token, operation = current
        token.cancel()
        if operation is not None:
            operation.cancel()
        self._speech.stop()
