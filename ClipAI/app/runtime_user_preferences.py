from __future__ import annotations

from collections.abc import Callable
from typing import TypeAlias
import uuid

from ClipAI.app.task_supervisor import TaskSupervisor
from ClipAI.core.commands import (
    GuidancePreferencesCompleted,
    EntryPanelDensityPreferencesCompleted,
    ResetFirstUseHints,
    SetEntryPanelDensity,
    SetFirstUseHintsEnabled,
    SetSpeechSpeed,
    SpeechSpeedPreferencesCompleted,
    SetInlineInputMode,
    InlineInputModePreferencesCompleted,
    SetActionDirectPaste, SetEnglishDirectPaste, EnglishDirectPasteCompleted,
    SetPopupOpacity,
    PopupOpacityPreferencesCompleted,
)
from ClipAI.core.models import EntryActionRef, EntryPanelDensity, InlineInputMode, ShortcutOutputSettingsState, SpeechSpeed, VoiceLanguagePreference
from ClipAI.core.ports import GuidancePreferencesPresenter, InlineInputModePresenter, OperationTracker, PopupOpacityPresenter, SpeechSpeedPresenter, UserNotifier
from ClipAI.services.user_preferences import SHORTCUT_OUTPUT_SAVE_ERROR, UserPreferencesCoordinator, UserPreferencesUpdate


UserPreferencesRuntimeCommand: TypeAlias = (
    SetFirstUseHintsEnabled
    | ResetFirstUseHints
    | GuidancePreferencesCompleted
    | SetSpeechSpeed
    | SpeechSpeedPreferencesCompleted
    | SetEntryPanelDensity
    | EntryPanelDensityPreferencesCompleted
    | SetInlineInputMode
    | InlineInputModePreferencesCompleted
    | SetActionDirectPaste
    | SetEnglishDirectPaste
    | EnglishDirectPasteCompleted
    | SetPopupOpacity
    | PopupOpacityPreferencesCompleted
)


