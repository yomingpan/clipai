from __future__ import annotations

import sys

from ClipAI.core.models import ActionLanguagePackDescriptor, ActionLanguagePackIdentity, ActionLanguagePackRecovery, ActionLanguagePackSelectionState, GuidancePreferences, InlineInputModeState, ModelSelectionState, ProviderOption, ProviderSelectionState, SpeechSpeedState
from ClipAI.core.voice import VoiceCapabilityPhase, VoiceProjection
from ClipAI.ui.tray import SHORTCUT_GUIDE_MENU_LABEL, STATUS_COLORS, TrayController, create_tray_image


class MenuItem:
    def __init__(self, text, action, **kwargs) -> None:
        if callable(action) and hasattr(action, "__code__") and action.__code__.co_argcount > 2:
            raise ValueError(action)
        self.text = text
        self.action = action
        self.checked = kwargs.get("checked")
        self.enabled = kwargs.get("enabled")
        self.radio = kwargs.get("radio", False)


class Menu:
    SEPARATOR = object()

    def __init__(self, *items) -> None:
        self.items = items


class Pystray:
    Menu = Menu
    MenuItem = MenuItem

    class Icon:
        def __init__(self, name, icon, title, *, menu) -> None:
            self.name = name
            self.icon = icon
            self.title = title
            self.menu = menu
            self.menu_updates = 0

        def run(self) -> None:
            pass

        def stop(self) -> None:
            pass

        def update_menu(self) -> None:
            self.menu_updates += 1


def test_tray_groups_daily_controls_before_settings_and_support_without_positions(monkeypatch):
    monkeypatch.setitem(sys.modules, "pystray", Pystray)
    calls = []
    tray = TrayController(
        lambda: calls.append("quit"), lambda: calls.append("export"),
        on_open_provider_settings=lambda: calls.append("settings"),
        on_open_personal_styles=lambda: calls.append("styles"),
        on_open_shortcut_guide=lambda: calls.append("shortcuts"),
        on_open_about=lambda: calls.append("about"),
        on_show_last_error=lambda: calls.append("error"),
        voice=VoiceProjection(VoiceCapabilityPhase.READY, "zh-TW"),
        on_enable_voice=lambda: None, on_disable_voice=lambda: None,
        on_manage_voice_permission=lambda: None,
        on_set_voice_language=lambda _language: None,
        inline_input_mode=InlineInputModeState("minimal"),
        on_set_inline_input_mode=lambda _mode: None,
        speech_speed=SpeechSpeedState("normal"), on_set_speech_speed=lambda _speed: None,
        action_language_selection=_action_language_state(), on_select_action_language=lambda _pack: None,
    )
    tray.start()
    try:
        items = [item for item in tray._icon.menu.items if item is not Menu.SEPARATOR]
        labels = [item.text(None) if callable(item.text) else item.text for item in items]
        assert labels == [
            "ClipAI · Ready", "No provider configured", "Voice Input: 繁體中文",
            "Inline Dictation: Minimal Input", "Speech Speed: Normal",
            "Settings & Models…", "Personal Styles…", "Action Language",
            "Shortcut Guide…", "Support and Diagnostics", "About & Updates…", "Quit",
        ]
        assert items[0].enabled is False and items[1].enabled is False
        inline = items[3].action.items
        assert [item.text for item in inline] == ["Full Choice", "Minimal Input"]
        assert [item.text for item in items[7].action.items] == ["繁體中文", "日本語"]
        voice_items = items[2].action.items
        assert [item.text for item in voice_items[:2]] == ["繁體中文", "English"]
        assert voice_items[2] is Menu.SEPARATOR
        assert voice_items[-2].text == "Manage Microphone Permission…"
        assert voice_items[-1].text(None) == "Disable Voice Input"
        for index in (5, 6, 8, 10):
            items[index].action(None, None)
        support = items[9].action.items
        assert [item.text for item in support] == ["Show Last Error", "Export Diagnostics…"]
        for item in support:
            item.action(None, None)
        assert calls == ["settings", "styles", "shortcuts", "about", "error", "export"]
    finally:
        tray.stop()


