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
