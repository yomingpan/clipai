from __future__ import annotations

import json
import pytest

from ClipAI.core.models import UserPreferences
from ClipAI.platform.user_preferences import JsonUserPreferencesStore


@pytest.mark.parametrize("schema", [7, 8, 9, 10])
@pytest.mark.parametrize("placement", ["cursor", "bottom_center", "invalid", {"legacy": True}])
def test_retired_positions_are_ignored_without_losing_other_preferences(tmp_path, schema, placement):
    path = tmp_path / "preferences.json"
    store = JsonUserPreferencesStore(path)
    expected = UserPreferences(
        first_use_hints_enabled=True, seen_action_ids=frozenset({"translate"}),
        speech_speed="fast", voice_input_enabled=True, voice_language="en-US",
        entry_panel_density="compact", inline_input_mode="minimal",
        entry_numeric_hint_count=3 if schema >= 9 else 0,
    )
    store.save(expected)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.update(schema_version=schema, popup_placement=placement, inline_dictation_placement=placement)
    path.write_text(json.dumps(payload), encoding="utf-8")
    original = path.read_bytes()
    assert store.load() == expected
    assert path.read_bytes() == original
    store.save(store.load())
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["schema_version"] == 10
    assert "popup_placement" not in saved
    assert "inline_dictation_placement" not in saved
    assert store.load() == expected


def test_preferences_default_disabled_when_file_is_missing(tmp_path) -> None:
    store = JsonUserPreferencesStore(tmp_path / "preferences.json")
    assert store.load() == UserPreferences(inline_input_mode="minimal")
    assert UserPreferences().inline_input_mode == "choice"


def test_corrupt_preferences_keep_legacy_choice_default(tmp_path) -> None:
    path = tmp_path / "preferences.json"
    path.write_text("{corrupt", encoding="utf-8")
    assert JsonUserPreferencesStore(path).load() == UserPreferences()


def test_numeric_migration_count_round_trips_and_legacy_file_starts_at_zero(tmp_path):
    path = tmp_path / "prefs.json"
    store = JsonUserPreferencesStore(path)
    store.save(UserPreferences(entry_numeric_hint_count=4, inline_input_mode="minimal"))
    assert store.load().entry_numeric_hint_count == 4
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["schema_version"] = 8
    payload.pop("entry_numeric_hint_count")
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert store.load().entry_numeric_hint_count == 0
    assert store.load().inline_input_mode == "minimal"


def test_preferences_round_trip_with_schema_and_no_temporary_file(tmp_path) -> None:
    path = tmp_path / "data" / "preferences.json"
    store = JsonUserPreferencesStore(path)
    expected = UserPreferences(False, frozenset({"translate", "shorten"}), "fast")

    store.save(expected)

    assert store.load() == expected
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload == {
        "schema_version": 10,
        "first_use_hints_enabled": False,
        "seen_action_ids": ["shorten", "translate"],
        "speech_speed": "fast",
        "voice_input_enabled": False,
        "voice_language": "zh-TW",
        "entry_panel_density": "detailed",
        "inline_input_mode": "choice",
        "entry_numeric_hint_count": 0,
        "popup_opacity": 75,
    }
    assert list(path.parent.glob("*.tmp")) == []


def test_preferences_round_trip_entry_panel_density(tmp_path) -> None:
    store = JsonUserPreferencesStore(tmp_path / "preferences.json")

    store.save(UserPreferences(entry_panel_density="compact"))

    assert store.load().entry_panel_density == "compact"


def test_inline_mode_round_trip_and_schema_five_defaults_to_choice(tmp_path) -> None:
    path = tmp_path / "preferences.json"
    store = JsonUserPreferencesStore(path)
    store.save(UserPreferences(inline_input_mode="minimal"))
    assert store.load().inline_input_mode == "minimal"

    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["schema_version"] = 5
    payload.pop("inline_input_mode")
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert store.load().inline_input_mode == "choice"


def test_invalid_or_future_preferences_fall_back_safely(tmp_path) -> None:
    path = tmp_path / "preferences.json"
    store = JsonUserPreferencesStore(path)
    path.write_text("[]", encoding="utf-8")
    assert store.load() == UserPreferences()
    path.write_text('{"schema_version": 4}', encoding="utf-8")
    assert store.load() == UserPreferences()


def test_v1_preferences_disable_old_default_but_preserve_seen_actions(tmp_path) -> None:
    path = tmp_path / "preferences.json"
    store = JsonUserPreferencesStore(path)
    path.write_text(
        '{"schema_version": 1, "first_use_hints_enabled": true, "seen_action_ids": ["shorten"]}',
        encoding="utf-8",
    )

    assert store.load() == UserPreferences(False, frozenset({"shorten"}))


def test_v2_preferences_preserve_guidance_without_creating_a_speech_override(tmp_path) -> None:
    path = tmp_path / "preferences.json"
    store = JsonUserPreferencesStore(path)
    path.write_text(
        '{"schema_version": 2, "first_use_hints_enabled": true, "seen_action_ids": ["shorten"]}',
        encoding="utf-8",
    )

    assert store.load() == UserPreferences(True, frozenset({"shorten"}), None)


def test_invalid_speech_speed_does_not_discard_valid_guidance_preferences(tmp_path) -> None:
    path = tmp_path / "preferences.json"
    store = JsonUserPreferencesStore(path)
    path.write_text(
        '{"schema_version": 3, "first_use_hints_enabled": true, "seen_action_ids": ["shorten"], "speech_speed": "turbo"}',
        encoding="utf-8",
    )

    assert store.load() == UserPreferences(True, frozenset({"shorten"}), None)


def test_voice_preferences_round_trip_and_invalid_language_falls_back_to_v3_values(tmp_path) -> None:
    path = tmp_path / "preferences.json"
    store = JsonUserPreferencesStore(path)
    store.save(UserPreferences(voice_input_enabled=True, voice_language="en-US"))
    assert store.load() == UserPreferences(voice_input_enabled=True, voice_language="en-US")

    path.write_text('{"schema_version": 4, "first_use_hints_enabled": false, "seen_action_ids": [], "voice_input_enabled": true, "voice_language": "ja-JP"}', encoding="utf-8")
    assert store.load() == UserPreferences()


def test_popup_opacity_round_trip_and_legacy_fallback(tmp_path):
    path = tmp_path / "preferences.json"
    store = JsonUserPreferencesStore(path)
    store.save(UserPreferences(popup_opacity=60))

    assert JsonUserPreferencesStore(path).load().popup_opacity == 60
    payload = json.loads(path.read_text(encoding="utf-8"))
    del payload["popup_opacity"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert store.load().popup_opacity == 75

    payload["popup_opacity"] = [60]
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert store.load().popup_opacity == 75
