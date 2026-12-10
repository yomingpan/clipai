from __future__ import annotations

from ClipAI.core.models import SelectionCaptureOutcome, SelectionCaptureRequest

import pytest

from ClipAI.core.errors import CancelledError, InputError, SpeechUnavailableError
from ClipAI.services.speech_coordinator import SpeechCoordinator, SpeechVoiceSelector


class Reader:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0
        self.bound_request = None
        self.captured_request = None
        self.cancellation = None

    def begin_capture(self, target=None):
        self.bound_request = SelectionCaptureRequest("test-capture", None)
        return self.bound_request

    def read_text(self) -> str:
        self.calls += 1
        return self.text

    def capture(self, cancellation=None, *, target=None, request=None):
        self.captured_request = request
        self.cancellation = cancellation
        text = self.read_text()
        return SelectionCaptureOutcome(text, "selected" if text else "none")


class Speech:
    def __init__(self, error: BaseException | None = None) -> None:
        self.requests = []
        self.stops = 0
        self.error = error

    def speak(self, request) -> None:
        self.requests.append(request)
        if self.error is not None:
            raise self.error

    def stop(self) -> None:
        self.stops += 1


class Handle:
    def __init__(self) -> None:
        self.outcomes: list[str] = []

    def succeed(self) -> None:
        self.outcomes.append("success")

    def fail(self) -> None:
        self.outcomes.append("error")

    def cancel(self) -> None:
        self.outcomes.append("cancel")


class Tracker:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Handle]] = []

    def start(self, operation_id: str, kind: str) -> Handle:
        handle = Handle()
        self.calls.append((operation_id, kind, handle))
        return handle


def make_coordinator(*, clipboard="clipboard", selection="selected", speech=None, tracker=None, speech_rate=None, **options):
    clipboard_reader = Reader(clipboard)
    selection_reader = Reader(selection)
    speech = speech or Speech()
    tracker = tracker or Tracker()
    coordinator = SpeechCoordinator(
        clipboard=clipboard_reader,
        selection_reader=selection_reader,
        speech=speech,
        voice_selector=SpeechVoiceSelector("en-GB-TestVoice"),
        operation_tracker=tracker,
        speech_rate=speech_rate,
        **options,
    )
    return coordinator, clipboard_reader, selection_reader, speech, tracker


@pytest.mark.parametrize(("target", "expected"), [
    ("pair", ["apple", "An apple fell."]),
    ("word", ["apple"]),
    ("example", ["An apple fell."]),
    ("full", ["apple", "蘋果", "An apple fell."]),
])
def test_learning_card_speech_targets(target, expected):
    coordinator, _, _, speech, _ = make_coordinator()
    coordinator.create_text_job(operation_id="replay", workflow_id="card",
                                text="apple\n蘋果\nAn apple fell.",
                                output_profile="english_learning_compact", target=target).run()
    assert [request.text for request in speech.requests] == expected


def test_frozen_clipboard_does_not_override_selection_or_configured_voice() -> None:
    coordinator, clipboard, selection, speech, tracker = make_coordinator()
    job = coordinator.create_job(clipboard_only=False)
    job.run()
    assert selection.calls == 1
    assert clipboard.calls == 1
    assert speech.requests[0].text == "selected"
    assert speech.requests[0].voice_override == "en-GB-TestVoice"
    assert tracker.calls == []


def test_clipboard_only_does_not_read_selection_and_cjk_uses_default_voice() -> None:
    coordinator, clipboard, selection, speech, _tracker = make_coordinator(clipboard="你好", selection="wrong")
    coordinator.create_job(clipboard_only=True).run()
    assert selection.calls == 0
    assert clipboard.calls == 1
    assert speech.requests[0].voice_override is None


