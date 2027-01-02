from __future__ import annotations

import asyncio
from dataclasses import replace
import pytest

from ClipAI.app.runtime import AppRuntime
from ClipAI.app.runtime_outputs import ResultOutputRuntimeModule
from ClipAI.app.runtime_provider_configuration import ProviderConfigurationRuntimeModule
from ClipAI.app.runtime_action_feedback import ActionFeedbackRuntimeModule
from ClipAI.app.runtime_user_preferences import UserPreferencesRuntimeModule
from ClipAI.app.runtime_workflows import VoiceCaptureIntent, WorkflowRuntimeModule
from ClipAI.core.commands import ActivateWorkflow, ArchiveResult, CancelSession, CloseSession, CopyResult, ExportDiagnostics, ExternalForegroundChanged, FollowUp, InterruptionRequested, InterruptAll, InterruptCurrent, OpenContextualQuestion, OpenProviderSettings, PasteOperationCompleted, PasteResult, RefineVoiceDraftInPlace, RefreshProviderModels, RegenerateResult, ReloadConfiguration, ResetFirstUseHints, SelectActionLanguagePack, SelectProvider, SelectProviderModel, SetFirstUseHintsEnabled, SetSpeechSpeed, ShortcutPressInvoked, SpeakSelectionOrClipboard, StartAction, SubmitActionFeedback, SubmitContextualQuestion, TogglePin, ToggleSpeech, ValidateAndSaveProviderSettings, WorkflowAttentionCompleted
from ClipAI.core.errors import InputError, PersonalStyleUnavailableError
from ClipAI.core.models import ActiveWorkflowContext, ActionDefinition, ActionFeedbackContract, ActionInvocation, ControlSurfaceRef, EntryActionRef, EnvironmentSetting, FeedbackReason, GuidancePreferences, InlineOrigin, InputDocument, InputTarget, ModelSelectionState, OutputOperationIntent, PasteOutcome, PasteRequest, PasteTarget, PersonalStyleProfile, ProviderCapabilities, ProviderOption, ProviderSelectionState, ProviderSettingsInput, ProviderSettingsState, ReadinessIssue, ShortcutDefinition, ShortcutObservationSnapshot, ShortcutPressId, UserPreferences, WorkflowStep
from ClipAI.core.commands import CancelInlineDictation, ToggleInlineDictation, ConfirmInlineDictation, InlineDictationRefineSettled, VoiceFinalizeWatchdogExpired
from ClipAI.core.commands import SetAutomaticSpeechPaused, SpeakAcceptedResult
from ClipAI.services.speech_coordinator import SpeechJob as TextSpeechJob
from ClipAI.app.runtime import _VOICE_COMMANDS


def test_new_voice_commands_are_in_runtime_routing_whitelist() -> None:
    assert {ToggleInlineDictation, ConfirmInlineDictation, CancelInlineDictation, InlineDictationRefineSettled, VoiceFinalizeWatchdogExpired} <= set(_VOICE_COMMANDS)


def test_inline_physical_press_routes_preview_events_and_release_intent_separately():
    from types import SimpleNamespace
    from ClipAI.core.commands import ShortcutPressStarted, ShortcutPressThresholdReached, ShortcutPressEnded
    from ClipAI.services.shortcut_catalog import ShortcutCatalog
    runtime, *_ = make_runtime(include_inline=True)
    events, intents = [], []
    runtime._voice_input_module = SimpleNamespace(handle_inline_shortcut_event=events.append, handle=intents.append)
    started = ShortcutPressStarted(1, "inline")
    threshold = ShortcutPressThresholdReached(1, "inline")
    ended = ShortcutPressEnded(1, "inline", "released")
    for event in (started, threshold): runtime.enqueue(event)
    runtime.drain_commands()
    assert events == [started, threshold]
    assert intents == []
    runtime.enqueue(ShortcutPressInvoked(1, "inline", "long"))
    runtime.enqueue(ended)
    runtime.drain_commands()
    assert intents == [ToggleInlineDictation("long")]
    assert events == [started, threshold, ended]


def test_inline_view_cancel_routes_to_voice_module_with_its_interaction_id() -> None:
    class VoiceModule:
        def __init__(self) -> None:
            self.commands = []

        def handle(self, command) -> None:
            self.commands.append(command)

    runtime, _view, _supervisor, _outputs, _listener = make_runtime()
    voice = VoiceModule()
    runtime._voice_input_module = voice
    command = CancelInlineDictation("inline-old")

    runtime.enqueue(command)
    runtime.drain_commands()

    assert voice.commands == [command]


def test_inline_paste_uses_output_operation_without_creating_workflow() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    target = PasteTarget("hwnd:1", 1, "Editor", "private", 1)

    runtime._result_output_module.paste_inline("spoken words", target, "inline-1", "paste-1")
    assert view.snapshots == []
    assert view.output_results == []
    assert isinstance(runtime._result_output_module._paste_operations.active.origin, InlineOrigin)
    assert len(supervisor.work) == 1
    next(iter(supervisor.work.values()))()
    runtime.drain_commands()

    assert outputs.pasted == ["spoken words"]
    assert outputs.paste_targets == [target]
    assert view.output_results == []


def test_inline_paste_admission_exception_reports_terminal_acknowledgement() -> None:
    runtime, _view, _supervisor, _outputs, _listener = make_runtime()
    module = runtime._result_output_module
    completions = []
    module._inline_paste_completion_sink = completions.append

    def fail_admission(_request):
        raise RuntimeError("admission unavailable")

    module._paste_operations.admit = fail_admission
    module.paste_inline("spoken words", PasteTarget("hwnd:1", 1, "Editor", "private", 1), "inline-1", "paste-1")

    assert len(completions) == 1
    assert completions[0].origin == InlineOrigin("inline-1")
    assert completions[0].operation_id == "paste-1"
    assert completions[0].outcome.state == "failed"


def test_explicit_inline_discard_before_dispatch_does_not_copy_dictation_to_clipboard() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    target = PasteTarget("hwnd:1", 1, "Editor", "private", 1)
    original_clipboard = outputs.clipboard_bits
    runtime._result_output_module.paste_inline("spoken words", target, "inline-1", "paste-1")

    assert runtime._result_output_module.cancel_operation("paste-1") == ("paste-1",)
    runtime.drain_commands()

    assert outputs.pasted == []
    assert outputs.copied == []
    assert outputs.clipboard_bits == original_clipboard
    assert view.output_results == []


def test_explicit_inline_copy_uses_output_owner_and_does_not_project_workflow_result() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    runtime._result_output_module.copy_inline("complete original text", "inline-1", "copy-1")

    assert outputs.copied == []
    supervisor.work["copy-1"]()
    runtime.drain_commands()

    assert outputs.copied == ["complete original text"]
    assert view.output_results == []
from ClipAI.core.state import SessionSnapshot, SessionStatus
from ClipAI.core.voice import VoiceCaptureSurfaceContext, VoiceFollowUpTarget, VoiceOrigin
from ClipAI.services.action_catalog import ActionCatalog
from ClipAI.services.shortcut_catalog import ShortcutCatalog
from ClipAI.providers.fake import FakeProvider
from ClipAI.services.provider_binding import ProviderExecutionBinding, ProviderRuntimeSnapshot
from ClipAI.services.provider_configuration import ProviderConfigurationCoordinator
from ClipAI.services.user_preferences import UserPreferencesCoordinator
from ClipAI.services.paste_target import PasteTargetCoordinator
from ClipAI.services.recent_actions import RecentActionHistory
from ClipAI.support.diagnostics import IncidentReporter


class FakeView:
    def __init__(self) -> None:
        self.snapshots: list[SessionSnapshot] = []
        self.sink = None
        self.stopped = False
        self.context: ActiveWorkflowContext | None = None
        self.output_results = []
        self.provider_settings_states = []
        self.workflow_controller = lambda _workflow_id: None
        self.execute_action = None
        self.actions = None
        self.speech_coordinator = None
        self.paste_target_states = []
        self.attentions = []

    def set_command_sink(self, sink) -> None:
        self.sink = sink

    def render(self, snapshot: SessionSnapshot) -> None:
        self.snapshots.append(snapshot)

    def run(self, command_pump) -> None:
        command_pump()

    def stop(self) -> None:
        self.stopped = True

    def workflow_context(self, workflow_id: str) -> ActiveWorkflowContext | None:
        return self.context if self.context is not None and self.context.workflow_id == workflow_id else None

    def focused_result_context(self, workflow_id: str) -> ActiveWorkflowContext | None:
        return None

    def present_output_operation(self, result) -> None:
        self.output_results.append(result)

    def present_paste_target(self, target) -> None:
        self.paste_target_states.append(target)

    def present_workflow_attention(self, attention) -> None:
        self.attentions.append(attention)

    def show_provider_settings(self, state) -> None:
        self.provider_settings_states.append(state)

    def set_provider_settings(self, state) -> None:
        self.provider_settings_states.append(state)


class FakeSupervisor:
    def __init__(self, submit_error: BaseException | None = None) -> None:
        self.work: dict[str, object] = {}
        self.cancelled: list[str] = []
        self.closed = False
        self.error_handlers: dict[str, object] = {}
        self.cancellation_hooks: dict[str, object] = {}
        self.submit_error = submit_error

    def submit(self, session_id, work, on_unhandled_error, **kwargs):
        if self.submit_error is not None:
            raise self.submit_error
        self.work[session_id] = work
        self.error_handlers[session_id] = on_unhandled_error
        if kwargs.get("cancellation_hook") is not None:
            self.cancellation_hooks[session_id] = kwargs["cancellation_hook"]

    def cancel(self, session_id) -> None:
        self.cancelled.append(session_id)
        hook = self.cancellation_hooks.get(session_id)
        if hook is not None:
            hook()

    def cancel_many(self, session_ids, on_settled) -> None:
        for session_id in dict.fromkeys(session_ids):
            self.cancel(session_id)
        on_settled()

    def shutdown(self) -> None:
        self.closed = True


class FakeProviderExecution:
    def __init__(self, supervisor: FakeSupervisor) -> None:
        self.supervisor = supervisor
        self.closed = False

    def start(self, operation_id, work, on_result, on_error, on_cancelled) -> None:
        if self.supervisor.submit_error is not None:
            raise self.supervisor.submit_error

        def run() -> None:
            try:
                result = asyncio.run(work())
            except asyncio.CancelledError:
                on_cancelled()
            except BaseException as error:
                on_error(error)
            else:
                on_result(result)

        self.supervisor.work[operation_id] = run
        self.supervisor.error_handlers[operation_id] = on_error

    def cancel(self, operation_id) -> bool:
        self.supervisor.cancel(operation_id)
        return operation_id in self.supervisor.work

    def shutdown(self) -> None:
        self.closed = True


class FakeExecute:
    def __init__(self) -> None:
        self.invocations = []
        self.models = []
        self.bindings = []
        self.follow_ups = []
        self.actions = []
        self.refinements = []

    def execute(self, action, controller) -> None:
        pass

    def execute_follow_up(self, action, text, controller) -> None:
        pass

    async def execute_invocation(self, action, invocation, controller, *, binding) -> None:
        self.actions.append(action)
        self.invocations.append(invocation)
        self.models.append(binding.model)
        self.bindings.append(binding)

    async def execute_follow_up_invocation(self, *args, **kwargs) -> None:
        self.follow_ups.append((args, kwargs))

    async def execute_refine_voice_draft_invocation(self, *args, **kwargs) -> None:
        self.refinements.append((args, kwargs))


class ContextResolver:
    def begin_selection(self, target=None):
        return None

    def __init__(self) -> None:
        self.document = InputDocument("fixed selected source", "selection")

    def resolve_text(self, _cancellation=None, *, request=None):
        return self.document


class FakeOutputs:
    def __init__(self) -> None:
        self.copied: list[str] = []
        self.spoken: list[str] = []
        self.stops = 0
        self.can_speak = True
        self.can_archive = True
        self.pasted: list[str] = []
        self.archived: list[str] = []
        self.paste_targets: list[PasteTarget] = []
        self.clipboard_bits = b"\x00\xfforiginal\x00"
        self.copy_error: Exception | None = None

    def copy(self, text: str) -> None:
        if self.copy_error is not None:
            raise self.copy_error
        self.copied.append(text)
        self.clipboard_bits = text.encode("utf-8")

    def speak(self, text: str) -> None:
        self.spoken.append(text)

    def archive(self, text: str) -> None:
        self.archived.append(text)


class FakePasteOperations:
    def __init__(self, outputs: FakeOutputs, completion_sink) -> None:
        self.outputs = outputs
        self.completion_sink = completion_sink
        self.active: PasteRequest | None = None
        self.cancel_requested = False
        self.running = False

    def has_active(self) -> bool:
        return self.active is not None

    def admit(self, request: PasteRequest) -> bool:
        if self.active is not None:
            self.completion_sink(PasteOperationCompleted(
                request.operation_id,
                request.workflow_id,
                PasteOutcome("failed", "not_dispatched", "not_required", "Paste still in progress.", "another_paste_active"),
                request.origin,
            ))
            return False
        self.active = request
        self.cancel_requested = False
        self.running = False
        return True

    def execute(self, operation_id: str) -> None:
        request = self.active
        if request is None or request.operation_id != operation_id:
            return
        self.running = True
        if self.cancel_requested:
            outcome = PasteOutcome("cancelled", "not_dispatched", "not_required")
        else:
            self.outputs.pasted.append(request.text)
            self.outputs.paste_targets.append(request.target)
            outcome = PasteOutcome(
                "dispatched_unconfirmed",
                "dispatched_unconfirmed",
                "restored",
                "Paste command was sent; confirm the target before trying again.",
            )
        self._complete(request, outcome)

    def request_cancel(self, operation_id: str) -> bool:
        request = self.active
        if request is None or request.operation_id != operation_id:
            return False
        self.cancel_requested = True
        if not self.running:
            self._complete(request, PasteOutcome("cancelled", "not_dispatched", "not_required"))
        return True

    def request_cancel_for_workflow(self, workflow_id: str) -> str | None:
        request = self.active
        if request is None or request.workflow_id != workflow_id:
            return None
        self.request_cancel(request.operation_id)
        return request.operation_id

    def request_cancel_active(self) -> str | None:
        request = self.active
        if request is None:
            return None
        self.request_cancel(request.operation_id)
        return request.operation_id

    def fail_to_start(self, operation_id: str, error: BaseException) -> bool:
        request = self.active
        if request is None or request.operation_id != operation_id:
            return False
        self._complete(
            request,
            PasteOutcome("failed", "not_dispatched", "not_required", str(error)),
        )
        return True

    def mark_running(self, operation_id: str) -> None:
        assert self.active is not None and self.active.operation_id == operation_id
        self.running = True

    def finish_running_cancel(self) -> None:
        assert self.active is not None and self.cancel_requested
        self._complete(
            self.active,
            PasteOutcome("cancelled", "not_dispatched", "not_required"),
        )

    def _complete(self, request: PasteRequest, outcome: PasteOutcome) -> None:
        if self.active is not request:
            return
        self.completion_sink(PasteOperationCompleted(request.operation_id, request.workflow_id, outcome, request.origin))
        self.active = None
        self.running = False


class Listener:
    def __init__(self) -> None:
        self.stopped = False
        self.settled_entry_panel_holds = []

    def stop(self) -> None:
        self.stopped = True

    def observe(self):
        class Lease:
            snapshot = ShortcutObservationSnapshot()

            def close(self) -> None:
                pass

        return Lease()

    def settle_entry_panel_hold(self, hold_id) -> None:
        self.settled_entry_panel_holds.append(hold_id)


class Monitor:
    def __init__(self) -> None:
        self.started = False
        self.stopped = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True


class Tray:
    def __init__(self, on_exit) -> None:
        self.on_exit = on_exit
        self.started = False
        self.stopped = False
        self.model_selections = []
        self.provider_selections = []
        self.guidance_preferences = []
        self.speech_speeds = []

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def set_model_selection(self, selection) -> None:
        self.model_selections.append(selection)

    def set_provider_selection(self, selection) -> None:
        self.provider_selections.append(selection)

    def set_guidance_preferences(self, preferences) -> None:
        self.guidance_preferences.append(preferences)

    def set_speech_speed(self, state) -> None:
        self.speech_speeds.append(state)


class ModelPreferences:
    def __init__(self, error=None) -> None:
        self.saved = []
        self.error = error

    def save_settings(self, settings) -> None:
        if self.error:
            raise self.error
        self.saved.extend((setting.name, setting.value) for setting in settings)


class RuntimeProviderBackend:
    def __init__(self, snapshot, preferences=None, reload=None, validate=None, build=None, discover=None) -> None:
        self.snapshot = snapshot
        self.preferences = preferences or ModelPreferences()
        self.reload_callback = reload
        self.validate = validate
        self.build = build
        self.discover = discover

    def reload(self):
        return self.reload_callback() if self.reload_callback is not None else self.snapshot

    def persist_provider(self, provider):
        current = self.reload()
        self.preferences.save_settings((EnvironmentSetting("CLIPAI_PROVIDER", provider),))
        self.snapshot = ProviderRuntimeSnapshot(provider, current.bindings, current.options, current.connection_name, current.connection_base_url)
        return self.snapshot

    def persist_model(self, provider, model):
        current = self.reload()
        env_name = "CLIPAI_GATEWAY_MODEL" if provider == "gateway" else f"{provider.upper()}_MODEL"
        self.preferences.save_settings((EnvironmentSetting(env_name, model),))
        bindings = tuple(
            ProviderExecutionBinding(item.provider, item.provider_id, model, item.readiness_issues) if item.provider_id == provider else item
            for item in current.bindings
        )
        options = tuple(
            ProviderOption(item.provider_id, item.display_name, item.available_models, model, item.configured, item.custom_models, item.credential_hint, item.capabilities)
            if item.provider_id == provider else item
            for item in current.options
        )
        self.snapshot = ProviderRuntimeSnapshot(current.active_provider, bindings, options, current.connection_name, current.connection_base_url)
        return self.snapshot

    async def validate_save_and_build(self, settings):
        if self.validate is not None:
            self.validate(settings.provider, settings.api_key, settings.connection_base_url, settings.model)
        candidate = self.build(settings.provider, settings.model, settings.api_key, settings.connection_name, settings.connection_base_url) if self.build is not None else self.snapshot
        updates = [EnvironmentSetting("CLIPAI_PROVIDER", settings.provider)]
        if settings.provider == "gateway":
            updates.extend((EnvironmentSetting("CLIPAI_GATEWAY_NAME", settings.connection_name), EnvironmentSetting("CLIPAI_GATEWAY_BASE_URL", settings.connection_base_url)))
            if settings.api_key:
                updates.append(EnvironmentSetting("CLIPAI_GATEWAY_API_KEY", settings.api_key))
            updates.append(EnvironmentSetting("CLIPAI_GATEWAY_MODEL", settings.model))
        else:
            if settings.api_key:
                updates.append(EnvironmentSetting(f"{settings.provider.upper()}_API_KEY", settings.api_key))
            updates.append(EnvironmentSetting(f"{settings.provider.upper()}_MODEL", settings.model))
        self.preferences.save_settings(tuple(updates))
        self.snapshot = candidate
        return candidate

    async def discover_models(self, provider, connection):
        return self.discover(provider, connection) if self.discover is not None else ()


class Operation:
    def __init__(self, events: list[tuple[str, ...]], operation_id: str) -> None:
        self.events = events
        self.operation_id = operation_id

    def succeed(self) -> None:
        self.events.append(("success", self.operation_id))

    def fail(self) -> None:
        self.events.append(("error", self.operation_id))

    def cancel(self) -> None:
        self.events.append(("cancel", self.operation_id))


class OperationTracker:
    def set_ready(self, ready: bool) -> None:
        self.events.append(("ready", ready))

    def __init__(self) -> None:
        self.events: list[tuple[str, ...]] = []
        self.stopped = False

    def start(self, operation_id: str, kind: str):
        self.events.append(("start", operation_id, kind))
        return Operation(self.events, operation_id)

    def stop(self) -> None:
        self.stopped = True

    def report_error(self, message, suggestion="") -> None:
        self.events.append(("report_error", message, suggestion))

    def report_waiting(self) -> None:
        self.events.append(("waiting",))

    @property
    def last_error(self):
        return None


