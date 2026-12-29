from __future__ import annotations

import logging
import pytest

from ClipAI.app.config_loader import load_config_bundle
from ClipAI.app.runtime_entry_panel import EntryPanelRuntimeModule
from ClipAI.core.commands import (
    EntryPanelActionSelected,
    EntryPanelBack,
    EntryPanelSlotSelected,
    EntryPanelToggleDensity,
    RetryEntryPanelInput,
    SetEntryPanelDensity,
)
from ClipAI.core.models import (
    ActionStartAdmission,
    ActiveWorkflowContext,
    DirectSelection,
    EntryActionRef,
    ExternalWindowActivationOutcome,
    ExternalWindowRef,
    ImageContent,
    InputDocument,
    ModifierHoldId,
    PreparedInput,
)
from ClipAI.services.entry_panel import EntryPanelCoordinator
from ClipAI.services.recent_actions import RecentActionHistory
from ClipAI.core.commands import UseEntryPanelClipboard
from ClipAI.core.commands import CloseEntryPanel, EntryPanelInputPreparationProgress
from ClipAI.core.models import SelectionCaptureOutcome, SelectionCaptureRequest, SelectionSource
from ClipAI.platform.external_window import SystemExternalWindowActivator


class Presenter:
    def __init__(self, events: list[str] | None = None) -> None:
        self.snapshots = []
        self.popup_transitions = []
        self.focus_handoffs = []
        self.events = events

    def present_entry_panel(self, snapshot) -> None:
        self.snapshots.append(snapshot)
        if self.events is not None:
            self.events.append("panel:presented")

    def transition_entry_panel_to_popup(self, panel_id, workflow_id) -> None:
        self.popup_transitions.append((panel_id, workflow_id))

    def handoff_entry_panel_focus(self, panel_id, target) -> bool:
        self.focus_handoffs.append((panel_id, target))
        self.present_entry_panel(None)
        return True


class Supervisor:
    def __init__(self) -> None:
        self.work = {}
        self.cancelled = []
        self.task_classes = {}

    def submit(self, task_id, work, on_unhandled_error, *, task_class="interactive", cancellation_hook=None):
        del on_unhandled_error, cancellation_hook
        self.work[task_id] = work
        self.task_classes[task_id] = task_class

    def cancel(self, task_id) -> None:
        self.cancelled.append(task_id)


class Workflows:
    def __init__(self, *, foreground_workflow_id=None, block_reason="") -> None:
        self.foreground_workflow_id = foreground_workflow_id
        self.block_reason = block_reason
        self.starts = []
        self.direct_requests = []

    def start_action(
        self,
        action_id,
        press_type,
        *,
        result_route="popup",
        direct=False,
        input_target=None,
        admission_origin="shortcut",
        before_first_projection=None,
    ):
        self.starts.append((action_id, press_type, result_route, input_target, admission_origin))
        self.direct_requests.append(direct)
        if before_first_projection is not None:
            before_first_projection("workflow-1")
        return ActionStartAdmission("accepted", workflow_id="workflow-1")

    def entry_panel_question_block_reason(self, target):
        if target.document is not None and target.document.image is not None:
            return "Text is required."
        return self.block_reason

    def open_contextual_question(self, *, input_target, before_first_projection):
        self.starts.append(("question", input_target))
        before_first_projection("workflow-1")
        return ActionStartAdmission("accepted", workflow_id="workflow-1")

    def entry_panel_action_block_reason(self, _action):
        return self.block_reason


class Activator:
    def __init__(self, outcome=ExternalWindowActivationOutcome("activated")) -> None:
        self.outcome = outcome
        self.targets = []

    def activate(self, target, cancellation, *, wait_policy=None, on_waiting=None):
        del cancellation
        self.targets.append(target)
        return self.outcome

    def confirm(self, _target, _cancellation=None, *, wait_policy=None, on_waiting=None):
        return self.outcome


class Inputs:
    def begin_selection(self, target=None):
        return None

    def __init__(self, prepared: PreparedInput | None = None) -> None:
        self.prepared = prepared or PreparedInput(
            selection_document=InputDocument("selected at open", "selection")
        )
        self.calls = 0

    def prepare_input(self, cancellation=None, *, target=None, request=None):
        del cancellation
        self.calls += 1
        return self.prepared


def make_module(
    *,
    activation_outcome=ExternalWindowActivationOutcome("activated"),
    foreground_workflow_id=None,
    workflow_context=None,
    external_window_activator=None,
    input_resolver=None,
    supervisor=None,
    events: list[str] | None = None,
    recent_actions: RecentActionHistory | None = None,
    consume_numeric_hint=lambda: False,
    english_direct_paste=lambda: False,
    read_direct_selection=None,
):
    bundle = load_config_bundle()
    coordinator = EntryPanelCoordinator(bundle.entry_panel, english_direct_paste=english_direct_paste)
    presenter = Presenter(events)
    supervisor = supervisor or Supervisor()
    workflows = Workflows(foreground_workflow_id=foreground_workflow_id)
    activator = external_window_activator or Activator(activation_outcome)
    inputs = input_resolver or Inputs()
    commands = []
    external = ExternalWindowRef("hwnd:10", 42, 7)

    def read_external():
        if events is not None:
            events.append("source:captured")
        return external

    module = EntryPanelRuntimeModule(
        coordinator=coordinator,
        actions=bundle.actions,
        workflows=workflows,
        workflow_context_reader=lambda _workflow_id: workflow_context,
        external_source_reader=read_external,
        external_window_activator=activator,
        input_resolver=inputs,
        supervisor=supervisor,
        enqueue=commands.append,
        presenter=presenter,
        recent_actions=recent_actions,
        consume_numeric_hint=consume_numeric_hint,
        read_direct_selection=read_direct_selection,
    )
    return module, coordinator, presenter, supervisor, workflows, activator, inputs, commands, external


