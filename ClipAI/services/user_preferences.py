from __future__ import annotations

from dataclasses import dataclass, replace
import logging
import threading
from typing import Literal

from ClipAI.core.models import POPUP_OPACITY_PRESETS, EntryPanelDensity, GuidancePreferences, InlineInputMode, InlineInputModeState, PopupOpacityState, SpeechSpeed, SpeechSpeedState, UserPreferences, VoiceLanguagePreference, VoicePreferencesState
from ClipAI.core.models import DIRECT_REPLACEMENT_ACTIONS, ENGLISH_TRANSLATION, EntryActionRef, ShortcutOutputSettingsState
from ClipAI.core.ports import UserPreferencesStore


SHORTCUT_OUTPUT_SAVE_ERROR = "無法儲存快捷鍵輸出設定，仍會使用上一次儲存的選項。"

logger = logging.getLogger("clipai.user_preferences")

SPEECH_SPEED_RATES: dict[SpeechSpeed, str] = {
    "slow": "-25%",
    "normal": "+0%",
    "fast": "+25%",
    "super_fast": "+50%",
}
_SPEECH_SPEED_BY_RATE = {rate: speed for speed, rate in SPEECH_SPEED_RATES.items()}
PreferenceOperationKind = Literal["entry_numeric_hint", "set_guidance_enabled", "reset_guidance", "set_speech_speed", "set_voice_enabled", "set_voice_language", "set_entry_panel_density", "set_inline_input_mode", "set_popup_opacity", "english_direct_paste", "action_direct_paste"]


@dataclass(frozen=True)
class UserPreferencesWork:
    operation_id: str
    kind: PreferenceOperationKind
    enabled: bool | None = None
    learning: bool = False
    speed: SpeechSpeed | None = None
    voice_language: VoiceLanguagePreference | None = None
    density: EntryPanelDensity | None = None
    inline_input_mode: InlineInputMode | None = None
    popup_opacity: int | None = None
    action: EntryActionRef | None = None


@dataclass(frozen=True)
class UserPreferencesUpdate:
    guidance: GuidancePreferences
    speech_speed: SpeechSpeedState
    voice: VoicePreferencesState
    inline_input_mode: InlineInputModeState
    popup_opacity: PopupOpacityState
    english_direct_paste: bool
    preference_pending: bool
    work: UserPreferencesWork | None = None
    ignored: bool = False
    error: str = ""


