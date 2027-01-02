from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import os
import uuid

from ClipAI.app.config_schema import ConfigBundle
from ClipAI.app.application_paths import resolve_runtime_file
from ClipAI.app.language_pack_bootstrap import ActionLanguageBootstrapResult
from ClipAI.core.errors import ConfigError, PasteFailure
from ClipAI.core.application_paths import ApplicationPaths
from ClipAI.app.provider_configuration import AppProviderConfigurationBackend, build_provider_snapshot
from ClipAI.app.provider_execution import ProviderExecutionModule
from ClipAI.app.readiness import assess_provider_readiness
from ClipAI.app.runtime import AppRuntime
from ClipAI.app.runtime_activity import RuntimeActivityTracker
from ClipAI.core.models import DirectSelection, SelectionSource
from ClipAI.platform.native_edit_paste import NativeEditPaste
from ClipAI.platform.uia_selection_paste import UiaSelectionPaste
from ClipAI.platform.window_focus import process_executable_name
from ClipAI.platform.word_paste import VERIFIED_WORD_BUILDS, WordRangePaste
from ClipAI.app.runtime_outputs import ResultOutputRuntimeModule
from ClipAI.app.runtime_entry_panel import EntryPanelRuntimeModule
from ClipAI.app.recent_action_persistence import RecentActionPersistence
from ClipAI.app.runtime_provider_configuration import ProviderConfigurationRuntimeModule
from ClipAI.app.runtime_shortcut_guide import ShortcutGuideRuntimeModule
from ClipAI.app.runtime_action_feedback import ActionFeedbackRuntimeModule
from ClipAI.app.runtime_user_preferences import UserPreferencesRuntimeModule
from ClipAI.app.runtime_action_language import ActionLanguageRuntimeModule
from ClipAI.app.runtime_voice_input import VoiceInputRuntimeModule
from ClipAI.app.inline_dictation import InlineDictationCoordinator
from ClipAI.app.managed_update_composition import ManagedUpdateRuntimeConfiguration, build_managed_update_runtime
from ClipAI.app.owned_processes import AppOwnedProcessRegistry
from ClipAI.app.runtime_workflows import WorkflowRuntimeModule
from ClipAI.app.speech_execution import SupervisedSpeechResultSink
from ClipAI.core.commands import ShortcutDirectOrigin
from ClipAI.core.models import DIRECT_OUTPUT_ACTIONS, OCR_INSERTION_ACTIONS
from ClipAI.platform.selection_uia import capture_windows_source
from ClipAI.core.commands import DisableVoiceInput, ExportDiagnostics, ExternalForegroundChanged, OpenAbout, OpenPersonalStyles, OpenProviderSettings, OpenShortcutGuide, OpenVoicePermissionSettings, OpenVoiceSetup, ResetFirstUseHints, SelectActionLanguagePack, SetAutomaticSpeechPaused, SetFirstUseHintsEnabled, SetSpeechSpeed, SetVoiceLanguage, ShortcutInputEvent, ShutdownApplication, VoiceDisablePreferenceSaved, VoiceEngineEventReceived, VoiceLanguagePreferenceSaved, VoicePreferenceSaved
from ClipAI.core.commands import InlineDictationRefineSettled
from ClipAI.core.commands import SetInlineInputMode, SetPopupOpacity
from ClipAI.core.models import ModelSelectionState, ProviderSelectionState
from ClipAI.app.task_supervisor import TaskSupervisor
from ClipAI.core.ports import LLMProvider, ShortcutInput
from ClipAI.platform.clipboard import SystemClipboard
from ClipAI.platform.action_feedback import JsonlActionFeedbackStore
from ClipAI.platform.user_preferences import JsonUserPreferencesStore
from ClipAI.platform.personal_styles import JsonPersonalStyleStore, Utf8PersonalStyleFileReader
from ClipAI.platform.hotkey import register_hotkeys_with_long_press
from ClipAI.platform.editor_focus import settle_editor_focus
from ClipAI.platform.selection import SystemSelectionCaptureAdapter
from ClipAI.platform.filesystem import JsonlArchiveStore
from ClipAI.platform.dotenv_preferences import DotenvModelPreferenceStore
from ClipAI.platform.display import WindowsDisplayMetricsReader
from ClipAI.platform.speech import EdgeSpeechOutput
from ClipAI.platform.keyboard import SystemKeyboardOutput
from ClipAI.platform.external_window import SystemExternalWindowActivator
from ClipAI.platform.recent_actions import JsonRecentActionStore
from ClipAI.platform.native_window import WindowsNativeWindowSurface
from ClipAI.platform.pointer_input import WindowsPointerPressReader
from ClipAI.platform.keyboard_state import windows_key_is_pressed
from ClipAI.platform.window_focus import WindowsForegroundWindowMonitor
from ClipAI.platform.browser_speech import WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS, WEBVIEW2_SPEECH_CETO_FALLBACK_ARGUMENT, BrowserSpeechWebView2Engine, find_webview2_runtime_for_major
from ClipAI.platform.voice_permissions import open_microphone_privacy_settings
from ClipAI.providers.fake import FakeProvider
from ClipAI.providers.gateway import OpenAICompatibleGatewayProvider
from ClipAI.providers.anthropic import AnthropicProvider
from ClipAI.providers.gemini import GeminiProvider
from ClipAI.providers.http_transport import HttpTransport, HttpxAsyncTransport
from ClipAI.providers.openai import OpenAIProvider
from ClipAI.providers.settings import ProviderCredential
from ClipAI.services.execute_action import ActionExecutor
from ClipAI.services.entry_panel import EntryPanelCoordinator
from ClipAI.services.recent_actions import RecentActionHistory
from ClipAI.services.clipboard_transaction import ClipboardTransactionCoordinator
from ClipAI.services.action_feedback import ActionFeedbackService
from ClipAI.services.action_language_selection import ActionLanguageSelectionCoordinator
from ClipAI.services.user_preferences import UserPreferencesCoordinator
from ClipAI.services.personal_styles import PersonalStyleCoordinator
from ClipAI.services.provider_binding import ProviderRuntimeSnapshot
from ClipAI.services.provider_configuration import ProviderConfigurationCoordinator
from ClipAI.services.input_resolver import InputResolver
from ClipAI.services.output_actions import OutputActions
from ClipAI.services.paste_target import PasteTargetCoordinator
from ClipAI.services.paste_operation import PasteOperationCoordinator
from ClipAI.services.operation_lifecycle import OperationLifecycleCoordinator
from ClipAI.services.result_router import ResultRouter
from ClipAI.services.shortcut_guide import ShortcutGuideCatalog, ShortcutGuideCoordinator
from ClipAI.services.speech_coordinator import SpeechCoordinator, SpeechVoiceSelector
from ClipAI.services.selection_capture import SelectionCaptureCoordinator
from ClipAI.platform.selection_uia import WindowsSelectionProbe
from ClipAI.services.user_control import UserControlCoordinator
from ClipAI.services.voice_input import VoiceInputController
from ClipAI.services.prompt_builder import PromptBuilder
from ClipAI.services.result_processor import ResultProcessor
from ClipAI.ui.popup_layout import PopupLayoutPolicy
from ClipAI.ui.result_dialog import ResultDialogPresenter
from ClipAI.ui.tray import TrayController
from ClipAI.app.runtime_personal_styles import PersonalStyleRuntimeModule
from ClipAI.support.logging_setup import configure_logging
from ClipAI.support.diagnostics import SafeDiagnosticsExporter
from ClipAI.support.diagnostics import IncidentReporter
from ClipAI.core.voice import VoiceDisableId, VoiceLanguage, VoiceLanguageChangeId, VoiceSetupId