def test_numeric_migration_hint_is_consumed_only_for_a_new_panel_lifetime():
    calls = []
    module, _, presenter, *_ = make_module(consume_numeric_hint=lambda: calls.append(True) or True)
    first = module.open()
    second = module.open()
    assert first.panel_id == second.panel_id
    assert first.header_hint == "數字已改:1–3 最近、4–7 分類"
    assert calls == [True]


def test_dictation_panel_uses_only_the_frozen_transcript_after_action_selection():
    events = []
    module, coordinator, _, supervisor, workflows, _, _, commands, _ = make_module(events=events)
    assert module.open_from_dictation(ModifierHoldId(7), "dictated words")
    assert coordinator.snapshot.source_preview.kind == "voice_transcript"
    assert not module.open_from_dictation(ModifierHoldId(8), "new text")
    assert not supervisor.work and not commands and not workflows.starts
    assert events == ["panel:presented"]
    module.select_action(EntryActionRef("shorten_content", "short"))
    assert workflows.starts[-1][3].document == InputDocument("dictated words", "voice_transcript")


def test_dictation_panel_mount_failure_releases_the_panel_lifetime():
    module, coordinator, presenter, supervisor, workflows, *_ = make_module()
    presenter.present_entry_panel = lambda snapshot: snapshot is None
    assert not module.open_from_dictation(ModifierHoldId(7), "dictated words")
    assert coordinator.snapshot is None
    assert module.active_hold_id is None
    assert not supervisor.work and not workflows.starts


def complete_external_preparation(module, supervisor, commands) -> str:
    task_id = next(reversed(supervisor.work))
    supervisor.work[task_id]()
    module.handle(commands.pop(0))
    return task_id


@pytest.mark.parametrize("activation_delay, confirmation_delay, expected", [
    (0, 0, "idle"), (0.3, 0.3, "idle"), (0.54, 0, "idle"),
    (0, 2.8, "idle"), (1.8, 0.8, "idle"), (1.8, 1.4, "error"),
])
def test_real_focus_wait_shares_budget_and_projects_only_actual_waiting(
    monkeypatch, activation_delay, confirmation_delay, expected,
):
    clock = [0.0]
    capture_done = [False]
    capture_completed_at = [0.0]
    monkeypatch.setattr("ClipAI.platform.external_window.time.monotonic", lambda: clock[0])
    class SlowInputs(Inputs):
        def prepare_input(self, cancellation=None, *, target=None, request=None):
            # Reading selected text has its own timeout, outside the focus budget.
            clock[0] += 5.0
            capture_done[0] = True
            capture_completed_at[0] = clock[0]
            return super().prepare_input(cancellation, target=target, request=request)
    inputs = SlowInputs()
    def wait(seconds):
        clock[0] += seconds
    activator = SystemExternalWindowActivator(
        modifier_is_pressed=lambda _: False,
        target_is_valid=lambda _: True,
        target_is_foreground=lambda _: (
            clock[0] - capture_completed_at[0] >= confirmation_delay - 1e-9
            if capture_done[0] else clock[0] >= activation_delay - 1e-9
        ),
        activate_target=lambda _: True,
        wait=wait,
    )
    module, coordinator, presenter, supervisor, workflows, _, _, commands, _ = make_module(
        external_window_activator=activator, input_resolver=inputs,
    )
    module.open()
    before = len(presenter.snapshots)
    supervisor.work[next(iter(supervisor.work))]()
    assert len(presenter.snapshots) == before  # worker only enqueues typed commands
    notices = [command for command in commands if isinstance(command, EntryPanelInputPreparationProgress) and command.phase == "waiting_for_window"]
    expected_notices = int(activation_delay > 0.5) + int(confirmation_delay > 0 and activation_delay + confirmation_delay > 0.5)
    assert len(notices) == expected_notices
    while commands:
        command = commands.pop(0)
        module.handle(command)
        if isinstance(command, EntryPanelInputPreparationProgress):
            assert coordinator.snapshot.status == "preparing"
            expected_message = "正在等待原視窗就緒…（Esc 可取消）" if command.phase == "waiting_for_window" else "正在讀取來源內容…"
            assert coordinator.snapshot.message == expected_message
    assert inputs.calls == 1
    assert coordinator.snapshot.status == expected
    assert clock[0] - 5.0 == pytest.approx(min(activation_delay + confirmation_delay, 3.0), abs=0.04)
    assert not workflows.starts
    if expected == "error":
        assert coordinator.snapshot.message == "等待原視窗就緒逾時，請重試。"
        assert coordinator.snapshot.source_preview.kind == "failed"
    else:
        assert coordinator.snapshot.message == ""


