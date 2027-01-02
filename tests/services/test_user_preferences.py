from __future__ import annotations

from ClipAI.core.models import UserPreferences
from ClipAI.services.user_preferences import UserPreferencesCoordinator


class MemoryStore:
    def __init__(self, preferences: UserPreferences | None = None, *, fail: bool = False) -> None:
        self.preferences = preferences or UserPreferences()
        self.fail = fail
        self.saved: list[UserPreferences] = []

    def load(self) -> UserPreferences:
        return self.preferences

    def save(self, preferences: UserPreferences) -> None:
        if self.fail:
            raise OSError("disk unavailable")
        self.preferences = preferences
        self.saved.append(preferences)


def test_entry_numeric_migration_counts_five_displays_through_shared_gate():
    store = MemoryStore()
    coordinator = UserPreferencesCoordinator(store)
    for index in range(5):
        assert coordinator.entry_numeric_hint_available
        update = coordinator.begin_entry_numeric_hint(str(index))
        assert update.work is not None
        assert coordinator.begin_set_inline_input_mode("minimal", "competing").ignored
        assert coordinator.execute(update.work) == ""
        coordinator.complete(str(index))
    assert not coordinator.entry_numeric_hint_available
    assert coordinator.begin_entry_numeric_hint("sixth").ignored
    assert store.preferences.entry_numeric_hint_count == 5


def test_failed_entry_numeric_hint_save_does_not_consume_display_allowance():
    coordinator = UserPreferencesCoordinator(MemoryStore(fail=True))
    update = coordinator.begin_entry_numeric_hint("failed")
    assert coordinator.execute(update.work)
    coordinator.complete("failed", "save failed")
    assert coordinator.entry_numeric_hint_available


def test_learning_speed_survives_reload_separately_from_general_speed():
    store = MemoryStore(UserPreferences(speech_speed="fast"))
    coordinator = UserPreferencesCoordinator(store)
    work = coordinator.begin_set_speech_speed("slow", "card-speed", learning=True).work
    assert work is not None
    assert coordinator.execute(work) == ""
    restored = UserPreferencesCoordinator(store)
    assert restored.current_learning_rate() == "-25%"
    assert restored.current_speech_rate() == "+25%"


def test_missing_speed_uses_normal_without_rewriting_preferences() -> None:
    store = MemoryStore()
    coordinator = UserPreferencesCoordinator(store, base_speech_rate="+0%")

    update = coordinator.begin_set_speech_speed("normal", "speed-1")

    assert coordinator.speech_speed_state.selected_speed == "normal"
    assert coordinator.current_speech_rate() == "+0%"
    assert update.ignored is True
    assert store.saved == []


def test_inline_mode_becomes_active_only_after_successful_atomic_save() -> None:
    store = MemoryStore()
    coordinator = UserPreferencesCoordinator(store)
    update = coordinator.begin_set_inline_input_mode("minimal", "mode-1")

    assert update.inline_input_mode.selected_mode == "choice"
    assert update.inline_input_mode.pending_mode == "minimal"
    assert coordinator.inline_input_mode == "choice"
    assert coordinator.execute(update.work) == ""
    assert coordinator.inline_input_mode == "minimal"
    assert coordinator.complete("mode-1").inline_input_mode.selected_mode == "minimal"


def test_failed_inline_mode_save_keeps_choice_and_clears_pending_on_completion() -> None:
    store = MemoryStore(fail=True)
    coordinator = UserPreferencesCoordinator(store)
    update = coordinator.begin_set_inline_input_mode("minimal", "mode-1")
    error = coordinator.execute(update.work)

    assert error
    assert coordinator.inline_input_mode == "choice"
    completed = coordinator.complete("mode-1", error)
    assert completed.inline_input_mode.selected_mode == "choice"
    assert completed.inline_input_mode.pending_mode is None


