from ClipAI.core.commands import CloseSession, PasteResult, StartAction
from ClipAI.core.models import PasteTarget

from test_runtime import make_runtime, workflow


def _runtime_with_paste():
    runtime, view, supervisor, outputs, listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    controller._snapshot = controller.snapshot.evolve(content="use me")
    runtime.enqueue(PasteResult(workflow_id, operation_id="paste-op"))
    runtime.drain_commands()
    return runtime, view, supervisor, outputs, listener


def test_queued_paste_cancellation_is_terminal_without_running_side_effect() -> None:
    runtime, view, supervisor, outputs, _listener = _runtime_with_paste()

    assert runtime._result_output_module.cancel_operation("paste-op") == ("paste-op",)
    runtime.drain_commands()

    assert view.output_results[-1].state == "cancelled"
    assert outputs.pasted == []
    assert supervisor.cancelled[-1] == "paste-op"


def test_inline_overlap_keeps_popup_cancellable_and_does_not_copy() -> None:
    runtime, view, supervisor, outputs, _listener = _runtime_with_paste()
    module = runtime._result_output_module
    module.paste_inline("dictation", PasteTarget("hwnd:1", 1, "Editor", "private", 1), "inline", "rejected")
    runtime.drain_commands()

    assert "rejected" not in supervisor.work
    assert outputs.clipboard_bits == b"\x00\xfforiginal\x00"
    assert module.cancel_operation("paste-op") == ("paste-op",)
    runtime.drain_commands()

    assert view.output_results[-1].operation_id == "paste-op"
    assert view.output_results[-1].state == "cancelled"
    assert outputs.pasted == []


def test_running_paste_cancellation_waits_for_real_operation_outcome() -> None:
    runtime, view, supervisor, outputs, _listener = _runtime_with_paste()
    paste_operations = runtime._result_output_module._paste_operations
    paste_operations.mark_running("paste-op")

    runtime._result_output_module.cancel_operation("paste-op")

    assert view.output_results[-1].state == "pending"
    paste_operations.finish_running_cancel()
    runtime.drain_commands()
    assert view.output_results[-1].state == "cancelled"
    assert outputs.pasted == []


def test_closing_workflow_cancels_queued_paste_before_dispatch() -> None:
    runtime, view, supervisor, outputs, _listener = _runtime_with_paste()
    workflow_id = view.snapshots[-1].session_id

    runtime.enqueue(CloseSession(workflow_id))
    runtime.drain_commands()
    supervisor.work["paste-op"]()

    assert outputs.pasted == []
    assert "paste-op" in supervisor.cancelled