@pytest.mark.parametrize("transition", ["success", "failure", "retry", "close", "reopen"])
def test_late_wait_notice_cannot_overwrite_terminal_or_replaced_preparation(transition):
    class ReportingActivator(Activator):
        def activate(self, target, cancellation, *, wait_policy=None, on_waiting=None):
            on_waiting()
            return super().activate(target, cancellation)
    activator = ReportingActivator(ExternalWindowActivationOutcome(
        "activated" if transition == "success" else "target_focus_timeout",
    ))
    module, coordinator, presenter, supervisor, _, _, _, commands, _ = make_module(
        external_window_activator=activator,
    )
    panel_id = module.open().panel_id
    supervisor.work[next(iter(supervisor.work))]()
    notice, terminal = commands[0], commands[-1]
    module.handle(terminal)
    if transition == "retry":
        module.handle(RetryEntryPanelInput(panel_id))
    elif transition in {"close", "reopen"}:
        module.handle(CloseEntryPanel(panel_id))
        if transition == "reopen":
            module.open()
    before = coordinator.snapshot
    renders = len(presenter.snapshots)
    module.handle(notice)
    assert coordinator.snapshot == before
    assert len(presenter.snapshots) == renders


def test_close_during_slow_native_wait_cancels_worker_and_never_captures(monkeypatch):
    class CancellableSupervisor(Supervisor):
        def submit(self, task_id, work, on_unhandled_error, *, task_class="interactive", cancellation_hook=None):
            super().submit(task_id, work, on_unhandled_error, task_class=task_class)
            self.cancel_hook = cancellation_hook
        def cancel(self, task_id):
            super().cancel(task_id)
            self.cancel_hook()
    clock = [0.0]
    monkeypatch.setattr("ClipAI.platform.external_window.time.monotonic", lambda: clock[0])
    def wait(seconds):
        clock[0] += seconds
        while commands:
            module.handle(commands.pop(0))
        if clock[0] >= 0.8:
            assert module.request_escape()
    activator = SystemExternalWindowActivator(
        modifier_is_pressed=lambda _: False, target_is_valid=lambda _: True,
        target_is_foreground=lambda _: False, activate_target=lambda _: True, wait=wait,
    )
    module, coordinator, presenter, supervisor, workflows, _, inputs, commands, _ = make_module(
        external_window_activator=activator, supervisor=CancellableSupervisor(),
    )
    panel_id = module.open().panel_id
    supervisor.work[next(iter(supervisor.work))]()
    assert any(snapshot and "等待原視窗" in snapshot.message for snapshot in presenter.snapshots)
    assert coordinator.snapshot is None
    assert clock[0] == pytest.approx(0.8, abs=0.021)
    assert inputs.calls == 0
    assert not commands
    assert not workflows.starts


def test_external_source_is_captured_before_panel_and_work_starts_after_projection() -> None:
    events: list[str] = []
    module, _coordinator, _presenter, supervisor, _workflows, _activator, inputs, _commands, _external = make_module(events=events)

    snapshot = module.open()

    assert events == ["source:captured", "panel:presented"]
    assert snapshot.status == "preparing"
    assert snapshot.source_preview.kind == "preparing"
    assert inputs.calls == 0
    task_id = next(iter(supervisor.work))
    assert supervisor.task_classes[task_id] == "interactive"


def test_replaying_recent_action_keeps_its_digit_when_panel_reopens() -> None:
    refs = (
        EntryActionRef("english_companion", "short"),
        EntryActionRef("shorten_content", "short"),
        EntryActionRef("critical_thinking", "short"),
    )
    history = RecentActionHistory(refs)
    module, _, _, supervisor, workflows, _, _, commands, _ = make_module(
        recent_actions=history,
    )
    opened = module.open()
    complete_external_preparation(module, supervisor, commands)
    module.handle(EntryPanelSlotSelected(opened.panel_id, 2))
    assert workflows.starts[-1][:2] == ("shorten_content", "short")

    # Simulate the accepted-step callback after the Action succeeds.
    history.record(refs[1])
    reopened = module.open()
    assert reopened.panel_id != opened.panel_id
    assert [(option.slot, option.action) for option in reopened.options[:3]] == list(
        enumerate(refs, start=1)
    )

    complete_external_preparation(module, supervisor, commands)
    module.handle(EntryPanelSlotSelected(reopened.panel_id, 2))
    assert [start[:2] for start in workflows.starts] == [("shorten_content", "short")] * 2


def test_recent_long_press_projects_the_current_block_reason() -> None:
    recent = RecentActionHistory(
        (EntryActionRef("translate_to_english", "long"),)
    )
    module, _coordinator, _presenter, _supervisor, workflows, *_rest = make_module(
        recent_actions=recent,
    )
    workflows.block_reason = "AI 正在回答，完成後再選擇功能。"

    snapshot = module.open()

    option = next(item for item in snapshot.options if item.action == recent.refs[0])
    assert option.enabled is False
    assert option.disabled_reason == workflows.block_reason