def test_custom_legacy_rate_is_preserved_until_a_preset_is_saved() -> None:
    store = MemoryStore()
    coordinator = UserPreferencesCoordinator(store, base_speech_rate="+12%")

    assert coordinator.speech_speed_state.selected_speed is None
    assert coordinator.current_speech_rate() == "+12%"

    update = coordinator.begin_set_speech_speed("fast", "speed-1")
    assert update.speech_speed.pending_speed == "fast"
    assert coordinator.execute(update.work) == ""
    completed = coordinator.complete("speed-1")

    assert completed.speech_speed.selected_speed == "fast"
    assert completed.speech_speed.pending_speed is None
    assert coordinator.current_speech_rate() == "+25%"
    assert store.preferences.speech_speed == "fast"


def test_failed_speed_save_keeps_authoritative_selection() -> None:
    coordinator = UserPreferencesCoordinator(MemoryStore(fail=True), base_speech_rate="+0%")
    update = coordinator.begin_set_speech_speed("super_fast", "speed-1")

    assert update.speech_speed.selected_speed == "normal"
    assert update.speech_speed.update_pending is True
    error = coordinator.execute(update.work)
    completed = coordinator.complete("speed-1", error)

    assert completed.speech_speed.selected_speed == "normal"
    assert completed.speech_speed.update_pending is False
    assert completed.error


def test_user_preference_gate_rejects_overlapping_guidance_change() -> None:
    coordinator = UserPreferencesCoordinator(MemoryStore())

    speed = coordinator.begin_set_speech_speed("fast", "speed-1")
    guidance = coordinator.begin_set_guidance_enabled(True, "guidance-1")

    assert speed.work is not None
    assert guidance.ignored is True
    assert guidance.guidance.update_pending is True


def test_unavailable_speech_disables_and_rejects_speed_updates() -> None:
    coordinator = UserPreferencesCoordinator(MemoryStore(), speech_available=False)

    update = coordinator.begin_set_speech_speed("fast", "speed-1")

    assert coordinator.speech_speed_state.available is False
    assert update.ignored is True


def test_stale_completion_cannot_clear_newer_pending_preference() -> None:
    coordinator = UserPreferencesCoordinator(MemoryStore())
    coordinator.begin_set_speech_speed("fast", "speed-1")

    stale = coordinator.complete("older")

    assert stale.ignored is True
    assert coordinator.speech_speed_state.pending_speed == "fast"


def test_stale_work_cannot_overwrite_a_newer_preference() -> None:
    store = MemoryStore()
    coordinator = UserPreferencesCoordinator(store)
    old = coordinator.begin_set_speech_speed("fast", "speed-1").work
    coordinator.complete("speed-1", "cancelled")
    newer = coordinator.begin_set_speech_speed("super_fast", "speed-2").work

    assert coordinator.execute(old) == ""
    assert store.saved == []
    assert coordinator.execute(newer) == ""
    coordinator.complete("speed-2")
    assert coordinator.current_speech_rate() == "+50%"


def test_voice_enablement_and_language_use_the_existing_single_preference_gate() -> None:
    store = MemoryStore()
    coordinator = UserPreferencesCoordinator(store)
    enabled = coordinator.begin_set_voice_enabled(True, "voice-enable")

    assert enabled.voice.enabled is False
    assert enabled.voice.update_pending is True
    assert coordinator.begin_set_voice_language("en-US", "voice-language").ignored is True
    assert coordinator.execute(enabled.work) == ""
    coordinator.complete("voice-enable")
    assert coordinator.voice_preferences.enabled is True

    language = coordinator.begin_set_voice_language("en-US", "voice-language")
    assert coordinator.execute(language.work) == ""
    coordinator.complete("voice-language")
    assert coordinator.voice_preferences.language == "en-US"


def test_entry_panel_density_uses_the_existing_preference_gate() -> None:
    store = MemoryStore()
    coordinator = UserPreferencesCoordinator(store)

    update = coordinator.begin_set_entry_panel_density("compact", "panel-density")

    assert update.work is not None
    assert coordinator.execute(update.work) == ""
    coordinator.complete("panel-density")
    assert coordinator.entry_panel_density == "compact"
    assert store.preferences.entry_panel_density == "compact"