def test_tray_inline_mode_stays_checked_on_saved_value_while_save_is_pending() -> None:
    selected = []
    tray = TrayController(
        lambda: None,
        voice=VoiceProjection(VoiceCapabilityPhase.READY, "zh-TW"),
        on_enable_voice=lambda: None,
        on_disable_voice=lambda: None,
        inline_input_mode=InlineInputModeState(),
        on_set_inline_input_mode=selected.append,
    )
    mode_menu = tray._build_inline_dictation_menu(Pystray)
    choice, minimal = mode_menu.action.items[:2]
    assert mode_menu.text(None) == "Inline Dictation: Full Choice"
    assert choice.text == "Full Choice"
    assert minimal.text == "Minimal Input"
    assert choice.checked(None) and not minimal.checked(None)
    minimal.action(None, None)
    assert selected == ["minimal"]

    tray.set_inline_input_mode(InlineInputModeState("choice", "minimal", True))
    assert mode_menu.text(None) == "Inline Dictation: Full Choice (Saving...)"
    assert choice.checked(None) and not minimal.checked(None)
    assert not minimal.enabled(None)
    tray.set_inline_input_mode(InlineInputModeState("minimal"))
    assert minimal.checked(None)
    assert mode_menu.text(None) == "Inline Dictation: Minimal Input"


class NotificationIcon:
    def __init__(self) -> None:
        self.notifications: list[tuple[str, str]] = []

    def notify(self, message: str, title: str) -> None:
        self.notifications.append((message, title))


def test_tray_image_uses_requested_size_and_status_palette() -> None:
    image = create_tray_image("processing", size=32)
    assert image.size == (32, 32)
    assert STATUS_COLORS["processing"] == (255, 140, 0)


def test_tray_memory_indicator_changes_rendered_pixels() -> None:
    idle = create_tray_image("idle", memory_active=False)
    memory = create_tray_image("idle", memory_active=True)
    assert idle.tobytes() != memory.tobytes()


def test_tray_status_is_a_dumb_projection_without_reset_timer() -> None:
    tray = TrayController(lambda: None)
    tray.set_status("success")
    assert tray._status == "success"
    tray.stop()


def test_tray_projects_status_and_current_configuration_as_compact_summaries() -> None:
    tray = TrayController(
        lambda: None,
        model_selection=ModelSelectionState("openai", ("gpt-test",), "gpt-test"),
        provider_selection=ProviderSelectionState((ProviderOption("openai", "OpenAI", ("gpt-test",), "gpt-test", True),), "openai"),
    )
    assert tray._configuration_summary() == "OpenAI · gpt-test"
    tray.set_status("error")
    assert tray._status == "error"
    assert tray._tooltip() == "ClipAI vdevelopment · Needs attention · OpenAI · gpt-test"


def test_tray_top_menu_and_tooltip_show_the_application_version() -> None:
    tray = TrayController(lambda: None, application_version="3.6.5")

    assert tray._application_label() == "ClipAI · Ready"
    assert tray._tooltip() == "ClipAI v3.6.5 · Ready · No provider configured"

    tray.stop()


def test_tray_notification_uses_the_existing_icon() -> None:
    tray = TrayController(lambda: None)
    icon = NotificationIcon()
    tray._icon = icon

    tray.notify("ClipAI", "Configuration saved")

    assert icon.notifications == [("Configuration saved", "ClipAI")]


def test_tray_keeps_diagnostics_callback_separate_from_export_work() -> None:
    events: list[str] = []
    tray = TrayController(lambda: None, lambda: events.append("export"))
    assert tray._on_export_diagnostics is not None
    tray._on_export_diagnostics()
    assert events == ["export"]


def test_tray_exposes_english_keyboard_shortcut_entry_callback() -> None:
    events = []
    tray = TrayController(lambda: None, on_open_shortcut_guide=lambda: events.append("open"))

    assert SHORTCUT_GUIDE_MENU_LABEL == "Shortcut Guide…"
    assert tray._on_open_shortcut_guide is not None
    tray._on_open_shortcut_guide()
    assert events == ["open"]


def test_tray_model_menu_projects_only_available_models_and_checks_active() -> None:
    tray = TrayController(
        lambda: None,
        model_selection=ModelSelectionState("openai", ("small", "large"), "small"),
        on_select_model=lambda _provider, _model: None,
    )
    root = tray._build_model_menu(Pystray)
    assert root.text == "Model: small"
    assert [item.text for item in root.action.items] == ["small", "large"]
    assert root.action.items[0].checked(None) is True
    assert root.action.items[1].checked(None) is False
    assert all(item.action.__code__.co_argcount == 2 for item in root.action.items)


