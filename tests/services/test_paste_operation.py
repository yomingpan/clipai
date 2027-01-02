from __future__ import annotations

import pytest

from dataclasses import dataclass
import logging
import threading

from ClipAI.core.errors import CancelledError, InputError, PasteFailure
from ClipAI.core.models import PasteDispatchReceipt, PasteRequest, PasteTarget
from ClipAI.platform.keyboard import SystemKeyboardOutput
from ClipAI.services.clipboard_transaction import ClipboardTransactionCoordinator
from ClipAI.services.paste_operation import PasteOperationCoordinator


TARGET = PasteTarget("hwnd:10", 42, "Notepad", "Untitled", 1)


@dataclass(frozen=True)
class Snapshot:
    value: str


class Clipboard:
    def __init__(self) -> None:
        self.value = "original"
        self.sequence = 1
        self.transient_writes: list[str] = []
        self.snapshot_error: Exception | None = None
        self.sequence_error_after_write: Exception | None = None
        self.restore_error: Exception | None = None
        self.external_change = False

    def snapshot(self) -> Snapshot:
        if self.snapshot_error is not None:
            raise self.snapshot_error
        return Snapshot(self.value)

    def read_text(self) -> str:
        return self.value

    def write_text(self, text: str) -> None:
        self.value = text
        self.sequence += 1

    def write_transient_text(self, text: str) -> None:
        self.value = text
        self.sequence += 1
        self.transient_writes.append(text)

    def sequence_number(self) -> int:
        if self.transient_writes and self.sequence_error_after_write is not None:
            raise self.sequence_error_after_write
        return self.sequence

    def restore_if_unchanged(self, snapshot: Snapshot, expected_sequence: int) -> bool:
        if self.restore_error is not None:
            raise self.restore_error
        if self.external_change:
            self.write_text("external")
            return False
        if self.sequence != expected_sequence:
            return False
        self.write_text(snapshot.value)
        return True


class Dispatcher:
    def __init__(self) -> None:
        self.calls = 0
        self.before_dispatch = None
        self.after_dispatch = None
        self.error: Exception | None = None
        self.dispatch_started: threading.Event | None = None
        self.release_dispatch: threading.Event | None = None

    def dispatch(self, operation_id: str, target: PasteTarget, cancellation) -> PasteDispatchReceipt:
        assert operation_id
        assert target == TARGET
        if self.before_dispatch is not None:
            self.before_dispatch(cancellation)
        if cancellation.is_cancelled:
            raise CancelledError("Paste was cancelled before dispatch.")
        if self.error is not None:
            raise self.error
        if self.dispatch_started is not None:
            self.dispatch_started.set()
        if self.release_dispatch is not None:
            self.release_dispatch.wait(1)
        if cancellation.is_cancelled:
            raise CancelledError("Paste was cancelled before dispatch.")
        self.calls += 1
        if self.after_dispatch is not None:
            self.after_dispatch(cancellation)
        return PasteDispatchReceipt("dispatched_unconfirmed")


def request(operation_id: str = "paste-1", workflow_id: str = "workflow-1") -> PasteRequest:
    return PasteRequest(operation_id, workflow_id, "result", TARGET)


def coordinator(clipboard: Clipboard, dispatcher: Dispatcher):
    completions = []
    paste = PasteOperationCoordinator(
        clipboard_transactions=ClipboardTransactionCoordinator(clipboard),
        dispatcher=dispatcher,
        completion_sink=completions.append,
    )
    return paste, completions


def execute_once(clipboard: Clipboard, dispatcher, paste_request: PasteRequest | None = None):
    paste_request = paste_request or request()
    paste, completions = coordinator(clipboard, dispatcher)
    assert paste.admit(paste_request) is True
    paste.execute(paste_request.operation_id)
    assert len(completions) == 1
    return completions[0].outcome


def test_preservation_failure_is_fail_closed_before_dispatch() -> None:
    clipboard = Clipboard()
    clipboard.snapshot_error = InputError("Clipboard cannot be completely preserved.")
    dispatcher = Dispatcher()

    outcome = execute_once(clipboard, dispatcher)

    assert outcome.state == "failed"
    assert outcome.delivery == "not_dispatched"
    assert outcome.cleanup == "not_required"
    assert outcome.reason == "clipboard_unavailable"
    assert dispatcher.calls == 0
    assert clipboard.transient_writes == []
    assert clipboard.value == "original"