def test_newer_entry_panel_density_replaces_an_unsettled_density_write() -> None:
    store = MemoryStore()
    coordinator = UserPreferencesCoordinator(store)
    compact = coordinator.begin_set_entry_panel_density("compact", "compact")
    detailed = coordinator.begin_set_entry_panel_density("detailed", "detailed")

    assert coordinator.execute(compact.work) == ""
    assert store.saved == []
    assert coordinator.execute(detailed.work) == ""
    coordinator.complete("detailed")
    assert coordinator.entry_panel_density == "detailed"


def test_popup_opacity_shares_the_save_gate_and_recovers_after_failure() -> None:
    store = MemoryStore(fail=True)
    coordinator = UserPreferencesCoordinator(store)
    pending = coordinator.begin_set_popup_opacity(60, "fail")

    assert pending.popup_opacity.percent == 75
    assert pending.popup_opacity.pending_percent == 60
    assert coordinator.begin_set_popup_opacity(90, "competing").ignored
    assert coordinator.begin_set_inline_input_mode("minimal", "competing").ignored
    assert pending.work is not None
    error = coordinator.execute(pending.work)
    assert "Could not save Popup Opacity" in error
    assert coordinator.complete("stale").ignored
    failed = coordinator.complete("fail", error)
    assert failed.popup_opacity.percent == 75
    assert not failed.popup_opacity.update_pending

    store.fail = False
    work = coordinator.begin_set_popup_opacity(90, "retry").work
    assert work is not None
    assert coordinator.execute(work) == ""
    assert coordinator.complete("retry").popup_opacity.percent == 90
    assert UserPreferencesCoordinator(store).popup_opacity_state.percent == 90
    assert coordinator.begin_set_popup_opacity(0, "invalid").ignored


def test_english_direct_paste_persistence_requires_boolean_opt_in(tmp_path):
    import json
    from ClipAI.platform.user_preferences import JsonUserPreferencesStore

    path = tmp_path / "prefs.json"
    store = JsonUserPreferencesStore(path)
    coordinator = UserPreferencesCoordinator(store)
    assert not coordinator.english_direct_paste
    for enabled in (True, False):
        update = coordinator.begin_english_direct_paste(enabled, str(enabled))
        assert update.work and coordinator.english_direct_paste != enabled
        assert not coordinator.execute(update.work)
        coordinator.complete(update.work.operation_id)
        assert UserPreferencesCoordinator(store).english_direct_paste is enabled
    data = json.loads(path.read_text())
    data["english_direct_paste"] = 1
    path.write_text(json.dumps(data))
    assert not store.load().english_direct_paste
    coordinator = UserPreferencesCoordinator(MemoryStore(fail=True))
    update = coordinator.begin_english_direct_paste(True, "fail")
    assert "無法儲存快捷鍵輸出設定" in coordinator.execute(update.work)
    assert not coordinator.english_direct_paste


def test_direct_replacement_preferences_are_independent_and_default_to_preview(tmp_path):
    from ClipAI.core.models import EntryActionRef
    from ClipAI.platform.user_preferences import JsonUserPreferencesStore

    store = JsonUserPreferencesStore(tmp_path / "preferences.json")
    coordinator = UserPreferencesCoordinator(store)
    japanese = EntryActionRef("translate_to_english", "long")
    shorten = EntryActionRef("shorten_content", "short")
    learning = EntryActionRef("english_companion", "short")
    assert not coordinator.direct_paste_for(japanese)
    assert not coordinator.direct_paste_for(shorten)
    assert coordinator.begin_action_direct_paste(learning, True, "learning").ignored
    for action in (japanese, shorten):
        work = coordinator.begin_action_direct_paste(action, True, action.action_id).work
        assert work is not None
        assert not coordinator.direct_paste_for(action)
        coordinator.complete(work.operation_id, coordinator.execute(work))
    reloaded = UserPreferencesCoordinator(store)
    assert reloaded.direct_paste_for(japanese)
    assert reloaded.direct_paste_for(shorten)
    assert not reloaded.english_direct_paste
    work = reloaded.begin_action_direct_paste(japanese, False, "preview").work
    assert work is not None
    reloaded.complete(work.operation_id, reloaded.execute(work))
    final = UserPreferencesCoordinator(store)
    assert not final.direct_paste_for(japanese)
    assert final.direct_paste_for(shorten)