def test_tray_model_click_enters_pending_and_emits_typed_values_once() -> None:
    events: list[tuple[str, str]] = []
    tray = TrayController(
        lambda: None,
        model_selection=ModelSelectionState("openai", ("small", "large"), "small"),
        on_select_model=lambda provider, model: events.append((provider, model)),
    )
    root = tray._build_model_menu(Pystray)
    root.action.items[1].action(None, None)
    root.action.items[0].action(None, None)
    pending = tray._build_model_menu(Pystray)
    assert events == [("openai", "large")]
    assert pending.text == "Model (large)..."
    assert all(item.enabled(None) is False for item in pending.action.items)


def test_tray_accepts_authoritative_model_projection_after_pending() -> None:
    tray = TrayController(
        lambda: None,
        model_selection=ModelSelectionState("openai", ("small", "large"), "small", "large"),
        on_select_model=lambda _provider, _model: None,
    )
    tray.set_model_selection(ModelSelectionState("openai", ("small", "large"), "large"))
    root = tray._build_model_menu(Pystray)
    assert root.text == "Model: large"
    assert root.action.items[1].checked(None) is True


def test_tray_provider_menu_projects_options_and_emits_selection() -> None:
    events: list[str] = []
    selection = ProviderSelectionState(
        (
            ProviderOption("openai", "OpenAI", ("small",), "small", True),
            ProviderOption("gemini", "Gemini", ("flash",), "flash", True),
        ),
        "openai",
    )
    tray = TrayController(
        lambda: None,
        provider_selection=selection,
        on_select_provider=events.append,
    )
    root = tray._build_provider_menu(Pystray)
    assert root.text == "Provider: openai"
    assert [item.text for item in root.action.items] == ["OpenAI", "Gemini"]
    root.action.items[1].action(None, None)
    assert events == ["gemini"]
    assert tray._build_provider_menu(Pystray).text == "Provider (gemini)..."


def _action_language_state(
    *,
    selected="zh-TW",
    pending=None,
    restart=False,
    recovery=None,
):
    zh = ActionLanguagePackIdentity("zh-TW", "1.0.0", "zh-TW")
    ja = ActionLanguagePackIdentity("ja-JP", "1.0.0", "ja-JP")
    return ActionLanguagePackSelectionState(
        (
            ActionLanguagePackDescriptor(zh, "繁體中文"),
            ActionLanguagePackDescriptor(ja, "日本語"),
        ),
        zh,
        selected,
        pending_pack_id=pending,
        restart_required=restart,
        recovery=recovery,
    )


def test_action_language_menu_checks_saved_selection_without_optimism() -> None:
    events = []
    tray = TrayController(
        lambda: None,
        action_language_selection=_action_language_state(),
        on_select_action_language=events.append,
    )

    menu = tray._build_action_language_menu(Pystray)
    zh, ja = menu.action.items
    ja.action(None, None)

    assert menu.text(None) == "Action Language"
    assert [item.checked(None) for item in (zh, ja)] == [True, False]
    assert events == ["ja-JP"]
    assert [item.checked(None) for item in (zh, ja)] == [True, False]


def test_action_language_pending_disables_all_options_and_preserves_check() -> None:
    tray = TrayController(
        lambda: None,
        action_language_selection=_action_language_state(pending="ja-JP"),
        on_select_action_language=lambda _pack_id: None,
    )

    menu = tray._build_action_language_menu(Pystray)

    assert menu.text(None) == "Action Language (saving...; current: 繁體中文)"
    assert [item.checked(None) for item in menu.action.items] == [True, False]
    assert all(item.enabled(None) is False for item in menu.action.items)


def test_action_language_restart_label_distinguishes_active_and_selected() -> None:
    tray = TrayController(
        lambda: None,
        action_language_selection=_action_language_state(
            selected="ja-JP",
            restart=True,
        ),
        on_select_action_language=lambda _pack_id: None,
    )

    menu = tray._build_action_language_menu(Pystray)

    assert menu.text(None) == (
        "Action Language (current: 繁體中文; after restart: 日本語)"
    )
    assert [item.checked(None) for item in menu.action.items] == [False, True]