def test_normal_dispatch_is_reported_as_unconfirmed_and_restores_clipboard() -> None:
    clipboard = Clipboard()
    dispatcher = Dispatcher()

    outcome = execute_once(clipboard, dispatcher)

    assert outcome.state == "dispatched_unconfirmed"
    assert outcome.delivery == "dispatched_unconfirmed"
    assert outcome.cleanup == "restored"
    assert dispatcher.calls == 1
    assert clipboard.transient_writes == ["result"]
    assert clipboard.value == "original"


def test_paste_trace_links_dispatch_and_cleanup_without_content_or_titles(caplog) -> None:
    clipboard = Clipboard()
    dispatcher = Dispatcher()
    private_text = "private paste payload"
    caplog.set_level(logging.INFO)

    outcome = execute_once(
        clipboard,
        dispatcher,
        PasteRequest("paste-trace", "workflow-trace", private_text, TARGET),
    )

    assert outcome.state == "dispatched_unconfirmed"
    trace = caplog.text
    assert "operation_id=paste-trace" in trace
    assert "workflow_id=workflow-trace" in trace
    assert "stage=admitted" in trace
    assert "stage=transient_written" in trace
    assert "stage=dispatch_started" in trace
    assert "stage=dispatch_returned" in trace
    assert "stage=cleanup" in trace
    assert "stage=terminal" in trace
    assert "target_window=hwnd:10" in trace
    assert "target_process_id=42" in trace
    assert private_text not in trace
    assert "Notepad" not in trace
    assert "Untitled" not in trace


def test_system_dispatch_keeps_transient_text_until_target_consumes_paste() -> None:
    clipboard = Clipboard()
    consumed = []
    dispatcher = SystemKeyboardOutput(
        modifier_is_pressed=lambda _modifier: False,
        wait=lambda _delay: consumed.append(clipboard.read_text()),
        paste_shortcut=lambda: None,
        target_is_valid=lambda _target: True,
        activate_target=lambda _target: True,
        target_is_foreground=lambda _target: True,
    )

    outcome = execute_once(clipboard, dispatcher)

    assert (consumed, clipboard.value, outcome.state) == (
        ["result"],
        "original",
        "dispatched_unconfirmed",
    )


def test_cleanup_failure_preserves_dispatch_truth_and_does_not_become_failed() -> None:
    clipboard = Clipboard()
    clipboard.restore_error = OSError("restore failed")
    dispatcher = Dispatcher()

    outcome = execute_once(clipboard, dispatcher)

    assert outcome.state == "cleanup_failed"
    assert outcome.delivery == "dispatched_unconfirmed"
    assert outcome.cleanup == "failed"
    assert dispatcher.calls == 1
    assert clipboard.value == "result"
    assert "may already be pasted" in outcome.message.lower()


def test_sequence_failure_after_mutation_never_dispatches_and_reports_cleanup_failure() -> None:
    clipboard = Clipboard()
    clipboard.sequence_error_after_write = OSError("sequence unavailable")
    dispatcher = Dispatcher()

    outcome = execute_once(clipboard, dispatcher)

    assert outcome.state == "cleanup_failed"
    assert outcome.delivery == "not_dispatched"
    assert outcome.cleanup == "failed"
    assert dispatcher.calls == 0
    assert clipboard.value == "result"


def test_cancellation_before_run_has_no_clipboard_or_keyboard_side_effect() -> None:
    clipboard = Clipboard()
    dispatcher = Dispatcher()
    paste, completions = coordinator(clipboard, dispatcher)
    assert paste.admit(request()) is True
    assert paste.request_cancel("paste-1") is True
    paste.execute("paste-1")

    assert len(completions) == 1
    outcome = completions[0].outcome

    assert outcome.state == "cancelled"
    assert outcome.delivery == "not_dispatched"
    assert clipboard.transient_writes == []
    assert dispatcher.calls == 0