def build_runtime(
    configuration: ConfigBundle | ActionLanguageBootstrapResult,
    *,
    paths: ApplicationPaths,
    managed_update: ManagedUpdateRuntimeConfiguration | None = None,
) -> AppRuntime:
    bootstrap = (
        configuration
        if isinstance(configuration, ActionLanguageBootstrapResult)
        else None
    )
    bundle = bootstrap.bundle if bootstrap is not None else configuration
    log_path = resolve_runtime_file(bundle.logging.file_path, paths.logs_root, "logs")
    configure_logging(replace(bundle.logging, file_path=str(log_path)))
    application_version = _application_version()
    settings_store = DotenvModelPreferenceStore(paths.secrets_file)
    provider_transport = HttpxAsyncTransport()
    provider_execution = ProviderExecutionModule(provider_transport)
    snapshot = build_provider_snapshot(bundle, os.environ, provider_transport)
    provider_backend = AppProviderConfigurationBackend(
        bundle,
        settings_store,
        lambda: dict(os.environ),
        provider_transport,
    )
    provider_configuration = ProviderConfigurationCoordinator(snapshot, provider_backend)
    active_binding = next(item for item in snapshot.bindings if item.provider_id == snapshot.active_provider)
    active_option = next(item for item in snapshot.options if item.provider_id == snapshot.active_provider)
    credential = _credential_for(bundle, snapshot.active_provider)
    provider, model = active_binding.provider, active_binding.model
    readiness_issues = active_binding.readiness_issues
    available_models = active_option.available_models
    clipboard = SystemClipboard()
    speech_available = bundle.tts.enabled and bool(bundle.tts.voice)
    user_preferences = UserPreferencesCoordinator(
        JsonUserPreferencesStore(paths.state_file("user_preferences.json")),
        base_speech_rate=bundle.tts.rate,
        speech_available=speech_available,
    )
    personal_styles = PersonalStyleCoordinator(
        JsonPersonalStyleStore(paths.state_file("personal_styles.json")),
        Utf8PersonalStyleFileReader(),
    )
    runtime_holder: list[AppRuntime] = []
    enqueue = lambda command: runtime_holder[0].enqueue(command)
    voice_controller = VoiceInputController(
        enabled=user_preferences.voice_preferences.enabled,
        language=VoiceLanguage(user_preferences.voice_preferences.language),
    )
    tray = TrayController(
        lambda: runtime_holder[0].enqueue(ShutdownApplication()),
        lambda: runtime_holder[0].enqueue(ExportDiagnostics()),
        lambda: runtime_holder[0].show_last_error(),
        model_selection=ModelSelectionState(snapshot.active_provider, available_models, model),
        provider_selection=ProviderSelectionState(snapshot.options, snapshot.active_provider),
        on_open_provider_settings=lambda: runtime_holder[0].enqueue(OpenProviderSettings()),
        on_open_shortcut_guide=lambda: runtime_holder[0].enqueue(OpenShortcutGuide(uuid.uuid4().hex)),
        on_open_personal_styles=lambda: runtime_holder[0].enqueue(OpenPersonalStyles()),
        action_language_selection=(bootstrap.state if bootstrap is not None else None),
        on_select_action_language=(
            lambda pack_id: runtime_holder[0].enqueue(
                SelectActionLanguagePack(pack_id, uuid.uuid4().hex)
            )
            if bootstrap is not None
            else None
        ),
        guidance_preferences=user_preferences.guidance_preferences,
        on_set_first_use_hints=lambda enabled: runtime_holder[0].enqueue(SetFirstUseHintsEnabled(enabled, uuid.uuid4().hex)),
        on_reset_first_use_hints=lambda: runtime_holder[0].enqueue(ResetFirstUseHints(uuid.uuid4().hex)),
        speech_speed=user_preferences.speech_speed_state,
        on_set_automatic_pause=(
            (lambda paused: enqueue(SetAutomaticSpeechPaused(paused))) if speech_available else None
        ),
        on_set_speech_speed=lambda speed: runtime_holder[0].enqueue(SetSpeechSpeed(speed, uuid.uuid4().hex)),
        voice=voice_controller.projection,
        on_enable_voice=lambda: runtime_holder[0].enqueue(OpenVoiceSetup()),
        on_disable_voice=lambda: runtime_holder[0].enqueue(DisableVoiceInput(VoiceDisableId(uuid.uuid4().hex))),
        on_set_voice_language=lambda language: runtime_holder[0].enqueue(SetVoiceLanguage(language)),
        inline_input_mode=user_preferences.inline_input_mode_state,
        popup_opacity=user_preferences.popup_opacity_state,
        on_set_popup_opacity=lambda percent: runtime_holder[0].enqueue(SetPopupOpacity(percent, uuid.uuid4().hex)),
        on_set_inline_input_mode=lambda mode: runtime_holder[0].enqueue(SetInlineInputMode(mode, uuid.uuid4().hex)),
        on_manage_voice_permission=lambda: runtime_holder[0].enqueue(OpenVoicePermissionSettings()),
        on_open_about=lambda: runtime_holder[0].enqueue(OpenAbout()),
        application_version=application_version,
    )
    operation_tracker = OperationLifecycleCoordinator(tray, ready=not readiness_issues)
    native_window_surface = WindowsNativeWindowSurface()
    native_window_surface.set_process_taskbar_identity("ClipAI.Desktop")
    activity = RuntimeActivityTracker()
    view = ResultDialogPresenter(
        runtime_activity=activity,
        result_popup_standby=bundle.app.result_popup_standby,
        popup_opacity=user_preferences.popup_opacity_state,
        speech_speed=user_preferences.speech_speed_state,
        display_metrics=WindowsDisplayMetricsReader(),
        layout_policy=PopupLayoutPolicy(),
        pointer_press_reader=WindowsPointerPressReader(),
        key_state_reader=windows_key_is_pressed,
        native_window_surface=native_window_surface,
        focus_transition_diagnostics=bundle.logging.diagnostics.enabled("focus_transitions"),
        voice_projection=voice_controller.projection,
        application_version=application_version,
    )
    diagnostics_exporter = SafeDiagnosticsExporter(
        metadata={
            "version": application_version,
            "schema_versions": {
                "config": bundle.schema_versions.app,
                "actions": bundle.schema_versions.actions,
                "shortcuts": bundle.schema_versions.shortcuts,
                "output_profiles": bundle.schema_versions.output_profiles,
            },
            "provider": snapshot.active_provider,
            "model": model,
            "ready": not readiness_issues,
            "readiness_codes": [issue.code for issue in readiness_issues],
            "tts_enabled": bundle.tts.enabled,
            "voice_input_backend": bundle.voice_input.backend,
            "voice_input_webview2_runtime_major": bundle.voice_input.webview2_runtime_major,
            "logging_enabled": bundle.logging.enabled,
            "action_language_pack": bundle.action_language.identity.pack_id,
            "action_language_pack_version": bundle.action_language.identity.pack_version,
            "action_language_locale": bundle.action_language.identity.locale,
            "action_language_diagnostics": (
                list(bootstrap.diagnostic_codes) if bootstrap is not None else []
            ),
        },
        log_path=log_path,
        output_dir=paths.diagnostics_root,
        sensitive_values=((credential.value,) if credential and credential.value else ()),
    )
    speech = (
        EdgeSpeechOutput(voice=bundle.tts.voice, rate=bundle.tts.rate, volume=bundle.tts.volume)
        if speech_available
        else None
    )
    clipboard_transactions = ClipboardTransactionCoordinator(clipboard)
    selection_probe = WindowsSelectionProbe(standby=bundle.app.selection_uia_standby)
    selection_reader = SelectionCaptureCoordinator(
        clipboard_transactions,
        SystemSelectionCaptureAdapter(),
        selection_probe,
    )
    voice_selector = SpeechVoiceSelector(
        bundle.tts.english_voice,
        japanese_voice=bundle.tts.japanese_voice,
    )
    speech_coordinator = (
        SpeechCoordinator(
            clipboard=clipboard,
            selection_reader=selection_reader,
            speech=speech,
            voice_selector=voice_selector,
            operation_tracker=operation_tracker,
            speech_rate=user_preferences.current_speech_rate,
            learning_rate=user_preferences.current_learning_rate,
        )
        if speech is not None
        else None
    )
    output_actions = OutputActions(
        clipboard=clipboard_transactions,
        archive=JsonlArchiveStore(paths.state_file("archive.jsonl")),
    )
    word = WordRangePaste(VERIFIED_WORD_BUILDS)
    native_edit = NativeEditPaste()
    keyboard_output = SystemKeyboardOutput()
    uia_edit = UiaSelectionPaste(selection_probe, keyboard_output)
    fixture_pid = os.environ.get("CLIPAI_TEST_UNDO_EDITOR_PID", "")
    from ClipAI.platform import uia_fixture_paste
    fixture = None
    uia_fixture_paste.trial_diagnostics_enabled = bool(fixture_pid)
    if fixture_pid.isdecimal() and int(fixture_pid) > 0:
        fixture = uia_fixture_paste.UiaFixturePaste(int(fixture_pid), keyboard_output)
        uia_fixture_paste.trial_trace("startup_configured")
    elif fixture_pid:
        uia_fixture_paste.trial_trace("startup_invalid_pid")

    def read_direct_selection(source: SelectionSource) -> DirectSelection | None:
        app = process_executable_name(source.window.process_id).casefold()
        if app == "winword" and VERIFIED_WORD_BUILDS:
            return word.capture(source)
        try:
            return native_edit.capture(source)
        except PasteFailure:
            if fixture is None:
                if native_edit.is_native_control(source):
                    raise
                return uia_edit.capture(source)
            if source.window.process_id != fixture.pid:
                uia_fixture_paste.trial_trace("configured_pid_does_not_match_source")
                raise
            try:
                proof = fixture.capture(source)
            except Exception:
                uia_fixture_paste.trial_trace("capture_uia_error")
                raise
            if proof is None:
                raise
            return proof

    paste_operations = PasteOperationCoordinator(
        direct_target_is_current=lambda target: foreground_monitor.is_same_external_visit(target),
        native_edit_dispatch=native_edit.dispatch,
        word_dispatch=word.dispatch if VERIFIED_WORD_BUILDS else None,
        clipboard_transactions=clipboard_transactions,
        dispatcher=keyboard_output,
        uia_fixture_dispatch=fixture.dispatch if fixture is not None else None,
        uia_selection_dispatch=uia_edit.dispatch,
        completion_sink=enqueue,
    )
    paste_targets = PasteTargetCoordinator(view)
    supervisor = TaskSupervisor(bundle.runtime.maintenance_workers)
    input_resolver = InputResolver(clipboard, selection_reader, clipboard_sequence=clipboard.sequence_number)
    execute_action = ActionExecutor(
        input_resolver=input_resolver,
        prompt_builder=PromptBuilder(bundle.app.system_prompt, bundle.output_profiles),
        result_processor=ResultProcessor(bundle.output_profiles),
        default_temperature=bundle.app.temperature,
        available_actions=("copy", "paste", "archive", "follow_up", "speaker") if speech is not None else ("copy", "paste", "archive", "follow_up"),
        operation_tracker=operation_tracker,
        result_router=ResultRouter(
            SupervisedSpeechResultSink(speech_coordinator, supervisor)
            if speech_coordinator is not None
            else None
        ),
        guidance_preferences=user_preferences,
        result_speech_sink=enqueue,
        blocking_runner=lambda task_id, work: supervisor.run(
            task_id,
            work,
            task_class="interactive",
        ),
    )

    def capture_direct_origin(shortcut_id: str, editor: SelectionSource | None) -> ShortcutDirectOrigin | None:
        try:
            action_id = bundle.shortcuts.definition(shortcut_id).action_id
        except ValueError:
            return ShortcutDirectOrigin(None)
        if not any(ref.action_id == action_id for ref in DIRECT_OUTPUT_ACTIONS):
            return None
        source = editor if editor is not None else capture_windows_source()
        if source is not None:
            observed = foreground_monitor.confirm_external_source(source.window)
            source = SelectionSource(observed.external_ref, source.focus_token) if observed is not None else None
        sequence = (
            input_resolver.clipboard_image_sequence()
            if any(ref.action_id == action_id for ref in OCR_INSERTION_ACTIONS) else None
        )
        return ShortcutDirectOrigin(source, sequence)

    def register(
        shortcut_map: dict[str, dict[str, str]],
        callback: Callable[[ShortcutInputEvent], None],
    ) -> ShortcutInput:
        return register_hotkeys_with_long_press(
            shortcut_map,
            callback,
            modifier_mode=bundle.app.modifier_mode,
            diagnostics_enabled=bundle.logging.diagnostics.enabled,
            entry_panel_enabled=bundle.app.entry_panel_enabled,
            inline_escape_owner=lambda: voice_controller.active_inline_interaction_id() is not None,
            popup_escape_owner=lambda: workflow_module.unpinned_foreground_popup_id() is not None,
            capture_direct_origin=capture_direct_origin,
            capture_origin_shortcuts=frozenset(
                shortcut_id for shortcut_id in shortcut_map
                if any(ref.action_id == bundle.shortcuts.definition(shortcut_id).action_id
                       for ref in DIRECT_OUTPUT_ACTIONS)
            ),
        )

    user_control = UserControlCoordinator()
    incident_reporter = IncidentReporter()
    recent_store = JsonRecentActionStore(paths.recent_actions_file)
    valid_recent = []
    for ref in recent_store.load():
        if bundle.entry_panel.recent_candidate_for_action(ref) is not None:
            valid_recent.append(ref)
    recent_actions = RecentActionHistory(tuple(valid_recent))
    recent_persistence = RecentActionPersistence(
        recent_store,
        supervisor,
        incident_reporter,
    )
    workflow_module = WorkflowRuntimeModule(
        read_direct_selection=read_direct_selection,
        actions=bundle.actions,
        shortcuts=bundle.shortcuts,
        execute_action=execute_action,
        view=view,
        provider_execution=provider_execution,
        enqueue=enqueue,
        provider_configuration=provider_configuration,
        workflow_context_reader=view,
        voice_capture_context_reader=view,
        incident_reporter=incident_reporter,
        operation_tracker=operation_tracker,
        notifier=tray,
        speech_coordinator=speech_coordinator,
        user_control=user_control,
        attention_presenter=view,
        personal_styles=personal_styles,
        input_resolver=input_resolver,
        supervisor=supervisor,
        recent_actions=recent_actions,
        recent_action_sink=recent_persistence.schedule,
    )
    result_output_module = ResultOutputRuntimeModule(
        output_actions=output_actions,
        paste_operations=paste_operations,
        supervisor=supervisor,
        workflow_controller=workflow_module.controller_for,
        output_operation_presenter=view,
        incident_reporter=incident_reporter,
        operation_tracker=operation_tracker,
        diagnostics_exporter=diagnostics_exporter,
        notifier=tray,
        present_automatic_pause=tray.set_automatic_pause,
        speech_coordinator=speech_coordinator,
        paste_targets=paste_targets,
        user_control=user_control,
        inline_copy_completion_sink=enqueue,
        inline_paste_completion_sink=enqueue,
    )
    provider_configuration_module = ProviderConfigurationRuntimeModule(
        coordinator=provider_configuration,
        provider_execution=provider_execution,
        enqueue=enqueue,
        operation_tracker=operation_tracker,
        model_selection_presenter=tray,
        provider_selection_presenter=tray,
        provider_settings_presenter=view,
        user_control=user_control,
    )
    action_feedback_module = ActionFeedbackRuntimeModule(
        supervisor=supervisor,
        workflow_controller=workflow_module.controller_for,
        enqueue=enqueue,
        action_feedback=ActionFeedbackService(
            JsonlActionFeedbackStore(paths.state_file("action_feedback.jsonl"))
        ),
    )
    user_preferences_module = UserPreferencesRuntimeModule(
        supervisor=supervisor,
        enqueue=enqueue,
        user_preferences=user_preferences,
        guidance_preferences_presenter=tray,
        speech_speed_presenter=tray,
        popup_speed_presenter=view,
        inline_input_mode_presenter=tray,
        present_shortcut_output_settings=view.set_shortcut_output_settings,
        popup_opacity_presenters=(tray, view),
        operation_tracker=operation_tracker,
        notifier=tray,
    )
    action_language_module = (
        ActionLanguageRuntimeModule(
            coordinator=ActionLanguageSelectionCoordinator(bootstrap.state),
            backend=bootstrap.selection_backend,
            supervisor=supervisor,
            enqueue=enqueue,
            presenter=tray,
        )
        if bootstrap is not None
        else None
    )
    personal_styles_module = PersonalStyleRuntimeModule(
        coordinator=personal_styles,
        supervisor=supervisor,
        enqueue=enqueue,
        presenter=view,
        operation_tracker=operation_tracker,
    )
    owned_processes = AppOwnedProcessRegistry()
    webview2_application_roots = tuple(
        Path(base) / "Microsoft" / "EdgeWebView" / "Application"
        for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
        if (base := os.environ.get(name))
    )
    browser_arguments = os.environ.get(WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS, "")
    if WEBVIEW2_SPEECH_CETO_FALLBACK_ARGUMENT not in browser_arguments:
        os.environ[WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS] = " ".join(
            part
            for part in (browser_arguments.strip(), WEBVIEW2_SPEECH_CETO_FALLBACK_ARGUMENT)
            if part
        )
    voice_engine = BrowserSpeechWebView2Engine(
        lambda event: enqueue(VoiceEngineEventReceived(event)),
        profile_root=paths.voice_profile_root,
        webview2_runtime_major=bundle.voice_input.webview2_runtime_major,
        runtime_resolver=lambda major: find_webview2_runtime_for_major(
            major,
            application_roots=webview2_application_roots,
        ),
        process_environment=dict(os.environ),
        on_process_started=owned_processes.register,
        on_process_stopped=owned_processes.unregister,
    )
    foreground_monitor = WindowsForegroundWindowMonitor(
        lambda target: runtime_holder[0].enqueue(ExternalForegroundChanged(target)),
        is_owned_process=owned_processes.contains,
    )

    def capture_entry_panel_source():
        target = foreground_monitor.capture_foreground_target()
        return target.external_ref if target is not None else None

    entry_panel_module = (
        EntryPanelRuntimeModule(
            coordinator=EntryPanelCoordinator(
                bundle.entry_panel,
                density=user_preferences.entry_panel_density,
                direct_paste_preference=user_preferences_module.direct_paste_for,
            ),
            actions=bundle.actions,
            workflows=workflow_module,
            workflow_context_reader=view.workflow_context,
            external_source_reader=capture_entry_panel_source,
            # Entry input preparation observes the original foreground; it cannot bring it back.
            external_window_activator=SystemExternalWindowActivator(activate_target=lambda _target: False),
            input_resolver=input_resolver,
            supervisor=supervisor,
            enqueue=enqueue,
            presenter=view,
            recent_actions=recent_actions,
            consume_numeric_hint=user_preferences_module.consume_entry_numeric_hint,
            read_direct_selection=read_direct_selection,
            read_current_paste_target=lambda: foreground_monitor.latest_external_target,
        )
        if bundle.app.entry_panel_enabled
        else None
    )

    def project_voice(projection) -> None:
        tray.set_voice_projection(projection)
        view.set_voice_projection(projection)

    try:
        inline_refine_action = bundle.actions.resolve("intent_preserving_dictation_editor", "short")
    except (KeyError, ValueError):
        inline_refine_action = None
    inline_dictation = InlineDictationCoordinator(
        provider_execution=provider_execution,
        executor=execute_action,
        refine_action=inline_refine_action,
        binding=lambda: provider_configuration.active_binding,
        paste=result_output_module.paste_inline,
        on_refine_settled=lambda interaction_id, operation_id, text, error, failure_reason: enqueue(InlineDictationRefineSettled(interaction_id, text, error, operation_id, failure_reason)),
    )

    voice_input_module = VoiceInputRuntimeModule(
        controller=voice_controller,
        engine=voice_engine,
        workflows=workflow_module,
        paste_target_reader=lambda: result_output_module.current_paste_target,
        inline_input_mode_reader=lambda: user_preferences.inline_input_mode,
        capture_external_target=foreground_monitor.capture_foreground_target,
        persist_enabled=lambda setup_id: user_preferences_module.begin_voice_enabled(
            True,
            setup_id,
            lambda error: VoicePreferenceSaved(VoiceSetupId(setup_id), error),
        ),
        persist_disabled=lambda disable_id: user_preferences_module.begin_voice_enabled(
            False,
            disable_id,
            lambda error: VoiceDisablePreferenceSaved(VoiceDisableId(disable_id), error),
        ),
        persist_language=lambda operation_id, language: user_preferences_module.begin_voice_language(
            language,
            operation_id,
            lambda error: VoiceLanguagePreferenceSaved(VoiceLanguageChangeId(operation_id), error),
        ),
        complete_voice_preference=user_preferences_module.complete_voice_enabled,
        dispatch=enqueue,
        projection_sink=project_voice,
        notifier=tray,
        setup_presenter=view,
        inline_presenter=view,
        paste_inline=lambda text, target, refine, interaction_id, operation_id: inline_dictation.submit(text, target, refine=refine, interaction_id=interaction_id, operation_id=operation_id),
        cancel_inline_paste=lambda operation_id: result_output_module.cancel_operation(operation_id),
        cancel_inline_refinement=inline_dictation.cancel,
        copy_inline=result_output_module.copy_inline,
        open_dictation_panel=(
            entry_panel_module.open_from_dictation if entry_panel_module is not None
            else lambda _hold_id, _text: False
        ),
        freeze_popup_dictation=view.freeze_popup_dictation_target,
        insert_popup_dictation=lambda target, text: (
            workflow_module.accepts_inline_insertion(target) and view.insert_popup_dictation(target, text)
        ),
        focused_surface_reader=lambda: user_control.focused_surface,
        open_permission_settings=open_microphone_privacy_settings,
    )
    shortcut_guide_module = ShortcutGuideRuntimeModule(
        catalog=ShortcutGuideCatalog(
            bundle.shortcuts,
            bundle.actions,
            modifier_mode=bundle.app.modifier_mode,
        ),
        coordinator=ShortcutGuideCoordinator(),
        presenter=view,
    )
    managed_update_module = build_managed_update_runtime(
        managed_update,
        supervisor=supervisor,
        enqueue=enqueue,
        presenter=view,
        request_shutdown=lambda: enqueue(ShutdownApplication()),
    )
    runtime = AppRuntime(
        settle_editor_focus=settle_editor_focus,
        editor_is_current=selection_probe.source_is_current,
        activity=activity,
        shortcuts=bundle.shortcuts,
        view=view,
        supervisor=supervisor,
        provider_execution=provider_execution,
        workflows=workflow_module,
        result_output=result_output_module,
        provider_configuration=provider_configuration_module,
        action_feedback=action_feedback_module,
        user_preferences=user_preferences_module,
        hotkey_registrar=register,
        tray_factory=lambda _on_exit: tray,
        operation_tracker=operation_tracker,
        shortcut_guide=shortcut_guide_module,
        foreground_monitor=foreground_monitor,
        user_control=user_control,
        voice_input=voice_input_module,
        personal_styles=personal_styles_module,
        entry_panel=entry_panel_module,
        action_language=action_language_module,
        managed_update=managed_update_module,
        background_components=(selection_probe,),
    )
    runtime_holder.append(runtime)
    return runtime