def test_action_language_recovery_keeps_unavailable_requested_id_checked() -> None:
    recovery = ActionLanguagePackRecovery(
        "missing",
        "pack_missing",
        "action_language_pack.pack_missing",
    )
    state = _action_language_state(selected="missing", recovery=recovery)
    state = ActionLanguagePackSelectionState(
        (state.available_packs[0],),
        state.active_pack,
        state.selected_pack_id,
        recovery=state.recovery,
    )
    tray = TrayController(
        lambda: None,
        action_language_selection=state,
        on_select_action_language=lambda _pack_id: None,
    )

    menu = tray._build_action_language_menu(Pystray)
    unavailable = menu.action.items[-1]

    assert menu.text(None) == (
        "Action Language (selection unavailable; current: 繁體中文)"
    )
    assert unavailable.text == "missing (unavailable)"
    assert unavailable.checked is True
    assert unavailable.enabled is False


def test_tray_marks_custom_current_model_and_disables_during_refresh() -> None:
    tray = TrayController(
        lambda: None,
        model_selection=ModelSelectionState("openai", ("custom-model",), "custom-model", refreshing=True, custom_models=("custom-model",)),
        on_select_model=lambda _provider, _model: None,
    )
    root = tray._build_model_menu(Pystray)
    assert root.text == "Model (refreshing)..."
    assert root.action.items[0].text == "custom-model (custom/current)"
    assert root.action.items[0].enabled(None) is False


def test_tray_disables_provider_and_model_mutations_during_configuration_operation() -> None:
    events = []
    providers = (
        ProviderOption("openai", "OpenAI", ("small", "large"), "small", True),
        ProviderOption("gemini", "Gemini", ("flash",), "flash", True),
    )
    tray = TrayController(
        lambda: None,
        model_selection=ModelSelectionState("openai", ("small", "large"), "small", configuration_pending=True),
        provider_selection=ProviderSelectionState(providers, "openai", configuration_pending=True),
        on_select_model=lambda provider, model: events.append((provider, model)),
        on_select_provider=lambda provider: events.append(provider),
    )

    model_menu = tray._build_model_menu(Pystray)
    provider_menu = tray._build_provider_menu(Pystray)
    model_menu.action.items[1].action(None, None)
    provider_menu.action.items[1].action(None, None)

    assert model_menu.text == "Model (updating)..."
    assert provider_menu.text == "Provider (updating)..."
    assert all(item.enabled(None) is False for item in model_menu.action.items)
    assert all(item.enabled(None) is False for item in provider_menu.action.items)
    assert events == []


def test_guidance_menu_emits_intents_without_optimistically_changing_checked_state() -> None:
    events = []
    tray = TrayController(
        lambda: None,
        guidance_preferences=GuidancePreferences(True, frozenset({"shorten"})),
        on_set_first_use_hints=lambda enabled: events.append(("set", enabled)),
        on_reset_first_use_hints=lambda: events.append(("reset",)),
    )
    menu = tray._build_guidance_menu(Pystray)
    toggle, reset = menu.action.items

    assert menu.text == "Usage Guidance"
    assert toggle.text == "Show tips the first time each Recipe is used"
    assert reset.text == "Show All Tips Again"

    toggle.action(None, None)
    reset.action(None, None)

    assert events == [("set", False), ("reset",)]
    assert toggle.checked(None) is True


def test_guidance_menu_reflects_only_authoritative_saved_projection() -> None:
    tray = TrayController(
        lambda: None,
        guidance_preferences=GuidancePreferences(True),
        on_set_first_use_hints=lambda _enabled: None,
        on_reset_first_use_hints=lambda: None,
    )
    pending = GuidancePreferences(True, update_pending=True)
    tray.set_guidance_preferences(pending)
    toggle, reset = tray._build_guidance_menu(Pystray).action.items
    assert toggle.checked(None) is True
    assert toggle.enabled(None) is False
    assert reset.enabled(None) is False

    tray.set_guidance_preferences(GuidancePreferences(False))
    toggle = tray._build_guidance_menu(Pystray).action.items[0]
    assert toggle.checked(None) is False
    assert toggle.enabled(None) is True