def test_submission_failure_settles_once_and_releases_single_flight_membership() -> None:
    clipboard = Clipboard()
    dispatcher = Dispatcher()
    paste, completions = coordinator(clipboard, dispatcher)
    assert paste.admit(request("failed-start")) is True

    assert paste.fail_to_start("failed-start", RuntimeError("executor closed")) is True
    paste.execute("failed-start")

    assert len(completions) == 1
    assert completions[0].outcome.state == "failed"
    assert completions[0].outcome.delivery == "not_dispatched"
    assert paste.admit(request("next")) is True


def test_running_cancellation_waits_for_cleanup_before_terminal_completion() -> None:
    clipboard = Clipboard()
    dispatcher = Dispatcher()
    dispatcher.dispatch_started = threading.Event()
    dispatcher.release_dispatch = threading.Event()
    paste, completions = coordinator(clipboard, dispatcher)
    assert paste.admit(request()) is True
    worker = threading.Thread(target=lambda: paste.execute("paste-1"))
    worker.start()
    assert dispatcher.dispatch_started.wait(1)

    assert paste.request_cancel("paste-1") is True
    assert completions == []
    dispatcher.release_dispatch.set()
    worker.join(1)

    assert len(completions) == 1
    assert completions[0].outcome.state == "cancelled"
    assert completions[0].outcome.cleanup == "restored"
    assert dispatcher.calls == 0


def test_cancellation_at_dispatch_gate_restores_without_sending_keys() -> None:
    clipboard = Clipboard()
    dispatcher = Dispatcher()
    dispatcher.before_dispatch = lambda cancellation: cancellation.cancel()

    outcome = execute_once(clipboard, dispatcher)

    assert outcome.state == "cancelled"
    assert outcome.delivery == "not_dispatched"
    assert outcome.cleanup == "restored"
    assert dispatcher.calls == 0
    assert clipboard.value == "original"


def test_cancellation_after_dispatch_never_erases_commit_truth() -> None:
    clipboard = Clipboard()
    dispatcher = Dispatcher()
    dispatcher.after_dispatch = lambda cancellation: cancellation.cancel()

    outcome = execute_once(clipboard, dispatcher)

    assert outcome.state == "dispatched_unconfirmed"
    assert outcome.delivery == "dispatched_unconfirmed"
    assert dispatcher.calls == 1


def test_new_operation_is_rejected_until_older_operation_reaches_terminal_outcome() -> None:
    clipboard = Clipboard()
    dispatcher = Dispatcher()
    paste, completions = coordinator(clipboard, dispatcher)
    assert paste.admit(request("older")) is True

    assert paste.admit(request("newer")) is False
    assert completions[-1].operation_id == "newer"
    assert completions[-1].outcome.state == "failed"
    assert completions[-1].outcome.reason == "another_paste_active"

    assert paste.request_cancel("older") is True
    older_outcome = completions[-1].outcome
    assert paste.admit(request("after-terminal")) is True
    paste.execute("after-terminal")
    newer_outcome = completions[-1].outcome

    assert older_outcome.state == "cancelled"
    assert newer_outcome.state == "dispatched_unconfirmed"
    assert dispatcher.calls == 1


def test_running_same_operation_twice_never_dispatches_twice() -> None:
    clipboard = Clipboard()
    dispatcher = Dispatcher()
    paste, completions = coordinator(clipboard, dispatcher)
    assert paste.admit(request()) is True

    paste.execute("paste-1")
    paste.execute("paste-1")

    assert len(completions) == 1
    assert dispatcher.calls == 1


def test_running_operation_rejects_overlap_from_another_workflow() -> None:
    clipboard = Clipboard()
    dispatcher = Dispatcher()
    dispatcher.dispatch_started = threading.Event()
    dispatcher.release_dispatch = threading.Event()
    paste, completions = coordinator(clipboard, dispatcher)
    assert paste.admit(request("older")) is True
    worker = threading.Thread(target=lambda: paste.execute("older"))
    worker.start()
    assert dispatcher.dispatch_started.wait(1)

    assert paste.admit(request("newer", "workflow-2")) is False
    assert completions[-1].operation_id == "newer"
    assert completions[-1].outcome.state == "failed"

    dispatcher.release_dispatch.set()
    worker.join(1)
    assert completions[-1].operation_id == "older"
    assert completions[-1].outcome.state == "dispatched_unconfirmed"
    assert dispatcher.calls == 1