def test_preparation_submission_failure_is_projected_as_retryable_error() -> None:
    class FailingSupervisor(Supervisor):
        def submit(self, *args, **kwargs):
            del args, kwargs
            raise RuntimeError("interactive lane unavailable")

    module, coordinator, _presenter, _supervisor, _workflows, _activator, _inputs, commands, _external = make_module(
        supervisor=FailingSupervisor()
    )

    panel_id = module.open().panel_id
    module.handle(commands.pop())

    snapshot = coordinator.snapshot
    assert snapshot is not None
    assert snapshot.panel_id == panel_id
    assert snapshot.status == "error"
    assert snapshot.message == "Input preparation could not start."
    assert snapshot.source_preview.kind == "failed"


def test_external_input_is_frozen_at_open_and_selection_never_recaptures() -> None:
    inputs = Inputs()
    module, coordinator, presenter, supervisor, workflows, activator, _inputs, commands, external = make_module(input_resolver=inputs)
    panel_id = module.open().panel_id
    complete_external_preparation(module, supervisor, commands)
    inputs.prepared = PreparedInput(
        selection_document=InputDocument("changed later", "selection")
    )

    module.select_action(EntryActionRef("shorten_content", "short"))

    assert inputs.calls == 1
    assert activator.targets == [external]
    assert workflows.starts[-1][3].document == InputDocument(
        "selected at open", "selection"
    )
    assert workflows.starts[-1][4] == "entry_panel"
    assert coordinator.snapshot is None
    assert presenter.popup_transitions == [(panel_id, "workflow-1")]


def test_english_panel_numbered_route_uses_saved_preference_and_frozen_proof():
    class SelectedInputs(Inputs):
        def begin_selection(self, target=None):
            return SelectionCaptureRequest("capture", SelectionSource(target, "hwnd:20"))

    captured = []

    def read_selection(source):
        proof = DirectSelection(
            source, "edit", "Document", 0, len("selected at open"),
            "selected at open", "notepad", b"digest", method="native_edit",
        )
        captured.append(proof)
        return proof

    direct_enabled = True
    module, coordinator, presenter, supervisor, workflows, _, inputs, commands, _ = make_module(
        input_resolver=SelectedInputs(), read_direct_selection=read_selection,
        english_direct_paste=lambda: direct_enabled,
    )
    first = module.open().panel_id
    complete_external_preparation(module, supervisor, commands)
    translation = EntryActionRef("translate_to_english", "short")
    module.handle(EntryPanelSlotSelected(first, 5))
    assert next(option for option in coordinator.snapshot.options if option.action == translation).direct_paste_enabled
    module.handle(EntryPanelSlotSelected(first, 1))
    target = workflows.starts[-1][3]
    assert target.prepared_direct_paste.selection == captured[0]
    assert target.document == InputDocument("selected at open", "selection")
    assert inputs.calls == len(captured) == 1
    assert presenter.snapshots[-1] is None
    assert presenter.focus_handoffs == [(first, target.selection_request.source.window)]
    assert not presenter.popup_transitions

    direct_enabled = False
    second = module.open().panel_id
    complete_external_preparation(module, supervisor, commands)
    module.handle(EntryPanelSlotSelected(second, 5))
    module.handle(EntryPanelActionSelected(first, translation))
    module.handle(EntryPanelSlotSelected(second, 1))
    assert workflows.direct_requests == [True, False]
    assert workflows.starts[-1][3].prepared_direct_paste is None
    assert presenter.popup_transitions == [(second, "workflow-1")]


def test_entry_panel_action_trace_links_panel_to_admitted_workflow(caplog) -> None:
    module, _coordinator, _presenter, supervisor, _workflows, _activator, _inputs, commands, _external = make_module()
    caplog.set_level(logging.INFO, logger="clipai.entry_input")
    panel_id = module.open().panel_id
    complete_external_preparation(module, supervisor, commands)

    module.select_action(EntryActionRef("shorten_content", "short"))

    trace = caplog.text
    assert "stage=action_admitted" in trace
    assert f"panel_id={panel_id}" in trace
    assert "workflow_id=workflow-1" in trace
    assert "action_id=shorten_content" in trace
    assert "press_type=short" in trace


@pytest.mark.parametrize('reason', ['uia_unsupported', 'uia_no_ranges', 'source_changed'])
def test_unknown_capture_auto_uses_frozen_clipboard_only_in_entry_panel(reason):
    inputs = Inputs(PreparedInput(
        clipboard_text_document=InputDocument("original clipboard", "clipboard"),
        selection_outcome=SelectionCaptureOutcome(reason=reason),
    ))
    module, coordinator, presenter, supervisor, workflows, activator, _, commands, _ = make_module(input_resolver=inputs)
    panel_id = module.open().panel_id
    complete_external_preparation(module, supervisor, commands)
    assert coordinator.snapshot.source_preview.kind == "clipboard_text"
    assert coordinator.snapshot.source_preview.clipboard_override_available
    module.handle(UseEntryPanelClipboard("stale-panel"))
    assert coordinator.snapshot.source_preview.kind == "clipboard_text"
    inputs.prepared = PreparedInput(clipboard_text_document=InputDocument("changed", "clipboard"))
    module.select_action(EntryActionRef("shorten_content", "short"))
    assert workflows.starts[-1][3].document.text == "original clipboard"
    assert inputs.calls == 1