@pytest.mark.parametrize(
    "text",
    (
        "これは日本語です。",
        "ひらがなだけ",
        "カタカナ",
        "ﾊﾝｶｸｶﾀｶﾅ",
    ),
)
def test_japanese_text_uses_configured_japanese_voice(text: str) -> None:
    speech = Speech()
    coordinator = SpeechCoordinator(
        clipboard=Reader(""),
        selection_reader=Reader(""),
        speech=speech,
        voice_selector=SpeechVoiceSelector(
            "en-GB-TestVoice",
            japanese_voice="ja-JP-NanamiNeural",
        ),
    )

    coordinator.create_text_job(
        operation_id="japanese-speech",
        workflow_id="workflow",
        text=text,
    ).run()

    assert speech.requests[0].voice_override == "ja-JP-NanamiNeural"


def test_empty_preprocessed_text_is_successful_noop() -> None:
    coordinator, _clipboard, _selection, speech, tracker = make_coordinator(clipboard="```py\npass\n```", selection="")
    coordinator.create_job(clipboard_only=False).run()
    assert speech.requests == []
    assert tracker.calls == []


def test_new_job_cancels_old_job_without_old_completion_overwriting_new() -> None:
    coordinator, _clipboard, _selection, _speech, tracker = make_coordinator()
    old_job = coordinator.create_job(clipboard_only=False)
    new_job = coordinator.create_job(clipboard_only=False)
    with pytest.raises(CancelledError):
        old_job.run()
    new_job.run()
    assert old_job.operation_id != new_job.operation_id
    assert tracker.calls == []


def test_each_trigger_reads_the_current_selection_again() -> None:
    coordinator, _clipboard, selection, speech, _tracker = make_coordinator()
    for value in ("first", "second", "third"):
        selection.text = value
        coordinator.create_job(clipboard_only=False).run()
    assert [request.text for request in speech.requests] == ["first", "second", "third"]
    assert selection.calls == 3


def test_selection_source_is_bound_at_admission_and_read_with_token_in_worker() -> None:
    coordinator, _clipboard, selection, speech, _tracker = make_coordinator()
    selection.text = "captured now"
    job = coordinator.create_job(clipboard_only=False)
    assert selection.bound_request is not None
    assert selection.calls == 0

    job.run()

    assert speech.requests[0].text == "captured now"
    assert selection.captured_request is selection.bound_request
    assert selection.cancellation is speech.requests[0].cancellation


def test_cancelled_global_job_never_probes_selection_or_reads_clipboard() -> None:
    coordinator, clipboard, selection, speech, _tracker = make_coordinator()
    job = coordinator.create_job(clipboard_only=False)
    coordinator.cancel_operation(job.operation_id)
    with pytest.raises(CancelledError):
        job.run()
    assert selection.calls == clipboard.calls == 0
    assert speech.requests == []


def test_speech_speed_is_captured_when_worker_starts() -> None:
    active_rate = ["+0%"]
    coordinator, _clipboard, _selection, speech, _tracker = make_coordinator(
        speech_rate=lambda: active_rate[0],
    )
    job = coordinator.create_text_job(operation_id="speech-1", workflow_id="workflow", text="hello")
    active_rate[0] = "+25%"

    job.run()
    active_rate[0] = "+50%"

    assert speech.requests[0].rate_override == "+25%"


def test_speech_error_is_propagated_after_one_retry_without_recapturing_input() -> None:
    coordinator, _clipboard, selection, speech, tracker = make_coordinator(speech=Speech(RuntimeError("tts failed")))
    job = coordinator.create_job(clipboard_only=False)
    with pytest.raises(RuntimeError, match="tts failed"):
        job.run()
    assert selection.calls == 1
    assert [request.text for request in speech.requests] == ["selected", "selected"]
    assert tracker.calls == []


@pytest.mark.parametrize("reason", ["failed", "network", "no_audio", "rate_limited"])
def test_only_rate_limited_speech_waits_and_only_before_the_retry(reason):
    waits = []
    speech = Speech(SpeechUnavailableError(reason))
    coordinator, *_ = make_coordinator(
        speech=speech, rate_limit_backoff=lambda token: waits.append(token),
    )
    with pytest.raises(SpeechUnavailableError):
        coordinator.create_job(clipboard_only=False).run()
    assert waits == ([speech.requests[0].cancellation] if reason == "rate_limited" else [])
    assert len(speech.requests) == 2