def _build_provider(
    bundle: ConfigBundle,
    credential: ProviderCredential | None = None,
    transport: HttpTransport | None = None,
) -> tuple[LLMProvider, str]:
    active = bundle.providers.active
    if active == "fake":
        return FakeProvider(), "fake-model"
    settings = bundle.providers.active_settings()
    assert settings is not None
    model = _resolve_active_model(bundle)
    credential = credential or ProviderCredential(settings.api_key_env)
    transport = transport or HttpxAsyncTransport()
    if active == "gemini":
        return GeminiProvider(bundle.providers.gemini, credential, transport), model
    if active == "openai":
        return OpenAIProvider(bundle.providers.openai, credential, transport), model
    if active == "anthropic":
        return AnthropicProvider(bundle.providers.anthropic, credential, transport), model
    if active == "gateway":
        return OpenAICompatibleGatewayProvider(bundle.providers.gateway, credential, transport), model
    raise ValueError(f"unsupported provider: {active}")


def _build_provider_snapshot(bundle: ConfigBundle, environment=None) -> ProviderRuntimeSnapshot:
    return build_provider_snapshot(
        bundle,
        os.environ if environment is None else environment,
        HttpxAsyncTransport(),
    )


def _credential_for(bundle: ConfigBundle, provider_id: str) -> ProviderCredential | None:
    if provider_id == "fake":
        return None
    settings = getattr(bundle.providers, provider_id)
    return ProviderCredential(settings.api_key_env, os.getenv(settings.api_key_env))


def _resolve_active_credential(bundle: ConfigBundle) -> ProviderCredential | None:
    settings = bundle.providers.active_settings()
    if settings is None:
        return None
    return ProviderCredential(settings.api_key_env, os.getenv(settings.api_key_env))


def _resolve_active_model(bundle: ConfigBundle) -> str:
    settings = bundle.providers.active_settings()
    if settings is None:
        return "fake-model"
    env_name = f"{bundle.providers.active.upper()}_MODEL"
    model = (os.getenv(env_name) or settings.model).strip()
    if not model:
        raise ConfigError(f"{env_name} must be a non-empty model name")
    return model


def _application_version() -> str:
    try:
        return version("clipai")
    except PackageNotFoundError:
        return "development"