def test_modifier_timeout_requires_explicit_frozen_clipboard_intent(monkeypatch):
    prepared = PreparedInput(
        clipboard_text_document=InputDocument('original clipboard', 'clipboard'),
        selection_outcome=SelectionCaptureOutcome(reason='modifier_timeout'))
    choices = []
    original = PreparedInput.use_clipboard
    def choose(value):
        choices.append(value)
        return original(value)
    monkeypatch.setattr(PreparedInput, 'use_clipboard', choose)
    inputs = Inputs(prepared)
    module, coordinator, _, supervisor, workflows, _, _, commands, _ = make_module(input_resolver=inputs)
    panel_id = module.open().panel_id
    complete_external_preparation(module, supervisor, commands)
    preview = coordinator.snapshot.source_preview
    assert preview.kind == 'failed'
    assert preview.summary == '請先放開按鍵，再按重試。'
    assert preview.clipboard_override_available
    assert choices == []
    module.handle(UseEntryPanelClipboard('stale-panel'))
    assert choices == []
    assert coordinator.snapshot.source_preview == preview
    inputs.prepared = PreparedInput(clipboard_text_document=InputDocument('changed', 'clipboard'))
    module.handle(UseEntryPanelClipboard(panel_id))
    assert choices == [prepared]
    assert coordinator.snapshot.source_preview.kind == 'clipboard_text'
    module.select_action(EntryActionRef('shorten_content', 'short'))
    assert workflows.starts[-1][3].document.text == 'original clipboard'
    assert inputs.calls == 1


def test_unknown_capture_with_empty_clipboard_stays_retryable():
    inputs = Inputs(PreparedInput(
        selection_outcome=SelectionCaptureOutcome(reason="uia_timeout"),
    ))
    module, coordinator, _presenter, supervisor, workflows, _activator, _, commands, _ = make_module(input_resolver=inputs)

    module.open()
    complete_external_preparation(module, supervisor, commands)

    assert coordinator.snapshot.source_preview.kind == "failed"
    module.select_action(EntryActionRef("shorten_content", "short"))
    assert workflows.starts == []


def test_source_binding_precedes_panel_projection_and_reaches_capture():
    events = []
    class BoundInputs(Inputs):
        def begin_selection(self, target=None):
            events.append("source:bound")
            return SelectionCaptureRequest("request", SelectionSource(target, "hwnd:2"))
        def prepare_input(self, cancellation=None, *, target=None, request=None):
            assert request.source.window == target
            assert request.source.focus_token == "hwnd:2"
            return super().prepare_input(cancellation)
    module, _, presenter, supervisor, _, _, _, commands, _ = make_module(input_resolver=BoundInputs())
    presenter.events = events
    module.open()
    assert events[:2] == ["source:bound", "panel:presented"]
    complete_external_preparation(module, supervisor, commands)


def test_handoff_registration_still_precedes_first_popup_projection() -> None:
    module, coordinator, presenter, supervisor, workflows, _activator, _inputs, commands, _external = make_module()
    events: list[str] = []

    presenter.transition_entry_panel_to_popup = lambda _panel, _workflow: events.append("handoff:registered")

    def start_action(
        _action_id,
        _press_type,
        *,
        result_route="popup",
        direct=False,
        input_target=None,
        admission_origin="shortcut",
        before_first_projection=None,
    ):
        del result_route, direct, input_target, admission_origin
        before_first_projection("workflow-1")
        events.append("popup:first-projection")
        return ActionStartAdmission("accepted", workflow_id="workflow-1")

    workflows.start_action = start_action
    module.open()
    complete_external_preparation(module, supervisor, commands)

    module.select_action(EntryActionRef("shorten_content", "short"))

    assert coordinator.snapshot is None
    assert events == ["handoff:registered", "popup:first-projection"]


def test_external_capture_does_not_recapture_after_confirmed_focus_loss() -> None:
    class FocusAwareActivator:
        def __init__(self) -> None:
            self.foreground = False
            self.activations = 0

        def activate(self, _target, _cancellation, *, wait_policy=None, on_waiting=None):
            self.activations += 1
            self.foreground = True
            return ExternalWindowActivationOutcome("activated")

        def confirm(self, _target, _cancellation=None, *, wait_policy=None, on_waiting=None):
            if self.foreground:
                return ExternalWindowActivationOutcome("activated")
            return ExternalWindowActivationOutcome("target_changed", "target changed")

    class FocusSensitiveInputs(Inputs):
        def __init__(self, activator: FocusAwareActivator) -> None:
            super().__init__()
            self.activator = activator

        def prepare_input(self, cancellation=None, *, target=None, request=None):
            prepared = super().prepare_input(cancellation)
            if self.calls == 1:
                self.activator.foreground = False
                return PreparedInput(
                    clipboard_text_document=InputDocument("untrusted", "clipboard")
                )
            return prepared

    activator = FocusAwareActivator()
    inputs = FocusSensitiveInputs(activator)
    module, coordinator, _presenter, supervisor, workflows, _activator, _inputs, commands, _external = make_module(
        external_window_activator=activator,
        input_resolver=inputs,
    )
    module.open()

    complete_external_preparation(module, supervisor, commands)
    assert coordinator.snapshot.status == "error"
    assert coordinator.snapshot.source_preview.kind == "failed"
    assert activator.activations == 1
    assert inputs.calls == 1
    assert workflows.starts == []