class Exporter:
    def __init__(self, destination="diagnostics.zip", error=None) -> None:
        self.destination = destination
        self.error = error

    def export(self):
        if self.error:
            raise self.error
        return self.destination


class Notifier:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def notify(self, title: str, message: str) -> None:
        self.messages.append((title, message))


class MissingPersonalStyles:
    def bind(self, action):
        if action.personal_style_mode is None:
            return action
        raise PersonalStyleUnavailableError("尚未選擇個人風格。")


class SwitchingPersonalStyles:
    def __init__(self) -> None:
        self.active = PersonalStyleProfile("first", "First", "first voice", "hash-first")

    def bind(self, action):
        return self.bind_to(action, self.active)

    @staticmethod
    def bind_to(action, profile):
        return replace(action, personal_style=profile, version_id=f"{action.version_id}:{profile.profile_id}")


class SpeechJob:
    operation_id = "tts:clipboard:unique"
    workflow_id = "global"

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def run(self) -> None:
        self.calls.append("run")


class GlobalSpeech:
    def __init__(self) -> None:
        self.clipboard_only: list[bool] = []
        self.calls: list[str] = []
        self.cancelled = 0
        self.current = None

    def create_job(self, *, clipboard_only: bool) -> SpeechJob:
        self.clipboard_only.append(clipboard_only)
        self.current = (SpeechJob.operation_id, SpeechJob.workflow_id)
        return SpeechJob(self.calls)

    def cancel_current(self) -> None:
        if self.current is not None:
            self.cancel_operation(self.current[0])

    def cancel_operation(self, operation_id: str) -> bool:
        if self.current is None or self.current[0] != operation_id:
            return False
        self.current = None
        self.cancelled += 1
        return True

    def operation_for(self, workflow_id: str):
        return self.current[0] if self.current is not None and self.current[1] == workflow_id else None

    def cancel_workflow(self, workflow_id: str) -> bool:
        operation_id = self.operation_for(workflow_id)
        return self.cancel_operation(operation_id) if operation_id is not None else False

    @property
    def current_identity(self):
        return self.current


class PopupSpeech:
    automatic_speech_generation = 0
    automatic_operation_id = None

    def __init__(self, outputs: FakeOutputs) -> None:
        self.outputs = outputs
        self.current = None

    @property
    def current_identity(self):
        return self.current

    def operation_for(self, workflow_id):
        return self.current[0] if self.current and self.current[1] == workflow_id else None

    def create_text_job(self, *, operation_id, workflow_id, text, output_profile=None, target="default", rate_override=None, step_id=None):
        self.current = (operation_id, workflow_id)

        def run():
            self.outputs.spoken.append(text)
            if self.current == (operation_id, workflow_id):
                self.current = None

        return TextSpeechJob(operation_id, workflow_id, text, run)

    def try_create_text_job(self, *, operation_id, workflow_id, automatic_speech_generation, text, output_profile=None, rate_override=None, step_id=None):
        if self.current is not None:
            return None
        return self.create_text_job(operation_id=operation_id, workflow_id=workflow_id, text=text)

    def create_job(self, *, clipboard_only):
        del clipboard_only
        return SpeechJob([])

    def cancel_operation(self, operation_id):
        if self.current is None or self.current[0] != operation_id:
            return False
        self.current = None
        self.outputs.stops += 1
        return True

    def cancel_workflow(self, workflow_id):
        operation_id = self.operation_for(workflow_id)
        return self.cancel_operation(operation_id) if operation_id else False

    def cancel_current(self):
        if self.current:
            self.cancel_operation(self.current[0])


def make_runtime(*, with_tray: bool = False, operation_tracker=None, diagnostics_exporter=None, notifier=None, speech_coordinator=None, model_preferences=None, reload_provider_settings=None, validate_provider_credential=None, build_provider_candidate=None, discover_provider_models=None, action_feedback=None, guidance_preferences=None, guidance_preferences_presenter=None, speech_speed_presenter=None, submit_error=None, include_voice_input: bool = False, include_inline: bool = False, personal_styles=None, entry_panel=None, recent_actions=None, recent_action_sink=None, action_language=None, config_bundle=None):
    action = ActionDefinition(
        "a",
        "Action",
        "system",
        "{input}",
        {},
        personal_style_mode="informal" if personal_styles is not None else None,
    )
    shorten = ActionDefinition(
        "shorten",
        "Shorten",
        "system",
        "{input}",
        {},
        feedback_contract=ActionFeedbackContract(
            "Shorten faithfully",
            "Do not change meaning",
            (FeedbackReason("meaning_lost", "Meaning lost"),),
        ),
    )
    refine = ActionDefinition(
        "intent_preserving_dictation_editor",
        "Refine dictation",
        "Preserve intent.",
        "{input}",
        {},
    )
    view = FakeView()
    supervisor = FakeSupervisor(submit_error)
    provider_execution = FakeProviderExecution(supervisor)
    outputs = FakeOutputs()
    speech_coordinator = speech_coordinator or PopupSpeech(outputs)
    listener = Listener()
    snapshot = ProviderRuntimeSnapshot(
        "openai",
        (
            ProviderExecutionBinding(FakeProvider(), "openai", "model"),
            ProviderExecutionBinding(FakeProvider(), "gemini", "gemini-model"),
        ),
        (
            ProviderOption("openai", "OpenAI", ("model", "new-model"), "model", True),
            ProviderOption("gemini", "Gemini", ("gemini-model",), "gemini-model", True),
        ),
    )
    backend = RuntimeProviderBackend(
        snapshot,
        model_preferences,
        reload_provider_settings,
        validate_provider_credential,
        build_provider_candidate,
        discover_provider_models,
    )
    shortcut_definitions = [
        ShortcutDefinition("contextual_question", "ctrl+alt+r", "open_contextual_question"),
        ShortcutDefinition("a", "ctrl+alt+8", "start_action", "a"),
        ShortcutDefinition("speech", "ctrl+alt+q", "speak_selection_or_clipboard"),
        ShortcutDefinition("describe", "ctrl+alt+z", "start_action", "describe"),
        ShortcutDefinition("shorten", "ctrl+alt+x", "start_action", "shorten"),
    ]
    if include_voice_input:
        shortcut_definitions.append(ShortcutDefinition("voice_input", "ctrl+alt+w", "push_to_talk"))
    if include_inline:
        shortcut_definitions.append(ShortcutDefinition("inline", "right_alt", "inline_dictation"))
    describe = replace(action, id="describe", output_mode="popup_and_speech", personal_style_mode=None)
    shortcuts = config_bundle.shortcuts if config_bundle is not None else ShortcutCatalog(shortcut_definitions)
    actions = config_bundle.actions if config_bundle is not None else ActionCatalog([action, shorten, refine, describe])
    execute_action = FakeExecute()
    provider_configuration = ProviderConfigurationCoordinator(snapshot, backend)
    incident_reporter = IncidentReporter()
    paste_targets = PasteTargetCoordinator(view)
    paste_targets.observe(PasteTarget("hwnd:10", 42, "Notepad", "Untitled", 1))
    runtime_holder = []
    enqueue = lambda command: runtime_holder[0].enqueue(command)
    workflow_module = WorkflowRuntimeModule(
        actions=actions,
        shortcuts=shortcuts,
        execute_action=execute_action,
        view=view,
        provider_execution=provider_execution,
        enqueue=enqueue,
        provider_configuration=provider_configuration,
        workflow_context_reader=view,
        incident_reporter=incident_reporter,
        operation_tracker=operation_tracker,
        notifier=notifier,
        speech_coordinator=speech_coordinator,
        attention_presenter=view,
        personal_styles=personal_styles,
        input_resolver=ContextResolver(),
        supervisor=supervisor,
        recent_actions=recent_actions,
        recent_action_sink=recent_action_sink,
    )
    output_module = ResultOutputRuntimeModule(
        output_actions=outputs,
        paste_operations=FakePasteOperations(outputs, enqueue),
        supervisor=supervisor,
        workflow_controller=workflow_module.controller_for,
        output_operation_presenter=view,
        incident_reporter=incident_reporter,
        operation_tracker=operation_tracker,
        diagnostics_exporter=diagnostics_exporter,
        notifier=notifier,
        speech_coordinator=speech_coordinator,
        paste_targets=paste_targets,
    )
    provider_module = ProviderConfigurationRuntimeModule(
        coordinator=provider_configuration,
        provider_execution=provider_execution,
        enqueue=enqueue,
        operation_tracker=operation_tracker,
        provider_settings_presenter=view,
    )
    action_feedback_module = ActionFeedbackRuntimeModule(
        supervisor=supervisor,
        workflow_controller=workflow_module.controller_for,
        enqueue=enqueue,
        action_feedback=action_feedback,
    )
    user_preferences_module = UserPreferencesRuntimeModule(
        supervisor=supervisor,
        enqueue=enqueue,
        user_preferences=guidance_preferences,
        guidance_preferences_presenter=guidance_preferences_presenter,
        speech_speed_presenter=speech_speed_presenter,
        operation_tracker=operation_tracker,
        notifier=notifier,
    )
    view.workflow_controller = workflow_module.controller_for
    view.execute_action = execute_action
    view.actions = actions
    view.speech_coordinator = speech_coordinator
    runtime = AppRuntime(
        shortcuts=shortcuts,
        view=view,
        supervisor=supervisor,
        provider_execution=provider_execution,
        workflows=workflow_module,
        result_output=output_module,
        provider_configuration=provider_module,
        action_feedback=action_feedback_module,
        user_preferences=user_preferences_module,
        hotkey_registrar=lambda _map, _callback: listener,
        tray_factory=Tray if with_tray else None,
        operation_tracker=operation_tracker,
        entry_panel=entry_panel,
        action_language=action_language,
    )
    runtime_holder.append(runtime)
    runtime._provider_backend = backend
    return runtime, view, supervisor, outputs, listener


def test_runtime_dispatches_action_language_commands_to_its_module() -> None:
    class ActionLanguageModule:
        def __init__(self) -> None:
            self.commands = []

        def handle(self, command) -> None:
            self.commands.append(command)

    module = ActionLanguageModule()
    runtime, _view, _supervisor, _outputs, _listener = make_runtime(
        action_language=module
    )
    command = SelectActionLanguagePack("ja-JP", "operation-1")

    runtime.enqueue(command)
    runtime.drain_commands()

    assert module.commands == [command]


def workflow(view: FakeView, workflow_id: str):
    controller = view.workflow_controller(workflow_id)
    assert controller is not None
    return controller


def test_contextual_question_captures_source_before_first_provider_request() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()

    runtime.enqueue(OpenContextualQuestion())
    runtime.drain_commands()
    controller = workflow(view, view.snapshots[-1].session_id)
    capture_id = controller.snapshot.contextual_source_capture_id

    assert capture_id is not None
    assert view.execute_action.follow_ups == []
    supervisor.work[f"context-source:{capture_id}"]()
    runtime.drain_commands()

    assert controller.snapshot.status is SessionStatus.CONTEXT_QUESTION
    assert controller.snapshot.contextual_source_text == "fixed selected source"
    assert controller.snapshot.source_preview == "Selection: fixed selected source"
    assert view.execute_action.follow_ups == []


def test_contextual_question_first_submit_uses_fixed_source_then_follow_up_history() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(OpenContextualQuestion())
    runtime.drain_commands()
    controller = workflow(view, view.snapshots[-1].session_id)
    capture_id = controller.snapshot.contextual_source_capture_id
    assert capture_id is not None
    supervisor.work[f"context-source:{capture_id}"]()
    runtime.drain_commands()
    workflow_id = controller.snapshot.session_id

    runtime.enqueue(SubmitContextualQuestion(workflow_id, "What does this mean?"))
    runtime.drain_commands()
    first_invocation_id = controller.snapshot.active_invocation_id
    assert first_invocation_id is not None
    assert len([key for key in supervisor.work if not key.startswith("context-source:")]) == 1
    supervisor.work[first_invocation_id]()
    first_continuation = view.execute_action.follow_ups[-1][0][0]
    assert first_continuation.question == "What does this mean?"

    first_invocation = view.execute_action.follow_ups[-1][0][1]
    controller.complete(
        first_invocation,
        first_continuation.action,
        first_continuation.input_document(workflow_id),
        "First answer",
        ("follow_up",),
    )
    assert controller.snapshot.source_preview == "Selection: fixed selected source"
    runtime.enqueue(FollowUp(workflow_id, "And why?"))
    runtime.drain_commands()
    second_invocation_id = controller.snapshot.active_invocation_id
    assert second_invocation_id is not None
    supervisor.work[second_invocation_id]()
    second_continuation = view.execute_action.follow_ups[-1][0][0]
    request = second_continuation.build_request(
        default_system_prompt="",
        action_system_prompt=lambda: "",
        model="model",
        default_temperature=0.2,
    )

    assert [message.content for message in request.messages[1:]] == [
        "<source_context>\nfixed selected source\n</source_context>",
        "What does this mean?",
        "First answer",
        "And why?",
    ]


def test_contextual_question_failure_closes_draft_and_reports_clear_error() -> None:
    notifier = Notifier()
    runtime, view, supervisor, _outputs, _listener = make_runtime(notifier=notifier)

    def missing(_cancellation=None, *, request=None):
        raise InputError("找不到文字。")

    runtime._workflow_module._input_resolver.resolve_text = missing
    runtime.enqueue(OpenContextualQuestion())
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    capture_id = controller.snapshot.contextual_source_capture_id
    assert capture_id is not None
    supervisor.work[f"context-source:{capture_id}"]()
    runtime.drain_commands()

    assert runtime._workflow_module.controller_for(workflow_id) is None
    assert notifier.messages[-1][0] == "ClipAI"
    assert "找不到文字" in notifier.messages[-1][1]


def test_contextual_shortcut_on_focused_result_opens_existing_composer_only() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    controller = workflow(view, view.snapshots[-1].session_id)
    invocation_id = controller.snapshot.active_invocation_id
    assert invocation_id is not None
    supervisor.work[invocation_id]()
    invocation = view.execute_action.invocations[-1]
    controller.complete(
        invocation,
        view.actions.resolve("a", "short"),
        InputDocument("source", "selection"),
        "answer",
        ("follow_up",),
    )
    workflow_id = controller.snapshot.session_id
    runtime.enqueue(ActivateWorkflow(workflow_id))
    runtime.drain_commands()
    before_revision = controller.snapshot.question_composer_revision
    before_capture_tasks = {key for key in supervisor.work if key.startswith("context-source:")}

    runtime.enqueue(OpenContextualQuestion())
    runtime.drain_commands()

    assert controller.snapshot.question_composer_revision == before_revision + 1
    assert {key for key in supervisor.work if key.startswith("context-source:")} == before_capture_tasks
    assert controller.snapshot.active_invocation_id is None


def test_regenerate_cancels_the_active_provider_invocation_and_starts_a_new_identity() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    original_id = controller.snapshot.active_invocation_id
    assert original_id is not None

    runtime.enqueue(RegenerateResult(workflow_id))
    runtime.drain_commands()

    regenerated_id = controller.snapshot.active_invocation_id
    assert regenerated_id is not None
    assert regenerated_id != original_id
    assert original_id in supervisor.cancelled
    assert regenerated_id in supervisor.work

    supervisor.work[regenerated_id]()
    assert view.execute_action.invocations[-1].invocation_id == regenerated_id


def test_missing_personal_style_stops_before_workflow_and_provider_execution() -> None:
    notifier = Notifier()
    runtime, view, supervisor, _outputs, _listener = make_runtime(
        notifier=notifier,
        personal_styles=MissingPersonalStyles(),
    )

    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()

    assert view.execute_action.invocations == []
    assert view.snapshots == []
    assert supervisor.work == {}
    assert notifier.messages == [
        ("ClipAI", "尚未選擇個人風格。 Open Personal Styles from the tray menu."),
    ]


def test_contextual_personal_style_actions_keep_the_workflow_profile_snapshot() -> None:
    styles = SwitchingPersonalStyles()
    runtime, view, supervisor, _outputs, _listener = make_runtime(personal_styles=styles)
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    first_invocation = controller.snapshot.active_invocation_id
    assert first_invocation is not None
    supervisor.work[first_invocation]()
    step = WorkflowStep("step-1", "a", "Action", "input", "result", "plain_text")
    controller._snapshot = controller.snapshot.evolve(
        status=SessionStatus.COMPLETED,
        content=step.result_text,
        steps=(step,),
        displayed_step_index=0,
        active_invocation_id=None,
    )
    view.context = ActiveWorkflowContext(workflow_id, step.step_id, step.result_text)
    styles.active = PersonalStyleProfile("second", "Second", "second voice", "hash-second")

    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    second_invocation = controller.snapshot.active_invocation_id
    assert second_invocation is not None
    supervisor.work[second_invocation]()

    assert [item.personal_style.profile_id for item in view.execute_action.actions] == ["first", "first"]


def test_output_submit_failure_settles_pending_and_releases_interruption_lease() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime(
        submit_error=RuntimeError("task supervisor is closed")
    )
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    controller._snapshot = controller.snapshot.evolve(content="copy me")

    runtime.enqueue(CopyResult(workflow_id, operation_id="copy-op-1"))
    runtime.drain_commands()

    assert [result.state for result in view.output_results[-2:]] == ["pending", "failed"]
    assert all(
        operation.operation_id != "copy-op-1"
        for operation in runtime._user_control.interrupt_current().operations
    )


def test_push_to_talk_invoked_event_never_reaches_the_action_shortcut_resolver() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime(include_voice_input=True)

    runtime.enqueue(ShortcutPressInvoked(ShortcutPressId(1), "voice_input", "long"))
    runtime.drain_commands()

    assert view.snapshots == []


def test_runtime_activity_counts_accepted_work_and_push_to_talk_presses():
    from ClipAI.core.commands import ShortcutPressEnded, ShortcutPressStarted

    runtime, *_ = make_runtime(include_voice_input=True)
    press = ShortcutPressId(1)
    runtime.enqueue(ShortcutPressStarted(press, "voice_input"))
    assert runtime.activity.current().queue_depth == 1
    runtime.drain_commands()
    active = runtime.activity.current()
    assert active.shortcut_press_active and active.queue_depth == 0
    assert runtime.activity.current() == active
    runtime.enqueue(ShortcutPressEnded(press, "voice_input", "released"))
    runtime.drain_commands()
    assert not runtime.activity.current().shortcut_press_active
    runtime.stop()
    stopped = runtime.activity.current()
    runtime.enqueue(ShortcutPressStarted(press, "voice_input"))
    assert runtime.activity.current() == stopped


class FakeActionFeedback:
    def __init__(self) -> None:
        self.calls = []

    def record(self, workflow_id, step, command) -> None:
        self.calls.append((workflow_id, step, command))


class GuidanceStore:
    def __init__(self, preferences=None, error=None) -> None:
        self.preferences = preferences or UserPreferences()
        self.error = error

    def load(self):
        return self.preferences

    def save(self, preferences) -> None:
        if self.error:
            raise self.error
        self.preferences = preferences


def test_guidance_setting_waits_for_persistence_before_changing_checked_state() -> None:
    coordinator = UserPreferencesCoordinator(GuidanceStore(UserPreferences(True)))
    presenter = Tray(lambda: None)
    runtime, _view, supervisor, _outputs, _listener = make_runtime(
        guidance_preferences=coordinator,
        guidance_preferences_presenter=presenter,
    )

    runtime.enqueue(SetFirstUseHintsEnabled(False, "guidance-1"))
    runtime.drain_commands()
    assert presenter.guidance_preferences[-1] == GuidancePreferences(True, update_pending=True)

    supervisor.work["guidance-preferences:guidance-1"]()
    runtime.drain_commands()
    assert presenter.guidance_preferences[-1] == GuidancePreferences(False)