class UserPreferencesCoordinator:
    """Single owner for persisted user preferences and their save lifecycle."""

    def __init__(
        self,
        store: UserPreferencesStore,
        *,
        base_speech_rate: str = "+0%",
        speech_available: bool = True,
    ) -> None:
        self._store = store
        self._lock = threading.RLock()
        self._preferences = store.load()
        self._base_speech_rate = base_speech_rate
        self._speech_available = speech_available
        self._pending: UserPreferencesWork | None = None

    @property
    def guidance_preferences(self) -> GuidancePreferences:
        with self._lock:
            return self._guidance_projection()

    @property
    def speech_speed_state(self) -> SpeechSpeedState:
        with self._lock:
            return self._speech_projection()

    @property
    def voice_preferences(self) -> VoicePreferencesState:
        with self._lock:
            return self._voice_projection()

    @property
    def entry_panel_density(self) -> EntryPanelDensity:
        with self._lock:
            return self._preferences.entry_panel_density

    @property
    def inline_input_mode(self) -> InlineInputMode:
        with self._lock:
            return self._preferences.inline_input_mode

    @property
    def inline_input_mode_state(self) -> InlineInputModeState:
        with self._lock:
            return self._inline_input_mode_projection()

    @property
    def popup_opacity_state(self) -> PopupOpacityState:
        with self._lock:
            return self._popup_opacity_projection()

    def current_learning_rate(self) -> str:
        with self._lock:
            speed = self._preferences.learning_speed
            return SPEECH_SPEED_RATES[speed] if speed else self.current_speech_rate()

    def current_speech_rate(self) -> str:
        with self._lock:
            speed = self._preferences.speech_speed
            return SPEECH_SPEED_RATES[speed] if speed is not None else self._base_speech_rate

    @property
    def entry_numeric_hint_available(self) -> bool:
        with self._lock:
            return self._preferences.entry_numeric_hint_count < 5

    def begin_entry_numeric_hint(self, operation_id: str) -> UserPreferencesUpdate:
        with self._lock:
            if not self.entry_numeric_hint_available:
                return self._update(ignored=True)
            return self._begin(UserPreferencesWork(operation_id, "entry_numeric_hint"))

    def begin_set_guidance_enabled(self, enabled: bool, operation_id: str) -> UserPreferencesUpdate:
        return self._begin(UserPreferencesWork(operation_id, "set_guidance_enabled", enabled=enabled))

    def begin_reset_guidance(self, operation_id: str) -> UserPreferencesUpdate:
        return self._begin(UserPreferencesWork(operation_id, "reset_guidance"))

    def begin_set_speech_speed(self, speed: SpeechSpeed, operation_id: str, *, learning: bool = False) -> UserPreferencesUpdate:
        with self._lock:
            if not self._speech_available or speed == (self._preferences.learning_speed if learning else self._selected_speech_speed()):
                return self._update(ignored=True)
        return self._begin(UserPreferencesWork(operation_id, "set_speech_speed", speed=speed, learning=learning))

    def begin_set_voice_enabled(self, enabled: bool, operation_id: str) -> UserPreferencesUpdate:
        with self._lock:
            if self._preferences.voice_input_enabled == enabled:
                return self._update(ignored=True)
        return self._begin(UserPreferencesWork(operation_id, "set_voice_enabled", enabled=enabled))

    def begin_set_voice_language(self, language: VoiceLanguagePreference, operation_id: str) -> UserPreferencesUpdate:
        with self._lock:
            if self._preferences.voice_language == language:
                return self._update(ignored=True)
        return self._begin(UserPreferencesWork(operation_id, "set_voice_language", voice_language=language))

    def begin_set_entry_panel_density(self, density: EntryPanelDensity, operation_id: str) -> UserPreferencesUpdate:
        with self._lock:
            if self._pending is not None:
                if self._pending.kind != "set_entry_panel_density":
                    return self._update(ignored=True)
                work = UserPreferencesWork(
                    operation_id,
                    "set_entry_panel_density",
                    density=density,
                )
                self._pending = work
                return self._update(work=work)
            if self._preferences.entry_panel_density == density:
                return self._update(ignored=True)
        return self._begin(UserPreferencesWork(operation_id, "set_entry_panel_density", density=density))

    def begin_set_inline_input_mode(self, mode: InlineInputMode, operation_id: str) -> UserPreferencesUpdate:
        if mode not in {"choice", "minimal"}:
            return self._update(ignored=True)
        with self._lock:
            if mode == self._preferences.inline_input_mode:
                return self._update(ignored=True)
        return self._begin(UserPreferencesWork(operation_id, "set_inline_input_mode", inline_input_mode=mode))

    @property
    def english_direct_paste(self) -> bool:
        with self._lock:
            return self._preferences.english_direct_paste

    @property
    def shortcut_output_settings(self) -> ShortcutOutputSettingsState:
        with self._lock:
            return ShortcutOutputSettingsState(self._preferences.english_direct_paste, self._pending is not None)

    def begin_english_direct_paste(self, enabled: bool, operation_id: str) -> UserPreferencesUpdate:
        with self._lock:
            if type(enabled) is not bool or enabled == self._preferences.english_direct_paste:
                return self._update(ignored=True)
            return self._begin(UserPreferencesWork(operation_id, "english_direct_paste", enabled=enabled))

    def direct_paste_for(self, action: EntryActionRef) -> bool:
        with self._lock:
            if action == ENGLISH_TRANSLATION:
                return self._preferences.english_direct_paste
            return action in self._preferences.direct_replacement_actions

    def begin_action_direct_paste(self, action: EntryActionRef, enabled: bool, operation_id: str) -> UserPreferencesUpdate:
        if action == ENGLISH_TRANSLATION:
            return self.begin_english_direct_paste(enabled, operation_id)
        with self._lock:
            if action not in DIRECT_REPLACEMENT_ACTIONS or type(enabled) is not bool or enabled == self.direct_paste_for(action):
                return self._update(ignored=True)
            return self._begin(UserPreferencesWork(operation_id, "action_direct_paste", enabled=enabled, action=action))

    def begin_set_popup_opacity(self, percent: int, operation_id: str) -> UserPreferencesUpdate:
        with self._lock:
            if type(percent) is not int or percent not in POPUP_OPACITY_PRESETS:
                return self._update(ignored=True)
            if percent == self._preferences.popup_opacity:
                return self._update(ignored=True)
            return self._begin(UserPreferencesWork(operation_id, "set_popup_opacity", popup_opacity=percent))

    def _begin(self, work: UserPreferencesWork) -> UserPreferencesUpdate:
        with self._lock:
            if self._pending is not None:
                return self._update(ignored=True)
            self._pending = work
            return self._update(work=work)

    def execute(self, work: UserPreferencesWork) -> str:
        try:
            with self._lock:
                if self._pending != work:
                    return ""
                current = self._preferences
                if work.kind == "entry_numeric_hint":
                    desired = replace(current, entry_numeric_hint_count=min(5, current.entry_numeric_hint_count + 1))
                elif work.kind == "set_guidance_enabled":
                    desired = replace(current, first_use_hints_enabled=bool(work.enabled))
                elif work.kind == "reset_guidance":
                    desired = replace(current, seen_action_ids=frozenset())
                elif work.kind == "set_speech_speed" and work.speed is not None:
                    desired = replace(current, learning_speed=work.speed) if work.learning else replace(current, speech_speed=work.speed)
                elif work.kind == "set_voice_enabled" and work.enabled is not None:
                    desired = replace(current, voice_input_enabled=work.enabled)
                elif work.kind == "set_voice_language" and work.voice_language is not None:
                    desired = replace(current, voice_language=work.voice_language)
                elif work.kind == "set_entry_panel_density" and work.density is not None:
                    desired = replace(current, entry_panel_density=work.density)
                elif work.kind == "set_inline_input_mode" and work.inline_input_mode is not None:
                    desired = replace(current, inline_input_mode=work.inline_input_mode)
                elif work.kind == "english_direct_paste" and work.enabled is not None:
                    desired = replace(current, english_direct_paste=work.enabled)
                elif work.kind == "action_direct_paste" and work.action is not None:
                    selected = current.direct_replacement_actions
                    selected = selected | {work.action} if work.enabled else selected - {work.action}
                    desired = replace(current, direct_replacement_actions=selected)
                elif work.kind == "set_popup_opacity" and work.popup_opacity is not None:
                    desired = replace(current, popup_opacity=work.popup_opacity)
                else:
                    raise ValueError(f"unsupported user preference operation: {work.kind}")
                self._store.save(desired)
                self._preferences = desired
        except (OSError, TypeError, ValueError):
            logger.exception("Unable to persist user preferences")
            if work.kind == "set_speech_speed":
                return "Could not save speech speed. The previous speed remains active."
            if work.kind in {"english_direct_paste", "action_direct_paste"}:
                return SHORTCUT_OUTPUT_SAVE_ERROR
            if work.kind == "set_popup_opacity":
                return "Could not save Popup Opacity. The previous setting is still active."
            if work.kind == "set_inline_input_mode":
                return "Could not save Inline Dictation mode. The previous mode remains active."
            return "無法儲存使用引導設定，請再試一次。"
        return ""

    def complete(self, operation_id: str, error: str = "") -> UserPreferencesUpdate:
        with self._lock:
            if self._pending is None or self._pending.operation_id != operation_id:
                return self._update(ignored=True)
            self._pending = None
            return self._update(error=error)

    def consume_first_use_hint(self, action_id: str) -> bool:
        with self._lock:
            current = self._preferences
            if not current.first_use_hints_enabled or action_id in current.seen_action_ids:
                return False
            desired = replace(current, seen_action_ids=current.seen_action_ids | {action_id})
            try:
                self._store.save(desired)
            except OSError:
                logger.exception("Unable to mark first-use guidance as seen action_id=%s", action_id)
                return True
            self._preferences = desired
            return True

    def _selected_speech_speed(self) -> SpeechSpeed | None:
        return self._preferences.speech_speed or _SPEECH_SPEED_BY_RATE.get(self._base_speech_rate)

    def _guidance_projection(self) -> GuidancePreferences:
        current = self._preferences
        return GuidancePreferences(
            current.first_use_hints_enabled,
            current.seen_action_ids,
            update_pending=self._pending is not None,
        )

    def _speech_projection(self) -> SpeechSpeedState:
        pending_speed = self._pending.speed if self._pending is not None and self._pending.kind == "set_speech_speed" else None
        return SpeechSpeedState(
            selected_speed=self._selected_speech_speed(),
            learning_speed=self._preferences.learning_speed,
            pending_learning_speed=pending_speed if self._pending and self._pending.learning else None,
            pending_speed=pending_speed if self._pending and not self._pending.learning else None,
            update_pending=self._pending is not None,
            available=self._speech_available,
        )

    def _voice_projection(self) -> VoicePreferencesState:
        return VoicePreferencesState(
            self._preferences.voice_input_enabled,
            self._preferences.voice_language,
            update_pending=self._pending is not None and self._pending.kind in {"set_voice_enabled", "set_voice_language"},
        )

    def _inline_input_mode_projection(self) -> InlineInputModeState:
        pending = self._pending
        return InlineInputModeState(
            self._preferences.inline_input_mode,
            pending.inline_input_mode if pending is not None and pending.kind == "set_inline_input_mode" else None,
            pending is not None and pending.kind == "set_inline_input_mode",
        )

    def _popup_opacity_projection(self) -> PopupOpacityState:
        pending = self._pending
        return PopupOpacityState(
            self._preferences.popup_opacity,
            pending.popup_opacity if pending is not None else None,
            update_pending=pending is not None,
        )

    def _update(
        self,
        *,
        work: UserPreferencesWork | None = None,
        ignored: bool = False,
        error: str = "",
    ) -> UserPreferencesUpdate:
        return UserPreferencesUpdate(
            self._guidance_projection(),
            self._speech_projection(),
            self._voice_projection(),
            self._inline_input_mode_projection(),
            self._popup_opacity_projection(),
            self._preferences.english_direct_paste,
            self._pending is not None,
            work=work,
            ignored=ignored,
            error=error,
        )