def test_external_capture_fails_closed_without_using_untrusted_clipboard() -> None:
    class UnstableActivator:
        def __init__(self) -> None:
            self.activations = 0

        def activate(self, _target, _cancellation, *, wait_policy=None, on_waiting=None):
            self.activations += 1
            return ExternalWindowActivationOutcome("activated")

        def confirm(self, _target, _cancellation=None, *, wait_policy=None, on_waiting=None):
            return ExternalWindowActivationOutcome("target_changed", "target changed")

    activator = UnstableActivator()
    inputs = Inputs(
        PreparedInput(
            clipboard_text_document=InputDocument("untrusted", "clipboard")
        )
    )
    module, coordinator, _presenter, supervisor, workflows, _activator, _inputs, commands, _external = make_module(
        external_window_activator=activator,
        input_resolver=inputs,
    )
    module.open()

    complete_external_preparation(module, supervisor, commands)

    assert coordinator.snapshot.status == "error"
    assert coordinator.snapshot.source_preview.kind == "failed"
    assert activator.activations == 1
    assert inputs.calls == 1
    assert workflows.starts == []


def test_external_capture_logs_stage_and_identity_without_clipboard_content(
    caplog,
) -> None:
    class ConfirmationFailureActivator:
        def activate(self, _target, _cancellation, *, wait_policy=None, on_waiting=None):
            return ExternalWindowActivationOutcome("activated")

        def confirm(self, _target, _cancellation=None, *, wait_policy=None, on_waiting=None):
            return ExternalWindowActivationOutcome(
                "target_changed",
                "target changed",
            )

    secret = "private clipboard content must not appear in diagnostics"
    activator = ConfirmationFailureActivator()
    inputs = Inputs(
        PreparedInput(
            clipboard_text_document=InputDocument(secret, "clipboard")
        )
    )
    module, _coordinator, _presenter, supervisor, _workflows, _activator, _inputs, commands, _external = make_module(
        external_window_activator=activator,
        input_resolver=inputs,
    )
    caplog.set_level(logging.INFO, logger="clipai.entry_input")

    module.open()
    complete_external_preparation(module, supervisor, commands)

    trace = caplog.text
    assert "stage=activation" in trace
    assert "stage=capture" in trace
    assert "stage=confirmation" in trace
    assert "state=target_changed" in trace
    assert "target_window=hwnd:10" in trace
    assert "preparation_id=" in trace
    assert secret not in trace


def test_retry_gets_new_identity_and_reuses_the_original_external_target() -> None:
    activator = Activator(
        ExternalWindowActivationOutcome("target_gone", "target unavailable")
    )
    module, coordinator, _presenter, supervisor, _workflows, _activator, _inputs, commands, external = make_module(
        external_window_activator=activator
    )
    panel_id = module.open().panel_id
    first_task = complete_external_preparation(module, supervisor, commands)
    activator.outcome = ExternalWindowActivationOutcome("activated")

    module.handle(RetryEntryPanelInput(panel_id))
    second_task = next(reversed(supervisor.work))
    complete_external_preparation(module, supervisor, commands)

    assert first_task != second_task
    assert activator.targets == [external, external]
    assert coordinator.snapshot.status == "idle"
    assert coordinator.snapshot.source_preview.kind == "selection_text"


def test_closed_or_reopened_panel_ignores_late_completion() -> None:
    module, coordinator, _presenter, supervisor, workflows, _activator, _inputs, commands, _external = make_module()
    first_panel = module.open().panel_id
    first_task = next(iter(supervisor.work))
    module.close(first_panel)
    second_panel = module.open().panel_id

    supervisor.work[first_task]()
    module.handle(commands.pop(0))

    assert coordinator.snapshot.panel_id == second_panel
    assert coordinator.snapshot.status == "preparing"
    assert first_task in supervisor.cancelled
    assert workflows.starts == []


def test_popup_selection_is_frozen_at_open_with_exact_lineage() -> None:
    context = ActiveWorkflowContext(
        "workflow-1", "step-1", "full result", "selected popup text"
    )
    module, coordinator, presenter, supervisor, workflows, activator, inputs, commands, _external = make_module(
        foreground_workflow_id="workflow-1",
        workflow_context=context,
    )
    panel_id = module.open().panel_id
    module.handle(commands.pop(0))

    module.select_action(EntryActionRef("shorten_content", "short"))

    assert workflows.starts[-1][3].document == InputDocument(
        "selected popup text", "workflow_result", "workflow-1", "step-1"
    )
    assert activator.targets == []
    assert inputs.calls == 0
    assert supervisor.work == {}
    assert coordinator.snapshot is None
    assert presenter.popup_transitions == [(panel_id, "workflow-1")]


def test_popup_canonical_content_is_frozen_when_selection_is_empty() -> None:
    context = ActiveWorkflowContext("workflow-1", "step-2", "full result", "  ")
    module, _coordinator, _presenter, _supervisor, workflows, _activator, _inputs, commands, _external = make_module(
        foreground_workflow_id="workflow-1",
        workflow_context=context,
    )
    module.open()
    module.handle(commands.pop(0))

    module.select_action(EntryActionRef("shorten_content", "short"))

    assert workflows.starts[-1][3].document == InputDocument(
        "full result", "workflow_result", "workflow-1", "step-2"
    )