def test_reset_guidance_keeps_global_switch_and_only_clears_seen_actions() -> None:
    coordinator = UserPreferencesCoordinator(GuidanceStore(UserPreferences(False, frozenset({"shorten"}))))
    presenter = Tray(lambda: None)
    runtime, _view, supervisor, _outputs, _listener = make_runtime(
        guidance_preferences=coordinator,
        guidance_preferences_presenter=presenter,
    )

    runtime.enqueue(ResetFirstUseHints("reset-1"))
    runtime.drain_commands()
    supervisor.work["guidance-preferences:reset-1"]()
    runtime.drain_commands()

    assert presenter.guidance_preferences[-1] == GuidancePreferences(False)


def test_speech_speed_waits_for_persistence_before_changing_checked_state() -> None:
    coordinator = UserPreferencesCoordinator(GuidanceStore(UserPreferences()), base_speech_rate="+0%")
    presenter = Tray(lambda: None)
    runtime, _view, supervisor, _outputs, _listener = make_runtime(
        guidance_preferences=coordinator,
        guidance_preferences_presenter=presenter,
        speech_speed_presenter=presenter,
    )

    runtime.enqueue(SetSpeechSpeed("super_fast", "speed-1"))
    runtime.drain_commands()
    assert presenter.speech_speeds[-1].selected_speed == "normal"
    assert presenter.speech_speeds[-1].pending_speed == "super_fast"

    supervisor.work["speech-speed-preferences:speed-1"]()
    runtime.drain_commands()
    assert presenter.speech_speeds[-1].selected_speed == "super_fast"
    assert presenter.speech_speeds[-1].pending_speed is None


def test_speech_speed_save_failure_restores_selection_and_marks_tray_error() -> None:
    coordinator = UserPreferencesCoordinator(
        GuidanceStore(UserPreferences(), error=OSError("read only")),
        base_speech_rate="+0%",
    )
    presenter = Tray(lambda: None)
    operations = OperationTracker()
    runtime, _view, supervisor, _outputs, _listener = make_runtime(
        operation_tracker=operations,
        guidance_preferences=coordinator,
        speech_speed_presenter=presenter,
    )

    runtime.enqueue(SetSpeechSpeed("fast", "speed-1"))
    runtime.drain_commands()
    supervisor.work["speech-speed-preferences:speed-1"]()
    runtime.drain_commands()

    assert presenter.speech_speeds[-1].selected_speed == "normal"
    assert presenter.speech_speeds[-1].update_pending is False
    assert operations.events[-1][0] == "report_error"