def test_pause_automatic_speech_waits_for_runtime_confirmation(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "pystray", Pystray)
    requests = []
    tray = TrayController(lambda: None, on_set_automatic_pause=requests.append)
    tray.start()
    try:
        item = next(
            item for item in tray._icon.menu.items
            if item is not Menu.SEPARATOR and item.text == "Pause Automatic Read-Aloud"
        )
        assert not item.checked(None)
        item.action(None, None)
        item.action(None, None)
        assert requests == [True]
        assert not item.checked(None) and not item.enabled(None)
        tray.set_automatic_pause(True)
        assert item.checked(None) and item.enabled(None)
        item.action(None, None)
        assert requests == [True, False]
        assert item.checked(None)
        tray.set_automatic_pause(False)
        assert not item.checked(None) and item.enabled(None)
        assert tray._icon.menu_updates >= 2
    finally:
        tray.stop()


def test_speech_speed_menu_lists_four_presets_and_emits_without_optimistic_selection() -> None:
    events = []
    tray = TrayController(
        lambda: None,
        speech_speed=SpeechSpeedState("normal"),
        on_set_speech_speed=events.append,
    )

    menu = tray._build_speech_speed_menu(Pystray)
    items = menu.action.items

    assert menu.text(None) == "Speech Speed: Normal"
    assert [item.text for item in items] == ["Slow", "Normal", "Fast", "Super Fast"]
    assert [item.checked(None) for item in items] == [False, True, False, False]
    assert all(item.radio is True for item in items)
    assert items[1].enabled(None) is False

    items[2].action(None, None)
    assert events == ["fast"]
    assert items[1].checked(None) is True


def test_speech_speed_menu_projects_saving_without_changing_authoritative_check() -> None:
    tray = TrayController(
        lambda: None,
        speech_speed=SpeechSpeedState("normal", "fast", update_pending=True),
        on_set_speech_speed=lambda _speed: None,
    )

    menu = tray._build_speech_speed_menu(Pystray)

    assert menu.text(None) == "Speech Speed: Normal (Saving...)"
    assert [item.checked(None) for item in menu.action.items] == [False, True, False, False]
    assert all(item.enabled(None) is False for item in menu.action.items)


def test_speech_speed_menu_distinguishes_custom_and_unavailable_states() -> None:
    tray = TrayController(
        lambda: None,
        speech_speed=SpeechSpeedState(None),
        on_set_speech_speed=lambda _speed: None,
    )
    assert tray._build_speech_speed_menu(Pystray).text(None) == "Speech Speed: Custom"

    tray.set_speech_speed(SpeechSpeedState("normal", available=False))
    menu = tray._build_speech_speed_menu(Pystray)
    assert menu.text(None) == "Speech Speed: Normal (Unavailable)"
    assert all(item.enabled(None) is False for item in menu.action.items)


def test_tray_groups_settings_voice_and_support_items(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "pystray", Pystray)
    tray = TrayController(
        lambda: None,
        on_show_last_error=lambda: None,
        on_open_provider_settings=lambda: None,
        on_open_shortcut_guide=lambda: None,
        on_open_personal_styles=lambda: None,
        speech_speed=SpeechSpeedState("normal"),
        on_set_speech_speed=lambda _speed: None,
        voice=VoiceProjection(VoiceCapabilityPhase.DISABLED, "zh-TW"),
        on_enable_voice=lambda: None,
        on_disable_voice=lambda: None,
        inline_input_mode=InlineInputModeState("minimal"),
        on_set_inline_input_mode=lambda _mode: None,
        on_open_about=lambda: None,
    )

    tray.start()
    tray._thread.join(timeout=1)
    assert tray._icon.menu.items[0].text(None) == "ClipAI · Ready"
    items = tray._icon.menu.items
    settings_index = next(index for index, item in enumerate(items) if getattr(item, "text", None) == "Settings & Models…")
    shortcut_index = next(index for index, item in enumerate(items) if getattr(item, "text", None) == "Shortcut Guide…")
    speech_index = next(index for index, item in enumerate(items) if callable(getattr(item, "text", None)) and item.text(None) == "Speech Speed: Normal")
    voice_index = next(index for index, item in enumerate(items) if callable(getattr(item, "text", None)) and item.text(None).startswith("Voice Input"))
    inline_index = next(index for index, item in enumerate(items) if callable(getattr(item, "text", None)) and item.text(None) == "Inline Dictation: Minimal Input")
    support_index = next(index for index, item in enumerate(items) if getattr(item, "text", None) == "Support and Diagnostics")
    about_index = next(index for index, item in enumerate(items) if getattr(item, "text", None) == "About & Updates…")

    assert voice_index == 3
    assert inline_index == voice_index + 1
    assert speech_index == inline_index + 1
    assert items[speech_index + 1] is Menu.SEPARATOR
    assert settings_index == speech_index + 2
    assert items[settings_index + 1].text == "Personal Styles…"
    assert shortcut_index == settings_index + 2
    assert items[shortcut_index + 1] is Menu.SEPARATOR
    assert support_index == shortcut_index + 2
    assert about_index == support_index + 1


