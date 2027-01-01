from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Literal, TypeAlias
import uuid

from ClipAI.app.runtime_outputs import ResultOutputRuntimeModule
from ClipAI.core.models import SelectionSource, DirectSelection, WorkflowOrigin
from ClipAI.platform.uia_fixture_paste import trial_trace
from ClipAI.services.english_direct_paste import EnglishPasteIntent, bind_english_paste
from ClipAI.app.provider_execution import ProviderExecutionModule
from ClipAI.services.voice_capture_admission import VoiceCaptureAdmissionPolicy
from ClipAI.app.task_supervisor import TaskSupervisor
from ClipAI.core.commands import ShortcutDirectOrigin
from ClipAI.core.models import SelectionCaptureRequest
from ClipAI.core.commands import ExpireInputRecovery, UseWorkflowClipboard, ActivateWorkflow, AppCommand, CancelSession, CloseSession, ContextualSourceCaptured, ContextualSourceCaptureFailed, FollowUp, NavigateWorkflowBack, OpenContextualQuestion, PasteOperationCompleted, RefineVoiceDraftInPlace, RegenerateResult, ShortcutPressInvoked, StartAction, SubmitContextualQuestion, TogglePin, WorkflowAttentionCompleted, WorkflowStepAccepted
from ClipAI.core.errors import InputError, PersonalStyleUnavailableError
from ClipAI.core.models import OCR_INSERTION_ACTIONS, ActionAdmissionOrigin, ActionInvocation, ActionStartAdmission, ControlSurfaceRef, EntryActionRef, InputDocument, InputTarget, InterruptibleOperationRef, PasteTarget, PersonalStyleProfile, PressType, ResultRoute, WorkflowAttention
from ClipAI.core.ports import ApplicationView, OperationTracker, UserNotifier, VoiceCaptureContextReader, WorkflowAttentionPresenter, WorkflowContextReader
from ClipAI.core.state import CancellationToken, SessionSnapshot, SessionStatus
from ClipAI.core.voice import PopupDictationTarget, VoiceCaptureAdmission, VoiceCaptureIntent, VoiceCaptureSurfaceContext, VoiceDraftTarget, VoiceFollowUpTarget, VoiceOrigin
from ClipAI.services.action_catalog import ActionCatalog
from ClipAI.services.execute_action import ActionExecutor
from ClipAI.services.follow_up_continuation import CONTEXTUAL_QUESTION_ACTION_ID, FollowUpContinuation, VOICE_DRAFT_FOLLOW_UP_ACTION_ID
from ClipAI.services.input_resolver import InputResolver
from ClipAI.services.input_target_resolver import InputTargetResolver
from ClipAI.services.personal_styles import PersonalStyleCoordinator
from ClipAI.services.provider_configuration import ProviderConfigurationCoordinator
from ClipAI.services.provider_binding import ProviderExecutionBinding
from ClipAI.services.recent_actions import RecentActionHistory
from ClipAI.services.shortcut_catalog import ShortcutCatalog
from ClipAI.services.shortcut_intent import ShortcutIntentCoordinator
from ClipAI.services.shortcut_sequence import ShortcutSequenceCoordinator
from ClipAI.services.speech_coordinator import SpeechCoordinator
from ClipAI.services.workflow_controller import CONTEXTUAL_SOURCE_MAX_CHARS, WorkflowController
from ClipAI.services.user_control import InterruptibleOperationLease, UserControlCoordinator
from ClipAI.support.diagnostics import IncidentReporter


WorkflowPresentation: TypeAlias = Literal["visible", "headless"]
REFINE_VOICE_DRAFT_ACTION_ID = "intent_preserving_dictation_editor"


@dataclass(frozen=True)
class WorkflowInvocationFailed:
    workflow_id: str
    error: BaseException


@dataclass(frozen=True)
class HeadlessWorkflowFinished:
    workflow_id: str


@dataclass(frozen=True)
class WorkflowSnapshotReady:
    snapshot: SessionSnapshot
    presentation: WorkflowPresentation


WorkflowRuntimeCommand: TypeAlias = (
    StartAction
    | UseWorkflowClipboard
    | ExpireInputRecovery
    | OpenContextualQuestion
    | SubmitContextualQuestion
    | ContextualSourceCaptured
    | ContextualSourceCaptureFailed
    | CloseSession
    | CancelSession
    | TogglePin
    | FollowUp
    | RegenerateResult
    | RefineVoiceDraftInPlace
    | ActivateWorkflow
    | NavigateWorkflowBack
    | WorkflowInvocationFailed
    | HeadlessWorkflowFinished
    | WorkflowSnapshotReady
    | WorkflowAttentionCompleted
    | WorkflowStepAccepted
)


@dataclass(frozen=True)
class _WorkflowRecord:
    controller: WorkflowController
    binding: ProviderExecutionBinding
    presentation: WorkflowPresentation
    personal_style: PersonalStyleProfile | None = None
    direct: EnglishPasteIntent | None = None
    replay_by_invocation: dict[str, FollowUpContinuation | None] = field(
        default_factory=dict,
        compare=False,
        repr=False,
    )


class _RuntimeWorkflowPresenter:
    def __init__(self, enqueue: Callable[[object], None], presentation: WorkflowPresentation) -> None:
        self._enqueue = enqueue
        self._presentation = presentation

    def render(self, snapshot: SessionSnapshot) -> None:
        self._enqueue(WorkflowSnapshotReady(snapshot, self._presentation))


