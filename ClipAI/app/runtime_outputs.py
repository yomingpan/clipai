from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum, auto
from typing import TypeAlias
import logging
import uuid

from ClipAI.app.task_supervisor import TaskSupervisor
from ClipAI.core.commands import ArchiveResult, CopyResult, ExportDiagnostics, InlineDictationCopyCompleted, PasteOperationCompleted, PasteResult, SetAutomaticSpeechPaused, SetPopupSpeechSpeed, SpeakAcceptedResult, SpeakSelectionOrClipboard, ToggleSpeech
from ClipAI.core.errors import CancelledError, InputError, PASTE_FAILURE_MESSAGES, PasteFailure, SpeechUnavailableError
from ClipAI.core.models import SpeechTarget, WorkflowOrigin, InlineOrigin, OutputOperationIntent, OutputOperationResult, PasteOutcome, PasteRequest, PasteTarget, UserFacingError
from ClipAI.core.ports import DiagnosticsExporter, OperationTracker, OutputOperationPresenter, UserNotifier
from ClipAI.core.state import SessionStatus
from ClipAI.services.output_actions import OutputActions
from ClipAI.services.output_operation import OutputOperationCoordinator, paste_outcome_result, should_recover_paste_to_clipboard
from ClipAI.services.paste_target import PasteTargetCoordinator
from ClipAI.services.paste_operation import PasteOperationCoordinator
from ClipAI.services.speech_coordinator import SpeechCoordinator, SpeechJob
from ClipAI.services.user_preferences import SPEECH_SPEED_RATES
from ClipAI.services.selection_feedback import selection_failure_guidance
from ClipAI.services.workflow_controller import WorkflowController
from ClipAI.services.user_control import UserControlCoordinator
from ClipAI.support.diagnostics import IncidentReporter

logger = logging.getLogger("clipai.runtime.outputs")

ResultOutputRuntimeCommand: TypeAlias = CopyResult | PasteResult | PasteOperationCompleted | InlineDictationCopyCompleted | ArchiveResult | ToggleSpeech | SetPopupSpeechSpeed | SetAutomaticSpeechPaused | SpeakAcceptedResult | SpeakSelectionOrClipboard | ExportDiagnostics


class PasteScheduleState(Enum):
    START_FAILED = auto()
    COMPLETION_MANAGED = auto()


@dataclass(frozen=True)
class PasteScheduleResult:
    state: PasteScheduleState
    failure: PasteFailure | None = None

    def __post_init__(self) -> None:
        if (self.state is PasteScheduleState.START_FAILED) != (self.failure is not None):
            raise ValueError("Only a failed Paste start carries a failure")