def test_voice_menu_projects_authoritative_state_without_optimistic_toggle() -> None:
    events = []
    tray = TrayController(
        lambda: None,
        voice=VoiceProjection(VoiceCapabilityPhase.SETUP_REQUIRED, "zh-TW"),
        on_enable_voice=lambda: events.append("enable"),
        on_disable_voice=lambda: events.append("disable"),
        on_manage_voice_permission=lambda: events.append("manage"),
    )
    menu = tray._build_voice_menu(Pystray)
    assert menu.text(None) == "Voice Input: Setup Required · 繁體中文"
    manage, toggle = menu.action.items
    assert toggle.text(None) == "Enable Voice Input"
    assert toggle.enabled(None) is True
    assert manage.enabled(None) is False
    toggle.action(None, None)
    assert events == ["enable"]


def test_existing_voice_menu_reprojects_enable_and_disable_after_authoritative_update(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "pystray", Pystray)
    events: list[str] = []
    tray = TrayController(
        lambda: None,
        voice=VoiceProjection(VoiceCapabilityPhase.SETUP_REQUIRED, "zh-TW"),
        on_enable_voice=lambda: events.append("enable"),
        on_disable_voice=lambda: events.append("disable"),
    )
    tray.start()
    tray._thread.join(timeout=1)
    menu = next(
        item
        for item in tray._icon.menu.items
        if callable(getattr(item, "text", None)) and item.text(None).startswith("Voice Input")
    )
    toggle = menu.action.items[-1]

    tray.set_voice_projection(VoiceProjection(VoiceCapabilityPhase.READY, "zh-TW"))

    assert tray._icon.menu_updates == 1
    assert menu.text(None) == "Voice Input: 繁體中文"
    assert toggle.text(None) == "Disable Voice Input"
    assert toggle.enabled(None) is True
    toggle.action(None, None)

    tray.set_voice_projection(VoiceProjection(VoiceCapabilityPhase.DISABLED, "zh-TW"))

    assert tray._icon.menu_updates == 2
    assert menu.text(None) == "Voice Input: Disabled · 繁體中文"
    assert toggle.text(None) == "Enable Voice Input"
    assert toggle.enabled(None) is True
    toggle.action(None, None)
    assert events == ["disable", "enable"]


def test_voice_menu_exposes_permission_repair_when_microphone_is_blocked() -> None:
    events = []
    tray = TrayController(
        lambda: None,
        voice=VoiceProjection(VoiceCapabilityPhase.PERMISSION_BLOCKED, "zh-TW"),
        on_enable_voice=lambda: None,
        on_disable_voice=lambda: None,
        on_manage_voice_permission=lambda: events.append("manage"),
    )

    menu = tray._build_voice_menu(Pystray)
    manage = menu.action.items[-2]
    assert manage.text == "Manage Microphone Permission…"
    assert manage.enabled(None) is True
    manage.action(None, None)
    assert events == ["manage"]