class WorkflowRuntimeModule:
    """Owns desktop coordination for workflow commands and workflow identities."""

    def __init__(
        self,
        *,
        actions: ActionCatalog,
        shortcuts: ShortcutCatalog,
        execute_action: ActionExecutor,
        view: ApplicationView,
        provider_execution: ProviderExecutionModule,
        enqueue: Callable[[object], None],
        provider_configuration: ProviderConfigurationCoordinator,
        workflow_context_reader: WorkflowContextReader,
        voice_capture_context_reader: VoiceCaptureContextReader | None = None,
        incident_reporter: IncidentReporter,
        operation_tracker: OperationTracker | None = None,
        notifier: UserNotifier | None = None,
        speech_coordinator: SpeechCoordinator | None = None,
        input_targets: InputTargetResolver | None = None,
        shortcut_intents: ShortcutIntentCoordinator | None = None,
        user_control: UserControlCoordinator | None = None,
        attention_presenter: WorkflowAttentionPresenter | None = None,
        personal_styles: PersonalStyleCoordinator | None = None,
        input_resolver: InputResolver | None = None,
        supervisor: TaskSupervisor | None = None,
        read_direct_selection: Callable[[SelectionSource], DirectSelection | None] | None = None,
        recent_actions: RecentActionHistory | None = None,
        recent_action_sink: Callable[[tuple[EntryActionRef, ...]], None] | None = None,
    ) -> None:
        self._actions = actions
        self._execute_action = execute_action
        self._view = view
        self._provider_execution = provider_execution
        self._enqueue = enqueue
        self._provider_configuration = provider_configuration
        self._workflow_context_reader = workflow_context_reader
        self._voice_capture_context_reader = voice_capture_context_reader
        self._incident_reporter = incident_reporter
        self._operation_tracker = operation_tracker
        self._notifier = notifier
        self._speech_coordinator = speech_coordinator
        self._input_targets = input_targets or InputTargetResolver()
        self._records: dict[str, _WorkflowRecord] = {}
        self._user_control = user_control
        self._attention_presenter = attention_presenter
        self._personal_styles = personal_styles
        self._input_resolver = input_resolver
        self._supervisor = supervisor
        self._read_direct_selection = read_direct_selection
        self._direct_output: ResultOutputRuntimeModule | None = None
        self._recent_actions = recent_actions
        self._recent_action_sink = recent_action_sink
        self._pending_attention: dict[str, tuple[str, str]] = {}
        self._interruption_leases: dict[str, InterruptibleOperationLease] = {}
        self._foreground_id: str | None = None
        self._shortcut_intents = shortcut_intents or ShortcutSequenceCoordinator(
            shortcuts,
            on_waiting=self._sequence_waiting,
            on_error=self._sequence_error,
            on_cancel_active=self._cancel_headless_workflows,
        )

    def controller_for(self, workflow_id: str) -> WorkflowController | None:
        record = self._records.get(workflow_id)
        return record.controller if record is not None else None

    def _new_controller(
        self,
        initial: SessionSnapshot,
        presentation: WorkflowPresentation,
    ) -> WorkflowController:
        return WorkflowController(
            initial,
            _RuntimeWorkflowPresenter(self._enqueue, presentation),
            on_step_accepted=lambda workflow_id, step_id: self._enqueue(
                WorkflowStepAccepted(workflow_id, step_id)
            ),
        )

    def create_voice_workflow(self, workflow_id: str, target: PasteTarget | None) -> WorkflowController:
        """Create a visible Voice draft standing by without opening the microphone."""
        if workflow_id in self._records:
            raise RuntimeError(f"workflow identity is already registered: {workflow_id}")
        if not self._replace_unpinned_visible_workflow():
            raise RuntimeError("cannot create a Voice Workflow while a pinned Workflow owns the popup")
        controller = self._new_controller(
            SessionSnapshot(
                workflow_id,
                0,
                SessionStatus.VOICE_REVIEW,
                "voice_input",
                "Voice Input",
                self._provider_configuration.active_binding.model,
                content="",
                source_preview="Voice Input draft",
                status_text="",
                available_actions=("copy", "paste", "follow_up", "refine"),
                result_completeness="complete",
                voice_origin=VoiceOrigin(target),
            ),
            "visible",
        )
        self._register(workflow_id, controller, self._provider_configuration.active_binding, "visible")
        self._foreground_id = workflow_id
        return controller

    def admit_voice_capture(self, intent: VoiceCaptureIntent) -> VoiceCaptureAdmission:
        """Choose one semantic destination without leaking the policy to either trigger."""
        return VoiceCaptureAdmissionPolicy(self).decide(intent)

    def voice_capture_presentation(self, workflow_id: str) -> WorkflowPresentation | None:
        record = self._records.get(workflow_id)
        return record.presentation if record is not None else None

    def accepts_inline_insertion(self, target: PopupDictationTarget) -> bool:
        return VoiceCaptureAdmissionPolicy(self).accepts_inline_insertion(target)

    def voice_capture_visible_workflow(self) -> tuple[str, SessionSnapshot] | None:
        visible = self._visible_record()
        return (visible[0], visible[1].controller.snapshot) if visible is not None else None

    def voice_capture_foreground_id(self) -> str | None:
        return self._foreground_id

    def voice_capture_snapshot(self, workflow_id: str) -> SessionSnapshot | None:
        record = self._records.get(workflow_id)
        return record.controller.snapshot if record is not None else None

    def voice_capture_surface_context(self, workflow_id: str) -> VoiceCaptureSurfaceContext | None:
        return self._voice_capture_surface_context(workflow_id)

    def voice_capture_review_target(
        self, workflow_id: str, context: VoiceCaptureSurfaceContext | None = None,
    ) -> VoiceDraftTarget | None:
        return self._voice_review_target(workflow_id, context)

    def request_voice_capture_attention(self, workflow_id: str) -> None:
        self._request_attention(workflow_id, "語音輸入進行中", duration_ms=1500, warning=False)

    def _voice_review_target(
        self,
        workflow_id: str,
        context: VoiceCaptureSurfaceContext | None = None,
    ) -> VoiceDraftTarget | None:
        record = self._records.get(workflow_id)
        if record is None or record.presentation != "visible":
            return None
        context = context or self._voice_capture_surface_context(workflow_id)
        selection = context.selection if context is not None else None
        if selection is None:
            return None
        return record.controller.freeze_voice_insertion(*selection)

    def _voice_capture_surface_context(self, workflow_id: str) -> VoiceCaptureSurfaceContext | None:
        reader = self._voice_capture_context_reader
        if reader is None:
            return None
        context = reader.voice_capture_surface_context(workflow_id)
        return context if context is not None and context.workflow_id == workflow_id else None

    def bind_direct_output(self, output: ResultOutputRuntimeModule) -> None:
        self._direct_output = output

    def bind_user_control(self, user_control: UserControlCoordinator) -> None:
        self._user_control = user_control

    def has_foreground_workflow(self) -> bool:
        return self._foreground_id in self._records

    def unpinned_foreground_popup_id(self) -> str | None:
        workflow_id = self._foreground_id
        record = self._records.get(workflow_id) if workflow_id is not None else None
        if record is None or record.presentation != "visible" or record.controller.snapshot.pinned:
            return None
        return workflow_id

    @property
    def foreground_workflow_id(self) -> str | None:
        return self._foreground_id if self._foreground_id in self._records else None

    def entry_panel_action_block_reason(self, action: EntryActionRef) -> str:
        try:
            resolved = self._actions.resolve(action.action_id, action.press_type)
        except ValueError as error:
            return str(error)
        return self._entry_panel_block_reason(resolved)

    def _entry_panel_block_reason(self, action) -> str:
        if action.output_mode == "popup_and_speech" and self._speech_coordinator is None:
            return "目前無法朗讀。"
        provider_active = any(
            record.controller.snapshot.active_invocation_id is not None
            and record.controller.snapshot.status in {
                SessionStatus.PREPARING_REQUEST,
                SessionStatus.REQUESTING_PROVIDER,
                SessionStatus.PROCESSING_RESULT,
            }
            for record in self._records.values()
        )
        if provider_active:
            return "AI 正在回答，完成後再選擇功能。"
        if self._personal_styles is not None:
            try:
                self._personal_styles.bind(action)
            except (PersonalStyleUnavailableError, ValueError) as error:
                return str(error)
        return ""

    def observe_paste_completion(
        self,
        command: PasteOperationCompleted,
    ) -> Literal["ignored", "released", "closed"]:
        """Apply semantic Foreground Workflow policy from authoritative Paste truth."""
        record = self._records.get(command.workflow_id)
        if (
            command.outcome.state != "dispatched_unconfirmed"
            or self._foreground_id != command.workflow_id
            or record is None
            or record.presentation != "visible"
            or record.controller.snapshot.pinned
        ):
            return "ignored"
        self._foreground_id = None
        return "closed" if record.controller.snapshot.voice_origin is not None else "released"

    def resolve_shortcut(self, command: ShortcutPressInvoked) -> AppCommand | None:
        return self._shortcut_intents.resolve(command)

    def reject_shortcut_attempt(self) -> None:
        self._shortcut_intents.reject_attempt()

    def start_focused_result_translation(self, action_id: str, press_type: PressType) -> bool:
        workflow_id = self._foreground_id
        record = self._records.get(workflow_id) if workflow_id is not None else None
        if record is None or record.presentation != "visible" or workflow_id is None:
            return False
        context = self._workflow_context_reader.focused_result_context(workflow_id)
        if context is None or context.workflow_id != workflow_id:
            return False
        target = self._input_targets.resolve(context)
        if target.document is None:
            return False
        self.start_action(action_id, press_type, result_route="popup", input_target=target)
        return True

    def cancel_shortcut_sequence(self) -> None:
        self._shortcut_intents.cancel()

    def has_pending_shortcut_sequence(self) -> bool:
        return self._shortcut_intents.is_waiting

    def cancel_active_operations(self) -> tuple[str, ...]:
        self._shortcut_intents.cancel()
        task_ids: list[str] = []
        for workflow_id, record in tuple(self._records.items()):
            capture_id = record.controller.stop_contextual_source_capture()
            if capture_id is not None and self._supervisor is not None:
                self._supervisor.cancel(f"context-source:{capture_id}")
            active_id = record.controller.snapshot.active_invocation_id
            if record.presentation == "headless":
                if active_id is not None:
                    task_ids.append(active_id)
                self._end(
                    workflow_id,
                    "cancel",
                    cancel_task=False,
                )
                if self._speech_coordinator is not None:
                    self._speech_coordinator.cancel_workflow(workflow_id)
                continue
            stopped_id = record.controller.stop_active()
            if stopped_id is not None:
                task_ids.append(stopped_id)
        return tuple(task_ids)

    def cancel_operation(self, operation_id: str) -> tuple[str, ...]:
        for workflow_id, record in tuple(self._records.items()):
            if record.controller.snapshot.active_invocation_id != operation_id:
                continue
            if record.presentation == "headless":
                self._end(workflow_id, "cancel", cancel_task=False)
                if self._speech_coordinator is not None:
                    self._speech_coordinator.cancel_workflow(workflow_id)
            else:
                record.controller.stop_active()
            self._provider_execution.cancel(operation_id)
            return (operation_id,)
        return ()

    def retire_hidden_direct_output(self) -> None:
        visible = self._visible_record()
        if visible is None:
            return
        workflow_id, record = visible
        if record.direct is not None and record.direct.target is not None:
            self._end(workflow_id, "cancel")

    def cancel_all_content_operations(self) -> tuple[str, ...]:
        return self.cancel_active_operations()

    def handle(self, command: WorkflowRuntimeCommand) -> None:
        if isinstance(command, StartAction):
            self.start_action(
                command.action_id,
                command.press_type,
                result_route=command.result_route,
                direct=command.english_direct_paste,
                direct_origin=command.direct_origin,
            )
        elif isinstance(command, ExpireInputRecovery):
            controller = self.controller_for(command.workflow_id)
            if controller is None:
                return
            snapshot = controller.snapshot
            recovery = snapshot.input_recovery
            if (snapshot.status is SessionStatus.AWAITING_INPUT_CHOICE
                and recovery is not None and recovery.recovery_id == command.recovery_id
                and not snapshot.pinned
                and (self._user_control is None or self._user_control.focused_surface != ControlSurfaceRef(command.workflow_id, "workflow"))):
                self._close(command.workflow_id)
        elif isinstance(command, UseWorkflowClipboard):
            record = self._records.get(command.workflow_id)
            if record is None or record.presentation != "visible":
                return
            choice = record.controller.consume_clipboard_choice(command.recovery_id)
            if choice is None:
                return
            invocation, action = choice
            record.controller.begin_invocation(invocation, action)
            record.replay_by_invocation[invocation.invocation_id] = None
            self._submit_invocation(
                command.workflow_id, invocation.invocation_id,
                lambda: self._execute_action.execute_invocation(action, invocation, record.controller, binding=record.binding),
            )
        elif isinstance(command, OpenContextualQuestion):
            self._open_contextual_question()
        elif isinstance(command, SubmitContextualQuestion):
            self._submit_contextual_question(command)
        elif isinstance(command, ContextualSourceCaptured):
            self._complete_contextual_source(command)
        elif isinstance(command, ContextualSourceCaptureFailed):
            self._fail_contextual_source(command)
        elif isinstance(command, CloseSession):
            self._close(command.session_id)
        elif isinstance(command, CancelSession):
            self._cancel(command.session_id)
        elif isinstance(command, TogglePin):
            controller = self.controller_for(command.session_id)
            if controller and controller.snapshot.status not in {SessionStatus.CANCELLED, SessionStatus.CLOSED}:
                controller.toggle_pin()
        elif isinstance(command, FollowUp):
            self._follow_up(command)
        elif isinstance(command, RegenerateResult):
            self._regenerate(command)
        elif isinstance(command, RefineVoiceDraftInPlace):
            self._refine_voice_draft(command)
        elif isinstance(command, ActivateWorkflow):
            record = self._records.get(command.workflow_id)
            if record is not None and record.presentation == "visible":
                self._foreground_id = command.workflow_id
        elif isinstance(command, NavigateWorkflowBack):
            controller = self.controller_for(command.workflow_id)
            if controller is not None:
                controller.navigate_back()
        elif isinstance(command, WorkflowInvocationFailed):
            self._handle_unhandled(command.workflow_id, command.error)
        elif isinstance(command, HeadlessWorkflowFinished):
            self._finish_headless(command.workflow_id)
        elif isinstance(command, WorkflowSnapshotReady):
            self._project_snapshot(command.snapshot, command.presentation)
        elif isinstance(command, WorkflowAttentionCompleted):
            self._complete_attention(command)
        elif isinstance(command, WorkflowStepAccepted):
            self._accept_direct_step(command)
            self._record_accepted_step(command)

    def stop(self) -> None:
        self._shortcut_intents.cancel()
        self._cancel_headless_workflows()
        for workflow_id in tuple(self._records):
            self._end(workflow_id, "cancel")

    def show_last_error(self) -> None:
        error = self._operation_tracker.last_error if self._operation_tracker is not None else None
        if error is not None and self._notifier is not None:
            self._notifier.notify("ClipAI — Last Error", " ".join(part for part in (error.message, error.suggestion) if part))

    def start_action(
        self,
        action_id: str,
        press_type: PressType,
        *,
        result_route: ResultRoute | None = None,
        direct: bool = False,
        direct_origin: ShortcutDirectOrigin | None = None,
        input_target: InputTarget | None = None,
        admission_origin: ActionAdmissionOrigin = "shortcut",
        before_first_projection: Callable[[str], bool | None] | None = None,
    ) -> ActionStartAdmission:
        """Admit an Action, invoking the hook before any visible projection."""
        try:
            action = self._actions.resolve(action_id, press_type)
        except ValueError as error:
            return ActionStartAdmission("rejected", "unknown_action", str(error))
        if admission_origin == "entry_panel":
            reason = self._entry_panel_block_reason(action)
            if reason:
                return ActionStartAdmission("blocked", "entry_panel_unavailable", reason)
        result_route = result_route or action.output_mode
        if result_route == "popup_and_speech" and self._speech_coordinator is None:
            message = "目前無法朗讀。"
            self._sequence_error(message, "請在啟用朗讀後再試一次。")
            return ActionStartAdmission("blocked", "speech_unavailable", message)
        if self._personal_styles is not None:
            try:
                action = self._personal_styles.bind(action)
            except PersonalStyleUnavailableError as error:
                self._sequence_error(str(error), "Open Personal Styles from the tray menu.")
                return ActionStartAdmission(
                    "rejected",
                    "personal_style_unavailable",
                    str(error),
                )
        command = StartAction(action_id, press_type, result_route)
        if result_route == "speech":
            self.retire_hidden_direct_output()
            workflow_id = self._start_headless_action(
                action,
                command,
                input_target=input_target,
            )
            return ActionStartAdmission("accepted", workflow_id=workflow_id)
        target = input_target or self._input_targets.resolve(
            self._foreground_context(),
            action.external_fallback,
        )
        action_ref = EntryActionRef(action.id, command.press_type)
        insert_ocr = direct and action_ref in OCR_INSERTION_ACTIONS
        if target.document is None and self._input_resolver is not None:
            if direct and direct_origin is not None:
                target = replace(
                    target, clipboard_image_sequence=direct_origin.clipboard_image_sequence if insert_ocr else None,
                    selection_request=SelectionCaptureRequest(uuid.uuid4().hex, direct_origin.editor),
                )
            elif insert_ocr:
                sequence = self._input_resolver.clipboard_image_sequence()
                target = replace(
                    target, clipboard_image_sequence=sequence,
                    selection_request=self._input_resolver.begin_selection(),
                )
            elif action.input_mode == "selection_or_clipboard":
                target = replace(target, selection_request=self._input_resolver.begin_selection())
        projection_prepared = False
        focus_handoff_failed = False

        def prepare_first_projection(workflow_id: str) -> None:
            nonlocal projection_prepared, focus_handoff_failed
            if projection_prepared:
                return
            projection_prepared = True
            if before_first_projection is not None:
                focus_handoff_failed = before_first_projection(workflow_id) is False

        document = target.document
        contextual = target.kind == "workflow_result" and document is not None
        if contextual:
            assert document is not None
            workflow_id = document.workflow_id
            parent_step_id = document.step_id
            if not workflow_id or not parent_step_id:
                return ActionStartAdmission(
                    "rejected",
                    "workflow_source_invalid",
                    "The original Workflow content is no longer available.",
                )
            record = self._records.get(workflow_id)
            if record is None or record.presentation != "visible":
                return ActionStartAdmission(
                    "rejected",
                    "workflow_source_unavailable",
                    "The original Workflow content is no longer available.",
                )
            controller = record.controller
            valid_voice_origin = (
                parent_step_id == "voice-origin"
                and controller.snapshot.status is SessionStatus.VOICE_REVIEW
            )
            if not valid_voice_origin and parent_step_id not in {
                step.step_id for step in controller.snapshot.steps
            }:
                return ActionStartAdmission(
                    "rejected",
                    "workflow_source_unavailable",
                    "The original Workflow content is no longer available.",
                )
        else:
            visible = self._visible_record()
            if visible is not None and visible[1].controller.snapshot.pinned:
                workflow_id, record = visible
                controller = record.controller
                parent_step_id = None
            else:
                if not self._replace_unpinned_visible_workflow():
                    return ActionStartAdmission(
                        "blocked",
                        "pinned_workflow",
                        "Close or unpin the current Workflow, then try again.",
                    )
                workflow_id = uuid.uuid4().hex
                parent_step_id = None
                prepare_first_projection(workflow_id)
                controller = self._new_controller(
                    SessionSnapshot(workflow_id, 0, SessionStatus.CREATED, action.id, action.name, self._provider_configuration.active_binding.model),
                    "visible",
                )
                record = self._register(
                    workflow_id,
                    controller,
                    self._provider_configuration.active_binding,
                    "visible",
                    personal_style=action.personal_style,
                )
        if action.personal_style_mode is not None and self._personal_styles is not None:
            if record.personal_style is not None:
                if (
                    action.personal_style is None
                    or action.personal_style.profile_id != record.personal_style.profile_id
                ):
                    action = self._personal_styles.bind_to(
                        self._actions.resolve(command.action_id, command.press_type),
                        record.personal_style,
                    )
            elif action.personal_style is not None:
                record = replace(record, personal_style=action.personal_style)
                self._records[workflow_id] = record
        prepare_first_projection(workflow_id)
        active_id = controller.snapshot.active_invocation_id
        if active_id is not None:
            controller.cancel_active()
            self._provider_execution.cancel(active_id)
        if controller.snapshot.pinned and self._speech_coordinator is not None:
            self._speech_coordinator.cancel_workflow(workflow_id)
        invocation = ActionInvocation(
            uuid.uuid4().hex,
            action.id,
            command.press_type,
            target,
            result_route=result_route,
            workflow_id=workflow_id,
            parent_step_id=parent_step_id,
            english_direct_paste=direct,
            automatic_speech_generation=(
                self._speech_coordinator.automatic_speech_generation
                if result_route == "popup_and_speech" and self._speech_coordinator is not None
                else None
            ),
        )
        intent = None
        if direct and self._direct_output is not None:
            intent = bind_english_paste(
                invocation.invocation_id, target, self._direct_output.current_paste_target, self._read_direct_selection,
                action=action_ref,
            )
            if controller.snapshot.pinned or contextual:
                intent = EnglishPasteIntent(invocation.invocation_id, None, "目前使用既有 Pop-up，已保留預覽。")
            elif focus_handoff_failed:
                intent = EnglishPasteIntent(invocation.invocation_id, None, "無法將焦點交回原欄位，已改為預覽。")
            intent = replace(intent, action=action_ref)
            trial_trace("route_proof_bound" if intent.target is not None else "route_proof_unavailable")
            if target.document is None:
                captured = intent.captured_native_input()
                if captured is not None:
                    invocation = replace(invocation, input_target=replace(target, document=captured))
        if record.direct is not None or intent is not None:
            record = replace(record, direct=intent)
            self._records[workflow_id] = record
        controller.begin_invocation(invocation, action)
        self._foreground_id = workflow_id
        record.replay_by_invocation[invocation.invocation_id] = None
        self._submit_invocation(
            workflow_id,
            invocation.invocation_id,
            lambda: self._execute_action.execute_invocation(action, invocation, controller, binding=record.binding),
        )
        return ActionStartAdmission("accepted", workflow_id=workflow_id)

    def _start_headless_action(
        self,
        action,
        command: StartAction,
        *,
        input_target: InputTarget | None = None,
    ) -> str:
        context = self._foreground_context()
        target = input_target or self._input_targets.resolve(context, action.external_fallback)
        if target.document is None and action.input_mode == "selection_or_clipboard" and self._input_resolver is not None:
            target = replace(target, selection_request=self._input_resolver.begin_selection())
        workflow_id = uuid.uuid4().hex
        controller = self._new_controller(
            SessionSnapshot(workflow_id, 0, SessionStatus.CREATED, action.id, action.name, self._provider_configuration.active_binding.model),
            "headless",
        )
        invocation = ActionInvocation(
            uuid.uuid4().hex,
            action.id,
            command.press_type,
            target,
            result_route="speech",
            workflow_id=workflow_id,
        )
        controller.begin_invocation(invocation, action)
        record = self._register(
            workflow_id,
            controller,
            self._provider_configuration.active_binding,
            "headless",
            personal_style=action.personal_style,
        )

        async def execute() -> None:
            await self._execute_action.execute_invocation(action, invocation, controller, binding=record.binding)
            if controller.snapshot.status in {SessionStatus.COMPLETED, SessionStatus.FAILED}:
                self._enqueue(HeadlessWorkflowFinished(workflow_id))

        self._submit_invocation(workflow_id, invocation.invocation_id, execute)
        return workflow_id

    def _cancel_headless_workflows(self) -> None:
        workflow_ids = tuple(
            workflow_id
            for workflow_id, record in self._records.items()
            if record.presentation == "headless"
        )
        for workflow_id in workflow_ids:
            self._end(workflow_id, "cancel")
            if self._speech_coordinator is not None:
                self._speech_coordinator.cancel_workflow(workflow_id)

    def _follow_up(self, command: FollowUp) -> None:
        record = self._records.get(command.session_id)
        if record is None or record.presentation != "visible" or not command.text.strip():
            return
        controller = record.controller
        previous = controller.snapshot
        if (
            previous.displayed_step_index >= 0
            and previous.steps[previous.displayed_step_index].action_id == CONTEXTUAL_QUESTION_ACTION_ID
            and previous.contextual_source_text
            and previous.contextual_source_kind in {"selection", "clipboard", "voice_transcript"}
        ):
            continuation = FollowUpContinuation.for_contextual_question(
                command.text.strip(),
                previous.contextual_source_text,
                previous.contextual_source_kind,
                history=previous.steps[: previous.displayed_step_index + 1],
            )
            self._start_follow_up_continuation(record, continuation)
            return
        if previous.voice_origin is not None and (
            previous.displayed_step_index < 0
            or previous.steps[previous.displayed_step_index].action_id == VOICE_DRAFT_FOLLOW_UP_ACTION_ID
        ):
            continuation = FollowUpContinuation.for_voice_draft(
                command.text.strip(),
                previous.voice_origin.text,
                history=previous.steps[: previous.displayed_step_index + 1],
            )
            self._start_follow_up_continuation(record, continuation)
            return
        if previous.displayed_step_index < 0:
            return
        parent = previous.steps[previous.displayed_step_index]
        action = self._actions.resolve(parent.action_id, parent.press_type)
        if self._personal_styles is not None:
            try:
                action = (
                    self._personal_styles.bind_to(action, record.personal_style)
                    if record.personal_style is not None
                    else self._personal_styles.bind(action)
                )
            except PersonalStyleUnavailableError as error:
                self._sequence_error(str(error), "Open Personal Styles from the tray menu.")
                return
        continuation = FollowUpContinuation.for_action(
            action,
            command.text.strip(),
            history=previous.steps[: previous.displayed_step_index + 1],
        )
        self._start_follow_up_continuation(record, continuation)

    def _start_follow_up_continuation(
        self,
        record: _WorkflowRecord,
        continuation: FollowUpContinuation,
    ) -> None:
        action = continuation.action
        workflow_id = record.controller.snapshot.session_id
        invocation = ActionInvocation(
            uuid.uuid4().hex,
            action.id,
            action.press_type,
            InputTarget(
                "workflow_result",
                continuation.input_document(workflow_id),
            ),
            workflow_id=workflow_id,
            parent_step_id=continuation.parent_step_id,
        )
        controller = record.controller
        controller.begin_invocation(invocation, action)
        record.replay_by_invocation[invocation.invocation_id] = continuation
        self._submit_invocation(
            workflow_id,
            invocation.invocation_id,
            lambda: self._execute_continuation(
                continuation,
                invocation,
                controller,
                record,
            ),
        )

    def _regenerate(self, command: RegenerateResult) -> None:
        record = self._records.get(command.workflow_id)
        if record is None or record.presentation != "visible":
            return
        prepared = record.controller.prepare_retry()
        if prepared is None:
            self._request_attention(
                command.workflow_id,
                "目前內容無法重新產生",
                duration_ms=1500,
                warning=True,
            )
            return
        source_invocation_id, invocation, action = prepared
        invocation = replace(invocation, result_route="popup")
        continuation = record.replay_by_invocation.get(source_invocation_id)
        if source_invocation_id == record.controller.snapshot.active_invocation_id:
            self._provider_execution.cancel(source_invocation_id)
        record.controller.begin_invocation(invocation, action)
        record.replay_by_invocation[invocation.invocation_id] = continuation
        if continuation is None:
            work = lambda: self._execute_action.execute_invocation(
                action,
                invocation,
                record.controller,
                binding=record.binding,
            )
        else:
            work = lambda: self._execute_continuation(
                continuation,
                invocation,
                record.controller,
                record,
            )
        self._submit_invocation(
            command.workflow_id,
            invocation.invocation_id,
            work,
        )

    def _refine_voice_draft(self, command: RefineVoiceDraftInPlace) -> None:
        record = self._records.get(command.workflow_id)
        if record is None or record.presentation != "visible":
            return
        controller = record.controller
        snapshot = controller.snapshot
        origin = snapshot.voice_origin
        if (
            snapshot.status is not SessionStatus.VOICE_REVIEW
            or origin is None
            or snapshot.active_invocation_id is not None
            or origin.revision != command.expected_revision
        ):
            return
        text_length = len(origin.text)
        start = max(0, min(command.selection_start, text_length))
        end = max(0, min(command.selection_end, text_length))
        if end <= start:
            start, end = 0, text_length
        selected_text = origin.text[start:end]
        if not selected_text.strip():
            return
        target = controller.freeze_voice_insertion(start, end)
        if target is None:
            return
        try:
            action = self._actions.resolve(REFINE_VOICE_DRAFT_ACTION_ID, "short")
        except ValueError as error:
            self._sequence_error(str(error), "Check the Action configuration and try again.")
            return
        invocation = ActionInvocation(
            uuid.uuid4().hex,
            action.id,
            action.press_type,
            InputTarget(
                "workflow_result",
                InputDocument(selected_text, "voice_draft", workflow_id=command.workflow_id),
            ),
            workflow_id=command.workflow_id,
        )
        controller.begin_invocation(invocation, action)
        record.replay_by_invocation[invocation.invocation_id] = None
        self._submit_invocation(
            command.workflow_id,
            invocation.invocation_id,
            lambda: self._execute_action.execute_refine_voice_draft_invocation(
                action,
                invocation,
                controller,
                binding=record.binding,
                target=target,
            ),
        )

    def _execute_continuation(
        self,
        continuation: FollowUpContinuation,
        invocation: ActionInvocation,
        controller: WorkflowController,
        record: _WorkflowRecord,
    ) -> Awaitable[None]:
        return self._execute_action.execute_follow_up_invocation(
            continuation,
            invocation,
            controller,
            binding=record.binding,
        )

    def entry_panel_question_block_reason(self, target: InputTarget) -> str:
        document = target.document
        if document is None:
            return "找不到可用的文字內容。"
        if target.kind == "workflow_result":
            record = self._records.get(document.workflow_id)
            if record is None or record.presentation != "visible":
                return "原本的內容已無法使用，請重新開啟選單。"
            snapshot = record.controller.snapshot
            if document.step_id not in {step.step_id for step in snapshot.steps} and not (
                document.step_id == "voice-origin" and snapshot.status is SessionStatus.VOICE_REVIEW
            ):
                return "原本的內容已無法使用，請重新開啟選單。"
            if not record.controller.can_open_question_composer:
                return "目前內容還不能提問，請等處理完成。"
            return ""
        if document.image is not None or document.source not in {"selection", "clipboard", "voice_transcript"} or not document.text.strip():
            return "找不到可用的文字內容。"
        if len(document.text) > CONTEXTUAL_SOURCE_MAX_CHARS:
            return "這段內容太長，請縮小選取範圍後再試一次。"
        visible = self._visible_record()
        if visible is not None and visible[1].controller.snapshot.pinned:
            return "目前視窗已固定，請在該視窗中使用問題輸入欄。"
        return ""

    def open_contextual_question(
        self,
        *,
        input_target: InputTarget,
        before_first_projection: Callable[[str], None],
    ) -> ActionStartAdmission:
        """Admit a Panel question using its frozen source, without recapturing input."""
        reason = self.entry_panel_question_block_reason(input_target)
        if reason:
            return ActionStartAdmission("blocked", "question_unavailable", reason)
        document = input_target.document
        assert document is not None
        if input_target.kind == "workflow_result":
            workflow_id = document.workflow_id
            record = self._records[workflow_id]
            before_first_projection(workflow_id)
            if record.controller.request_question_composer() is None:
                return ActionStartAdmission("blocked", "question_unavailable", "目前內容還不能提問。")
            self._foreground_id = workflow_id
        else:
            if not self._replace_unpinned_visible_workflow():
                return ActionStartAdmission("blocked", "pinned_workflow", "目前視窗已固定。")
            workflow_id, capture_id, controller, _token = self._create_contextual_question(
                before_first_projection,
            )
            controller.complete_contextual_source_capture(capture_id, document)
        return ActionStartAdmission("accepted", workflow_id=workflow_id)

    def _open_contextual_question(self) -> None:
        visible = self._visible_record()
        if visible is not None:
            workflow_id, record = visible
            focused = (
                self._user_control is not None
                and self._user_control.focused_surface == ControlSurfaceRef(workflow_id, "workflow")
            )
            if focused:
                if record.controller.request_question_composer() is not None:
                    self._foreground_id = workflow_id
                    self._request_attention(
                        workflow_id,
                        "想知道什麼？",
                        duration_ms=1200,
                        warning=False,
                    )
                else:
                    self._sequence_error("目前內容還不能提問。", "請等這次處理完成後再試一次。")
                return
            if record.controller.snapshot.pinned:
                self._sequence_error("目前視窗已固定。", "請先點選該視窗，再按 Ctrl+Alt+R 開啟問題欄。")
                return
        if self._input_resolver is None or self._supervisor is None:
            self._sequence_error("無法啟動「問這段」。", "請重新啟動 ClipAI 後再試一次。")
            return
        if not self._replace_unpinned_visible_workflow():
            self._sequence_error("目前視窗已固定。", "請在該視窗中直接使用問題輸入欄。")
            return

        selection_request = self._input_resolver.begin_selection()
        workflow_id, capture_id, controller, token = self._create_contextual_question()
        resolver = self._input_resolver

        def capture() -> None:
            try:
                document = resolver.resolve_text(token, request=selection_request)
            except InputError as error:
                self._enqueue(ContextualSourceCaptureFailed(workflow_id, capture_id, str(error)))
            except BaseException:
                self._enqueue(ContextualSourceCaptureFailed(
                    workflow_id,
                    capture_id,
                    "無法讀取反白或剪貼簿內容。",
                ))
            else:
                self._enqueue(ContextualSourceCaptured(workflow_id, capture_id, document))

        try:
            self._supervisor.submit(
                f"context-source:{capture_id}",
                capture,
                lambda _error: self._enqueue(ContextualSourceCaptureFailed(
                    workflow_id,
                    capture_id,
                    "無法讀取反白或剪貼簿內容。",
                )),
                task_class="interactive",
                cancellation_hook=token.cancel,
            )
        except BaseException:
            self._enqueue(ContextualSourceCaptureFailed(
                workflow_id,
                capture_id,
                "無法開始讀取反白或剪貼簿內容。",
            ))

    def _create_contextual_question(
        self,
        before_first_projection: Callable[[str], None] | None = None,
    ) -> tuple[str, str, WorkflowController, CancellationToken]:
        workflow_id = uuid.uuid4().hex
        capture_id = uuid.uuid4().hex
        if before_first_projection is not None:
            before_first_projection(workflow_id)
        controller = self._new_controller(
            SessionSnapshot(
                workflow_id,
                0,
                SessionStatus.CREATED,
                CONTEXTUAL_QUESTION_ACTION_ID,
                "問這段",
                self._provider_configuration.active_binding.model,
                status_text="準備讀取內容…",
            ),
            "visible",
        )
        self._register(
            workflow_id,
            controller,
            self._provider_configuration.active_binding,
            "visible",
        )
        self._foreground_id = workflow_id
        token = controller.begin_contextual_source_capture(capture_id)
        return workflow_id, capture_id, controller, token

    def _complete_contextual_source(self, command: ContextualSourceCaptured) -> None:
        record = self._records.get(command.workflow_id)
        if record is None or record.presentation != "visible":
            return
        try:
            completed = record.controller.complete_contextual_source_capture(
                command.capture_id,
                command.document,
            )
        except ValueError as error:
            self._fail_contextual_source(ContextualSourceCaptureFailed(
                command.workflow_id,
                command.capture_id,
                str(error),
            ))
            return
        if completed is not None:
            self._foreground_id = command.workflow_id

    def _fail_contextual_source(self, command: ContextualSourceCaptureFailed) -> None:
        record = self._records.get(command.workflow_id)
        if record is None or record.presentation != "visible":
            return
        if record.controller.fail_contextual_source_capture(command.capture_id, command.message) is None:
            return
        suggestion = (
            "請重新選取較小範圍的文字後再試一次。"
            if "太長" in command.message
            else "請先反白文字，或把文字複製到剪貼簿後再試一次。"
        )
        self._sequence_error(command.message, suggestion)
        self._end(command.workflow_id, "close")

    def _submit_contextual_question(self, command: SubmitContextualQuestion) -> None:
        record = self._records.get(command.workflow_id)
        if record is None or record.presentation != "visible" or not command.question.strip():
            return
        snapshot = record.controller.snapshot
        if (
            snapshot.status is not SessionStatus.CONTEXT_QUESTION
            or not snapshot.contextual_source_text
            or snapshot.contextual_source_kind not in {"selection", "clipboard", "voice_transcript"}
        ):
            return
        continuation = FollowUpContinuation.for_contextual_question(
            command.question.strip(),
            snapshot.contextual_source_text,
            snapshot.contextual_source_kind,
        )
        self._start_follow_up_continuation(record, continuation)

    def _cancel(self, session_id: str) -> None:
        self._end(session_id, "cancel")

    def _close(self, session_id: str) -> None:
        self._end(session_id, "close")

    def _handle_unhandled(self, session_id: str, error: BaseException) -> None:
        incident_id = self._incident_reporter.report(error, context=f"session:{session_id}")
        record = self._records.get(session_id)
        controller = record.controller if record is not None else None
        if controller:
            active_id = controller.snapshot.active_invocation_id
            if active_id is not None:
                controller.fail(active_id, f"ClipAI encountered an unexpected error. Incident: {incident_id}")
            if record is not None and record.presentation == "headless":
                self._end(session_id, "release")

    def _submit_invocation(
        self,
        workflow_id: str,
        invocation_id: str,
        work: Callable[[], Awaitable[None]],
    ) -> None:
        try:
            if self._user_control is not None:
                record = self._records.get(workflow_id)
                lease = self._user_control.begin(InterruptibleOperationRef(
                    invocation_id,
                    "workflow",
                    workflow_id=workflow_id,
                    surface_id=workflow_id if record is not None and record.presentation == "visible" else "",
                ))
                self._interruption_leases[invocation_id] = lease

            async def tracked_work() -> None:
                try:
                    await work()
                finally:
                    current = self._interruption_leases.pop(invocation_id, None)
                    if current is not None:
                        current.finish()

            self._provider_execution.start(
                invocation_id,
                tracked_work,
                lambda _result: None,
                lambda error: self._enqueue(WorkflowInvocationFailed(workflow_id, error)),
                lambda: None,
            )
        except BaseException as error:
            self._handle_unhandled(workflow_id, error)

    def _finish_headless(self, workflow_id: str) -> None:
        record = self._records.get(workflow_id)
        if record is not None and record.presentation == "headless":
            self._end(workflow_id, "release")

    def _project_snapshot(self, snapshot: SessionSnapshot, presentation: WorkflowPresentation) -> None:
        record = self._records.get(snapshot.session_id)
        if record is not None and record.controller.snapshot.revision < snapshot.revision:
            return
        if presentation == "visible":
            if record is not None and record.direct is not None:
                if snapshot.status in {SessionStatus.FAILED, SessionStatus.STOPPED, SessionStatus.AWAITING_INPUT_CHOICE}:
                    self._records[snapshot.session_id] = replace(record, direct=None)
                elif record.direct.target is not None:
                    return
            self._view.render(snapshot)
        elif snapshot.status == SessionStatus.FAILED:
            self._sequence_error(snapshot.error, "Check the active model and try again.")

    def _foreground_context(self):
        workflow_id = self._foreground_id
        if workflow_id is None:
            return None
        record = self._records.get(workflow_id)
        if record is None or record.presentation != "visible":
            self._foreground_id = None
            return None
        context = self._workflow_context_reader.workflow_context(workflow_id)
        return context if context is not None and context.workflow_id == workflow_id else None

    def _register(
        self,
        workflow_id: str,
        controller: WorkflowController,
        binding: ProviderExecutionBinding,
        presentation: WorkflowPresentation,
        *,
        personal_style: PersonalStyleProfile | None = None,
    ) -> _WorkflowRecord:
        if workflow_id in self._records:
            raise RuntimeError(f"workflow identity is already registered: {workflow_id}")
        if presentation == "visible" and self._visible_record() is not None:
            raise RuntimeError("only one visible Workflow may own the popup")
        record = _WorkflowRecord(controller, binding, presentation, personal_style)
        self._records[workflow_id] = record
        return record

    def _visible_record(self) -> tuple[str, _WorkflowRecord] | None:
        for workflow_id, record in self._records.items():
            if record.presentation == "visible":
                return workflow_id, record
        return None

    def _preview_direct(self, workflow_id: str, record: _WorkflowRecord, reason: str, *, trial_reason: str) -> None:
        if record.direct is None:
            return
        trial_trace(f"workflow_preview_{trial_reason}")
        self._records[workflow_id] = replace(record, direct=None)
        if record.controller.preview_instead_of_paste(record.direct.step_id, reason):
            self._request_attention(workflow_id, reason, duration_ms=6500)

    def _accept_direct_step(self, command: WorkflowStepAccepted) -> None:
        record = self._records.get(command.workflow_id)
        output = self._direct_output
        if record is None or record.direct is None or output is None:
            return
        intent = record.direct
        snapshot = record.controller.snapshot
        if (intent.operation_id or command.step_id != intent.step_id
                or snapshot.status != SessionStatus.COMPLETED or snapshot.result_completeness != "complete"
                or snapshot.displayed_step_index < 0 or not snapshot.steps):
            return
        step = snapshot.steps[snapshot.displayed_step_index]
        if step.step_id != command.step_id or not step.result_text.strip():
            return
        reason = intent.preview_reason(step, output.current_paste_target)
        if reason or intent.target is None or self._foreground_id != command.workflow_id:
            if intent.reason:
                trial_reason = "initial_admission"
            elif self._foreground_id != command.workflow_id:
                trial_reason = "superseded"
            elif intent.target is None or output.current_paste_target != replace(intent.target, direct_selection=None):
                trial_reason = "target_revalidation"
            elif step.input_source != "selection":
                trial_reason = "input_source"
            elif not step.provider_text_unchanged or step.output_profile != "plain_text":
                trial_reason = "result_format"
            elif intent.target.direct_selection and intent.target.direct_selection.text != step.input_text:
                trial_reason = "input_text_mismatch"
            else:
                trial_reason = "result_contract"
            self._preview_direct(command.workflow_id, record, reason or "原工作流程已切換，已改為預覽。", trial_reason=trial_reason)
            return
        trial_trace("route_dispatch_requested")
        operation_id = uuid.uuid4().hex
        self._records[command.workflow_id] = replace(record, direct=replace(intent, operation_id=operation_id))
        start = output.paste_english(command.workflow_id, step.step_id, operation_id, intent.replacement_text(step), intent.target)
        if start.failure is not None:
            self._preview_direct(command.workflow_id, record, f"{start.failure} 已改為預覽。", trial_reason="output_admission")

    def finish_direct_paste(self, command: PasteOperationCompleted) -> None:
        record = self._records.get(command.workflow_id)
        if (record is None or record.direct is None or not record.direct.operation_id
                or record.direct.operation_id != command.operation_id
                or command.origin != WorkflowOrigin(command.workflow_id, record.direct.step_id)):
            return
        outcome = command.outcome
        trial_trace(f"dispatch_complete_{outcome.state}_{outcome.cleanup}_{outcome.reason or 'none'}")
        if outcome.needs_review:
            self._preview_direct(command.workflow_id, record, outcome.message, trial_reason="dispatch_review")
            return
        if outcome.delivery == "dispatched_unconfirmed" or outcome.state == "cancelled":
            self._end(command.workflow_id, "release")
            if self._notifier is not None and outcome.state == "cancelled":
                self._notifier.notify("ClipAI", "已取消貼上。")
            return
        self._preview_direct(command.workflow_id, record, (outcome.message or "無法確認原欄位。") + " 已改為預覽。", trial_reason=f"dispatch_{outcome.reason or outcome.state}")

    def _record_accepted_step(self, command: WorkflowStepAccepted) -> None:
        if self._recent_actions is None:
            return
        record = self._records.get(command.workflow_id)
        if record is None:
            return
        steps = {step.step_id: step for step in record.controller.snapshot.steps}
        step = steps.get(command.step_id)
        if step is None:
            return
        root = step
        visited = {root.step_id}
        while root.parent_step_id is not None:
            parent = steps.get(root.parent_step_id)
            if parent is None or parent.step_id in visited:
                return
            root = parent
            visited.add(root.step_id)
        if not self._actions.contains(root.action_id):
            return
        refs = self._recent_actions.record(
            EntryActionRef(root.action_id, root.press_type)
        )
        if self._recent_action_sink is not None:
            self._recent_action_sink(refs)

    def _replace_unpinned_visible_workflow(self) -> bool:
        visible = self._visible_record()
        if visible is None:
            return True
        workflow_id, record = visible
        if record.controller.snapshot.pinned:
            return False
        self._end(workflow_id, "cancel")
        return True

    def _request_attention(
        self,
        workflow_id: str,
        message: str,
        *,
        duration_ms: int = 3000,
        warning: bool = True,
    ) -> None:
        attention_id = uuid.uuid4().hex
        self._pending_attention[workflow_id] = (attention_id, message)
        attention = WorkflowAttention(
            attention_id,
            workflow_id,
            message,
            duration_ms=duration_ms,
            warning=warning,
        )
        if self._attention_presenter is not None:
            self._attention_presenter.present_workflow_attention(attention)
        elif self._notifier is not None:
            self._notifier.notify("ClipAI", message)

    def _complete_attention(self, command: WorkflowAttentionCompleted) -> None:
        pending = self._pending_attention.get(command.workflow_id)
        if pending is None or pending[0] != command.attention_id:
            return
        self._pending_attention.pop(command.workflow_id, None)
        if not command.focus_acquired and self._notifier is not None:
            separator = "" if pending[1].endswith(("。", ".", "!", "？", "?")) else "。"
            self._notifier.notify(
                "ClipAI",
                f"{pending[1]}{separator}視窗未取得焦點，請先點選該視窗後再操作。",
            )

    def _end(
        self,
        workflow_id: str,
        disposition: Literal["cancel", "close", "release"],
        *,
        cancel_task: bool = True,
    ) -> None:
        record = self._records.pop(workflow_id, None)
        if record is None:
            return
        if self._foreground_id == workflow_id:
            self._foreground_id = None
        if record.direct and record.direct.operation_id and disposition != "release" and self._direct_output:
            self._direct_output.close_workflow(workflow_id)
        active_id = record.controller.snapshot.active_invocation_id
        capture_id = record.controller.snapshot.contextual_source_capture_id
        if disposition == "cancel":
            record.controller.cancel()
        elif disposition == "close":
            record.controller.close()
        if active_id is not None and cancel_task:
            self._provider_execution.cancel(active_id)
        if capture_id is not None and self._supervisor is not None:
            self._supervisor.cancel(f"context-source:{capture_id}")

    def _sequence_waiting(self) -> None:
        if self._operation_tracker is not None:
            self._operation_tracker.report_waiting()

    def _sequence_error(self, message: str, suggestion: str) -> None:
        if self._operation_tracker is not None:
            self._operation_tracker.report_error(message, suggestion)
        if self._notifier is not None:
            self._notifier.notify("ClipAI", " ".join(part for part in (message, suggestion) if part))