def test_cancellation_while_waiting_for_rate_limit_prevents_retry():
    speech = Speech(SpeechUnavailableError("rate_limited"))
    coordinator, *_ = make_coordinator(
        speech=speech, rate_limit_backoff=lambda _token: coordinator.cancel_operation(job.operation_id),
    )
    job = coordinator.create_job(clipboard_only=False)
    with pytest.raises(CancelledError):
        job.run()
    assert len(speech.requests) == 1


@pytest.mark.parametrize("meaning", ["**開胃菜**", "前菜のことです。"])
def test_learning_speech_retries_only_the_failed_segment(meaning) -> None:
    class IntermittentSpeech(Speech):
        def speak(self, request) -> None:
            super().speak(request)
            if len(self.requests) == 2:
                raise RuntimeError("temporary playback failure")

    coordinator, _, _, speech, _ = make_coordinator(speech=IntermittentSpeech())
    job = coordinator.create_text_job(
        operation_id="speech",
        workflow_id="workflow",
        text=f"**appetizer**\n{meaning}\n\nWe ordered an appetizer.\n記憶：先吃的小菜。",
        output_profile="english_learning_compact",
    )
    job.run()

    assert [request.text for request in speech.requests] == [
        "appetizer", "We ordered an appetizer.", "We ordered an appetizer.",
    ]
    assert all(request.voice_override == "en-GB-TestVoice" for request in speech.requests)


def test_cancel_during_learning_speech_prevents_retry_and_example() -> None:
    class CancellingSpeech(Speech):
        def speak(self, request) -> None:
            super().speak(request)
            coordinator.cancel_operation("speech")
            raise RuntimeError("playback was interrupted")

    coordinator, _, _, speech, _ = make_coordinator(speech=CancellingSpeech())
    job = coordinator.create_text_job(
        operation_id="speech",
        workflow_id="workflow",
        text="appetizer\n開胃菜\nWe ordered an appetizer.",
        output_profile="english_learning_compact",
    )
    with pytest.raises(CancelledError):
        job.run()

    assert [request.text for request in speech.requests] == ["appetizer"]
    assert coordinator.current_identity is None


def test_learning_speech_does_not_play_a_localized_explanation_in_place_of_an_example() -> None:
    coordinator, _, _, speech, _ = make_coordinator()
    job = coordinator.create_text_job(
        operation_id="speech",
        workflow_id="workflow",
        text="appetizer\n開胃菜\n點餐時可以用。",
        output_profile="english_learning_compact",
    )

    with pytest.raises(InputError):
        job.run()
    assert speech.requests == []


def test_retime_replays_only_the_current_example_at_the_new_speed():
    class SlowExample(Speech):
        def speak(self, request):
            super().speak(request)
            if len(self.requests) == 2:
                operation, remaining = coordinator.playback_position("card")
                assert coordinator.cancel_operation(operation)
                coordinator.create_text_job(operation_id="slow", workflow_id="card", text="",
                                            remaining=remaining, rate_override="-25%").run()

    coordinator, _, _, speech, _ = make_coordinator(speech=SlowExample())
    with pytest.raises(CancelledError):
        coordinator.create_text_job(operation_id="original", workflow_id="card",
                                    text="apple\nAn apple fell.", output_profile="english_learning_compact").run()
    assert [(r.text, r.rate_override) for r in speech.requests] == [
        ("apple", "+0%"), ("An apple fell.", "+0%"), ("An apple fell.", "-25%"),
    ]
    assert coordinator.playback_position("card") is None


def test_cancel_by_old_operation_id_does_not_stop_new_speech() -> None:
    coordinator, _clipboard, _selection, speech, _tracker = make_coordinator()
    old = coordinator.create_text_job(operation_id="old", workflow_id="a", text="old")
    new = coordinator.create_text_job(operation_id="new", workflow_id="b", text="new")
    assert coordinator.cancel_operation(old.operation_id) is False
    assert coordinator.operation_for("b") == new.operation_id
    assert speech.stops == 1