def test_voice_language_is_one_level_deep_and_pending_keeps_saved_choice() -> None:
    events = []
    tray = TrayController(
        lambda: None,
        voice=VoiceProjection(VoiceCapabilityPhase.READY, "zh-TW"),
        on_enable_voice=lambda: None,
        on_disable_voice=lambda: None,
        on_set_voice_language=events.append,
    )
    menu = tray._build_voice_menu(Pystray)
    chinese, english, separator, toggle = menu.action.items
    assert toggle.text(None) == "Disable Voice Input"
    assert separator is Menu.SEPARATOR
    assert [item.text for item in (chinese, english)] == ["繁體中文", "English"]
    assert [item.checked(None) for item in (chinese, english)] == [True, False]
    assert chinese.radio and english.radio
    english.action(None, None)
    assert events == ["en-US"]

    tray.set_voice_projection(VoiceProjection(VoiceCapabilityPhase.READY, "zh-TW", pending_language="en-US"))
    assert menu.text(None) == "Voice Input: 繁體中文 (Saving...)"
    assert [item.checked(None) for item in (chinese, english)] == [True, False]
    assert not english.enabled(None)
    english.action(None, None)
    assert events == ["en-US"]

    tray.set_voice_projection(VoiceProjection(VoiceCapabilityPhase.READY, "en-US"))
    assert menu.text(None) == "Voice Input: English"
    assert [item.checked(None) for item in (chinese, english)] == [False, True]


def test_voice_toggle_names_pending_and_cleanup_retry_states() -> None:
    events = []
    tray = TrayController(
        lambda: None,
        voice=VoiceProjection(VoiceCapabilityPhase.REQUESTING_PERMISSION, "zh-TW"),
        on_enable_voice=lambda: events.append("enable"),
        on_disable_voice=lambda: events.append("disable"),
    )
    toggle = tray._build_voice_menu(Pystray).action.items[0]
    assert toggle.text(None) == "Enabling Voice Input..."
    assert toggle.enabled(None) is False

    tray.set_voice_projection(VoiceProjection(VoiceCapabilityPhase.DISABLING, "zh-TW"))
    assert toggle.text(None) == "Disabling Voice Input..."
    assert toggle.enabled(None) is False

    tray.set_voice_projection(VoiceProjection(VoiceCapabilityPhase.CLEANUP_UNCONFIRMED, "zh-TW"))
    assert toggle.text(None) == "Retry Disabling Voice Input"
    assert toggle.enabled(None) is True
    toggle.action(None, None)
    assert events == ["disable"]


def test_tray_popup_opacity_menu_projects_saved_and_pending_values(monkeypatch) -> None:
    from ClipAI.core.models import PopupOpacityState

    monkeypatch.setitem(sys.modules, "pystray", Pystray)
    selected = []
    tray = TrayController(lambda: None, popup_opacity=PopupOpacityState(), on_set_popup_opacity=selected.append)
    tray.start()
    try:
        menu = next(
            item for item in tray._icon.menu.items
            if item is not Menu.SEPARATOR and callable(item.text) and item.text(None).startswith("Popup Opacity")
        )
        dim, default, _, opaque = menu.action.items
        assert default.checked(None) and opaque.enabled(None)
        dim.action(None, None)
        assert selected == [60]
        tray.set_popup_opacity(PopupOpacityState(75, 60, True))
        assert menu.text(None) == "Popup Opacity (75%, saving 60%...)"
        assert default.checked(None) and not dim.enabled(None)
        tray.set_popup_opacity(PopupOpacityState(60))
        assert dim.checked(None) and opaque.enabled(None)
    finally:
        tray.stop()


def test_english_direct_tray_position_and_saved_state(monkeypatch):
    from ClipAI.core.models import PopupOpacityState
    monkeypatch.setitem(sys.modules, "pystray", Pystray)
    requests = []
    tray = TrayController(
        lambda: None, popup_opacity=PopupOpacityState(), on_set_popup_opacity=lambda _: None,
        on_set_direct_paste=requests.append, on_open_provider_settings=lambda: None,
    )
    tray.start()
    try:
        items = [item for item in tray._icon.menu.items if item is not Menu.SEPARATOR]
        index = next(i for i, item in enumerate(items) if item.text == "English Direct Paste (Beta)")
        assert items[index-1].text(None).startswith("Popup Opacity")
        assert items[index+1].text.startswith("Settings & Models")
        toggle = items[index]
        assert not toggle.checked(None)
        toggle.action(None, None)
        tray.set_direct_paste(False, True)
        assert not toggle.enabled(None) and not toggle.checked(None)
        toggle.action(None, None)
        tray.set_direct_paste(True, False)
        assert toggle.enabled(None) and toggle.checked(None)
        toggle.action(None, None)
        assert requests == [True, False]
    finally:
        tray.stop()