def test_external_clipboard_change_is_not_overwritten_and_is_visible_in_outcome() -> None:
    clipboard = Clipboard()
    clipboard.external_change = True
    dispatcher = Dispatcher()

    outcome = execute_once(clipboard, dispatcher)

    assert outcome.state == "dispatched_unconfirmed"
    assert outcome.cleanup == "external_change"
    assert clipboard.value == "external"


def test_untyped_dispatch_failure_is_reported_as_unknown_without_message_inference() -> None:
    clipboard = Clipboard()
    dispatcher = Dispatcher()
    dispatcher.error = RuntimeError("arbitrary adapter detail")

    outcome = execute_once(clipboard, dispatcher)

    assert outcome.state == "failed"
    assert outcome.reason == "unknown"


def test_completion_is_emitted_after_transaction_and_membership_release() -> None:
    clipboard = Clipboard()
    transactions = ClipboardTransactionCoordinator(clipboard)
    dispatcher = Dispatcher()
    paste = None
    completions = []

    def complete(command) -> None:
        completions.append(command)
        transactions.write_text("fallback")
        assert paste.admit(request("next")) is True

    paste = PasteOperationCoordinator(
        clipboard_transactions=transactions,
        dispatcher=dispatcher,
        completion_sink=complete,
    )
    assert paste.admit(request()) is True

    paste.execute("paste-1")

    assert len(completions) == 1
    assert clipboard.value == "fallback"


def test_word_paste_never_retargets_or_overwrites_later_clipboard():
    from dataclasses import replace
    from ClipAI.core.models import SelectionSource, DirectSelection, WorkflowOrigin

    class GuardedClipboard(Clipboard):
        def write_transient_if_unchanged(self, text, expected_sequence):
            if case == "during_snapshot":
                self.write_text("user")
            if self.sequence != expected_sequence:
                return 0
            self.write_transient_text(text)
            return self.sequence

    source = SelectionSource(TARGET.external_ref, "hwnd:11")
    proof = DirectSelection(source, "tested", "document", 2, 5, "早安。", "winword")
    target = replace(TARGET, application_name="WINWORD", direct_selection=proof)
    for case in ("before_dispatch", "after_dispatch", "during_snapshot", "cancel", "ok"):
        clipboard = GuardedClipboard()
        keyboard = Dispatcher()
        completions, calls = [], []

        def dispatch(expected, cancellation, owns):
            assert expected == proof
            if case == "before_dispatch":
                clipboard.write_text("user")
            if not owns():
                raise PasteFailure("clipboard_unavailable", "changed")
            calls.append(clipboard.value)
            if case == "after_dispatch":
                clipboard.write_text("user")
            return PasteDispatchReceipt("dispatched_unconfirmed")

        paste = PasteOperationCoordinator(
            clipboard_transactions=ClipboardTransactionCoordinator(clipboard),
            dispatcher=keyboard, completion_sink=completions.append, word_dispatch=dispatch,
        )
        assert paste.admit(PasteRequest("op", "wf", "Good morning.", target, WorkflowOrigin("wf", "step")))
        if case == "cancel":
            paste.request_cancel("op")
        paste.execute("op")
        paste.execute("op")
        assert keyboard.calls == 0 and len(completions) == 1
        dispatched = case in ("after_dispatch", "ok")
        assert calls == (["Good morning."] if dispatched else [])
        assert (completions[0].outcome.delivery == "dispatched_unconfirmed") is dispatched
        assert clipboard.value == ("original" if case in ("ok", "cancel") else "user")