class UserPreferencesRuntimeModule:
    """Owns background persistence and projection for user preferences."""

    def __init__(
        self,
        *,
        supervisor: TaskSupervisor,
        enqueue: Callable[[object], None],
        user_preferences: UserPreferencesCoordinator | None = None,
        guidance_preferences_presenter: GuidancePreferencesPresenter | None = None,
        popup_speed_presenter: SpeechSpeedPresenter | None = None,
        speech_speed_presenter: SpeechSpeedPresenter | None = None,
        inline_input_mode_presenter: InlineInputModePresenter | None = None,
        present_shortcut_output_settings: Callable[[ShortcutOutputSettingsState], None] | None = None,
        popup_opacity_presenters: tuple[PopupOpacityPresenter, ...] = (),
        operation_tracker: OperationTracker | None = None,
        notifier: UserNotifier | None = None,
    ) -> None:
        self._supervisor = supervisor
        self._enqueue = enqueue
        self._user_preferences = user_preferences
        self._guidance_preferences_presenter = guidance_preferences_presenter
        self._popup_speed_presenter = popup_speed_presenter
        self._speech_speed_presenter = speech_speed_presenter
        self._inline_input_mode_presenter = inline_input_mode_presenter
        self._present_shortcut_output_settings = present_shortcut_output_settings
        self._popup_opacity_presenters = popup_opacity_presenters
        self._operation_tracker = operation_tracker
        self._notifier = notifier

    @property
    def english_direct_paste(self) -> bool:
        return self._user_preferences is not None and self._user_preferences.english_direct_paste

    def direct_paste_for(self, action: EntryActionRef) -> bool:
        return self._user_preferences is not None and self._user_preferences.direct_paste_for(action)

    @property
    def shortcut_output_settings(self) -> ShortcutOutputSettingsState:
        if self._user_preferences is None:
            return ShortcutOutputSettingsState(False)
        return self._user_preferences.shortcut_output_settings

    def handle(self, command: UserPreferencesRuntimeCommand) -> bool | None:
        if isinstance(command, SetFirstUseHintsEnabled):
            self._begin_preference("guidance_enabled", command.operation_id or uuid.uuid4().hex, enabled=command.enabled)
        elif isinstance(command, ResetFirstUseHints):
            self._begin_preference("guidance_reset", command.operation_id or uuid.uuid4().hex)
        elif isinstance(command, SetSpeechSpeed):
            return self._begin_preference("speech_speed", command.operation_id or uuid.uuid4().hex, speed=command.speed, learning=command.learning)
        elif isinstance(command, SetEntryPanelDensity):
            self._begin_preference("entry_panel_density", command.operation_id or uuid.uuid4().hex, density=command.density)
        elif isinstance(command, SetInlineInputMode):
            self._begin_preference("inline_input_mode", command.operation_id or uuid.uuid4().hex, inline_input_mode=command.mode)
        elif isinstance(command, SetActionDirectPaste) and self._user_preferences is not None:
            self._schedule_preference(
                self._user_preferences.begin_action_direct_paste(command.action, command.enabled, command.operation_id),
                EnglishDirectPasteCompleted, "action-direct-paste", SHORTCUT_OUTPUT_SAVE_ERROR,
            )
        elif isinstance(command, SetEnglishDirectPaste) and self._user_preferences is not None:
            update = self._user_preferences.begin_english_direct_paste(command.enabled, command.operation_id)
            if update.ignored and self._present_shortcut_output_settings is not None:
                self._present_shortcut_output_settings(self.shortcut_output_settings)
            self._schedule_preference(
                update, EnglishDirectPasteCompleted, "english-direct-paste",
                SHORTCUT_OUTPUT_SAVE_ERROR,
            )
        elif isinstance(command, SetPopupOpacity):
            self._begin_popup_opacity(command)
        elif isinstance(command, (GuidancePreferencesCompleted, SpeechSpeedPreferencesCompleted, EntryPanelDensityPreferencesCompleted, InlineInputModePreferencesCompleted, EnglishDirectPasteCompleted, PopupOpacityPreferencesCompleted)):
            if self._user_preferences is not None:
                update = self._user_preferences.complete(command.operation_id, command.error)
                message = (update.error or "已儲存") if isinstance(command, EnglishDirectPasteCompleted) else ""
                self._project_preferences(update, shortcut_output_message=message)

    def _begin_popup_opacity(self, command: SetPopupOpacity) -> None:
        preferences = self._user_preferences
        if preferences is None:
            return
        operation_id = command.operation_id or uuid.uuid4().hex
        update = preferences.begin_set_popup_opacity(command.percent, operation_id)
        self._schedule_preference(
            update, PopupOpacityPreferencesCompleted, "popup-opacity-preferences",
            "Could not save Popup Opacity. The previous setting is still active.",
        )

    def consume_entry_numeric_hint(self) -> bool:
        if self._user_preferences is None:
            return False
        operation_id = uuid.uuid4().hex
        update = self._user_preferences.begin_entry_numeric_hint(operation_id)
        if update.work is None:
            return False
        work, preferences = update.work, self._user_preferences
        self._supervisor.submit(
            f"entry-numeric-hint:{operation_id}",
            lambda: self._enqueue(GuidancePreferencesCompleted(operation_id, preferences.execute(work))),
            lambda _error: self._enqueue(GuidancePreferencesCompleted(operation_id, "Unable to save numeric guidance.")),
            task_class="interactive",
        )
        return True

    def begin_voice_enabled(self, enabled: bool, operation_id: str, completion: Callable[[str], object]) -> None:
        """Persist one Voice enablement request, then return through its typed caller command."""
        if self._user_preferences is None:
            self._enqueue(completion("Voice Input preferences are unavailable."))
            return
        update = self._user_preferences.begin_set_voice_enabled(enabled, operation_id)
        self._project_preferences(update)
        if update.work is None:
            current = self._user_preferences.voice_preferences
            self._enqueue(completion("" if current.enabled == enabled else "Another settings update is in progress."))
            return
        user_preferences = self._user_preferences
        work = update.work

        def save() -> None:
            self._enqueue(completion(user_preferences.execute(work)))

        self._supervisor.submit(
            f"voice-preferences:{operation_id}",
            save,
            lambda _error: self._enqueue(completion("Could not save Voice Input settings.")),
            task_class="interactive",
        )

    def complete_voice_enabled(self, operation_id: str, error: str = "") -> None:
        if self._user_preferences is not None:
            self._project_preferences(self._user_preferences.complete(operation_id, error))

    def begin_voice_language(self, language: VoiceLanguagePreference, operation_id: str, completion: Callable[[str], object]) -> None:
        if self._user_preferences is None:
            self._enqueue(completion("Voice Input preferences are unavailable."))
            return
        update = self._user_preferences.begin_set_voice_language(language, operation_id)
        self._project_preferences(update)
        if update.work is None:
            current = self._user_preferences.voice_preferences
            self._enqueue(completion("" if current.language == language else "Another settings update is in progress."))
            return
        user_preferences, work = self._user_preferences, update.work

        def save() -> None:
            self._enqueue(completion(user_preferences.execute(work)))

        self._supervisor.submit(
            f"voice-language-preferences:{operation_id}",
            save,
            lambda _error: self._enqueue(completion("Could not save Voice Input language.")),
            task_class="interactive",
        )

    def _begin_preference(
        self,
        kind: str,
        operation_id: str,
        *,
        learning: bool = False,
        enabled: bool = False,
        speed: SpeechSpeed | None = None,
        density: EntryPanelDensity | None = None,
        inline_input_mode: InlineInputMode | None = None,
    ) -> bool | None:
        if self._user_preferences is None:
            return
        if kind == "guidance_enabled":
            update = self._user_preferences.begin_set_guidance_enabled(enabled, operation_id)
        elif kind == "guidance_reset":
            update = self._user_preferences.begin_reset_guidance(operation_id)
        elif speed is not None:
            update = self._user_preferences.begin_set_speech_speed(speed, operation_id, learning=learning)
        elif density is not None:
            update = self._user_preferences.begin_set_entry_panel_density(density, operation_id)
        elif inline_input_mode is not None:
            update = self._user_preferences.begin_set_inline_input_mode(inline_input_mode, operation_id)
        else:
            return
        completion = (
            SpeechSpeedPreferencesCompleted
            if kind == "speech_speed"
            else EntryPanelDensityPreferencesCompleted
            if kind == "entry_panel_density"
            else InlineInputModePreferencesCompleted
            if kind == "inline_input_mode"
            else GuidancePreferencesCompleted
        )
        unexpected_error = (
            "Could not save speech speed. The previous speed remains active."
            if kind == "speech_speed"
            else "Unable to save the Entry Panel view preference. The previous setting remains active."
            if kind == "entry_panel_density"
            else "Could not save Inline Dictation mode. The previous mode remains active."
            if kind == "inline_input_mode"
            else "無法儲存使用引導設定，請再試一次。"
        )

        task_prefix = "speech-speed-preferences" if kind == "speech_speed" else "guidance-preferences"
        return self._schedule_preference(update, completion, task_prefix, unexpected_error)

    def _schedule_preference(
        self,
        update: UserPreferencesUpdate,
        completion: Callable[[str, str], object],
        task_prefix: str,
        unexpected_error: str,
    ) -> bool | None:
        self._project_preferences(update)
        work, preferences = update.work, self._user_preferences
        if work is None or preferences is None:
            return None

        def save() -> None:
            self._enqueue(completion(work.operation_id, preferences.execute(work)))

        self._supervisor.submit(
            f"{task_prefix}:{work.operation_id}",
            save,
            lambda _error: self._enqueue(completion(work.operation_id, unexpected_error)),
            task_class="interactive",
        )
        return True

    def _project_preferences(self, update: UserPreferencesUpdate, *, shortcut_output_message: str = "") -> None:
        if update.ignored:
            return
        if self._guidance_preferences_presenter is not None:
            self._guidance_preferences_presenter.set_guidance_preferences(update.guidance)
        if self._popup_speed_presenter is not None:
            self._popup_speed_presenter.set_speech_speed(update.speech_speed)
        if self._speech_speed_presenter is not None:
            self._speech_speed_presenter.set_speech_speed(update.speech_speed)
        if self._inline_input_mode_presenter is not None:
            self._inline_input_mode_presenter.set_inline_input_mode(update.inline_input_mode)
        if self._present_shortcut_output_settings is not None:
            self._present_shortcut_output_settings(ShortcutOutputSettingsState(
                update.english_direct_paste, update.preference_pending, shortcut_output_message,
            ))
        for presenter in self._popup_opacity_presenters:
            presenter.set_popup_opacity(update.popup_opacity)
        if update.error and self._notifier is not None:
            self._notifier.notify("ClipAI", update.error)
        if update.error and self._operation_tracker is not None:
            self._operation_tracker.report_error(update.error)
