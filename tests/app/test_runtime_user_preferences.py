from types import SimpleNamespace

from ClipAI.app.runtime_user_preferences import UserPreferencesRuntimeModule
from ClipAI.core.models import UserPreferences
from ClipAI.services.user_preferences import UserPreferencesCoordinator


def test_entry_numeric_hint_display_uses_existing_background_preference_gate():
    saved, tasks, commands = [], [], []
    coordinator = UserPreferencesCoordinator(SimpleNamespace(load=lambda: UserPreferences(), save=saved.append))
    module = UserPreferencesRuntimeModule(
        supervisor=SimpleNamespace(submit=lambda identity, work, failed, **kwargs: tasks.append(work)),
        enqueue=commands.append, user_preferences=coordinator,
    )
    assert module.consume_entry_numeric_hint()
    assert saved == []
    assert not module.consume_entry_numeric_hint()
    tasks.pop()()
    assert saved[-1].entry_numeric_hint_count == 1
    module.handle(commands.pop())
    assert module.consume_entry_numeric_hint()



def test_popup_opacity_dispatch_projects_pending_then_saved_to_both_presenters():
    from ClipAI.core.commands import PopupOpacityPreferencesCompleted, SetPopupOpacity
    from ClipAI.core.models import PopupOpacityState

    saved, tasks, commands = [], [], []
    tray, popup = [], []
    coordinator = UserPreferencesCoordinator(SimpleNamespace(load=UserPreferences, save=saved.append))
    module = UserPreferencesRuntimeModule(
        supervisor=SimpleNamespace(submit=lambda identity, work, failed, **kwargs: tasks.append(work)),
        enqueue=commands.append,
        user_preferences=coordinator,
        popup_opacity_presenters=(
            SimpleNamespace(set_popup_opacity=tray.append),
            SimpleNamespace(set_popup_opacity=popup.append),
        ),
    )

    module.handle(SetPopupOpacity(60, "opacity-1"))
    assert tray == popup == [PopupOpacityState(75, 60, True)]
    assert saved == []
    tasks.pop()()
    assert saved[0].popup_opacity == 60
    assert commands == [PopupOpacityPreferencesCompleted("opacity-1")]
    module.handle(commands.pop())
    assert tray == popup == [PopupOpacityState(75, 60, True), PopupOpacityState(60)]


def test_shortcut_output_projects_saved_and_failed_preferences(tmp_path):
    from ClipAI.core.commands import SetEnglishDirectPaste
    from ClipAI.core.models import ShortcutOutputSettingsState
    from ClipAI.platform.user_preferences import JsonUserPreferencesStore
    from ClipAI.services.user_preferences import SHORTCUT_OUTPUT_SAVE_ERROR

    store = JsonUserPreferencesStore(tmp_path / "preferences.json")
    tasks, commands, projections = [], [], []
    module = UserPreferencesRuntimeModule(
        supervisor=SimpleNamespace(submit=lambda _identity, work, failed, **_kwargs: tasks.append((work, failed))),
        enqueue=commands.append,
        user_preferences=UserPreferencesCoordinator(store),
        present_shortcut_output_settings=projections.append,
    )
    assert module.shortcut_output_settings == ShortcutOutputSettingsState(False)
    module.handle(SetEnglishDirectPaste(True, "enable"))
    assert projections[-1] == ShortcutOutputSettingsState(False, pending=True)
    tasks.pop()[0]()
    module.handle(commands.pop())
    assert projections[-1] == ShortcutOutputSettingsState(True, message="已儲存")
    assert UserPreferencesCoordinator(store).english_direct_paste

    module.handle(SetEnglishDirectPaste(False, "disable"))
    assert projections[-1] == ShortcutOutputSettingsState(True, pending=True)
    tasks.pop()[1](OSError("save failed"))
    module.handle(commands.pop())
    assert projections[-1] == ShortcutOutputSettingsState(True, message=SHORTCUT_OUTPUT_SAVE_ERROR)
    assert module.english_direct_paste and UserPreferencesCoordinator(store).english_direct_paste