class ResultOutputRuntimeModule:
    """Owns output-operation scheduling, identity, and user-visible completion."""

    def __init__(
        self,
        *,
        output_actions: OutputActions,
        paste_operations: PasteOperationCoordinator,
        supervisor: TaskSupervisor,
        workflow_controller: Callable[[str], WorkflowController | None],
        output_operation_presenter: OutputOperationPresenter,
        incident_reporter: IncidentReporter,
        operation_tracker: OperationTracker | None = None,
        diagnostics_exporter: DiagnosticsExporter | None = None,
        notifier: UserNotifier | None = None,
        speech_coordinator: SpeechCoordinator | None = None,
        present_automatic_pause: Callable[[bool], None] = lambda _paused: None,
        paste_targets: PasteTargetCoordinator | None = None,
        user_control: UserControlCoordinator | None = None,
        inline_copy_completion_sink: Callable[[InlineDictationCopyCompleted], None] = lambda _command: None,
        inline_paste_completion_sink: Callable[[PasteOperationCompleted], None] = lambda _command: None,
    ) -> None:
        self._output_actions = output_actions
        self._paste_operations = paste_operations
        self._supervisor = supervisor
        self._workflow_controller = workflow_controller
        self._incident_reporter = incident_reporter
        self._operation_tracker = operation_tracker
        self._diagnostics_exporter = diagnostics_exporter
        self._notifier = notifier
        self._speech_coordinator = speech_coordinator
        self._present_automatic_pause = present_automatic_pause
        self._paste_targets = paste_targets or PasteTargetCoordinator()
        self._operations = OutputOperationCoordinator(output_operation_presenter, operation_tracker)
        self._user_control = user_control
        self._inline_copy_completion_sink = inline_copy_completion_sink
        self._inline_paste_completion_sink = inline_paste_completion_sink

    def observe_paste_target(self, target: PasteTarget) -> None:
        self._paste_targets.observe(target)

    @property
    def current_paste_target(self) -> PasteTarget | None:
        """Expose the latest external foreground target for capture-time freezing."""
        return self._paste_targets.current

    def bind_user_control(self, user_control: UserControlCoordinator) -> None:
        self._user_control = user_control
        self._operations.bind_user_control(user_control)

    def handle(self, command: ResultOutputRuntimeCommand) -> None:
        if isinstance(command, CopyResult):
            self._copy(command)
        elif isinstance(command, PasteResult):
            self._paste(command)
        elif isinstance(command, PasteOperationCompleted):
            self.complete_paste_output(command)
        elif isinstance(command, InlineDictationCopyCompleted):
            self._inline_copy_completed(command)
        elif isinstance(command, ArchiveResult):
            self._archive(command)
        elif isinstance(command, ToggleSpeech):
            self._toggle_speech(command.session_id, command.text, command.operation_id, command.target, command.step_id)
        elif isinstance(command, SetPopupSpeechSpeed):
            controller = self._workflow_controller(command.workflow_id)
            if controller is not None and controller.set_popup_speech_speed(command.step_id, command.speed):
                self.retime_popup(command.workflow_id, command.step_id, SPEECH_SPEED_RATES[command.speed])
        elif isinstance(command, SetAutomaticSpeechPaused):
            if self._speech_coordinator is not None:
                operation_id = self._speech_coordinator.set_automatic_speech_paused(command.paused)
                self._present_automatic_pause(self._speech_coordinator.automatic_speech_generation is None)
                if operation_id is not None:
                    self._cancel_current_speech_projection(expected_id=operation_id)
        elif isinstance(command, SpeakAcceptedResult):
            self._speak_accepted_result(command)
        elif isinstance(command, SpeakSelectionOrClipboard):
            self._speak_selection_or_clipboard()
        elif isinstance(command, ExportDiagnostics):
            self._export_diagnostics()

    def close_workflow(self, workflow_id: str) -> None:
        self._operations.discard_failed_paste_registration(workflow_id)
        paste_operation_id = self._paste_operations.request_cancel_for_workflow(workflow_id)
        if paste_operation_id is not None:
            self._supervisor.cancel_many((paste_operation_id,), lambda: None)
        if self._speech_coordinator is None:
            return
        operation_id = self._speech_coordinator.operation_for(workflow_id)
        if operation_id is None:
            return
        self._speech_coordinator.cancel_operation(operation_id)
        self._supervisor.cancel(operation_id)
        self._operations.settle(OutputOperationResult(operation_id, workflow_id, "speech", "cancelled"))

    def stop(self) -> None:
        paste_operation_id = self._paste_operations.request_cancel_active()
        if paste_operation_id is not None:
            self._supervisor.cancel_many((paste_operation_id,), lambda: None)
        if self._speech_coordinator is not None:
            self._speech_coordinator.cancel_current()

    def cancel_active_operations(self) -> tuple[str, ...]:
        speech_identity = self._speech_coordinator.current_identity if self._speech_coordinator is not None else None
        if self._speech_coordinator is not None:
            self._speech_coordinator.cancel_current()
        task_ids: list[str] = []
        paste_operation_id = self._paste_operations.request_cancel_active()
        if paste_operation_id is not None:
            task_ids.append(paste_operation_id)
        intents = self._operations.cancel_all(
            exclude_operation_ids=(
                frozenset({paste_operation_id})
                if paste_operation_id is not None
                else frozenset()
            )
        )
        for intent in intents:
            task_ids.append(intent.operation_id)
            if intent.kind == "speech":
                task_ids.append(f"speech:{intent.operation_id}")
                controller = self._workflow_controller(intent.workflow_id)
                if controller is not None and controller.snapshot.speaking:
                    controller.set_speaking(False)
        if speech_identity is not None and all(intent.operation_id != speech_identity[0] for intent in intents):
            task_ids.extend((speech_identity[0], f"speech:{speech_identity[0]}"))
            controller = self._workflow_controller(speech_identity[1])
            if controller is not None and controller.snapshot.speaking:
                controller.set_speaking(False)
        return tuple(dict.fromkeys(task_ids))

    def cancel_operation(self, operation_id: str) -> tuple[str, ...]:
        if self._paste_operations.request_cancel(operation_id):
            self._supervisor.cancel_many((operation_id,), lambda: None)
            return (operation_id,)
        identity = self._speech_coordinator.current_identity if self._speech_coordinator is not None else None
        if identity is not None and identity[0] == operation_id:
            self._speech_coordinator.cancel_operation(operation_id)
        intent = self._operations.cancel_operation(operation_id)
        if intent is None and (identity is None or identity[0] != operation_id):
            return ()
        workflow_id = intent.workflow_id if intent is not None else identity[1]
        controller = self._workflow_controller(workflow_id)
        if controller is not None and controller.snapshot.speaking:
            controller.set_speaking(False)
        task_ids = [operation_id]
        if (intent is not None and intent.kind == "speech") or (identity is not None and identity[0] == operation_id):
            task_ids.append(f"speech:{operation_id}")
        self._supervisor.cancel_many(task_ids, lambda: None)
        return tuple(task_ids)

    def cancel_all_content_operations(self) -> tuple[str, ...]:
        return self.cancel_active_operations()

    def _copy(self, command: CopyResult) -> None:
        controller = self._workflow_controller(command.session_id)
        if controller and controller.snapshot.content:
            text = _selected_or_result(command.text, controller)
            intent = OutputOperationIntent(command.operation_id or uuid.uuid4().hex, command.session_id, "copy", text)
            self._run_output_action(intent, lambda: self._output_actions.copy(text))

    def _paste(self, command: PasteResult) -> None:
        controller = self._workflow_controller(command.session_id)
        operation_id = command.operation_id or uuid.uuid4().hex
        if controller is None or not controller.snapshot.content:
            self._reject_paste(
                operation_id,
                command.session_id,
                "",
                PasteFailure("unknown", PASTE_FAILURE_MESSAGES["unknown"]),
            )
            return
        text = _selected_or_result(command.text, controller)
        voice_origin = controller.snapshot.voice_origin
        target = (
            voice_origin.paste_target
            if voice_origin is not None and voice_origin.paste_target is not None
            else self._paste_targets.current
        )
        if target is None:
            self._reject_paste(
                operation_id,
                command.session_id,
                text,
                PasteFailure(
                    "no_target_observed",
                    PASTE_FAILURE_MESSAGES["no_target_observed"],
                ),
            )
            return
        intent = OutputOperationIntent(operation_id, command.session_id, "paste", text)
        result = self._schedule_paste(intent, target)
        if result.failure is not None:
            self._reject_paste(operation_id, command.session_id, text, result.failure)

    def paste_english(
        self, workflow_id: str, step_id: str, operation_id: str, text: str, target: PasteTarget
    ) -> PasteScheduleResult:
        if not target.direct_selection or not text.strip():
            return PasteScheduleResult(
                PasteScheduleState.START_FAILED,
                PasteFailure("target_changed", "無法確認原選取欄位。"),
            )
        origin = WorkflowOrigin(workflow_id, step_id)
        return self._schedule_paste(OutputOperationIntent(operation_id, workflow_id, "paste", text, origin), target)

    def _schedule_paste(self, intent: OutputOperationIntent, target: PasteTarget) -> PasteScheduleResult:
        operation_id = intent.operation_id
        try:
            admitted = self._paste_operations.admit(
                PasteRequest(operation_id, intent.workflow_id, intent.text, target, intent.origin)
            )
        except Exception as error:
            logger.error("Could not admit Paste %s: %s", operation_id, type(error).__name__)
            failure = error if isinstance(error, PasteFailure) else PasteFailure("unknown", PASTE_FAILURE_MESSAGES["unknown"])
            return PasteScheduleResult(PasteScheduleState.START_FAILED, failure)
        if not admitted:
            return PasteScheduleResult(PasteScheduleState.COMPLETION_MANAGED)
        try:
            self._operations.begin(intent, retain_on_failure=True)
            self._supervisor.submit(
                operation_id,
                lambda: self._paste_operations.execute(operation_id),
                lambda error: logger.error("Paste %s failed: %s", operation_id, type(error).__name__),
                task_class="interactive",
                cancellation_hook=lambda: self._paste_operations.request_cancel(operation_id),
            )
        except BaseException as error:
            failure = error if isinstance(error, PasteFailure) else PasteFailure("unknown", PASTE_FAILURE_MESSAGES["unknown"])
            self._paste_operations.fail_to_start(operation_id, failure)
            logger.error("Could not start Paste %s: %s", operation_id, type(error).__name__)
        return PasteScheduleResult(PasteScheduleState.COMPLETION_MANAGED)

    def paste_inline(self, text: str, target: PasteTarget | None, interaction_id: str, operation_id: str) -> None:
        """Dispatch explicit dictation through the shared Paste Operation owner."""
        origin = InlineOrigin(interaction_id)
        if not text.strip():
            failure = PasteFailure("unknown", "No recognized text is available.")
        elif target is None:
            failure = PasteFailure("no_target_observed", PASTE_FAILURE_MESSAGES["no_target_observed"])
        else:
            result = self._schedule_paste(OutputOperationIntent(operation_id, "", "paste", text, origin), target)
            failure = result.failure
        if failure is not None:
            self._inline_paste_completion_sink(PasteOperationCompleted(
                operation_id, "", PasteOutcome("failed", "not_dispatched", "not_required", str(failure), failure.reason), origin
            ))

    def copy_inline(self, text: str, interaction_id: str, operation_id: str) -> None:
        intent = OutputOperationIntent(operation_id, "", "copy", text, InlineOrigin(interaction_id))
        try:
            self._operations.begin(intent)
            self._supervisor.submit(
                operation_id,
                lambda: self._perform_inline_copy(intent),
                lambda error: self._inline_copy_completion_sink(
                    InlineDictationCopyCompleted(interaction_id, operation_id, type(error).__name__)
                ),
                task_class="interactive",
            )
        except BaseException as error:
            self._inline_copy_completion_sink(
                InlineDictationCopyCompleted(interaction_id, operation_id, type(error).__name__)
            )

    def _perform_inline_copy(self, intent: OutputOperationIntent) -> None:
        self._output_actions.copy(intent.text)
        assert isinstance(intent.origin, InlineOrigin)
        self._inline_copy_completion_sink(
            InlineDictationCopyCompleted(intent.origin.interaction_id, intent.operation_id)
        )

    def _inline_copy_completed(self, command: InlineDictationCopyCompleted) -> None:
        intent = self._operations.active_intent(command.operation_id, "", "copy")
        if intent is None or intent.origin != InlineOrigin(command.interaction_id):
            return
        if command.error:
            self._operations.fail(intent, OSError(command.error))
        else:
            self._operations.settle(OutputOperationResult(command.operation_id, "", "copy", "succeeded", origin=intent.origin))

    def _reject_paste(
        self,
        operation_id: str,
        workflow_id: str,
        text: str,
        failure: PasteFailure,
    ) -> None:
        intent = OutputOperationIntent(operation_id, workflow_id, "paste", text)
        outcome = PasteOutcome("failed", "not_dispatched", "not_required", str(failure), failure.reason)
        result = paste_outcome_result(intent, outcome)
        if should_recover_paste_to_clipboard(intent, outcome) and not self._paste_operations.has_active():
            result = self._preserve_failed_paste_content(intent, result)
        self._operations.present_paste_rejection(result)

    def _archive(self, command: ArchiveResult) -> None:
        controller = self._workflow_controller(command.session_id)
        if controller and controller.snapshot.content and self._output_actions.can_archive:
            text = _selected_or_result(command.text, controller)
            intent = OutputOperationIntent(command.operation_id or uuid.uuid4().hex, command.session_id, "archive", text)
            self._run_output_action(intent, lambda: self._output_actions.archive(text))

    def _run_output_action(self, intent: OutputOperationIntent, work: Callable[[], None]) -> None:
        self._begin_and_submit(intent, work, task_class="interactive")

    def _complete_output_action(self, intent, work: Callable[[], None]) -> None:
        try:
            work()
        except BaseException as exc:
            self._operations.fail(intent, exc)
            raise
        self._operations.settle(OutputOperationResult(
            intent.operation_id, intent.workflow_id, intent.kind, "succeeded"
        ))

    def complete_paste_output(self, command: PasteOperationCompleted) -> bool:
        """Settle matching output and authorize any subsequent Workflow projection."""
        intent = self._operations.active_intent(command.operation_id, command.workflow_id, "paste")
        if intent is None or intent.origin != command.origin:
            if command.origin is None and command.outcome.reason == "another_paste_active":
                rejected = OutputOperationIntent(command.operation_id, command.workflow_id, "paste", "")
                self._operations.present_paste_rejection(paste_outcome_result(rejected, command.outcome))
            return False
        result = paste_outcome_result(intent, command.outcome)
        direct = isinstance(intent.origin, WorkflowOrigin) and bool(intent.origin.direct_step_id)
        latest = self._operations.is_latest_paste(command.operation_id)
        if latest and should_recover_paste_to_clipboard(intent, command.outcome) and not self._paste_operations.has_active():
            result = self._preserve_failed_paste_content(intent, result)
        try:
            settled = self._operations.settle(result)
        except Exception as error:
            # Settlement removes the matching record before calling the tracker or presenter.
            logger.error("Paste %s acknowledgement failed: %s", command.operation_id, type(error).__name__)
            settled = True
        if (latest and settled and direct
                and self._notifier is not None and command.outcome.delivery == "dispatched_unconfirmed"
                and command.outcome.cleanup == "failed"):
            self._notifier.notify("ClipAI", "無法復原剪貼簿。請核對原欄位。")
        return settled and (latest or direct)

    def _preserve_failed_paste_content(
        self, intent: OutputOperationIntent, result: OutputOperationResult,
    ) -> OutputOperationResult:
        try:
            self._output_actions.copy(intent.text)
        except Exception as error:
            failure = PasteFailure("clipboard_unavailable", PASTE_FAILURE_MESSAGES["clipboard_unavailable"])
            logger.error("Paste %s recovery failed (%s, %s): %s",
                         intent.operation_id, result.reason, failure.reason, type(error).__name__)
            primary = result.error.message if result.error is not None else (result.message or "貼上已取消。")
            return replace(
                result,
                error=UserFacingError(f"{primary} {failure} 請從預覽手動複製。", ""),
                recovery_reason=failure.reason,
            )
        fallback = "結果已保留在剪貼簿，可切回目標視窗自行按 Ctrl+V。"
        if result.error is not None:
            return replace(result, error=replace(result.error, message=f"{result.error.message} {fallback}"))
        return replace(result, message=f"{result.message or '貼上已取消。'} {fallback}")

    def _speak_selection_or_clipboard(self) -> None:
        if self._speech_coordinator is None:
            return
        replacing = self._cancel_current_speech_projection()
        job = self._speech_coordinator.create_job(clipboard_only=False)
        if replacing and self._notifier is not None:
            preview = " ".join(getattr(job, "text", "").split())
            if len(preview) > 36:
                preview = f"{preview[:35]}…"
            self._notifier.notify("ClipAI", f"正在切換到：{preview}" if preview else "正在切換朗讀內容…")
        intent = OutputOperationIntent(job.operation_id, job.workflow_id, "speech", "")
        self._begin_and_submit(
            intent,
            lambda: self._run_speech_job(job, intent, None),
            task_class="media",
            task_id=f"speech:{job.operation_id}",
            on_error=lambda error: self._handle_speech_error(job.operation_id, error),
            cancellation_hook=lambda: self._speech_coordinator.cancel_operation(job.operation_id),
            settles_itself=True,
        )

    def _toggle_speech(
        self, session_id: str, selected_text: str | None, requested_operation_id: str,
        target: SpeechTarget = "default", step_id: str = "",
    ) -> None:
        controller = self._workflow_controller(session_id)
        if controller is None or not controller.snapshot.content or self._speech_coordinator is None:
            return
        snapshot = controller.snapshot
        index = snapshot.displayed_step_index
        if step_id and (snapshot.status is not SessionStatus.COMPLETED or index < 0 or snapshot.steps[index].step_id != step_id):
            return
        if target in {"pair", "word", "example"} and (index < 0 or snapshot.steps[index].output_profile != "english_learning_compact"):
            return
        if controller.snapshot.speaking and target == "default":
            operation_id = self._speech_coordinator.operation_for(session_id)
            if operation_id is not None:
                self._speech_coordinator.cancel_operation(operation_id)
                self._supervisor.cancel(operation_id)
                self._operations.settle(OutputOperationResult(operation_id, session_id, "speech", "cancelled"))
            controller.set_speaking(False)
            return
        self._cancel_current_speech_projection()
        snapshot = controller.snapshot
        selection = selected_text if selected_text and selected_text.strip() else None
        index = snapshot.displayed_step_index
        step = snapshot.steps[index] if snapshot.status is SessionStatus.COMPLETED and index >= 0 else None
        output_profile = step.output_profile if step is not None else None
        operation_id = requested_operation_id or uuid.uuid4().hex
        job = self._speech_coordinator.create_text_job(
            operation_id=operation_id,
            workflow_id=session_id,
            text=selection or snapshot.content,
            output_profile=output_profile,
            target="full" if selection is not None else target,
            step_id=step.step_id if step else None,
            rate_override=SPEECH_SPEED_RATES[step.popup_speech_speed] if step and step.popup_speech_speed else None,
        )
        self._submit_popup_speech(job, controller)

    def retime_popup(self, workflow_id: str, step_id: str, rate: str) -> None:
        controller = self._workflow_controller(workflow_id)
        if controller is None or self._speech_coordinator is None:
            return
        snapshot = controller.snapshot
        index = snapshot.displayed_step_index
        if snapshot.status is not SessionStatus.COMPLETED or index < 0 or snapshot.steps[index].step_id != step_id:
            return
        position = self._speech_coordinator.playback_position(workflow_id, step_id=step_id)
        if position is None:
            return
        operation_id, remaining = position
        automatic = self._speech_coordinator.automatic_operation_id == operation_id
        if not self._cancel_current_speech_projection(expected_id=operation_id):
            return
        job = self._speech_coordinator.create_text_job(
            operation_id=uuid.uuid4().hex,
            workflow_id=workflow_id,
            text=snapshot.content,
            remaining=remaining,
            automatic=automatic,
            rate_override=rate,
            step_id=step_id,
        )
        self._submit_popup_speech(job, controller)

    def _speak_accepted_result(self, command: SpeakAcceptedResult) -> None:
        controller = self._workflow_controller(command.workflow_id)
        if controller is None or self._speech_coordinator is None:
            return
        snapshot = controller.snapshot
        index = snapshot.displayed_step_index
        if (
            index < 0
            or snapshot.status is not SessionStatus.COMPLETED
            or snapshot.steps[index].step_id != command.step_id
            or not snapshot.content.strip()
        ):
            return
        step = snapshot.steps[index]
        job = self._speech_coordinator.try_create_text_job(
            automatic_speech_generation=command.automatic_speech_generation,
            operation_id=uuid.uuid4().hex,
            workflow_id=command.workflow_id,
            text=step.result_text,
            output_profile=step.output_profile,
            step_id=step.step_id,
            rate_override=SPEECH_SPEED_RATES[step.popup_speech_speed] if step.popup_speech_speed else None,
        )
        if job is not None:
            self._submit_popup_speech(job, controller)

    def _submit_popup_speech(self, job: SpeechJob, controller: WorkflowController) -> None:
        coordinator = self._speech_coordinator
        assert coordinator is not None
        controller.set_speaking(True)
        intent = OutputOperationIntent(job.operation_id, job.workflow_id, "speech", job.text)

        def cancel() -> None:
            if coordinator.cancel_operation(job.operation_id):
                controller.set_speaking(False)

        self._begin_and_submit(
            intent,
            lambda: self._run_speech_job(job, intent, controller),
            task_class="media",
            on_error=lambda error: self._incident_reporter.report(error, context=f"speech:{job.workflow_id}"),
            cancellation_hook=cancel,
            settles_itself=True,
        )

    def _run_speech_job(self, job, intent, controller) -> None:
        try:
            job.run()
        except CancelledError:
            current = self._operations.settle(OutputOperationResult(
                intent.operation_id, intent.workflow_id, intent.kind, "cancelled"
            ))
            if current and controller is not None:
                controller.set_speaking(False)
            return
        except SpeechUnavailableError as exc:
            current = self._operations.fail(intent, exc)
            if current and controller is not None:
                controller.set_speaking(False)
            if current and intent.workflow_id == "global" and self._notifier is not None:
                self._notifier.notify("ClipAI 朗讀", str(exc))
            logger.info("Speech unavailable operation_id=%s reason=%s", intent.operation_id, exc.reason)
            return
        except InputError as exc:
            current = self._operations.fail(intent, exc)
            if current and controller is not None:
                controller.set_speaking(False)
            if current and intent.workflow_id == "global" and self._notifier is not None:
                reason = getattr(exc, 'reason', '')
                self._notifier.notify(
                    "ClipAI 朗讀", selection_failure_guidance(reason) if reason else str(exc),
                )
            logger.info("Speech input unavailable operation_id=%s reason=%s",
                        intent.operation_id, getattr(exc, "reason", exc.code))
            return
        except BaseException as exc:
            current = self._operations.fail(intent, exc)
            if current and controller is not None:
                controller.set_speaking(False)
            raise
        current = self._operations.settle(OutputOperationResult(
            intent.operation_id, intent.workflow_id, intent.kind, "succeeded"
        ))
        if current and controller is not None:
            controller.set_speaking(False)

    def _cancel_current_speech_projection(self, expected_id: str | None = None) -> bool:
        if self._speech_coordinator is None:
            return False
        identity = self._speech_coordinator.current_identity
        if identity is None or (expected_id is not None and identity[0] != expected_id):
            return False
        operation_id, workflow_id = identity
        if not self._speech_coordinator.cancel_operation(operation_id):
            return False
        self._supervisor.cancel(operation_id)
        self._operations.settle(OutputOperationResult(operation_id, workflow_id, "speech", "cancelled"))
        previous = self._workflow_controller(workflow_id)
        if previous is not None:
            previous.set_speaking(False)
        return True

    def _begin_and_submit(
        self,
        intent: OutputOperationIntent,
        work: Callable[[], None],
        *,
        task_class: str,
        task_id: str | None = None,
        on_error: Callable[[BaseException], None] | None = None,
        cancellation_hook: Callable[[], None] | None = None,
        settles_itself: bool = False,
    ) -> None:
        try:
            self._operations.begin(intent)
            self._supervisor.submit(
                task_id or intent.operation_id,
                work if settles_itself else lambda: self._complete_output_action(intent, work),
                on_error or (lambda error: logger.error("%s failed workflow_id=%s: %s", intent.kind, intent.workflow_id, error)),
                task_class=task_class,
                cancellation_hook=cancellation_hook,
            )
        except BaseException as exc:
            if cancellation_hook is not None:
                cancellation_hook()
            self._operations.fail(intent, exc)
            logger.error("Could not schedule %s workflow_id=%s: %s", intent.kind, intent.workflow_id, exc)

    def _handle_speech_error(self, session_id: str, error: BaseException) -> None:
        self._incident_reporter.report(error, context=f"speech:{session_id}")
        controller = self._workflow_controller(session_id)
        if controller:
            controller.set_speaking(False)

    def _export_diagnostics(self) -> None:
        if self._diagnostics_exporter is None:
            if self._notifier is not None:
                self._notifier.notify("ClipAI Diagnostics", "Diagnostics export is not configured.")
            return
        diagnostics_exporter = self._diagnostics_exporter

        def export() -> None:
            destination = diagnostics_exporter.export()
            if self._notifier is not None:
                self._notifier.notify("ClipAI Diagnostics", f"Exported to {destination}")

        self._supervisor.submit(
            "diagnostics:export",
            export,
            self._handle_diagnostics_error,
            task_class="maintenance",
        )

    def _handle_diagnostics_error(self, error: BaseException) -> None:
        incident_id = self._incident_reporter.report(error, context="diagnostics:export")
        if self._notifier is not None:
            self._notifier.notify("ClipAI Diagnostics", f"Export failed. Incident: {incident_id}")


def _selected_or_result(selected: str | None, controller: WorkflowController) -> str:
    return selected if selected is not None else controller.snapshot.content