def test_provider_busy_still_prepares_but_never_queues_an_action() -> None:
    module, coordinator, _presenter, supervisor, workflows, _activator, inputs, commands, _external = make_module()
    workflows.block_reason = "AI 正在回答，完成後再選擇功能。"
    module.open()
    complete_external_preparation(module, supervisor, commands)
    scene = coordinator.select_digit("5").snapshot

    module.select_action(EntryActionRef("shorten_content", "short"))

    assert inputs.calls == 1
    assert all(not option.enabled for option in scene.options)
    assert workflows.starts == []


def test_mode_compatibility_disables_only_incompatible_actions() -> None:
    inputs = Inputs(
        PreparedInput(
            clipboard_text_document=InputDocument("clipboard text", "clipboard")
        )
    )
    module, coordinator, _presenter, supervisor, _workflows, _activator, _inputs, commands, _external = make_module(
        input_resolver=inputs
    )
    module.open()
    complete_external_preparation(module, supervisor, commands)

    tools_scene = coordinator.select_digit("7").snapshot
    ocr = next(
        option
        for option in tools_scene.options
        if option.action == EntryActionRef("extract_screenshot_text", "short")
    )
    text_action = next(
        option
        for option in tools_scene.options
        if option.action == EntryActionRef("session_handoff", "short")
    )

    assert ocr.enabled is False
    assert "截圖" in ocr.disabled_reason
    assert text_action.enabled is True


@pytest.mark.parametrize("image", [None, ImageContent(b"chart", "image/png")])
def test_chart_action_from_understand_list_uses_frozen_screenshot(image) -> None:
    inputs = Inputs(
        PreparedInput(
            selection_document=InputDocument("selected text", "selection"),
            clipboard_image=image,
        )
    )
    module, coordinator, presenter, supervisor, workflows, _, _, commands, _ = make_module(
        input_resolver=inputs,
    )
    root = module.open()
    complete_external_preparation(module, supervisor, commands)
    module.handle(EntryPanelSlotSelected(root.panel_id, 4))
    option = coordinator.snapshot.options[4]
    assert option.action == EntryActionRef("explain_chart", "short")
    assert option.enabled is (image is not None)

    inputs.prepared = PreparedInput(clipboard_image=ImageContent(b"new clipboard", "image/png"))
    module.handle(EntryPanelActionSelected(root.panel_id, option.action))

    assert inputs.calls == 1
    if image is None:
        assert "截圖" in option.disabled_reason
        assert workflows.starts == []
        assert presenter.popup_transitions == []
        return

    (start,) = workflows.starts
    assert start[:3] == ("explain_chart", "short", "popup")
    assert start[3].document == InputDocument("", "screenshot", image=image)
    assert presenter.popup_transitions == [(root.panel_id, "workflow-1")]


@pytest.mark.parametrize("outcome, needs_confirmation", [
    (SelectionCaptureOutcome("a dog", "selected"), False),
    (SelectionCaptureOutcome(status="none"), False),
    (SelectionCaptureOutcome(status="unknown", reason="uia_unsupported"), True),
    (SelectionCaptureOutcome(status="unavailable", reason="selection_unavailable"), True),
])
def test_english_speech_card_uses_visible_frozen_source(outcome, needs_confirmation):
    action = EntryActionRef("describe_in_english", "short")
    image = ImageContent(b"dog", "image/png")
    text = InputDocument(outcome.text, "selection") if outcome.status == "selected" else None
    inputs = Inputs(PreparedInput(selection_document=text, clipboard_image=image, selection_outcome=outcome))
    history = RecentActionHistory()
    history.record(action)
    module, coordinator, presenter, supervisor, workflows, _, _, commands, _ = make_module(
        input_resolver=inputs, recent_actions=history,
    )
    root = module.open()
    complete_external_preparation(module, supervisor, commands)
    card = next(option for option in coordinator.snapshot.options if option.action == action)
    assert card.enabled is not needs_confirmation
    inputs.prepared = PreparedInput(clipboard_image=ImageContent(b"new clipboard", "image/png"))
    if needs_confirmation:
        assert coordinator.snapshot.source_preview.clipboard_override_available
        module.handle(EntryPanelActionSelected(root.panel_id, action))
        assert not workflows.starts
        module.handle(UseEntryPanelClipboard(root.panel_id))
    module.handle(EntryPanelActionSelected(root.panel_id, action))
    (start,) = workflows.starts
    assert start[3].document == (text or InputDocument("", "clipboard", image=image))
    assert presenter.popup_transitions == [(root.panel_id, "workflow-1")]
    assert inputs.calls == 1


def test_action_rechecks_runtime_availability_at_selection_intent() -> None:
    module, coordinator, _presenter, supervisor, workflows, _activator, _inputs, commands, _external = make_module()
    module.open()
    complete_external_preparation(module, supervisor, commands)
    workflows.block_reason = "AI 正在回答，完成後再選擇功能。"

    module.select_action(EntryActionRef("shorten_content", "short"))

    assert coordinator.snapshot.status == "error"
    assert "AI 正在回答" in coordinator.snapshot.message
    assert workflows.starts == []