def test_english_direct_exact_vocabulary_and_source_boundary():
    from dataclasses import replace
    from ClipAI.core.models import InputTarget, SelectionCaptureRequest, SelectionSource, DirectSelection, WorkflowStep
    from ClipAI.services.english_direct_paste import bind_english_paste

    target = replace(TARGET, application_name="WINWORD")
    source = SelectionSource(target.external_ref, "hwnd:11")
    external = InputTarget("external_text", selection_request=SelectionCaptureRequest("capture", source))
    for phrase, translation in (
        ("早安。", "Good morning."), ("晚安。", "Good night."),
        ("謝謝你。", "Thank you."), ("明天見。", "See you tomorrow."),
    ):
        proof = DirectSelection(source, "tested", "document", 0, len(phrase), phrase, "winword")
        intent = bind_english_paste("step", external, target, lambda _: proof)
        step = WorkflowStep(
            "step", "translate_to_english", "English", phrase, translation, "plain_text",
            input_source="selection", provider_text_unchanged=True,
        )
        assert not intent.preview_reason(step, target)
        assert not intent.preview_reason(replace(step, result_text=translation.removesuffix(".")), target)
        for mismatch in (
            replace(step, input_source="screenshot"), replace(step, input_source="clipboard"),
            replace(step, action_id="other"), replace(step, input_text=""),
            replace(step, result_text=translation + " "), replace(step, result_text=""),
            replace(step, press_type="long"), replace(step, output_profile="markdown"),
        ):
            assert intent.preview_reason(mismatch, target)
    for text in ("早安", "同意。", "匯款。", "早安。" * 50, "早安。\n晚安。"):
        proof = DirectSelection(source, "tested", "document", 0, len(text), text, "winword")
        intent = bind_english_paste("step", external, target, lambda _: proof)
        assert intent.preview_reason(replace(step, input_text=text), target)


def test_ocr_inserts_only_at_original_native_caret():
    from dataclasses import replace
    from ClipAI.core.models import DirectSelection, EntryActionRef, InputTarget, SelectionCaptureRequest, SelectionSource, WorkflowStep
    from ClipAI.services.english_direct_paste import bind_english_paste

    target = replace(TARGET, application_name="editor")
    source = SelectionSource(target.external_ref, "hwnd:11")
    external = InputTarget("external_text", selection_request=SelectionCaptureRequest("capture", source))
    action = EntryActionRef("extract_screenshot_text", "short")
    caret = DirectSelection(source, "edit", "Document", 3, 3, "", "editor", b"digest", "native_edit")
    step = WorkflowStep(
        "step", action.action_id, "OCR", "", "recognized", "plain_text",
        input_source="screenshot", provider_text_unchanged=True,
    )
    intent = bind_english_paste("step", external, target, lambda _: caret, action=action)
    assert intent.target.direct_selection == caret
    assert intent.preview_reason(step, target) == ""
    assert intent.preview_reason(replace(step, input_source="clipboard"), target)
    assert intent.preview_reason(step, replace(target, external_focus_epoch=9))
    selection = replace(caret, end=4, text="x")
    refusal = bind_english_paste("step", external, target, lambda _: selection, action=action)
    assert refusal.target is None and refusal.preview_reason(step, target)


def test_uncertain_direct_write_does_not_settle_as_success():
    from ClipAI.core.models import OutputOperationIntent, PasteOutcome, WorkflowOrigin
    from ClipAI.services.output_operation import paste_outcome_result

    intent = OutputOperationIntent("paste-op", "workflow", "paste", "result", WorkflowOrigin("workflow", "step"))
    outcome = PasteOutcome(
        "dispatched_unconfirmed", "dispatched_unconfirmed", "not_required", "Check the target.",
        needs_review=True,
    )
    result = paste_outcome_result(intent, outcome)
    assert result.state == "failed"
    assert result.error.message == "Check the target."