def test_feedback_is_typed_supervised_work_and_projects_real_completion() -> None:
    feedback = FakeActionFeedback()
    runtime, view, supervisor, _outputs, _listener = make_runtime(action_feedback=feedback)
    runtime.enqueue(StartAction("shorten", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    invocation_id = controller.snapshot.active_invocation_id
    assert invocation_id is not None
    supervisor.work[invocation_id]()
    invocation = view.execute_action.invocations[-1]
    action = view.actions.resolve("shorten", "short")
    controller.complete(
        invocation,
        action,
        InputDocument("private input", "selection"),
        "result",
        ("copy",),
    )

    runtime.enqueue(SubmitActionFeedback(
        workflow_id, invocation_id, "feedback-1", "needs_adjustment", "meaning_lost", "note", True
    ))
    runtime.drain_commands()

    assert controller.snapshot.feedback_state == "pending"
    supervisor.work["action-feedback:feedback-1"]()
    runtime.drain_commands()
    assert controller.snapshot.feedback_state == "succeeded"
    assert feedback.calls[0][1].input_text == "private input"


def test_model_selection_persists_before_switching_new_workflows() -> None:
    preferences = ModelPreferences()
    runtime, view, supervisor, _outputs, _listener = make_runtime(model_preferences=preferences)
    presenter = Tray(lambda: None)
    runtime._model_selection_presenter = presenter
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    first_id = view.snapshots[-1].session_id
    first_work = supervisor.work[workflow(view, first_id).snapshot.active_invocation_id]
    runtime.enqueue(SelectProviderModel("openai", "new-model"))
    runtime.drain_commands()
    first_work()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    second_id = view.snapshots[-1].session_id
    supervisor.work[workflow(view, second_id).snapshot.active_invocation_id]()
    assert preferences.saved == [("OPENAI_MODEL", "new-model")]
    assert view.execute_action.models == ["model", "new-model"]
    assert presenter.model_selections[-1] == ModelSelectionState("openai", ("model", "new-model"), "new-model")


def test_workflow_captures_provider_binding_before_runtime_switch() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    first_id = view.snapshots[-1].session_id
    first_work = supervisor.work[workflow(view, first_id).snapshot.active_invocation_id]

    replacement = ProviderExecutionBinding(FakeProvider("replacement"), "gemini", "gemini-model")
    runtime._provider_backend.snapshot = ProviderRuntimeSnapshot(
        "gemini",
        (runtime._provider_configuration.active_binding, replacement),
        (
            ProviderOption("openai", "OpenAI", ("model",), "model", True),
            ProviderOption("gemini", "Gemini", ("gemini-model",), "gemini-model", True),
        ),
    )
    runtime._provider_configuration.reload()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    second_id = view.snapshots[-1].session_id
    second_work = supervisor.work[workflow(view, second_id).snapshot.active_invocation_id]

    first_work()
    second_work()
    assert [(item.provider_id, item.model) for item in view.execute_action.bindings] == [
        ("openai", "model"),
        ("gemini", "gemini-model"),
    ]


def test_follow_up_keeps_workflow_provider_binding_after_runtime_switch() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    supervisor.work[controller.snapshot.active_invocation_id]()
    invocation = view.execute_action.invocations[-1]
    action = view.actions.resolve("a", "short")
    controller.complete(
        invocation,
        action,
        InputDocument("input", "selection"),
        "first result",
        ("follow_up",),
    )

    replacement = ProviderExecutionBinding(FakeProvider("replacement"), "gemini", "gemini-model")
    runtime._provider_backend.snapshot = ProviderRuntimeSnapshot(
        "gemini",
        (runtime._provider_configuration.active_binding, replacement),
        (
            ProviderOption("openai", "OpenAI", ("model",), "model", True),
            ProviderOption("gemini", "Gemini", ("gemini-model",), "gemini-model", True),
        ),
    )
    runtime._provider_configuration.reload()

    runtime.enqueue(FollowUp(workflow_id, "What changed?"))
    runtime.drain_commands()
    supervisor.work[controller.snapshot.active_invocation_id]()

    binding = view.execute_action.follow_ups[-1][1]["binding"]
    assert (binding.provider_id, binding.model) == ("openai", "model")


def test_model_selection_write_failure_keeps_previous_model() -> None:
    operations = OperationTracker()
    runtime, _view, _supervisor, _outputs, _listener = make_runtime(
        operation_tracker=operations,
        model_preferences=ModelPreferences(OSError("denied")),
    )
    presenter = Tray(lambda: None)
    runtime._model_selection_presenter = presenter
    runtime.enqueue(SelectProviderModel("openai", "new-model"))
    runtime.drain_commands()
    assert runtime._provider_configuration.active_binding.model == "model"
    assert presenter.model_selections[-1].selected_model == "model"
    assert operations.events[-1][0] == "report_error"


def test_provider_selection_persists_before_switching_new_workflows() -> None:
    preferences = ModelPreferences()
    runtime, _view, _supervisor, _outputs, _listener = make_runtime(model_preferences=preferences)
    presenter = Tray(lambda: None)
    runtime._provider_selection_presenter = presenter
    runtime._model_selection_presenter = presenter
    runtime.enqueue(SelectProvider("gemini"))
    runtime.drain_commands()
    assert preferences.saved == [("CLIPAI_PROVIDER", "gemini")]
    assert runtime._provider_configuration.active_binding.provider_id == "gemini"
    assert presenter.provider_selections[-1].selected_provider == "gemini"
    assert presenter.model_selections[-1] == ModelSelectionState("gemini", ("gemini-model",), "gemini-model")


def test_reload_failure_keeps_previous_provider() -> None:
    operations = OperationTracker()
    runtime, _view, _supervisor, _outputs, _listener = make_runtime(
        operation_tracker=operations,
        reload_provider_settings=lambda: (_ for _ in ()).throw(ValueError("bad env")),
    )
    presenter = Tray(lambda: None)
    runtime._provider_selection_presenter = presenter
    runtime.enqueue(ReloadConfiguration())
    runtime.drain_commands()
    assert runtime._provider_configuration.active_binding.provider_id == "openai"
    assert operations.events[-1][0] == "report_error"


def test_reload_success_replaces_catalog_and_active_binding() -> None:
    option = ProviderOption("gemini", "Gemini", ("fresh",), "fresh", True)
    binding = ProviderExecutionBinding(FakeProvider(), "gemini", "fresh")
    runtime, _view, _supervisor, _outputs, _listener = make_runtime(
        reload_provider_settings=lambda: ProviderRuntimeSnapshot("gemini", (binding,), (option,)),
    )
    presenter = Tray(lambda: None)
    runtime._provider_selection_presenter = presenter
    runtime._model_selection_presenter = presenter
    runtime.enqueue(ReloadConfiguration())
    runtime.drain_commands()
    assert runtime._provider_configuration.active_binding.provider_id == "gemini"
    assert runtime._provider_configuration.active_binding.model == "fresh"
    assert presenter.provider_selections[-1].selected_provider == "gemini"
    assert presenter.provider_selections[-1].providers[0].available_models == ("fresh", "gemini-model")


def test_provider_without_key_is_rejected_without_persistence() -> None:
    preferences = ModelPreferences()
    operations = OperationTracker()
    runtime, _view, _supervisor, _outputs, _listener = make_runtime(
        model_preferences=preferences,
        operation_tracker=operations,
    )
    old = runtime._provider_backend.snapshot
    runtime._provider_backend.snapshot = ProviderRuntimeSnapshot(
        old.active_provider,
        (old.bindings[0], ProviderExecutionBinding(FakeProvider(), "gemini", "gemini-model", (ReadinessIssue("missing", "missing", "llm"),))),
        old.options,
    )
    presenter = Tray(lambda: None)
    runtime._provider_selection_presenter = presenter
    runtime.enqueue(SelectProvider("gemini"))
    runtime.drain_commands()
    assert preferences.saved == []
    assert runtime._provider_configuration.active_binding.provider_id == "openai"
    assert operations.events[-1][0] == "report_error"
    assert runtime._view.provider_settings_states[-1].selected_provider == "gemini"


def test_provider_settings_validate_then_save_and_activate() -> None:
    preferences = ModelPreferences()
    validated: list[tuple[str, str]] = []
    option = ProviderOption("gemini", "Gemini", ("gemini-model",), "gemini-model", True)
    binding = ProviderExecutionBinding(FakeProvider(), "gemini", "gemini-model")
    candidate = ProviderRuntimeSnapshot("gemini", (binding,), (option,))
    runtime, view, supervisor, _outputs, _listener = make_runtime(
        model_preferences=preferences,
        validate_provider_credential=lambda provider, key, _base_url, _model: validated.append((provider, key)),
        build_provider_candidate=lambda _provider, _model, _key, _name, _base_url: candidate,
    )
    command = ValidateAndSaveProviderSettings(ProviderSettingsInput("gemini", "gemini-model", "top-secret"), "save-1")
    assert "top-secret" not in repr(command)
    runtime.enqueue(command)
    runtime.drain_commands()
    assert view.provider_settings_states[-1].operation_state == "pending"
    supervisor.work["provider-settings:save-1"]()
    runtime.drain_commands()
    assert validated == [("gemini", "top-secret")]
    assert preferences.saved == [
        ("CLIPAI_PROVIDER", "gemini"),
        ("GEMINI_API_KEY", "top-secret"),
        ("GEMINI_MODEL", "gemini-model"),
    ]
    assert runtime._provider_configuration.active_binding.provider_id == "gemini"
    assert view.provider_settings_states[-1].operation_state == "succeeded"


def test_provider_settings_operation_gate_rejects_overlapping_save() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime(
        model_preferences=ModelPreferences(),
        validate_provider_credential=lambda _provider, _key, _base_url, _model: (_ for _ in ()).throw(RuntimeError("failed")),
        build_provider_candidate=lambda _provider, _model, _key, _name, _base_url: (_ for _ in ()).throw(AssertionError()),
    )
    runtime.enqueue(ValidateAndSaveProviderSettings(ProviderSettingsInput("gemini", "gemini-model", "first"), "old"))
    runtime.drain_commands()
    runtime.enqueue(ValidateAndSaveProviderSettings(ProviderSettingsInput("gemini", "gemini-model", "second"), "new"))
    runtime.drain_commands()
    assert "provider-settings:new" not in supervisor.work
    assert view.provider_settings_states[-1].operation_id == "old"
    supervisor.work["provider-settings:old"]()
    runtime.drain_commands()
    assert view.provider_settings_states[-1].operation_state == "failed"


def test_gateway_settings_allow_empty_key_and_save_single_profile() -> None:
    preferences = ModelPreferences()
    validated = []
    capabilities = ProviderCapabilities(True, True, True, True)
    option = ProviderOption("gateway", "Local AI", ("local-model",), "local-model", True, capabilities=capabilities)
    binding = ProviderExecutionBinding(FakeProvider(), "gateway", "local-model")
    candidate = ProviderRuntimeSnapshot("gateway", (binding,), (option,), "Local AI", "http://localhost:8000/v1")
    runtime, view, supervisor, _outputs, _listener = make_runtime(
        model_preferences=preferences,
        validate_provider_credential=lambda provider, key, base_url, model: validated.append((provider, key, base_url, model)),
        build_provider_candidate=lambda _provider, _model, _key, _name, _base_url: candidate,
    )
    old = runtime._provider_backend.snapshot
    runtime._provider_backend.snapshot = ProviderRuntimeSnapshot(
        old.active_provider,
        (*old.bindings, ProviderExecutionBinding(FakeProvider(), "gateway", "")),
        (*old.options, ProviderOption("gateway", "Custom Gateway", (), "", False, capabilities=capabilities)),
    )
    runtime._provider_configuration.reload()
    command = ValidateAndSaveProviderSettings(
        ProviderSettingsInput("gateway", "local-model", "", "Local AI", "http://localhost:8000"),
        "gateway-save",
    )
    secret_url_command = ValidateAndSaveProviderSettings(ProviderSettingsInput("gateway", "model", connection_base_url="https://gateway.test?token=hidden"))
    assert "token=hidden" not in repr(secret_url_command)
    runtime.enqueue(command)
    runtime.drain_commands()
    supervisor.work["provider-settings:gateway-save"]()
    runtime.drain_commands()
    assert validated == [("gateway", "", "http://localhost:8000", "local-model")]
    assert preferences.saved == [
        ("CLIPAI_PROVIDER", "gateway"),
        ("CLIPAI_GATEWAY_NAME", "Local AI"),
        ("CLIPAI_GATEWAY_BASE_URL", "http://localhost:8000"),
        ("CLIPAI_GATEWAY_MODEL", "local-model"),
    ]
    assert runtime._provider_configuration.active_binding.provider_id == "gateway"
    assert view.provider_settings_states[-1].operation_state == "succeeded"


def test_refresh_models_replaces_catalog_but_keeps_current_model() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime(
        discover_provider_models=lambda provider, _connection: ("remote-a", "remote-a", "remote-b") if provider == "openai" else (),
    )
    presenter = Tray(lambda: None)
    runtime._model_selection_presenter = presenter
    runtime.enqueue(RefreshProviderModels("openai", "refresh-1"))
    runtime.drain_commands()
    assert presenter.model_selections[-1].refreshing is True
    supervisor.work["provider-models:refresh-1"]()
    runtime.drain_commands()
    assert runtime._provider_configuration.model_selection().available_models == ("model", "remote-a", "remote-b")
    assert presenter.model_selections[-1].refreshing is False
    assert view.provider_settings_states[-1].operation_state == "succeeded"


def test_provider_settings_model_change_keeps_existing_api_key() -> None:
    preferences = ModelPreferences()
    validated = []
    binding = ProviderExecutionBinding(FakeProvider(), "gemini", "gemini-model")
    candidate = ProviderRuntimeSnapshot("gemini", (binding,), (ProviderOption("gemini", "Gemini", ("gemini-model",), "gemini-model", True),))
    runtime, _view, supervisor, _outputs, _listener = make_runtime(
        model_preferences=preferences,
        validate_provider_credential=lambda provider, key, _base_url, _model: validated.append((provider, key)),
        build_provider_candidate=lambda _provider, _model, _key, _name, _base_url: candidate,
    )

    runtime.enqueue(ValidateAndSaveProviderSettings(ProviderSettingsInput("gemini", "gemini-model", ""), "keep-key"))
    runtime.drain_commands()
    supervisor.work["provider-settings:keep-key"]()
    runtime.drain_commands()

    assert validated == [("gemini", "")]
    assert preferences.saved == [("CLIPAI_PROVIDER", "gemini"), ("GEMINI_MODEL", "gemini-model")]


def test_opening_selected_provider_reloads_credential_hint_without_activating_it() -> None:
    openai_option = ProviderOption("openai", "OpenAI", ("model",), "model", True, credential_hint="••••old1")
    gemini_option = ProviderOption("gemini", "Gemini", ("gemini-model",), "gemini-model", True, credential_hint="••••new2")
    snapshot = ProviderRuntimeSnapshot(
        "openai",
        (
            ProviderExecutionBinding(FakeProvider(), "openai", "model"),
            ProviderExecutionBinding(FakeProvider(), "gemini", "gemini-model"),
        ),
        (openai_option, gemini_option),
    )
    runtime, view, _supervisor, _outputs, _listener = make_runtime(reload_provider_settings=lambda: snapshot)

    runtime.enqueue(OpenProviderSettings("gemini"))
    runtime.drain_commands()

    state = view.provider_settings_states[-1]
    selected = next(item for item in state.providers if item.provider_id == "gemini")
    assert state.selected_provider == "gemini"
    assert selected.credential_hint == "••••new2"
    assert runtime._provider_configuration.active_binding.provider_id == "openai"


def test_provider_switch_reloads_binding_before_activation() -> None:
    preferences = ModelPreferences()
    refreshed = ProviderExecutionBinding(FakeProvider(), "gemini", "fresh-model")
    snapshot = ProviderRuntimeSnapshot(
        "openai",
        (
            ProviderExecutionBinding(FakeProvider(), "openai", "model"),
            refreshed,
        ),
        (
            ProviderOption("openai", "OpenAI", ("model",), "model", True),
            ProviderOption("gemini", "Gemini", ("fresh-model",), "fresh-model", True, credential_hint="••••new2"),
        ),
    )
    runtime, _view, _supervisor, _outputs, _listener = make_runtime(
        model_preferences=preferences,
        reload_provider_settings=lambda: snapshot,
    )
    presenter = Tray(lambda: None)
    runtime._provider_selection_presenter = presenter
    runtime._model_selection_presenter = presenter

    runtime.enqueue(SelectProvider("gemini"))
    runtime.drain_commands()

    assert runtime._provider_configuration.active_binding is refreshed
    assert runtime._provider_configuration.active_binding.model == "fresh-model"


def test_gateway_refresh_uses_unsaved_connection_without_writing_settings() -> None:
    preferences = ModelPreferences()
    received = []
    runtime, _view, supervisor, _outputs, _listener = make_runtime(
        model_preferences=preferences,
        discover_provider_models=lambda provider, connection: received.append((provider, connection)) or ("gateway-a", "gateway-b"),
    )
    old = runtime._provider_backend.snapshot
    runtime._provider_backend.snapshot = ProviderRuntimeSnapshot(
        old.active_provider,
        (*old.bindings, ProviderExecutionBinding(FakeProvider(), "gateway", "")),
        (*old.options, ProviderOption("gateway", "Gateway", (), "", False)),
    )
    runtime._provider_configuration.reload()
    from ClipAI.core.models import ModelCatalogConnection

    runtime.enqueue(RefreshProviderModels("gateway", "gateway-refresh", ModelCatalogConnection("http://localhost:8000", "secret", "fallback")))
    runtime.drain_commands()
    supervisor.work["provider-models:gateway-refresh"]()
    runtime.drain_commands()

    assert received == [("gateway", ModelCatalogConnection("http://localhost:8000", "secret", "fallback"))]
    assert preferences.saved == []
    option = next(item for item in runtime._provider_configuration.provider_selection().providers if item.provider_id == "gateway")
    assert option.available_models == ("gateway-a", "gateway-b")


def test_refresh_failure_keeps_previous_catalog() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime(discover_provider_models=lambda _provider, _connection: ())
    presenter = Tray(lambda: None)
    runtime._model_selection_presenter = presenter
    runtime.enqueue(RefreshProviderModels("openai", "refresh-empty"))
    runtime.drain_commands()
    supervisor.work["provider-models:refresh-empty"]()
    runtime.drain_commands()
    assert runtime._provider_configuration.model_selection().available_models == ("model", "new-model")
    assert view.provider_settings_states[-1].operation_state == "failed"


def test_model_refresh_operation_gate_rejects_overlapping_refresh() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime(discover_provider_models=lambda _provider, _connection: ("old-model",))
    runtime.enqueue(RefreshProviderModels("openai", "old-refresh"))
    runtime.drain_commands()
    runtime.enqueue(RefreshProviderModels("openai", "new-refresh"))
    runtime.drain_commands()
    assert "provider-models:new-refresh" not in supervisor.work
    assert view.provider_settings_states[-1].operation_id == "old-refresh"
    supervisor.work["provider-models:old-refresh"]()
    runtime.drain_commands()
    assert runtime._provider_configuration.model_selection().available_models == ("model", "old-model")


def test_gateway_model_selection_uses_clipai_env_name() -> None:
    preferences = ModelPreferences()
    runtime, _view, _supervisor, _outputs, _listener = make_runtime(model_preferences=preferences)
    binding = ProviderExecutionBinding(FakeProvider(), "gateway", "old")
    runtime._provider_backend.snapshot = ProviderRuntimeSnapshot(
        "gateway",
        (binding,),
        (ProviderOption("gateway", "Gateway", ("old", "new"), "old", True),),
    )
    runtime._provider_configuration.reload()
    presenter = Tray(lambda: None)
    runtime._model_selection_presenter = presenter
    runtime.enqueue(SelectProviderModel("gateway", "new"))
    runtime.drain_commands()
    assert preferences.saved == [("CLIPAI_GATEWAY_MODEL", "new")]


def test_global_speech_command_is_supervised_without_creating_session() -> None:
    speech = GlobalSpeech()
    runtime, view, supervisor, _outputs, _listener = make_runtime(speech_coordinator=speech)
    runtime.enqueue(SpeakSelectionOrClipboard())
    runtime.drain_commands()
    assert speech.clipboard_only == [False]
    assert view.snapshots == []
    work = supervisor.work["speech:tts:clipboard:unique"]
    work()
    assert speech.calls == ["run"]


@pytest.mark.parametrize('reason,advice', [
    ('uia_unsupported', '請先反白一段文字，或改用剪貼簿。'),
    ('uia_timeout', '建議重新開啟 ClipAI。'),
    ('uia_text_failed', '建議重新開啟 ClipAI。'),
    ('uia_provider_failed', '建議重新開啟 ClipAI。'),
    ('uia_focus_restore_failed', '建議重新開啟 ClipAI。'),
    ('source_changed', '請點回原本的視窗後再試一次。'),
    ('modifier_timeout', '請先放開 Ctrl／Alt 等按鍵，再試一次。'),
    ('cancelled', ''),
])
def test_global_speech_unknown_selection_reports_failure_without_breaking_pump(reason, advice) -> None:
    from ClipAI.core.models import SelectionCaptureOutcome, SelectionCaptureRequest
    from ClipAI.services.speech_coordinator import SpeechCoordinator, SpeechVoiceSelector

    class Selection:
        def begin_capture(self, target=None):
            return SelectionCaptureRequest("capture-1", None)

        def capture(self, cancellation=None, *, target=None, request=None):
            assert target is None
            assert request.operation_id == "capture-1"
            assert cancellation is not None
            return SelectionCaptureOutcome(
                status="cancelled" if reason == "cancelled" else "unknown", reason=reason
            )

    class Clipboard:
        def read_text(self):
            return "frozen clipboard must not be used"

    class Speech:
        def speak(self, request):
            pytest.fail("unknown selection must not start TTS")

        def stop(self):
            pass

    speech = SpeechCoordinator(clipboard=Clipboard(), selection_reader=Selection(),
                               speech=Speech(), voice_selector=SpeechVoiceSelector("en-test"))
    notifier = Notifier()
    runtime, view, supervisor, _, _ = make_runtime(speech_coordinator=speech, notifier=notifier)
    runtime.enqueue(ShortcutPressInvoked(ShortcutPressId(1), "speech", "short"))
    runtime.drain_commands()
    assert [result.state for result in view.output_results] == ["pending"]
    for work in tuple(supervisor.work.values()):
        work()
    terminal = "cancelled" if reason == "cancelled" else "failed"
    assert [result.state for result in view.output_results] == ["pending", terminal]
    if reason == "cancelled":
        assert notifier.messages == []
    else:
        assert "無法確認反白內容" in view.output_results[-1].error.message
        assert notifier.messages[-1][1].startswith('讀不到反白的文字：')
        assert advice in notifier.messages[-1][1]
    assert speech.current_identity is None
    assert view.snapshots == []


def test_global_speech_submit_failure_releases_current_job() -> None:
    speech = GlobalSpeech()
    runtime, view, _, _, _ = make_runtime(
        speech_coordinator=speech, submit_error=RuntimeError("worker unavailable")
    )
    runtime.enqueue(SpeakSelectionOrClipboard())
    runtime.drain_commands()
    assert [result.state for result in view.output_results] == ["pending", "failed"]
    assert speech.current_identity is None


def test_global_speech_shortcut_replaces_active_speech_with_latest_request() -> None:
    speech = GlobalSpeech()
    runtime, view, supervisor, _outputs, _listener = make_runtime(speech_coordinator=speech)
    runtime.enqueue(ShortcutPressInvoked(ShortcutPressId(1), "speech", "short"))
    runtime.drain_commands()

    runtime.enqueue(ShortcutPressInvoked(ShortcutPressId(2), "speech", "short"))
    runtime.drain_commands()

    assert speech.clipboard_only == [False, False]
    assert speech.cancelled == 1
    assert speech.current_identity == (SpeechJob.operation_id, SpeechJob.workflow_id)
    assert supervisor.cancelled == [SpeechJob.operation_id]
    assert [(result.operation_id, result.state) for result in view.output_results] == [
        (SpeechJob.operation_id, "pending"),
        (SpeechJob.operation_id, "cancelled"),
        (SpeechJob.operation_id, "pending"),
    ]


def test_long_speech_shortcut_keeps_active_speech_and_arms_sequence() -> None:
    speech = GlobalSpeech()
    runtime, _view, _supervisor, _outputs, _listener = make_runtime(speech_coordinator=speech)
    runtime.enqueue(ShortcutPressInvoked(ShortcutPressId(1), "speech", "short"))
    runtime.drain_commands()

    runtime.enqueue(ShortcutPressInvoked(ShortcutPressId(2), "speech", "long"))
    runtime.drain_commands()

    assert speech.current_identity == (SpeechJob.operation_id, SpeechJob.workflow_id)
    assert speech.cancelled == 0
    assert speech.clipboard_only == [False]


def test_global_speech_still_prefers_current_selection_when_session_exists() -> None:
    speech = GlobalSpeech()
    runtime, _view, _supervisor, _outputs, _listener = make_runtime(speech_coordinator=speech)
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    runtime.enqueue(SpeakSelectionOrClipboard())
    runtime.drain_commands()
    assert speech.clipboard_only == [False]


def test_short_escape_stops_current_speech_without_windows_notifications() -> None:
    notifier = Notifier()
    tracker = OperationTracker()
    speech = GlobalSpeech()
    runtime, _view, supervisor, _outputs, _listener = make_runtime(
        notifier=notifier,
        operation_tracker=tracker,
        speech_coordinator=speech,
    )
    runtime.enqueue(SpeakSelectionOrClipboard())
    runtime.drain_commands()

    runtime.enqueue(InterruptionRequested("current"))
    runtime.drain_commands()

    assert speech.current_identity is None
    assert f"speech:{SpeechJob.operation_id}" in supervisor.cancelled
    assert notifier.messages == []
    assert ("cancel", f"tts:{SpeechJob.operation_id}") in tracker.events


def test_short_escape_uses_latest_operation_without_stopping_older_workflow() -> None:
    speech = GlobalSpeech()
    runtime, view, _supervisor, _outputs, _listener = make_runtime(speech_coordinator=speech)
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    invocation_id = workflow(view, workflow_id).snapshot.active_invocation_id
    runtime.enqueue(SpeakSelectionOrClipboard())
    runtime.drain_commands()

    runtime.enqueue(InterruptCurrent())
    runtime.drain_commands()

    assert speech.current_identity is None
    assert workflow(view, workflow_id).snapshot.active_invocation_id == invocation_id


def test_unfocused_unpinned_popup_escape_cancels_then_closes() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    assert runtime._workflow_module.unpinned_foreground_popup_id() == workflow_id

    runtime.enqueue(InterruptCurrent())
    runtime.drain_commands()
    assert runtime._workflow_module.controller_for(workflow_id) is not None

    runtime.enqueue(InterruptCurrent())
    runtime.drain_commands()
    assert runtime._workflow_module.controller_for(workflow_id) is None


def test_unfocused_pinned_popup_escape_never_closes() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    runtime.enqueue(TogglePin(workflow_id))
    runtime.drain_commands()
    assert runtime._workflow_module.unpinned_foreground_popup_id() is None

    runtime.enqueue(InterruptCurrent())
    runtime.enqueue(InterruptCurrent())
    runtime.drain_commands()
    assert runtime._workflow_module.controller_for(workflow_id) is not None


def test_short_escape_closes_focused_popup_without_stopping_unowned_speech() -> None:
    speech = GlobalSpeech()
    runtime, view, _supervisor, _outputs, _listener = make_runtime(speech_coordinator=speech)
    runtime.enqueue(SpeakSelectionOrClipboard())
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    runtime.enqueue(ActivateWorkflow(workflow_id))
    runtime.enqueue(InterruptCurrent())
    runtime.drain_commands()

    assert runtime._workflow_module.controller_for(workflow_id) is None
    assert speech.current_identity == (SpeechJob.operation_id, SpeechJob.workflow_id)


def test_pinned_workflow_reuses_the_same_popup_for_a_new_visible_action() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    pinned_id = view.snapshots[-1].session_id
    pinned = workflow(view, pinned_id)
    pinned._snapshot = pinned.snapshot.evolve(
        status=SessionStatus.COMPLETED,
        content="keep me",
        pinned=True,
        active_invocation_id=None,
    )
    prior_task_ids = set(supervisor.work)

    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()

    assert view.workflow_controller(pinned_id) is pinned
    assert pinned.snapshot.content == "keep me"
    assert pinned.snapshot.pinned is True
    assert pinned.snapshot.active_invocation_id is not None
    assert pinned.snapshot.active_invocation_id not in prior_task_ids
    assert pinned.snapshot.active_invocation_id in supervisor.work
    assert len({snapshot.session_id for snapshot in view.snapshots}) == 1
    assert view.attentions == []


def test_unfocused_pinned_workflow_requires_explicit_focus_for_voice_input() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    runtime.enqueue(TogglePin(workflow_id))
    runtime.drain_commands()
    pinned = workflow(view, workflow_id)
    invocation_id = pinned.snapshot.active_invocation_id
    assert invocation_id is not None

    rejected = runtime._workflow_module.admit_voice_capture(VoiceCaptureIntent("shortcut"))
    continued = runtime._workflow_module.admit_voice_capture(
        VoiceCaptureIntent("shortcut", active_voice_workflow_id=workflow_id)
    )

    assert rejected.kind == "rejected"
    assert rejected.workflow_id == workflow_id
    assert "點選目前的 ClipAI 視窗" in rejected.message
    assert continued.kind == "continue"
    assert continued.workflow_id == workflow_id
    assert runtime._workflow_module.controller_for(workflow_id) is pinned
    assert pinned.snapshot.pinned is True
    assert pinned.snapshot.active_invocation_id == invocation_id
    assert invocation_id not in _supervisor.cancelled


def test_focused_completed_result_routes_voice_input_to_follow_up() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    step = WorkflowStep("step-1", "a", "Action", "input", "answer", "plain_text")
    controller._snapshot = controller.snapshot.evolve(
        status=SessionStatus.COMPLETED,
        content="answer",
        available_actions=("copy", "follow_up"),
        steps=(step,),
        displayed_step_index=0,
        active_invocation_id=None,
    )

    admission = runtime._workflow_module.admit_voice_capture(VoiceCaptureIntent(
        "shortcut",
        focused_surface=ControlSurfaceRef(workflow_id, "workflow"),
    ))

    assert admission.kind == "follow_up"
    assert admission.workflow_id == workflow_id
    assert admission.target == VoiceFollowUpTarget(workflow_id)


def test_open_voice_follow_up_routes_ptt_to_follow_up_instead_of_the_draft() -> None:
    class VoiceSurface:
        def voice_capture_surface_context(self, workflow_id: str) -> VoiceCaptureSurfaceContext:
            return VoiceCaptureSurfaceContext(workflow_id, follow_up_requested=True, selection=(0, 0))

    runtime, _view, _supervisor, _outputs, _listener = make_runtime()
    workflow_id = "voice-workflow"
    controller = runtime._workflow_module.create_voice_workflow(
        workflow_id,
        PasteTarget("hwnd:10", 42, "Notepad", "Untitled", 1),
    )
    controller._snapshot = controller.snapshot.evolve(
        status=SessionStatus.VOICE_REVIEW,
        content="reviewed voice draft",
        available_actions=("copy", "paste", "follow_up"),
    )
    runtime._workflow_module._voice_capture_context_reader = VoiceSurface()

    shortcut_admission = runtime._workflow_module.admit_voice_capture(VoiceCaptureIntent(
        "shortcut",
        focused_surface=ControlSurfaceRef(workflow_id, "workflow"),
    ))
    popup_admission = runtime._workflow_module.admit_voice_capture(
        VoiceCaptureIntent("popup", workflow_id=workflow_id)
    )

    assert shortcut_admission.kind == "follow_up"
    assert shortcut_admission.target == VoiceFollowUpTarget(workflow_id)
    assert popup_admission.kind == "voice_review"
    assert popup_admission.target is not None


@pytest.mark.parametrize(
    (
        "trigger",
        "status",
        "focused",
        "follow_up_requested",
        "available_actions",
        "active_invocation_id",
        "active_capture",
        "expected_kind",
    ),
    (
        pytest.param("shortcut", None, False, False, (), None, False, "create", id="shortcut-creates-without-visible-workflow"),
        pytest.param("popup", None, False, False, (), None, False, "rejected", id="popup-requires-existing-workflow"),
        pytest.param("shortcut", SessionStatus.VOICE_REVIEW, True, False, ("follow_up",), None, False, "voice_review", id="shortcut-continues-voice-review"),
        pytest.param("shortcut", SessionStatus.VOICE_REVIEW, True, True, ("follow_up",), None, False, "follow_up", id="shortcut-honors-follow-up-intent"),
        pytest.param("popup", SessionStatus.VOICE_REVIEW, True, True, ("follow_up",), None, False, "voice_review", id="popup-keeps-voice-review-intent"),
        pytest.param("shortcut", SessionStatus.CONTEXT_QUESTION, True, True, ("follow_up",), None, False, "follow_up", id="shortcut-dictates-contextual-question"),
        pytest.param("popup", SessionStatus.CONTEXT_QUESTION, True, False, ("follow_up",), None, False, "follow_up", id="popup-dictates-contextual-question"),
        pytest.param("shortcut", SessionStatus.COMPLETED, True, False, ("follow_up",), None, False, "follow_up", id="shortcut-continues-completed-result"),
        pytest.param("popup", SessionStatus.COMPLETED, True, False, ("follow_up",), None, False, "follow_up", id="popup-continues-completed-result"),
        pytest.param("shortcut", SessionStatus.FAILED, True, False, ("follow_up",), None, False, "follow_up", id="shortcut-continues-failed-result"),
        pytest.param("popup", SessionStatus.STOPPED, True, False, ("follow_up",), None, False, "follow_up", id="popup-continues-stopped-result"),
        pytest.param("shortcut", SessionStatus.COMPLETED, True, False, ("copy",), None, False, "rejected", id="shortcut-rejects-unavailable-follow-up"),
        pytest.param("popup", SessionStatus.COMPLETED, True, False, ("follow_up",), "provider-1", False, "rejected", id="popup-rejects-active-invocation"),
        pytest.param("shortcut", SessionStatus.REQUESTING_PROVIDER, True, False, ("follow_up",), "provider-1", False, "rejected", id="shortcut-rejects-provider-active"),
        pytest.param("shortcut", SessionStatus.REQUESTING_PROVIDER, True, True, ("follow_up",), "provider-1", False, "rejected", id="shortcut-open-follow-up-does-not-bypass-provider"),
        pytest.param("popup", SessionStatus.REQUESTING_PROVIDER, True, False, ("follow_up",), "provider-1", False, "rejected", id="popup-rejects-provider-active"),
        pytest.param("shortcut", SessionStatus.VOICE_REVIEW, False, False, ("follow_up",), None, False, "rejected", id="shortcut-requires-focused-visible-workflow"),
        pytest.param("shortcut", SessionStatus.VOICE_REVIEW, False, False, ("follow_up",), None, True, "continue", id="shortcut-continues-active-capture"),
    ),
)
def test_voice_capture_destination_admission_matrix(
    trigger,
    status,
    focused,
    follow_up_requested,
    available_actions,
    active_invocation_id,
    active_capture,
    expected_kind,
) -> None:
    class VoiceSurface:
        def voice_capture_surface_context(self, workflow_id: str) -> VoiceCaptureSurfaceContext:
            return VoiceCaptureSurfaceContext(
                workflow_id,
                follow_up_requested=follow_up_requested,
                selection=(0, 0),
            )

    runtime, _view, _supervisor, _outputs, _listener = make_runtime()
    workflow_id = "voice-workflow"
    if status is not None:
        controller = runtime._workflow_module.create_voice_workflow(workflow_id, None)
        steps = (
            (WorkflowStep("step-1", "a", "Action", "input", "answer", "plain_text"),)
            if status in {SessionStatus.COMPLETED, SessionStatus.FAILED, SessionStatus.STOPPED}
            else ()
        )
        controller._snapshot = controller.snapshot.evolve(
            status=status,
            content="reviewed voice draft",
            available_actions=available_actions,
            active_invocation_id=active_invocation_id,
            steps=steps,
            displayed_step_index=0 if steps else -1,
        )
    runtime._workflow_module._voice_capture_context_reader = VoiceSurface()
    intent = VoiceCaptureIntent(
        trigger,
        workflow_id=workflow_id if trigger == "popup" else None,
        focused_surface=(ControlSurfaceRef(workflow_id, "workflow") if focused else None),
        active_voice_workflow_id=(workflow_id if active_capture else None),
    )

    admission = runtime._workflow_module.admit_voice_capture(intent)

    assert admission.kind == expected_kind


def test_voice_review_follow_up_submission_starts_a_voice_draft_provider_request() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime(include_voice_input=True)
    workflow_id = "voice-workflow"
    controller = runtime._workflow_module.create_voice_workflow(
        workflow_id,
        PasteTarget("hwnd:10", 42, "Notepad", "Untitled", 1),
    )
    controller._snapshot = controller.snapshot.evolve(
        status=SessionStatus.VOICE_REVIEW,
        content="reviewed voice draft",
        available_actions=("copy", "paste", "follow_up"),
        voice_origin=VoiceOrigin(
            PasteTarget("hwnd:10", 42, "Notepad", "Untitled", 1),
            "reviewed voice draft",
            1,
        ),
    )

    runtime.enqueue(FollowUp(workflow_id, "What should I do next?"))
    runtime.drain_commands()

    invocation_id = controller.snapshot.active_invocation_id
    assert invocation_id is not None
    assert invocation_id in supervisor.work
    supervisor.work[invocation_id]()
    assert len(view.execute_action.follow_ups) == 1
    args, kwargs = view.execute_action.follow_ups[0]
    continuation = args[0]
    assert continuation.question == "What should I do next?"
    assert continuation.action.id == "voice_draft_follow_up"
    assert continuation.input_source == "voice_draft"
    assert continuation.parent_step_id is None
    assert kwargs["binding"] is runtime._workflow_module._records[workflow_id].binding


def test_focused_answering_popup_rejects_a_second_voice_question() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id

    admission = runtime._workflow_module.admit_voice_capture(VoiceCaptureIntent(
        "shortcut",
        focused_surface=ControlSurfaceRef(workflow_id, "workflow"),
    ))

    assert admission.kind == "rejected"
    assert admission.workflow_id == workflow_id
    assert admission.message == "AI 正在回答，完成後再追問。"


def test_focused_result_without_follow_up_does_not_become_a_voice_draft() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    step = WorkflowStep("step-1", "a", "Action", "input", "answer", "plain_text")
    controller._snapshot = controller.snapshot.evolve(
        status=SessionStatus.COMPLETED,
        content="answer",
        available_actions=("copy",),
        steps=(step,),
        displayed_step_index=0,
        active_invocation_id=None,
    )

    admission = runtime._workflow_module.admit_voice_capture(VoiceCaptureIntent(
        "shortcut",
        focused_surface=ControlSurfaceRef(workflow_id, "workflow"),
    ))

    assert admission.kind == "rejected"
    assert admission.workflow_id == workflow_id
    assert admission.message == "這份內容目前無法使用 Follow-up。"
    assert controller.snapshot.content == "answer"
    assert controller.snapshot.status is SessionStatus.COMPLETED


def test_failed_active_voice_attention_repeats_the_status_through_the_notifier() -> None:
    notifier = Notifier()
    runtime, view, _supervisor, _outputs, _listener = make_runtime(notifier=notifier)
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    admission = runtime._workflow_module.admit_voice_capture(
        VoiceCaptureIntent("shortcut", active_voice_workflow_id=workflow_id)
    )
    assert admission.kind == "continue"
    attention = view.attentions[-1]

    runtime.enqueue(WorkflowAttentionCompleted(attention.attention_id, workflow_id, False))
    runtime.drain_commands()

    assert notifier.messages[-1] == (
        "ClipAI",
        "語音輸入進行中。視窗未取得焦點，請先點選該視窗後再操作。",
    )


def test_global_cancel_stops_pinned_invocation_and_restores_its_completed_content() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    pinned_id = view.snapshots[-1].session_id
    pinned = workflow(view, pinned_id)
    step = WorkflowStep("step-1", "a", "Action", "input", "keep me", "plain_text")
    pinned._snapshot = pinned.snapshot.evolve(
        status=SessionStatus.REQUESTING_PROVIDER,
        content=step.result_text,
        pinned=True,
        steps=(step,),
        displayed_step_index=0,
        active_invocation_id="pinned-follow-up",
    )

    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    runtime.enqueue(InterruptAll())
    runtime.drain_commands()

    assert "pinned-follow-up" in supervisor.cancelled
    assert pinned.snapshot.status == SessionStatus.COMPLETED
    assert pinned.snapshot.active_invocation_id is None
    assert pinned.snapshot.content == "keep me"


def test_contextual_action_reuses_active_workflow_and_prefers_popup_selection() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    old_invocation = controller.snapshot.active_invocation_id
    step = WorkflowStep("step-1", "a", "Action", "input", "full popup result", "plain_text")
    controller._snapshot = controller.snapshot.evolve(
        status=SessionStatus.COMPLETED,
        content=step.result_text,
        steps=(step,),
        displayed_step_index=0,
        active_invocation_id=None,
    )
    view.context = ActiveWorkflowContext(workflow_id, step.step_id, step.result_text, "selected popup text")

    runtime.enqueue(StartAction("shorten", "long"))
    runtime.drain_commands()

    assert {snapshot.session_id for snapshot in view.snapshots} == {workflow_id}
    new_invocation = controller.snapshot.active_invocation_id
    assert new_invocation != old_invocation
    supervisor.work[new_invocation]()
    invocation = view.execute_action.invocations[-1]
    assert invocation.input_target.document.text == "selected popup text"
    assert invocation.parent_step_id == "step-1"


@pytest.mark.parametrize("selected", [None, "selected text", "full popup result"])
def test_english_shortcut_translates_focused_popup_without_external_editor(selected) -> None:
    from ClipAI.app.config_loader import load_config_bundle
    from ClipAI.core.commands import ShortcutDirectOrigin

    prefs = UserPreferencesCoordinator(GuidanceStore(UserPreferences(english_direct_paste=True)))
    runtime, view, supervisor, outputs, _ = make_runtime(
        config_bundle=load_config_bundle(), guidance_preferences=prefs,
    )
    runtime.enqueue(StartAction("translate_to_english", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    step = WorkflowStep("step-result", "translate_to_english", "English", "input", "full popup result", "plain_text")
    controller._snapshot = controller.snapshot.evolve(
        status=SessionStatus.COMPLETED, content=step.result_text, steps=(step,),
        displayed_step_index=0, active_invocation_id=None,
    )
    view.context = ActiveWorkflowContext(workflow_id, step.step_id, step.result_text, selected)
    view.focused_result_context = view.workflow_context

    runtime.enqueue(ShortcutPressInvoked("press-popup", "translate_to_english", "short", direct_origin=ShortcutDirectOrigin(None)))
    runtime.drain_commands()

    invocation_id = controller.snapshot.active_invocation_id
    assert invocation_id is not None
    supervisor.work[invocation_id]()
    invocation = view.execute_action.invocations[-1]
    assert invocation.input_target.document.text == (selected or step.result_text)
    assert invocation.parent_step_id == step.step_id
    assert invocation.result_route == "popup"
    assert not invocation.english_direct_paste


def test_start_action_admission_uses_explicit_prepared_input_target() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    prepared_target = InputTarget(
        "external_text",
        InputDocument("prepared panel input", "selection"),
    )

    admission = runtime._workflow_module.start_action(
        "a",
        "short",
        input_target=prepared_target,
    )
    runtime.drain_commands()

    assert admission.accepted
    controller = workflow(view, view.snapshots[-1].session_id)
    invocation_id = controller.snapshot.active_invocation_id
    assert invocation_id is not None
    supervisor.work[invocation_id]()
    assert view.execute_action.invocations[-1].input_target is prepared_target


def test_visible_action_runs_admission_hook_before_enqueuing_first_projection() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    admitted_workflows: list[str] = []

    def before_first_projection(workflow_id: str) -> None:
        admitted_workflows.append(workflow_id)
        runtime.drain_commands()
        assert view.snapshots == []

    admission = runtime._workflow_module.start_action(
        "a",
        "short",
        before_first_projection=before_first_projection,
    )
    runtime.drain_commands()

    assert admission.accepted
    assert admitted_workflows == [admission.workflow_id]
    assert view.snapshots[-1].session_id == admission.workflow_id


def test_start_action_admission_uses_captured_workflow_lineage_without_current_foreground() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    first = runtime._workflow_module.start_action("a", "short")
    runtime.drain_commands()
    assert first.accepted
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    captured_step = WorkflowStep(
        "captured-step",
        "a",
        "Action",
        "input",
        "captured popup result",
        "plain_text",
    )
    controller._snapshot = controller.snapshot.evolve(
        status=SessionStatus.COMPLETED,
        steps=(captured_step,),
        active_invocation_id=None,
    )
    captured_target = InputTarget(
        "workflow_result",
        InputDocument("captured popup result", "workflow_result", workflow_id, "captured-step"),
    )
    view.context = None

    admission = runtime._workflow_module.start_action(
        "shorten",
        "long",
        input_target=captured_target,
    )
    runtime.drain_commands()

    assert admission.accepted
    invocation_id = controller.snapshot.active_invocation_id
    assert invocation_id is not None
    supervisor.work[invocation_id]()
    invocation = view.execute_action.invocations[-1]
    assert invocation.workflow_id == workflow_id
    assert invocation.parent_step_id == "captured-step"


def test_start_action_admission_rejects_unavailable_captured_workflow_source() -> None:
    runtime, _view, _supervisor, _outputs, _listener = make_runtime()

    admission = runtime._workflow_module.start_action(
        "a",
        "short",
        input_target=InputTarget(
            "workflow_result",
            InputDocument("captured", "workflow_result", "closed-workflow", "old-step"),
        ),
    )

    assert admission.state == "rejected"
    assert admission.reason == "workflow_source_unavailable"


def test_entry_panel_admission_rechecks_provider_activity_before_starting() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    first = runtime._workflow_module.start_action("a", "short")
    runtime.drain_commands()
    assert first.accepted
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    controller._snapshot = controller.snapshot.evolve(
        status=SessionStatus.REQUESTING_PROVIDER,
    )
    active_invocation_id = controller.snapshot.active_invocation_id

    admitted_workflows: list[str] = []
    admission = runtime._workflow_module.start_action(
        "shorten",
        "long",
        input_target=InputTarget("external_text", InputDocument("prepared", "selection")),
        admission_origin="entry_panel",
        before_first_projection=admitted_workflows.append,
    )

    assert admission.state == "blocked"
    assert admission.reason == "entry_panel_unavailable"
    assert controller.snapshot.active_invocation_id == active_invocation_id
    assert admitted_workflows == []


def test_accepted_follow_up_records_its_root_action_as_recent() -> None:
    history = RecentActionHistory()
    persisted = []
    runtime, view, supervisor, _outputs, _listener = make_runtime(
        recent_actions=history,
        recent_action_sink=persisted.append,
    )
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    controller = workflow(view, view.snapshots[-1].session_id)
    root_invocation_id = controller.snapshot.active_invocation_id
    assert root_invocation_id is not None
    supervisor.work[root_invocation_id]()
    root_invocation = view.execute_action.invocations[-1]
    root_action = view.execute_action.actions[-1]
    controller.complete(
        root_invocation,
        root_action,
        InputDocument("source", "selection"),
        "root result",
        ("follow_up",),
    )
    runtime.drain_commands()

    follow_invocation = ActionInvocation(
        "follow-step",
        "shorten",
        "long",
        InputTarget(
            "workflow_result",
            InputDocument("question", "workflow_result", controller.snapshot.session_id, root_invocation_id),
        ),
        workflow_id=controller.snapshot.session_id,
        parent_step_id=root_invocation_id,
    )
    follow_action = view.actions.resolve("shorten", "long")
    controller.begin_invocation(follow_invocation, follow_action)
    controller.complete(
        follow_invocation,
        follow_action,
        follow_invocation.input_target.document,
        "follow result",
        ("follow_up",),
    )
    runtime.drain_commands()

    assert history.refs == (EntryActionRef("a", "short"),)
    assert persisted[-1] == history.refs


def test_new_visible_action_replaces_a_released_unpinned_popup() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    hidden_id = view.snapshots[-1].session_id
    controller = workflow(view, hidden_id)
    step = WorkflowStep("step-1", "a", "Action", "input", "hidden result", "plain_text")
    controller._snapshot = controller.snapshot.evolve(
        status=SessionStatus.COMPLETED,
        content=step.result_text,
        steps=(step,),
        displayed_step_index=0,
        active_invocation_id=None,
    )
    view.context = ActiveWorkflowContext(hidden_id, step.step_id, step.result_text, "selected hidden text")

    runtime._result_output_module._operations.begin(OutputOperationIntent("paste-op", hidden_id, "paste", step.result_text))
    runtime.enqueue(PasteOperationCompleted(
        "paste-op",
        hidden_id,
        PasteOutcome("dispatched_unconfirmed", "dispatched_unconfirmed", "restored"),
    ))
    runtime.enqueue(StartAction("shorten", "short"))
    runtime.drain_commands()

    workflow_ids = {snapshot.session_id for snapshot in view.snapshots}
    assert len(workflow_ids) == 2
    assert hidden_id in workflow_ids
    assert runtime._workflow_module.controller_for(hidden_id) is None


def test_contextual_action_without_popup_context_creates_external_workflow() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("shorten", "short"))
    runtime.drain_commands()
    controller = workflow(view, view.snapshots[-1].session_id)
    assert controller.snapshot.active_invocation_id is not None


def test_speech_sequence_is_headless_and_prefers_popup_selection() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    popup_id = view.snapshots[-1].session_id
    controller = workflow(view, popup_id)
    step = WorkflowStep("step-1", "a", "Action", "input", "full popup result", "plain_text")
    controller._snapshot = controller.snapshot.evolve(
        status=SessionStatus.COMPLETED,
        content=step.result_text,
        steps=(step,),
        displayed_step_index=0,
        active_invocation_id=None,
    )
    view.context = ActiveWorkflowContext(popup_id, step.step_id, step.result_text, "selected popup text")
    rendered_before = len(view.snapshots)

    runtime.enqueue(StartAction("a", "short", "speech"))
    runtime.drain_commands()
    speech_invocation_id = next(reversed(supervisor.work))
    supervisor.work[speech_invocation_id]()

    invocation = view.execute_action.invocations[-1]
    assert invocation.result_route == "speech"
    assert invocation.input_target.document.text == "selected popup text"
    assert len(view.snapshots) == rendered_before


def test_latest_start_cancels_previous_unpinned_session() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    first_id = view.snapshots[-1].session_id
    first_invocation = workflow(view, first_id).snapshot.active_invocation_id
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    assert first_invocation in supervisor.cancelled
    assert any(s.session_id == first_id and s.status == SessionStatus.CANCELLED for s in view.snapshots)


def test_cancel_ends_workflow_and_repeated_cancel_is_idempotent() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    invocation_id = controller.snapshot.active_invocation_id

    runtime.enqueue(CancelSession(workflow_id))
    runtime.enqueue(CancelSession(workflow_id))
    runtime.drain_commands()

    assert controller.snapshot.status == SessionStatus.CANCELLED
    assert view.workflow_controller(workflow_id) is None
    assert supervisor.cancelled.count(invocation_id) == 1


def test_pinned_workflow_ignores_stale_activation_and_reuses_its_popup() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    first_id = view.snapshots[-1].session_id
    runtime.enqueue(TogglePin(first_id))
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    runtime.enqueue(ActivateWorkflow("already-ended"))
    runtime.enqueue(StartAction("shorten", "short"))
    runtime.drain_commands()

    assert view.workflow_controller(first_id) is not None
    assert len({snapshot.session_id for snapshot in view.snapshots}) == 1
    assert workflow(view, first_id).snapshot.action_id == "shorten"
    assert workflow(view, first_id).snapshot.active_invocation_id is not None
    assert view.attentions == []


def test_pinned_workflow_remains_the_only_activation_candidate() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    pinned_id = view.snapshots[-1].session_id
    runtime.enqueue(TogglePin(pinned_id))
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    assert runtime._workflow_module.controller_for(pinned_id) is not None
    assert runtime._workflow_module.has_foreground_workflow() is True


def test_direct_headless_actions_do_not_form_a_global_singleton() -> None:
    runtime, _view, supervisor, _outputs, _listener = make_runtime()

    runtime.enqueue(StartAction("a", "short", "speech"))
    runtime.enqueue(StartAction("a", "short", "speech"))
    runtime.drain_commands()

    assert len(supervisor.work) == 2
    assert supervisor.cancelled == []


def test_headless_workflow_cannot_be_activated(monkeypatch) -> None:
    class FixedIdentity:
        hex = "headless-workflow"

    monkeypatch.setattr("ClipAI.app.runtime_workflows.uuid.uuid4", lambda: FixedIdentity())
    runtime, _view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short", "speech"))
    runtime.enqueue(ActivateWorkflow("headless-workflow"))
    runtime.drain_commands()

    assert runtime._workflow_module.has_foreground_workflow() is False


def test_pinned_workflow_reuse_prevents_duplicate_visible_workflow_admission(monkeypatch) -> None:
    class FixedIdentity:
        hex = "duplicate-workflow"

    monkeypatch.setattr("ClipAI.app.runtime_workflows.uuid.uuid4", lambda: FixedIdentity())
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    runtime.enqueue(TogglePin("duplicate-workflow"))
    runtime.drain_commands()

    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()

    assert view.workflow_controller("duplicate-workflow") is not None
    assert len({snapshot.session_id for snapshot in view.snapshots}) == 1
    assert view.attentions == []


def test_visible_submission_failure_remains_as_failed_workflow() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime(
        submit_error=RuntimeError("supervisor closed"),
    )

    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()

    workflow_id = view.snapshots[-1].session_id
    assert view.snapshots[-1].status == SessionStatus.FAILED
    assert view.workflow_controller(workflow_id) is not None


def test_worker_failure_reenters_runtime_through_typed_command() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    invocation_id = controller.snapshot.active_invocation_id

    supervisor.error_handlers[invocation_id](RuntimeError("worker failed"))
    assert controller.snapshot.status != SessionStatus.FAILED

    runtime.drain_commands()
    assert controller.snapshot.status == SessionStatus.FAILED


def test_headless_submission_failure_releases_workflow_identity(monkeypatch) -> None:
    class FixedIdentity:
        hex = "headless-workflow"

    monkeypatch.setattr("ClipAI.app.runtime_workflows.uuid.uuid4", lambda: FixedIdentity())
    runtime, _view, _supervisor, _outputs, _listener = make_runtime(
        submit_error=RuntimeError("supervisor closed"),
    )

    runtime.enqueue(StartAction("a", "short", "speech"))
    runtime.enqueue(StartAction("a", "short", "speech"))
    runtime.drain_commands()

    runtime.enqueue(ActivateWorkflow("headless-workflow"))
    runtime.drain_commands()
    assert runtime._workflow_module.has_foreground_workflow() is False


def test_completed_pinned_session_survives_new_start() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    session_id = view.snapshots[-1].session_id
    controller = workflow(view, session_id)
    controller._snapshot = controller.snapshot.evolve(status=SessionStatus.COMPLETED, content="saved")
    runtime.enqueue(TogglePin(session_id))
    runtime.drain_commands()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    assert session_id not in supervisor.cancelled
    assert controller.snapshot.pinned is True


def test_copy_and_close_are_commands() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    session_id = view.snapshots[-1].session_id
    controller = workflow(view, session_id)
    active_invocation = controller.snapshot.active_invocation_id
    controller._snapshot = controller.snapshot.evolve(content="clean result")
    runtime.enqueue(CopyResult(session_id, operation_id="copy-op"))
    runtime.enqueue(CloseSession(session_id))
    runtime.drain_commands()
    supervisor.work["copy-op"]()
    assert outputs.copied == ["clean result"]
    assert active_invocation in supervisor.cancelled
    assert view.workflow_controller(session_id) is None


def test_closed_popup_context_cannot_supply_a_new_action_input() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    first_id = view.snapshots[-1].session_id
    view.context = ActiveWorkflowContext(first_id, "step-a", "stale popup result", None)

    runtime.enqueue(CloseSession(first_id))
    runtime.drain_commands()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()

    second_id = view.snapshots[-1].session_id
    second = workflow(view, second_id)
    supervisor.work[second.snapshot.active_invocation_id]()
    invocation = view.execute_action.invocations[-1]
    assert view.workflow_controller(first_id) is None
    assert invocation.input_target.kind == "external_text"


def test_copy_prefers_selected_command_text() -> None:
    runtime, view, _supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    session_id = view.snapshots[-1].session_id
    controller = workflow(view, session_id)
    controller._snapshot = controller.snapshot.evolve(content="full result")
    runtime.enqueue(CopyResult(session_id, " selected ", "copy-op"))
    runtime.drain_commands()
    _supervisor.work["copy-op"]()
    assert outputs.copied == [" selected "]


def test_stop_releases_listener_supervisor_and_view() -> None:
    runtime, view, supervisor, _outputs, listener = make_runtime()
    runtime.start()
    runtime.stop()
    assert listener.stopped and supervisor.closed and view.stopped


def test_runtime_starts_and_stops_foreground_monitor() -> None:
    runtime, _view, _supervisor, _outputs, _listener = make_runtime()
    monitor = Monitor()
    runtime._foreground_monitor = monitor

    runtime.start()
    runtime.stop()

    assert monitor.started is True
    assert monitor.stopped is True


def test_runtime_starts_background_components_before_input_and_stops_them() -> None:
    runtime, _view, _supervisor, _outputs, listener = make_runtime()
    events = []

    class Component:
        def start(self): events.append("component:start")
        def stop(self): events.append("component:stop")

    runtime._background_components = (Component(),)
    runtime._hotkey_registrar = lambda *_args: events.append("input:start") or listener

    runtime.start()
    runtime.stop()

    assert events[:2] == ["component:start", "input:start"]
    assert "component:stop" in events


def test_runtime_shutdown_continues_after_one_teardown_fails() -> None:
    runtime, view, supervisor, _outputs, listener = make_runtime()
    events = []

    class BrokenComponent:
        def start(self): pass
        def stop(self):
            events.append("component:failed")
            raise RuntimeError("stop failed")

    runtime._background_components = (BrokenComponent(),)
    runtime.start()
    runtime.stop()

    assert events == ["component:failed"]
    assert listener.stopped and supervisor.closed and view.stopped


def test_run_forever_cleans_up_when_start_fails() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()

    class BrokenComponent:
        def start(self): raise RuntimeError("start failed")
        def stop(self): pass

    runtime._background_components = (BrokenComponent(),)

    with pytest.raises(RuntimeError, match="start failed"):
        runtime.run_forever()

    assert supervisor.closed and view.stopped


def test_run_forever_reports_started_after_components_and_before_view_loop() -> None:
    runtime, view, _supervisor, _outputs, listener = make_runtime()
    events: list[str] = []

    class Component:
        def start(self): events.append("component:start")
        def stop(self): pass

    runtime._background_components = (Component(),)
    runtime._hotkey_registrar = lambda *_args: events.append("input:start") or listener
    view.run = lambda _pump: events.append("view:run")

    runtime.run_forever(on_started=lambda: events.append("runtime:started"))

    assert events == ["component:start", "input:start", "runtime:started", "view:run"]


def test_run_forever_does_not_report_started_when_component_start_fails() -> None:
    runtime, _view, _supervisor, _outputs, _listener = make_runtime()
    started: list[bool] = []

    class BrokenComponent:
        def start(self): raise RuntimeError("start failed")
        def stop(self): pass

    runtime._background_components = (BrokenComponent(),)

    with pytest.raises(RuntimeError, match="start failed"):
        runtime.run_forever(on_started=lambda: started.append(True))

    assert started == []


def test_tray_exit_uses_typed_shutdown_command() -> None:
    runtime, view, supervisor, _outputs, listener = make_runtime(with_tray=True)
    runtime.start()
    tray = runtime._tray
    assert tray is not None and tray.started
    tray.on_exit()
    runtime.drain_commands()
    assert tray.stopped and listener.stopped and supervisor.closed and view.stopped


def test_pause_revokes_pending_results_and_only_cancels_automatic_playback() -> None:
    from unittest.mock import Mock

    from ClipAI.services.speech_coordinator import SpeechCoordinator, SpeechVoiceSelector

    output = Mock()
    speech = SpeechCoordinator(
        clipboard=Mock(), selection_reader=Mock(), speech=output,
        voice_selector=SpeechVoiceSelector("en-test"),
    )
    runtime, view, supervisor, _, _ = make_runtime(speech_coordinator=speech)
    projected = []
    runtime._result_output_module._present_automatic_pause = projected.append

    def send(command):
        runtime.enqueue(command)
        runtime.drain_commands()

    def start():
        send(StartAction("describe", "short"))
        workflow_id = view.snapshots[-1].session_id
        controller = workflow(view, workflow_id)
        supervisor.work[controller.snapshot.active_invocation_id]()
        invocation = view.execute_action.invocations[-1]
        assert invocation.result_route == "popup_and_speech"
        return controller, invocation

    def finish(controller, invocation):
        controller.complete(
            invocation, view.execute_action.actions[-1], InputDocument("dog", "selection"),
            "A dog jumps.", ("speaker",),
        )
        if invocation.automatic_speech_generation is not None:
            send(SpeakAcceptedResult(
                invocation.workflow_id, invocation.invocation_id, invocation.automatic_speech_generation,
            ))

    controller, pending = start()
    assert pending.automatic_speech_generation == 0
    send(SetAutomaticSpeechPaused(True))
    send(SetAutomaticSpeechPaused(False))
    finish(controller, pending)
    assert speech.current_identity is None

    send(SetAutomaticSpeechPaused(True))
    controller, muted = start()
    assert muted.automatic_speech_generation is None
    send(SetAutomaticSpeechPaused(False))
    finish(controller, muted)
    assert not controller.snapshot.speaking
    assert not view.output_results

    controller, fresh = start()
    finish(controller, fresh)
    automatic = speech.operation_for(fresh.workflow_id)
    assert automatic and controller.snapshot.speaking
    send(SetAutomaticSpeechPaused(True))
    assert automatic in supervisor.cancelled
    assert not controller.snapshot.speaking
    assert [result.state for result in view.output_results] == ["pending", "cancelled"]
    supervisor.work[automatic]()
    output.speak.assert_not_called()

    send(ToggleSpeech(fresh.workflow_id, operation_id="manual"))
    send(SetAutomaticSpeechPaused(False))
    send(SetAutomaticSpeechPaused(True))
    assert speech.operation_for(fresh.workflow_id) == "manual"
    supervisor.work["manual"]()
    assert output.speak.call_args.args[0].text == "A dog jumps."
    assert projected == [True, False, True, False, True, False, True]
    send(SpeakSelectionOrClipboard())
    assert speech.current_identity[1] == "global"
    send(SetAutomaticSpeechPaused(True))
    assert speech.current_identity[1] == "global"


def test_english_description_shortcut_admits_the_configured_audio_route() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(ShortcutPressInvoked(ShortcutPressId(1), "describe", "short"))
    runtime.drain_commands()
    invocation_id = view.snapshots[-1].active_invocation_id
    supervisor.work[invocation_id]()
    (invocation,) = view.execute_action.invocations
    assert invocation.result_route == "popup_and_speech"
    workflow_id = view.snapshots[-1].session_id
    assert invocation.workflow_id == workflow_id
    assert outputs.spoken == []
    controller = workflow(view, workflow_id)
    controller.complete(invocation, view.execute_action.actions[-1], InputDocument("dog", "selection"), "A dog jumps.", ("speaker",))
    runtime.enqueue(RegenerateResult(workflow_id))
    runtime.drain_commands()
    supervisor.work[controller.snapshot.active_invocation_id]()
    assert view.execute_action.invocations[-1].result_route == "popup"


def test_panel_audio_result_speaks_only_its_accepted_step() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    document = InputDocument("source", "selection")
    admission = runtime._workflow_module.start_action(
        "describe", "short", admission_origin="entry_panel",
        input_target=InputTarget("external_text", document),
    )
    workflow_id = admission.workflow_id
    controller = workflow(view, workflow_id)
    invocation_id = controller.snapshot.active_invocation_id
    supervisor.work[invocation_id]()
    invocation = view.execute_action.invocations[-1]
    assert invocation.result_route == "popup_and_speech"
    controller.complete(invocation, view.execute_action.actions[-1], document, "A dog jumps.", ("speaker", "follow_up"))

    runtime.enqueue(SpeakAcceptedResult(workflow_id, "stale-step", 0))
    runtime.drain_commands()
    assert view.speech_coordinator.current_identity is None

    runtime.enqueue(SpeakAcceptedResult(workflow_id, invocation_id, 0))
    runtime.drain_commands()
    original_id = view.speech_coordinator.operation_for(workflow_id)
    assert original_id != invocation_id
    assert controller.snapshot.speaking
    supervisor.work[original_id]()
    assert outputs.spoken == ["A dog jumps."]
    assert not controller.snapshot.speaking

    runtime.enqueue(ToggleSpeech(workflow_id, operation_id="newer-speech"))
    runtime.enqueue(SpeakAcceptedResult(workflow_id, invocation_id, 0))
    runtime.drain_commands()
    assert view.speech_coordinator.operation_for(workflow_id) == "newer-speech"


def test_memory_assistant_shortcut_shows_one_cue_for_the_selected_phrase(monkeypatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from ClipAI.app.config_loader import load_config_bundle
    from ClipAI.core.models import LLMCompleted, LLMResult, SelectionCaptureOutcome, SelectionCaptureRequest
    from ClipAI.platform.hotkey import create_hotkey_dispatcher
    from ClipAI.services.execute_action import ActionExecutor
    from ClipAI.services.input_resolver import InputResolver
    from ClipAI.services.prompt_builder import PromptBuilder
    from ClipAI.services.result_processor import ResultProcessor

    bundle = load_config_bundle()
    runtime, view, supervisor, outputs, _listener = make_runtime(config_bundle=bundle)
    phrase = "scalloped edge"
    cue = "想像扇貝殼的弧線連成一排，那一弧接一弧的邊就是 scalloped edge。"
    clipboard = Mock(read_image=lambda: None, read_text=lambda: "unrelated clipboard")
    selection = Mock(
        begin_capture=lambda _target: SelectionCaptureRequest("test-capture", None),
        capture=lambda *_args, **_kwargs: SelectionCaptureOutcome(text=phrase, status="selected"),
    )
    resolver = InputResolver(clipboard, selection)
    runtime._workflow_module._input_resolver = resolver
    runtime._workflow_module._execute_action = ActionExecutor(
        input_resolver=resolver,
        prompt_builder=PromptBuilder(bundle.app.system_prompt, bundle.output_profiles),
        result_processor=ResultProcessor(bundle.output_profiles),
        default_temperature=bundle.app.temperature,
    )
    requests = []

    async def complete(_provider, request, _token, *, stream):
        requests.append(request)
        yield LLMCompleted(LLMResult(cue, "fake", request.model))

    monkeypatch.setattr(FakeProvider, "execute", complete)
    dispatcher = create_hotkey_dispatcher(
        bundle.shortcuts.hotkey_map(), runtime.enqueue,
        modifier_mode=bundle.app.modifier_mode,
        timer_factory=lambda *_args: SimpleNamespace(start=lambda: None, cancel=lambda: None),
    )
    modifier_ctrl = SimpleNamespace(name="ctrl_l")
    modifier_alt = SimpleNamespace(name="alt_l")
    key_m = SimpleNamespace(char="m", vk=0x4D)
    for key in (modifier_ctrl, modifier_alt, key_m):
        dispatcher.on_press(key)
    for key in (key_m, modifier_alt, modifier_ctrl):
        dispatcher.on_release(key)
    runtime.drain_commands()

    controller = workflow(view, view.snapshots[-1].session_id)
    supervisor.work[controller.snapshot.active_invocation_id]()
    runtime.drain_commands()

    assert len(requests) == 1
    assert requests[0].messages[-1].content == f"【選文】\n{phrase}"
    assert "最多兩個短句" in requests[0].messages[0].content
    completed = view.snapshots[-1]
    assert completed.status is SessionStatus.COMPLETED
    assert completed.content == cue
    assert completed.input_source == "selection"
    assert outputs.spoken == [] and outputs.pasted == [] and outputs.copied == []


def test_english_companion_plays_the_expression_then_the_example_from_the_accepted_step() -> None:
    from unittest.mock import Mock

    from ClipAI.app.config_loader import load_config_bundle
    from ClipAI.services.speech_coordinator import SpeechCoordinator, SpeechVoiceSelector

    output = Mock()
    output.speak.side_effect = [None, RuntimeError("temporary playback failure"), None]
    speech = SpeechCoordinator(
        clipboard=Mock(), selection_reader=Mock(), speech=output,
        voice_selector=SpeechVoiceSelector("en-test"),
    )
    preferences = UserPreferencesCoordinator(GuidanceStore(UserPreferences()))
    runtime, view, supervisor, _, _ = make_runtime(speech_coordinator=speech, guidance_preferences=preferences)
    runtime._workflow_module._actions = load_config_bundle().actions
    document = InputDocument("appetizer", "selection")
    admission = runtime._workflow_module.start_action(
        "english_companion", "short", admission_origin="entry_panel",
        input_target=InputTarget("external_text", document),
    )
    controller = workflow(view, admission.workflow_id)
    invocation_id = controller.snapshot.active_invocation_id
    supervisor.work[invocation_id]()
    invocation = view.execute_action.invocations[-1]
    assert invocation.result_route == "popup_and_speech"
    content = "appetizer\n**開胃菜**\nWe ordered an appetizer.\n記憶：先吃的小菜。"
    controller.complete(invocation, view.execute_action.actions[-1], document, content, ("speaker",))
    assert not output.speak.called

    runtime.enqueue(SpeakAcceptedResult(admission.workflow_id, invocation_id, 0))
    runtime.drain_commands()
    assert controller.snapshot.speaking
    supervisor.work[speech.operation_for(admission.workflow_id)]()

    assert [call.args[0].text for call in output.speak.call_args_list] == [
        "appetizer", "We ordered an appetizer.", "We ordered an appetizer.",
    ]
    assert [result.state for result in view.output_results] == ["pending", "succeeded"]
    assert controller.snapshot.content == content
    assert not controller.snapshot.speaking

    def slow_down(request):
        output.speak.side_effect = None
        runtime.enqueue(SetSpeechSpeed("slow", "speed", True, admission.workflow_id, invocation_id))
        runtime.drain_commands()

    output.speak.side_effect = slow_down
    runtime.enqueue(ToggleSpeech(admission.workflow_id, operation_id="example", target="example", step_id=invocation_id))
    runtime.drain_commands()
    supervisor.work["example"]()
    replacement = speech.operation_for(admission.workflow_id)
    assert replacement and replacement != "example"
    assert controller.snapshot.speaking
    supervisor.work[replacement]()
    assert [(call.args[0].text, call.args[0].rate_override) for call in output.speak.call_args_list[-2:]] == [
        ("We ordered an appetizer.", "+0%"), ("We ordered an appetizer.", "-25%"),
    ]
    assert not controller.snapshot.speaking

    runtime.enqueue(ToggleSpeech(admission.workflow_id, operation_id="last-example", target="example", step_id=invocation_id))
    runtime.drain_commands()
    assert speech.operation_for(admission.workflow_id) == "last-example"
    runtime.enqueue(CloseSession(admission.workflow_id))
    runtime.drain_commands()
    assert speech.operation_for(admission.workflow_id) is None
    assert view.output_results[-1].operation_id == "last-example"
    assert view.output_results[-1].state == "cancelled"


def test_popup_speed_is_scoped_to_the_displayed_card_and_never_changes_global_selection() -> None:
    from unittest.mock import Mock

    from ClipAI.core.commands import SetPopupSpeechSpeed
    from ClipAI.core.models import SelectionCaptureOutcome
    from ClipAI.services.speech_coordinator import SpeechCoordinator, SpeechVoiceSelector

    output = Mock()
    selection = Mock()
    selection.capture.return_value = SelectionCaptureOutcome("External selection", "selected")
    preferences = UserPreferencesCoordinator(GuidanceStore(UserPreferences(speech_speed="fast")))
    speech = SpeechCoordinator(
        clipboard=Mock(), selection_reader=selection, speech=output,
        voice_selector=SpeechVoiceSelector("en-test"), speech_rate=preferences.current_speech_rate,
    )
    runtime, view, supervisor, _, _ = make_runtime(speech_coordinator=speech, guidance_preferences=preferences)
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    first = WorkflowStep("first", "a", "Action", "input", "Card one", "plain_text")
    second = WorkflowStep("second", "a", "Action", "input", "Card two", "plain_text")
    controller._snapshot = controller.snapshot.evolve(
        status=SessionStatus.COMPLETED, steps=(first, second),
        displayed_step_index=0, content=first.result_text,
    )

    runtime.enqueue(SetPopupSpeechSpeed(workflow_id, "second", "super_fast"))  # stale/not displayed
    runtime.enqueue(SetPopupSpeechSpeed(workflow_id, "first", "slow"))
    runtime.drain_commands()
    assert output.speak.call_count == 0
    assert view.snapshots[-1].steps[0].popup_speech_speed == "slow"
    assert controller.snapshot.steps[1].popup_speech_speed is None
    assert preferences.current_speech_rate() == "+25%"

    runtime.enqueue(ToggleSpeech(workflow_id, operation_id="first-card", step_id="first"))
    runtime.drain_commands()
    supervisor.work["first-card"]()

    runtime.enqueue(ShortcutPressInvoked(ShortcutPressId(1), "speech", "short"))
    runtime.drain_commands()
    supervisor.work[next(reversed(supervisor.work))]()

    controller._snapshot = controller.snapshot.evolve(displayed_step_index=1, content=second.result_text)
    runtime.enqueue(SpeakAcceptedResult(workflow_id, "second", 0))
    runtime.drain_commands()
    supervisor.work[speech.operation_for(workflow_id)]()

    assert [(call.args[0].text, call.args[0].rate_override) for call in output.speak.call_args_list] == [
        ("Card one", "-25%"), ("External selection", "+25%"), ("Card two", "+25%"),
    ]


def test_speech_runs_as_supervised_output_and_can_stop() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    session_id = view.snapshots[-1].session_id
    controller = workflow(view, session_id)
    controller._snapshot = controller.snapshot.evolve(content="speak me")
    runtime.enqueue(ToggleSpeech(session_id))
    runtime.drain_commands()
    assert controller.snapshot.speaking is True
    operation_id = view.speech_coordinator.operation_for(session_id)
    work = supervisor.work[operation_id]
    work()
    assert outputs.spoken == ["speak me"]
    assert controller.snapshot.speaking is False


@pytest.mark.parametrize("global_speech", [False, True])
def test_typed_speech_failure_settles_and_only_notifies_for_global_speech(global_speech, monkeypatch):
    from ClipAI.core.errors import SpeechUnavailableError

    error = SpeechUnavailableError("network")

    def fail():
        raise error

    notifier = Notifier()
    if global_speech:
        coordinator = GlobalSpeech()
        monkeypatch.setattr(coordinator, "create_job", lambda **_: TextSpeechJob("tts", "global", "", fail))
        runtime, view, supervisor, *_ = make_runtime(speech_coordinator=coordinator, notifier=notifier)
        runtime.enqueue(SpeakSelectionOrClipboard())
        task = "speech:tts"
    else:
        runtime, view, supervisor, *_ = make_runtime(notifier=notifier)
        runtime.enqueue(StartAction("a", "short"))
        runtime.drain_commands()
        workflow_id = view.snapshots[-1].session_id
        controller = workflow(view, workflow_id)
        controller._snapshot = controller.snapshot.evolve(content="speak me")
        create = view.speech_coordinator.create_text_job
        monkeypatch.setattr(view.speech_coordinator, "create_text_job", lambda **kwargs: replace(create(**kwargs), run=fail))
        runtime.enqueue(ToggleSpeech(workflow_id, operation_id="popup-speech"))
        task = "popup-speech"
    runtime.drain_commands()
    supervisor.work[task]()
    assert [result.state for result in view.output_results] == ["pending", "failed"]
    assert view.output_results[-1].error.message == str(error)
    assert notifier.messages == ([("ClipAI 朗讀", str(error))] if global_speech else [])
    if not global_speech:
        assert not controller.snapshot.speaking


def test_global_speech_shortcut_stops_popup_speech_and_resets_speaker_state() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    session_id = view.snapshots[-1].session_id
    controller = workflow(view, session_id)
    controller._snapshot = controller.snapshot.evolve(content="speak me")
    runtime.enqueue(ToggleSpeech(session_id, operation_id="popup-speech"))
    runtime.drain_commands()
    assert controller.snapshot.speaking is True

    runtime.enqueue(ShortcutPressInvoked(ShortcutPressId(1), "speech", "short"))
    runtime.drain_commands()

    assert view.speech_coordinator.current_identity is None
    assert controller.snapshot.speaking is False
    assert outputs.stops == 1
    assert supervisor.cancelled == ["popup-speech"]


def test_late_completion_from_stopped_speech_cannot_clear_new_speaker_state() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    session_id = view.snapshots[-1].session_id
    controller = workflow(view, session_id)
    controller._snapshot = controller.snapshot.evolve(content="speak me")
    runtime.enqueue(ToggleSpeech(session_id, operation_id="old-speech"))
    runtime.drain_commands()
    old_work = supervisor.work["old-speech"]

    runtime.enqueue(SpeakSelectionOrClipboard())
    runtime.enqueue(ToggleSpeech(session_id, operation_id="new-speech"))
    runtime.drain_commands()
    old_work()

    assert view.speech_coordinator.current_identity == ("new-speech", session_id)
    assert controller.snapshot.speaking is True


def test_speech_prefers_selected_command_text() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    session_id = view.snapshots[-1].session_id
    controller = workflow(view, session_id)
    controller._snapshot = controller.snapshot.evolve(content="full")
    runtime.enqueue(ToggleSpeech(session_id, "selected"))
    runtime.drain_commands()
    supervisor.work[view.speech_coordinator.operation_for(session_id)]()
    assert outputs.spoken == ["selected"]


def test_speech_reports_one_external_api_lifecycle() -> None:
    operations = OperationTracker()
    runtime, view, supervisor, _outputs, _listener = make_runtime(operation_tracker=operations)
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    session_id = view.snapshots[-1].session_id
    controller = workflow(view, session_id)
    controller._snapshot = controller.snapshot.evolve(content="speak")
    runtime.enqueue(ToggleSpeech(session_id))
    runtime.drain_commands()
    operation_id = view.speech_coordinator.operation_for(session_id)
    supervisor.work[operation_id]()
    assert operations.events == [("start", f"tts:{operation_id}", "tts"), ("success", f"tts:{operation_id}")]


def test_pinned_popup_stops_owned_speech_before_reusing_the_visible_action() -> None:
    runtime, view, _supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    first_id = view.snapshots[-1].session_id
    first = workflow(view, first_id)
    first._snapshot = first.snapshot.evolve(status=SessionStatus.COMPLETED, content="first")
    runtime.enqueue(TogglePin(first_id))
    runtime.enqueue(ToggleSpeech(first_id, operation_id="speech-a"))
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()

    assert view.speech_coordinator.operation_for(first_id) is None
    assert outputs.stops == 1
    assert first.snapshot.pinned is True
    assert first.snapshot.active_invocation_id is not None
    assert view.attentions == []


def test_diagnostics_export_is_typed_supervised_work_with_feedback() -> None:
    notifier = Notifier()
    runtime, _view, supervisor, _outputs, _listener = make_runtime(
        diagnostics_exporter=Exporter("C:/diagnostics/report.zip"),
        notifier=notifier,
    )
    runtime.enqueue(ExportDiagnostics())
    runtime.drain_commands()
    supervisor.work["diagnostics:export"]()
    assert notifier.messages == [("ClipAI Diagnostics", "Exported to C:/diagnostics/report.zip")]


def test_diagnostics_export_failure_reports_incident() -> None:
    notifier = Notifier()
    runtime, _view, supervisor, _outputs, _listener = make_runtime(
        diagnostics_exporter=Exporter(error=OSError("disk full")),
        notifier=notifier,
    )
    runtime.enqueue(ExportDiagnostics())
    runtime.drain_commands()
    try:
        supervisor.work["diagnostics:export"]()
    except OSError as error:
        supervisor.error_handlers["diagnostics:export"](error)
    assert "Export failed. Incident:" in notifier.messages[-1][1]


def test_paste_and_archive_flow_through_typed_commands_without_claiming_delivery_confirmation() -> None:
    runtime, view, _supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    session_id = view.snapshots[-1].session_id
    controller = workflow(view, session_id)
    controller._snapshot = controller.snapshot.evolve(content="use me")
    runtime.enqueue(ActivateWorkflow(session_id))
    runtime.drain_commands()
    assert runtime._user_control.focused_surface == ControlSurfaceRef(session_id, "workflow")
    runtime.enqueue(ArchiveResult(session_id, operation_id="archive-op"))
    runtime.drain_commands()
    _supervisor.work["archive-op"]()
    assert outputs.archived == ["use me"]
    runtime.enqueue(PasteResult(session_id, "selected", "paste-op"))
    runtime.drain_commands()
    assert view.workflow_controller(session_id) is not None
    _supervisor.work["paste-op"]()
    runtime.drain_commands()
    assert view.workflow_controller(session_id) is controller
    assert outputs.pasted == ["selected"]
    assert view.output_results[-1].state == "dispatched_unconfirmed"
    assert runtime._workflow_module.has_foreground_workflow() is False
    assert runtime._user_control.focused_surface is None


def test_pinned_unconfirmed_paste_preserves_workflow_and_foreground() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    session_id = view.snapshots[-1].session_id
    controller = workflow(view, session_id)
    controller._snapshot = controller.snapshot.evolve(content="use me")
    runtime.enqueue(TogglePin(session_id))
    runtime.drain_commands()

    runtime.enqueue(PasteResult(session_id, operation_id="paste-op"))
    runtime.drain_commands()
    supervisor.work["paste-op"]()
    runtime.drain_commands()

    assert view.workflow_controller(session_id) is controller
    assert controller.snapshot.pinned is True
    assert runtime._workflow_module.has_foreground_workflow() is True
    assert outputs.pasted == ["use me"]
    assert view.output_results[-1].state == "dispatched_unconfirmed"


@pytest.mark.parametrize(
    "outcome",
    (
        PasteOutcome("failed", "not_dispatched", "not_required"),
        PasteOutcome("cancelled", "not_dispatched", "restored"),
        PasteOutcome("cleanup_failed", "not_dispatched", "failed"),
    ),
)
def test_non_dispatched_paste_completion_does_not_release_foreground(outcome) -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id

    runtime.enqueue(PasteOperationCompleted("paste-op", workflow_id, outcome))
    runtime.drain_commands()

    assert runtime._workflow_module.has_foreground_workflow() is True


def test_dispatched_voice_paste_closes_the_unpinned_workflow_before_the_next_shortcut() -> None:
    runtime, _view, _supervisor, _outputs, _listener = make_runtime(include_voice_input=True)
    workflow_id = "voice-workflow"
    runtime._workflow_module.create_voice_workflow(
        workflow_id,
        PasteTarget("hwnd:10", 42, "Notepad", "Untitled", 1),
    )

    runtime._result_output_module._operations.begin(OutputOperationIntent("paste-op", workflow_id, "paste", "voice text"))
    runtime.enqueue(PasteOperationCompleted(
        "paste-op",
        workflow_id,
        PasteOutcome("dispatched_unconfirmed", "dispatched_unconfirmed", "restored"),
    ))
    runtime.drain_commands()

    assert runtime._workflow_module.controller_for(workflow_id) is None
    assert runtime._workflow_module.has_foreground_workflow() is False


def test_dispatched_action_paste_allows_next_voice_shortcut_to_create_fresh_draft() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime(include_voice_input=True)
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id

    runtime._result_output_module._operations.begin(OutputOperationIntent("paste-op", workflow_id, "paste", "output"))
    runtime.enqueue(PasteOperationCompleted(
        "paste-op",
        workflow_id,
        PasteOutcome("dispatched_unconfirmed", "dispatched_unconfirmed", "restored"),
    ))
    runtime.drain_commands()

    assert runtime._workflow_module.controller_for(workflow_id) is not None
    assert runtime._workflow_module.has_foreground_workflow() is False
    assert runtime._user_control.focused_surface is None

    admission = runtime._workflow_module.admit_voice_capture(VoiceCaptureIntent("shortcut"))

    assert admission.kind == "create"
    assert admission.message == ""


def test_new_voice_workflow_is_an_editable_standby_draft_before_microphone_open() -> None:
    runtime, _view, _supervisor, _outputs, _listener = make_runtime()

    controller = runtime._workflow_module.create_voice_workflow(
        "standby-voice-workflow",
        None,
    )

    assert controller.snapshot.status is SessionStatus.VOICE_REVIEW
    assert controller.snapshot.status_text == ""
    assert controller.snapshot.available_actions == ("copy", "paste", "follow_up", "refine")
    assert controller.snapshot.result_completeness == "complete"


def test_refine_voice_draft_freezes_selection_before_submitting_provider_work() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    workflow_id = "voice-workflow"
    controller = runtime._workflow_module.create_voice_workflow(workflow_id, None)
    controller._snapshot = controller.snapshot.evolve(
        content="rough voice draft",
        voice_origin=VoiceOrigin(None, "rough voice draft", 4),
    )

    runtime.enqueue(RefineVoiceDraftInPlace(workflow_id, 4, 6, 11))
    runtime.drain_commands()

    invocation_id = controller.snapshot.active_invocation_id
    assert invocation_id is not None
    assert invocation_id in supervisor.work
    supervisor.work[invocation_id]()
    args, kwargs = view.execute_action.refinements[0]
    invocation = args[1]
    assert invocation.input_target.document == InputDocument("voice", "voice_draft", workflow_id=workflow_id)
    assert kwargs["target"].expected_revision == 4
    assert kwargs["target"].selection_start == 6
    assert kwargs["target"].selection_end == 11


def test_refine_voice_draft_without_selection_targets_the_whole_draft() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    workflow_id = "voice-workflow"
    controller = runtime._workflow_module.create_voice_workflow(workflow_id, None)
    controller._snapshot = controller.snapshot.evolve(
        content="whole draft",
        voice_origin=VoiceOrigin(None, "whole draft", 2),
    )

    runtime.enqueue(RefineVoiceDraftInPlace(workflow_id, 2, 5, 5))
    runtime.drain_commands()
    invocation_id = controller.snapshot.active_invocation_id
    assert invocation_id is not None
    supervisor.work[invocation_id]()

    args, kwargs = view.execute_action.refinements[0]
    assert args[1].input_target.document == InputDocument("whole draft", "voice_draft", workflow_id=workflow_id)
    assert (kwargs["target"].selection_start, kwargs["target"].selection_end) == (0, 11)


def test_refine_voice_draft_rejects_a_non_visible_workflow() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    workflow_id = "voice-workflow"
    controller = runtime._workflow_module.create_voice_workflow(workflow_id, None)
    controller._snapshot = controller.snapshot.evolve(
        content="voice draft",
        voice_origin=VoiceOrigin(None, "voice draft", 1),
    )
    record = runtime._workflow_module._records[workflow_id]
    runtime._workflow_module._records[workflow_id] = replace(record, presentation="headless")

    runtime.enqueue(RefineVoiceDraftInPlace(workflow_id, 1, 0, 5))
    runtime.drain_commands()

    assert view.execute_action.refinements == []
    assert supervisor.work == {}
    assert controller.snapshot.content == "voice draft"


@pytest.mark.parametrize(
    ("status", "expected_revision", "selection", "active_invocation_id"),
    (
        (SessionStatus.COMPLETED, 4, (0, 5), None),
        (SessionStatus.VOICE_REVIEW, 3, (0, 5), None),
        (SessionStatus.VOICE_REVIEW, 4, (5, 6), None),
        (SessionStatus.VOICE_REVIEW, 4, (0, 5), "already-active"),
    ),
)
def test_refine_voice_draft_rejects_invalid_or_stale_intent_without_provider_submission(
    status,
    expected_revision,
    selection,
    active_invocation_id,
) -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    workflow_id = "voice-workflow"
    controller = runtime._workflow_module.create_voice_workflow(workflow_id, None)
    controller._snapshot = controller.snapshot.evolve(
        status=status,
        content="voice draft",
        voice_origin=VoiceOrigin(None, "voice draft", 4),
        active_invocation_id=active_invocation_id,
    )

    runtime.enqueue(RefineVoiceDraftInPlace(workflow_id, expected_revision, *selection))
    runtime.drain_commands()

    assert view.execute_action.refinements == []
    assert supervisor.work == {}
    assert controller.snapshot.content == "voice draft"


def test_completion_for_non_foreground_workflow_does_not_release_current_foreground() -> None:
    runtime, view, _supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    old_workflow_id = view.snapshots[-1].session_id
    runtime.enqueue(TogglePin(old_workflow_id))
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    current_workflow_id = view.snapshots[-1].session_id

    runtime.enqueue(PasteOperationCompleted(
        "old-paste",
        old_workflow_id,
        PasteOutcome("dispatched_unconfirmed", "dispatched_unconfirmed", "restored"),
    ))
    runtime.drain_commands()

    assert runtime._workflow_module.has_foreground_workflow() is True
    assert runtime._workflow_module._foreground_id == current_workflow_id


def test_overlapping_paste_on_the_single_popup_is_rejected_without_cancelling_active_dispatch() -> None:
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    controller._snapshot = controller.snapshot.evolve(content="first")

    runtime.enqueue(PasteResult(workflow_id, operation_id="old-paste"))
    runtime.enqueue(PasteResult(workflow_id, operation_id="new-paste"))
    runtime.drain_commands()

    assert view.output_results[-1].operation_id == "new-paste"
    assert view.output_results[-1].state == "failed"
    assert "new-paste" not in supervisor.work
    assert runtime._result_output_module._operations.active_intent("old-paste", workflow_id, "paste") is not None
    assert [item.operation_id for item in runtime._user_control.interrupt_current().operations] == ["old-paste"]

    supervisor.work["old-paste"]()
    runtime.drain_commands()

    assert view.workflow_controller(workflow_id) is controller
    assert _outputs.pasted == ["first"]
    assert _outputs.clipboard_bits == b"\x00\xfforiginal\x00"
    assert [result.state for result in view.output_results if result.operation_id == "old-paste"] == [
        "pending", "dispatched_unconfirmed",
    ]


def test_late_paste_completion_does_not_release_popup_or_copy_into_new_paste() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    controller._snapshot = controller.snapshot.evolve(content="result")
    runtime.enqueue(PasteResult(workflow_id, operation_id="old-paste"))
    runtime.drain_commands()

    runtime.enqueue(PasteResult(workflow_id, operation_id="new-paste"))
    supervisor.work["old-paste"]()
    runtime.enqueue(PasteOperationCompleted(
        "old-paste", workflow_id, PasteOutcome("failed", "not_dispatched", "not_required")
    ))
    runtime.drain_commands()

    assert runtime._workflow_module.has_foreground_workflow()
    assert runtime._result_output_module._operations.active_intent("new-paste", workflow_id, "paste") is not None
    assert outputs.clipboard_bits == b"\x00\xfforiginal\x00"
    assert [result.state for result in view.output_results if result.operation_id == "old-paste"] == ["pending"]


def test_paste_registration_failure_recovers_frozen_popup_selection(monkeypatch) -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    controller._snapshot = controller.snapshot.evolve(content="whole result")
    module = runtime._result_output_module

    def fail_lease(_operation):
        raise RuntimeError("lease unavailable")

    monkeypatch.setattr(runtime._user_control, "begin", fail_lease)
    runtime.enqueue(PasteResult(workflow_id, text="selected portion", operation_id="failed-start"))
    runtime.drain_commands()

    assert not module._paste_operations.has_active()
    assert module._operations.active_intent("failed-start", workflow_id, "paste") is None
    assert "failed-start" not in supervisor.work
    assert outputs.clipboard_bits == b"selected portion"
    assert [result.state for result in view.output_results if result.operation_id == "failed-start"] == ["failed"]


def test_inline_submit_failure_keeps_original_clipboard() -> None:
    runtime, _view, supervisor, outputs, _listener = make_runtime()
    module = runtime._result_output_module

    def fail_submit(*args, **kwargs):
        raise RuntimeError("worker unavailable")

    supervisor.submit = fail_submit
    module.paste_inline("recognized text", PasteTarget("hwnd:1", 1, "Editor", "private", 1), "inline-1", "paste-1")
    runtime.drain_commands()

    assert not module._paste_operations.has_active()
    assert module._operations.active_intent("paste-1", "", "paste") is None
    assert outputs.clipboard_bits == b"\x00\xfforiginal\x00"


def test_old_popup_failure_cannot_copy_after_new_inline_paste_settles() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    module = runtime._result_output_module
    module._operations.begin(OutputOperationIntent("old-popup", workflow_id, "paste", "old result"))
    module.paste_inline("recognized text", PasteTarget("hwnd:1", 1, "Editor", "private", 1), "inline", "new-inline")
    supervisor.work["new-inline"]()
    runtime.drain_commands()

    runtime.enqueue(PasteOperationCompleted(
        "old-popup", workflow_id, PasteOutcome("failed", "not_dispatched", "not_required")
    ))
    runtime.drain_commands()

    assert view.output_results[-1].operation_id == "old-popup"
    assert view.output_results[-1].state == "failed"
    assert outputs.clipboard_bits == b"\x00\xfforiginal\x00"


def test_paste_captures_latest_target_when_operation_begins() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    session_id = view.snapshots[-1].session_id
    controller = workflow(view, session_id)
    controller._snapshot = controller.snapshot.evolve(content="use me")
    target_two = PasteTarget("hwnd:20", 84, "Writer", "Draft", 2)
    target_three = PasteTarget("hwnd:30", 126, "Mail", "Reply", 3)

    runtime.enqueue(ExternalForegroundChanged(target_two))
    runtime.enqueue(PasteResult(session_id, operation_id="paste-op"))
    runtime.drain_commands()
    runtime.enqueue(ExternalForegroundChanged(target_three))
    runtime.drain_commands()
    supervisor.work["paste-op"]()

    assert outputs.paste_targets == [target_two]
    assert view.paste_target_states[-1] == target_three


def test_targetless_voice_draft_uses_latest_target_when_paste_begins() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    workflow_id = view.snapshots[-1].session_id
    controller = workflow(view, workflow_id)
    controller._snapshot = controller.snapshot.evolve(
        content="dictated text",
        voice_origin=VoiceOrigin(None, "dictated text"),
    )

    runtime.enqueue(PasteResult(workflow_id, operation_id="paste-op"))
    runtime.drain_commands()
    supervisor.work["paste-op"]()

    assert outputs.paste_targets == [
        PasteTarget("hwnd:10", 42, "Notepad", "Untitled", 1)
    ]


def test_paste_without_target_fails_without_scheduling_keyboard_output() -> None:
    runtime, view, supervisor, outputs, _listener = make_runtime()
    runtime._result_output_module._paste_targets = PasteTargetCoordinator(view)
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    session_id = view.snapshots[-1].session_id
    controller = workflow(view, session_id)
    controller._snapshot = controller.snapshot.evolve(content="use me")

    runtime.enqueue(PasteResult(session_id, operation_id="paste-op"))
    runtime.drain_commands()

    assert "paste-op" not in supervisor.work
    assert outputs.pasted == []
    assert view.output_results[-1].state == "failed"
    assert view.output_results[-1].reason == "no_target_observed"
    assert outputs.copied == ["use me"]
    assert "Ctrl+V" in view.output_results[-1].error.message


@pytest.mark.parametrize(
    ("outcome", "expects_copy"),
    (
        (
            PasteOutcome(
                "failed",
                "not_dispatched",
                "restored",
                "target changed",
                "target_changed",
            ),
            True,
        ),
        (PasteOutcome("cancelled", "not_dispatched", "restored"), True),
        (
            PasteOutcome(
                "dispatched_unconfirmed",
                "dispatched_unconfirmed",
                "restored",
            ),
            False,
        ),
        (
            PasteOutcome(
                "cleanup_failed",
                "dispatched_unconfirmed",
                "failed",
                reason="clipboard_unavailable",
            ),
            False,
        ),
    ),
)
def test_paste_terminal_state_controls_clipboard_fallback(outcome, expects_copy) -> None:
    runtime, view, _supervisor, outputs, _listener = make_runtime()
    workflow_id = "workflow-fallback"
    intent = OutputOperationIntent("paste-fallback", workflow_id, "paste", "canonical result")
    runtime._result_output_module._operations.begin(intent)
    bits_before = outputs.clipboard_bits

    runtime.enqueue(PasteOperationCompleted(intent.operation_id, workflow_id, outcome))
    runtime.drain_commands()

    if expects_copy:
        assert outputs.copied == ["canonical result"]
        assert outputs.clipboard_bits == b"canonical result"
        terminal = view.output_results[-1]
        message = terminal.error.message if terminal.error is not None else terminal.message
        assert "Ctrl+V" in message
    else:
        assert outputs.copied == []
        assert outputs.clipboard_bits == bits_before


def test_failed_paste_fallback_copy_failure_settles_with_clipboard_reason() -> None:
    runtime, view, _supervisor, outputs, _listener = make_runtime()
    outputs.copy_error = OSError("clipboard busy")
    intent = OutputOperationIntent("paste-copy-failed", "workflow", "paste", "result")
    runtime._result_output_module._operations.begin(intent)

    runtime.enqueue(PasteOperationCompleted(
        intent.operation_id,
        intent.workflow_id,
        PasteOutcome(
            "failed",
            "not_dispatched",
            "restored",
            "target changed",
            "target_changed",
        ),
    ))
    runtime.drain_commands()

    assert view.output_results[-1].state == "failed"
    assert view.output_results[-1].reason == "target_changed"
    assert view.output_results[-1].recovery_reason == "clipboard_unavailable"
    assert outputs.clipboard_bits == b"\x00\xfforiginal\x00"


def test_clipboard_recovery_dispatch_preserves_binding_and_rejects_duplicate_and_expired_intents():
    from ClipAI.core.commands import UseWorkflowClipboard, ExpireInputRecovery
    from ClipAI.core.models import PreparedInput, SelectionCaptureOutcome

    runtime, view, supervisor, _, _ = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    controller = workflow(view, view.snapshots[-1].session_id)
    first_id = controller.snapshot.active_invocation_id
    supervisor.work[first_id]()
    invocation = view.execute_action.invocations[-1]
    resolved = view.execute_action.actions[-1]
    original_binding = view.execute_action.bindings[-1]
    controller.await_input_choice(invocation, resolved, PreparedInput(
        clipboard_text_document=InputDocument("frozen", "clipboard"),
        selection_outcome=SelectionCaptureOutcome(reason="unsupported"),
    ))
    recovery = controller.snapshot.input_recovery
    runtime.enqueue(SelectProviderModel("openai", "new-model"))
    runtime.drain_commands()
    command = UseWorkflowClipboard(controller.snapshot.session_id, recovery.recovery_id)
    runtime.enqueue(command)
    runtime.enqueue(command)
    runtime.enqueue(ExpireInputRecovery(command.workflow_id, command.recovery_id))
    runtime.drain_commands()
    next_id = controller.snapshot.active_invocation_id
    assert next_id is not None and next_id != first_id
    supervisor.work[next_id]()
    assert len(view.execute_action.invocations) == 2
    assert view.execute_action.invocations[-1].input_target.document.text == "frozen"
    assert view.execute_action.bindings[-1] is original_binding
    assert controller.snapshot.status is SessionStatus.PREPARING_REQUEST


def test_unfocused_input_recovery_expiry_closes_only_matching_workflow():
    from ClipAI.core.commands import ExpireInputRecovery
    from ClipAI.core.models import PreparedInput, SelectionCaptureOutcome

    runtime, view, supervisor, _, _ = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    controller = workflow(view, view.snapshots[-1].session_id)
    supervisor.work[controller.snapshot.active_invocation_id]()
    controller.await_input_choice(view.execute_action.invocations[-1], view.execute_action.actions[-1], PreparedInput(selection_outcome=SelectionCaptureOutcome(reason="unsupported")))
    recovery = controller.snapshot.input_recovery
    runtime.enqueue(ExpireInputRecovery(controller.snapshot.session_id, "old"))
    runtime.drain_commands()
    assert controller.snapshot.status is SessionStatus.AWAITING_INPUT_CHOICE
    runtime.enqueue(ExpireInputRecovery(controller.snapshot.session_id, recovery.recovery_id))
    runtime.drain_commands()
    assert controller.snapshot.status is SessionStatus.CLOSED


@pytest.mark.parametrize("source", ["selection", "clipboard"])
def test_panel_question_admission_uses_frozen_source_without_capture_or_provider(source):
    from ClipAI.core.models import InputTarget
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    transitions = []
    admission = runtime._workflow_module.open_contextual_question(
        input_target=InputTarget("external_text", InputDocument("frozen panel text", source)),
        before_first_projection=transitions.append,
    )
    assert admission.accepted
    controller = runtime._workflow_module.controller_for(admission.workflow_id)
    assert controller.snapshot.status is SessionStatus.CONTEXT_QUESTION
    assert controller.snapshot.contextual_source_text == "frozen panel text"
    assert controller.snapshot.contextual_source_kind == source
    assert controller.snapshot.active_invocation_id is None
    assert supervisor.work == {}
    assert view.execute_action.follow_ups == []
    assert transitions == [admission.workflow_id]
    runtime.enqueue(SubmitContextualQuestion(admission.workflow_id, "Why?"))
    runtime.drain_commands()
    invocation_id = controller.snapshot.active_invocation_id
    supervisor.work[invocation_id]()
    continuation = view.execute_action.follow_ups[-1][0][0]
    assert continuation.question == "Why?"
    request = continuation.build_request(default_system_prompt="", action_system_prompt=lambda: "", model="model", default_temperature=0.2)
    assert request.messages[1].content == "<source_context>\nfrozen panel text\n</source_context>"


@pytest.mark.parametrize("image_only", [False, True])
def test_panel_question_rejects_invalid_source_before_surface_handoff(image_only):
    from ClipAI.core.models import ImageContent, InputTarget
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    transitions = []
    admission = runtime._workflow_module.open_contextual_question(
        input_target=InputTarget("external_text", InputDocument("", "clipboard", image=ImageContent(b"image", "image/png")) if image_only else InputDocument("x" * 40_001, "selection")),
        before_first_projection=transitions.append,
    )
    assert not admission.accepted
    assert transitions == []
    assert supervisor.work == {}
    assert view.execute_action.follow_ups == []


def test_panel_question_on_existing_result_preserves_workflow_and_source_identity():
    from ClipAI.core.models import InputTarget
    runtime, view, supervisor, _outputs, _listener = make_runtime()
    runtime.enqueue(StartAction("a", "short"))
    runtime.drain_commands()
    controller = workflow(view, view.snapshots[-1].session_id)
    invocation_id = controller.snapshot.active_invocation_id
    supervisor.work[invocation_id]()
    invocation = view.execute_action.invocations[-1]
    controller.complete(invocation, view.actions.resolve("a", "short"), InputDocument("source", "selection"), "answer", ("follow_up",))
    workflow_id = controller.snapshot.session_id
    target = InputTarget("workflow_result", InputDocument("answer", "workflow_result", workflow_id, controller.snapshot.steps[-1].step_id))
    before = controller.snapshot.question_composer_revision
    tasks_before = set(supervisor.work)
    transitions = []
    admission = runtime._workflow_module.open_contextual_question(input_target=target, before_first_projection=transitions.append)
    assert admission.workflow_id == workflow_id
    assert controller.snapshot.question_composer_revision == before + 1
    assert controller.snapshot.steps[-1].result_text == "answer"
    assert set(supervisor.work) == tasks_before
    assert transitions == [workflow_id]
    stale = InputTarget("workflow_result", InputDocument("stale", "workflow_result", "missing-workflow", "missing-step"))
    assert not runtime._workflow_module.open_contextual_question(input_target=stale, before_first_projection=transitions.append).accepted
    assert transitions == [workflow_id]


@pytest.mark.parametrize("case", [
    "direct", "uia_fixture", "uia_line", "uia_browser_panel", "notepad", "other_editor", "native_unconfirmed", "needs_review", "unverified", "other_window", "changed", "clipboard", "risk", "mismatch", "filtered",
    "paragraph", "internal_break",
    "disabled", "long", "menu", "cancel", "failed", "empty", "truncated", "repeat", "late", "provider_error",
    "panel_once", "panel_switched", "panel_handoff_failed",
])
def test_english_direct_shortcut_pipeline(monkeypatch, case):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from ClipAI.app.config_loader import load_config_bundle
    from ClipAI.core.commands import SetEnglishDirectPaste, WorkflowStepAccepted
    from ClipAI.core.models import (
        DirectPastePreparation, LLMCompleted, LLMResult, SelectionCaptureOutcome, SelectionCaptureRequest, SelectionSource, DirectSelection,
    )
    from ClipAI.platform.hotkey import create_hotkey_dispatcher
    from ClipAI.services.execute_action import ActionExecutor
    from ClipAI.services.input_resolver import InputResolver
    from ClipAI.services.prompt_builder import PromptBuilder
    from ClipAI.services.result_processor import ResultProcessor

    bundle = load_config_bundle()
    panel = case.startswith("panel_") or case == "uia_browser_panel"
    prefs = UserPreferencesCoordinator(GuidanceStore(UserPreferences(english_direct_paste=case != "disabled" and not panel)))
    notifier = Notifier()
    runtime, view, supervisor, outputs, _ = make_runtime(
        config_bundle=bundle, guidance_preferences=prefs, notifier=notifier,
    )
    app = {"other_window": "Other", "notepad": "Notepad", "native_unconfirmed": "Notepad", "other_editor": "AnotherEditor"}.get(case, "WINWORD")
    if case in {"paragraph", "internal_break"}:
        app = "Notepad"
    if panel:
        app = "Notepad"
    if case in {"uia_fixture", "uia_line", "uia_browser_panel"}:
        app = {"uia_fixture": "SyntheticEditor", "uia_line": "LINE", "uia_browser_panel": "Browser"}[case]
    target = PasteTarget("hwnd:20", 20, app, "", 2, external_focus_epoch=2)
    runtime.enqueue(ExternalForegroundChanged(target))
    source = SelectionSource(target.external_ref, "hwnd:21")
    phrase = "我同意。" if case == "risk" else "早安。"
    if case == "notepad":
        phrase = "今天早上很高興見到你。"
    if case in {"paragraph", "internal_break"}:
        phrase = "早安。\r" if case == "paragraph" else "早\r安。"
    if case in {"uia_line", "uia_browser_panel"}:
        phrase = "synthetic morning greeting"
    proof = DirectSelection(
        source, "test", "doc", 3, 3 + len(phrase), phrase, app.casefold(),
        document_fingerprint=b"verified-digest" if case in {"notepad", "other_editor", "paragraph", "internal_break", "uia_line", "uia_browser_panel"} else b"",
        method=("uia_selection" if case in {"uia_line", "uia_browser_panel"} else
                "uia_fixture" if case == "uia_fixture" else ("word_range" if app == "WINWORD" else "native_edit")),
    )
    capture = Mock(return_value=(
        SelectionCaptureOutcome(status="none") if case == "clipboard"
        else SelectionCaptureOutcome(status="unknown", reason="uia_unsupported")
        if case in {"notepad", "other_editor", "native_unconfirmed"}
        else SelectionCaptureOutcome(text=phrase, status="selected")
    ))
    selection = Mock(
        begin_capture=lambda _target: SelectionCaptureRequest("capture", source),
        capture=capture,
    )
    resolver = InputResolver(Mock(read_image=lambda: None, read_text=lambda: "舊剪貼簿"), selection)
    module = runtime._workflow_module
    module._read_direct_selection = None if case == "unverified" else Mock(return_value=None if case == "other_window" else proof)
    if case == "uia_fixture":
        coordinator = runtime._result_output_module._paste_operations

        def dispatch_fixture(captured, request, cancellation, owns):
            assert captured == proof and owns()
            return coordinator._dispatcher.dispatch(request.operation_id, request.target, cancellation)

        coordinator._uia_fixture_dispatch = dispatch_fixture
    module._input_resolver = resolver
    module._execute_action = ActionExecutor(
        input_resolver=resolver,
        prompt_builder=PromptBuilder(bundle.app.system_prompt, bundle.output_profiles),
        result_processor=ResultProcessor(bundle.output_profiles),
        default_temperature=bundle.app.temperature,
    )

    async def complete(_provider, request, _token, *, stream):
        if case == "provider_error":
            raise InputError("Provider failed")
        if case in {"notepad", "other_editor"}:
            capture.assert_not_called()
            assert phrase in request.messages[-1].content
            assert "舊剪貼簿" not in request.messages[-1].content
        assert case != "native_unconfirmed"
        result = {"notepad": "Nice to see you this morning.", "empty": "", "mismatch": "Good morning.\nMore", "filtered": "Good morning.\nInput: extra"}.get(case, "Good morning.")
        yield LLMCompleted(LLMResult(result, "fake", request.model, "length" if case == "truncated" else "stop"))

    monkeypatch.setattr(FakeProvider, "execute", complete)
    if panel:
        runtime.drain_commands()
        module.start_action(
            "translate_to_english", "short", direct=True, admission_origin="entry_panel",
            input_target=InputTarget(
                "external_text", InputDocument(phrase, "selection"),
                SelectionCaptureRequest("capture", source), DirectPastePreparation(proof),
            ),
            before_first_projection=(lambda _workflow_id: case != "panel_handoff_failed"),
        )
        assert not prefs.english_direct_paste
        module._read_direct_selection.assert_not_called()
        runtime.enqueue(ExternalForegroundChanged(replace(
            target, observation_sequence=3, external_focus_epoch=3 if case == "panel_switched" else 2,
        )))
    elif case == "menu":
        runtime.enqueue(StartAction("translate_to_english", "short"))
    elif case == "notepad":
        runtime._settle_editor_focus = lambda original, token: original == source and not token.is_cancelled
        runtime._editor_is_current = lambda original: original == source
        runtime.enqueue(ShortcutPressInvoked(ShortcutPressId(1), "translate_to_english", "short", editor_source=source))
        runtime.drain_commands()
        assert not module.foreground_workflow_id
        # The first completion arrives after the second press has taken ownership.
        runtime.enqueue(ShortcutPressInvoked(ShortcutPressId(2), "translate_to_english", "short", editor_source=source))
        supervisor.work["editor-focus:1"]()
        runtime.drain_commands()
        assert not module.foreground_workflow_id
        supervisor.work["editor-focus:2"]()
    elif case == "long":
        runtime.enqueue(ShortcutPressInvoked(ShortcutPressId(1), "translate_to_english", "long"))
    else:
        dispatcher = create_hotkey_dispatcher(
            bundle.shortcuts.hotkey_map(), runtime.enqueue, modifier_mode=bundle.app.modifier_mode,
            timer_factory=lambda *_args: SimpleNamespace(start=lambda: None, cancel=lambda: None),
        )
        keys = (SimpleNamespace(name="ctrl_l"), SimpleNamespace(name="alt_l"), SimpleNamespace(char="2", vk=0x32))
        for key in keys:
            dispatcher.on_press(key)
        for key in reversed(keys):
            dispatcher.on_release(key)
    runtime.drain_commands()
    workflow_id = module.foreground_workflow_id
    controller = workflow(view, workflow_id)
    step_id = controller.snapshot.active_invocation_id
    if case == "changed":
        runtime.enqueue(ExternalForegroundChanged(replace(target, observation_sequence=3)))
    if case == "direct":
        runtime.enqueue(SetEnglishDirectPaste(False, "toggle"))
        runtime.drain_commands()
        supervisor.work["english-direct-paste:toggle"]()
        runtime.drain_commands()
        assert not prefs.english_direct_paste
    if case == "late":
        runtime.enqueue(CloseSession(workflow_id))
        runtime.drain_commands()
    supervisor.work[step_id]()
    runtime.drain_commands()
    paste = runtime._result_output_module._paste_operations
    if case == "native_unconfirmed":
        assert controller.snapshot.status == SessionStatus.AWAITING_INPUT_CHOICE
        assert controller.snapshot.input_recovery.clipboard_document.text == "舊剪貼簿"
        assert paste.active is None and not outputs.pasted
        return
    if case in {"empty", "truncated", "late", "provider_error"}:
        assert paste.active is None and not outputs.pasted
        if case != "late":
            assert controller.snapshot.status == SessionStatus.FAILED
        return
    if case in {"long", "disabled", "menu"}:
        assert not view.attentions and view.snapshots[-1].content == "Good morning."
        assert not view.snapshots[-1].output_preview_reason
        module._read_direct_selection.assert_not_called()
        assert paste.active is None
        return
    if case in {"unverified", "other_window", "changed", "clipboard", "risk", "mismatch", "filtered", "internal_break", "panel_switched", "panel_handoff_failed"}:
        assert paste.active is None and "預覽" in view.attentions[-1].message
        assert view.snapshots[-1].output_preview_reason == view.attentions[-1].message
        assert view.snapshots[-1].content.startswith("Good morning.")
        return
    assert not view.snapshots and paste.active.target.direct_selection == proof
    request = paste.active
    if case == "needs_review":
        from ClipAI.core.commands import PasteOperationCompleted
        from ClipAI.core.models import PasteOutcome

        runtime.enqueue(PasteOperationCompleted(
            request.operation_id, workflow_id,
            PasteOutcome("dispatched_unconfirmed", "dispatched_unconfirmed", "not_required",
                         "Check the original field.", needs_review=True),
            request.origin,
        ))
        runtime.drain_commands()
        assert view.snapshots[-1].output_preview_reason == "Check the original field."
        assert view.snapshots[-1].content == "Good morning."
        assert not outputs.pasted and not outputs.copied
        return
    if case == "cancel":
        paste.request_cancel(request.operation_id)
    elif case == "failed":
        paste.fail_to_start(request.operation_id, RuntimeError("原選取範圍已變更。"))
    elif case == "repeat":
        runtime.enqueue(WorkflowStepAccepted(workflow_id, step_id))
        runtime.drain_commands()
        assert paste.active is request
    supervisor.work[request.operation_id]()
    runtime.drain_commands()
    assert outputs.copied == []
    if case == "failed":
        assert not outputs.pasted and "已變更" in view.attentions[-1].message
    elif case == "cancel":
        assert not outputs.pasted
    else:
        expected = {"notepad": "Nice to see you this morning.", "paragraph": "Good morning.\n"}
        assert outputs.pasted == [expected.get(case, "Good morning.")] and not view.snapshots
        assert notifier.messages == []


@pytest.mark.parametrize(("action_id", "press"), [
    ("translate_to_english", "short"), ("translate_to_english", "long"),
    ("translate_to_traditional_chinese", "short"), ("translate_to_traditional_chinese", "long"),
    ("shorten_content", "short"), ("shorten_content", "long"),
    ("personal_style_informal", "short"), ("personal_style_oral", "short"),
    ("personal_style_presentation", "short"),
    ("intent_preserving_dictation_editor", "short"), ("intent_preserving_dictation_editor", "long"),
    ("extract_screenshot_text", "short"), ("extract_screenshot_text", "long"),
    ("english_companion", "short"), ("reading_friction", "short"),
])
def test_configured_shortcuts_request_the_saved_direct_output_only_for_supported_actions(monkeypatch, action_id, press):
    from unittest.mock import Mock
    from ClipAI.app.config_loader import load_config_bundle
    from ClipAI.core.models import DIRECT_OUTPUT_ACTIONS

    action = EntryActionRef(action_id, press)
    prefs = UserPreferencesCoordinator(GuidanceStore(UserPreferences(
        english_direct_paste=True,
        direct_replacement_actions=frozenset({action}),
    )))
    runtime, *_ = make_runtime(config_bundle=load_config_bundle(), guidance_preferences=prefs)
    start = Mock()
    monkeypatch.setattr(runtime._workflow_module, "start_action", start)
    runtime.enqueue(ShortcutPressInvoked(ShortcutPressId(1), action_id, press))
    runtime.drain_commands()
    assert start.call_args.args == (action_id, press)
    assert start.call_args.kwargs["direct"] is (action in DIRECT_OUTPUT_ACTIONS)