def test_availability_refresh_preserves_navigation_and_frozen_input() -> None:
    module, coordinator, _presenter, supervisor, workflows, _activator, _inputs, commands, _external = make_module()
    module.open()
    complete_external_preparation(module, supervisor, commands)
    before = coordinator.select_digit("5").snapshot
    workflows.block_reason = "AI 正在回答，完成後再選擇功能。"

    module.refresh_availability()

    after = coordinator.snapshot
    assert after.page == before.page
    assert after.category_id == before.category_id
    assert after.source_preview == before.source_preview
    assert all(not option.enabled for option in after.options)


def test_density_toggle_projects_immediately_and_requests_persistence() -> None:
    module, coordinator, presenter, _supervisor, _workflows, _activator, _inputs, commands, _external = make_module()
    panel_id = module.open().panel_id

    module.handle(EntryPanelToggleDensity(panel_id))

    assert coordinator.snapshot.density == "compact"
    assert presenter.snapshots[-1].density == "compact"
    assert commands[-1] == SetEntryPanelDensity("compact")


def test_back_preserves_pending_panel_lifecycle_and_root_is_a_noop() -> None:
    module, coordinator, presenter, supervisor, _workflows, _activator, _inputs, _commands, _external = make_module()
    opened = module.open()
    scene = coordinator.select_digit("5").snapshot
    coordinator.toggle_density()

    module.handle(EntryPanelBack(opened.panel_id))
    root = coordinator.snapshot
    module.handle(EntryPanelBack(opened.panel_id))

    assert root is not None
    assert root.page == "root"
    assert root.status == "preparing"
    assert root.source_preview == scene.source_preview
    assert root.density == "compact"
    assert coordinator.snapshot == root
    assert supervisor.cancelled == []
    assert presenter.snapshots[-1] == root


def test_escape_closes_from_non_root_and_cancels_preparation() -> None:
    module, coordinator, presenter, supervisor, _workflows, _activator, _inputs, _commands, _external = make_module()
    panel_id = module.open().panel_id
    task_id = next(iter(supervisor.work))
    coordinator.select_digit("5")

    assert module.request_escape() is True

    assert coordinator.snapshot is None
    assert task_id in supervisor.cancelled
    assert presenter.snapshots[-1] is None


@pytest.mark.parametrize("via_hold", [False, True])
def test_question_uses_frozen_panel_input_and_hands_off_surface(via_hold):
    from ClipAI.core.commands import EntryPanelDigitPressed, EntryPanelSlotSelected
    from ClipAI.core.models import ModifierHoldId
    module, coordinator, presenter, supervisor, workflows, _, inputs, commands, _ = make_module()
    hold_id = ModifierHoldId(8)
    root = module.open(hold_id)
    module.handle(EntryPanelSlotSelected(root.panel_id, 8))
    assert workflows.starts == []
    complete_external_preparation(module, supervisor, commands)
    inputs.prepared = PreparedInput(selection_document=InputDocument("changed", "selection"))
    command = EntryPanelDigitPressed(hold_id, "8") if via_hold else EntryPanelSlotSelected(root.panel_id, 8)
    module.handle(command)
    assert workflows.starts[0][0] == "question"
    assert workflows.starts[0][1].document.text == "selected at open"
    assert inputs.calls == 1
    assert coordinator.snapshot is None
    assert presenter.popup_transitions == [(root.panel_id, "workflow-1")]


@pytest.mark.parametrize("image_only", [False, True])
def test_question_unavailable_for_empty_input_and_image_only_clipboard(image_only):
    from ClipAI.core.commands import EntryPanelSlotSelected
    from ClipAI.core.models import ImageContent
    module, coordinator, presenter, supervisor, workflows, _, _, commands, _ = make_module(
        input_resolver=Inputs(PreparedInput(clipboard_image=ImageContent(b"image", "image/png") if image_only else None)),
    )
    root = module.open()
    complete_external_preparation(module, supervisor, commands)
    option = next(item for item in coordinator.snapshot.options if item.slot == 8)
    assert not option.enabled
    assert option.disabled_reason
    module.handle(EntryPanelSlotSelected(root.panel_id, 8))
    assert workflows.starts == []
    assert presenter.popup_transitions == []


def test_question_requires_explicit_clipboard_choice_when_selection_is_unknown():
    from ClipAI.core.commands import EntryPanelSlotSelected
    inputs = Inputs(PreparedInput(
        clipboard_text_document=InputDocument("frozen clipboard", "clipboard"),
        selection_outcome=SelectionCaptureOutcome(reason="uia_unsupported"),
    ))
    module, coordinator, presenter, supervisor, workflows, _, _, commands, _ = make_module(input_resolver=inputs)
    root = module.open()
    complete_external_preparation(module, supervisor, commands)
    question = next(item for item in coordinator.snapshot.options if item.slot == 8)
    assert not question.enabled
    assert coordinator.snapshot.source_preview.clipboard_override_available
    module.handle(EntryPanelSlotSelected(root.panel_id, 8))
    assert workflows.starts == []
    module.handle(UseEntryPanelClipboard(root.panel_id))
    module.handle(EntryPanelSlotSelected(root.panel_id, 8))
    assert workflows.starts[0][1].document.text == "frozen clipboard"
    assert inputs.calls == 1