@pytest.mark.parametrize("entry", ["shortcut", "panel"])
@pytest.mark.parametrize(("action_id", "press", "method", "shape", "accepted"), [
    ("translate_to_english", "short", "native_edit", "selection", True),
    ("translate_to_english", "long", "native_edit", "selection", True),
    ("translate_to_traditional_chinese", "short", "native_edit", "selection", True),
    ("shorten_content", "short", "native_edit", "selection", True),
    ("shorten_content", "long", "native_edit", "selection", True),
    ("personal_style_informal", "short", "native_edit", "selection", True),
    ("personal_style_oral", "short", "native_edit", "selection", True),
    ("personal_style_presentation", "short", "native_edit", "selection", True),
    ("intent_preserving_dictation_editor", "short", "native_edit", "selection", True),
    ("extract_screenshot_text", "short", "native_edit", "caret", True),
    ("extract_screenshot_text", "long", "native_edit", "caret", True),
    ("extract_screenshot_text", "short", "native_edit", "selection", False),
    ("extract_screenshot_text", "short", "word_range", "caret", False),
    ("shorten_content", "short", "word_range", "selection", False),
    ("translate_to_english", "long", "uia_fixture", "selection", False),
    ("shorten_content", "short", "native_edit", "caret", False),
    ("shorten_content", "short", None, "selection", False),
])
def test_direct_edit_capability_is_shared_by_both_inputs(entry, action_id, press, method, shape, accepted):
    from dataclasses import replace
    from unittest.mock import Mock

    from ClipAI.core.models import (
        DirectPastePreparation, DirectSelection, EntryActionRef, InputTarget,
        SelectionCaptureRequest, SelectionSource, WorkflowStep,
    )
    from ClipAI.services.english_direct_paste import bind_english_paste

    target = replace(TARGET, application_name="IndependentEditor")
    source = SelectionSource(target.external_ref, "hwnd:11")
    text = "synthetic" if shape == "selection" else ""
    proof = None if method is None else DirectSelection(
        source, "tested", "draft", 3, 3 + len(text), text, "independenteditor", b"proof", method,
    )
    prepared = DirectPastePreparation(proof) if entry == "panel" else None
    capture = Mock(return_value=proof)
    action = EntryActionRef(action_id, press)
    intent = bind_english_paste(
        "step", InputTarget("external_text", selection_request=SelectionCaptureRequest("test", source),
                           prepared_direct_paste=prepared),
        target, capture, action=action,
    )
    assert (intent.target is not None) is accepted
    assert capture.call_count == (1 if entry == "shortcut" else 0)
    step = WorkflowStep(
        "step", action_id, "Synthetic action", text, "result", "plain_text",
        press_type=press, input_source="screenshot" if action_id == "extract_screenshot_text" else "selection",
        provider_text_unchanged=True,
    )
    assert bool(intent.preview_reason(step, target)) is not accepted
    assert intent.preview_reason(step, replace(target, external_focus_epoch=100))

@pytest.mark.parametrize("case", ["ok", "external", "focus"])
def test_shared_uia_transaction_stages_plain_text_and_restores_conditionally(case):
    from dataclasses import replace
    from ClipAI.core.models import DirectSelection, SelectionSource, WorkflowOrigin

    class PlainClipboard(Clipboard):
        def stage_guarded_text(self, text, *, plain_text_only=False):
            assert plain_text_only
            snapshot = self.snapshot()
            self.write_transient_text(text)
            return snapshot, self.sequence

    clipboard = PlainClipboard()
    source = SelectionSource(TARGET.external_ref, "hwnd:11")
    proof = DirectSelection(source, "uia", "control", 0, 6, "sample", "notepad", b"proof", "uia_selection")
    target = replace(TARGET, direct_selection=proof)
    visited = True
    calls, outcomes = [], []
    normal_dispatcher = Dispatcher()

    def guarded_dispatch(bound, request, cancellation, owns):
        nonlocal visited
        assert clipboard.value == request.text and bound == proof
        if case == "external":
            clipboard.write_text("new copy")
        if case == "focus":
            visited = False
        if not owns():
            raise PasteFailure("target_changed", "Selection or clipboard changed")
        calls.append(request.text)
        return PasteDispatchReceipt("dispatched_unconfirmed")

    coordinator = PasteOperationCoordinator(
        clipboard_transactions=ClipboardTransactionCoordinator(clipboard),
        dispatcher=normal_dispatcher, completion_sink=outcomes.append,
        direct_target_is_current=lambda _: visited,
        uia_selection_dispatch=guarded_dispatch,
    )
    request = PasteRequest("op", "workflow", "arbitrary wording", target, WorkflowOrigin("workflow", "step"))
    assert coordinator.admit(request)
    coordinator.execute(request.operation_id)
    assert calls == (["arbitrary wording"] if case == "ok" else [])
    assert normal_dispatcher.calls == 0
    assert clipboard.value == ("new copy" if case == "external" else "original")
    assert outcomes[0].outcome.delivery == ("dispatched_unconfirmed" if case == "ok" else "not_dispatched")
