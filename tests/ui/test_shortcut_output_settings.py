from scripts.popup_construction_benchmark import make_presenter
from ClipAI.core.commands import CloseShortcutOutputSettings, SetEnglishDirectPaste
from ClipAI.core.models import ShortcutOutputSettingsState

import pytest


@pytest.mark.integration
def test_shortcut_output_dialog_shows_saved_choice_and_save_lifecycle():
    presenter = make_presenter(standby=False)
    commands = []
    presenter.set_command_sink(commands.append)
    try:
        presenter.show_shortcut_output_settings(ShortcutOutputSettingsState(False))
        presenter._root.update()
        dialog = presenter._modals._shortcut_output_dialog
        assert dialog.is_open()
        assert dialog._selection.get() == 0
        dialog._paste.focus_set()
        dialog._window.focus_get().event_generate("<space>")
        command = next(cmd for cmd in commands if isinstance(cmd, SetEnglishDirectPaste))
        assert command.enabled
        assert dialog._message.cget("text") == "儲存中…"
        assert dialog._preview.cget("state") == "disabled"
        assert dialog._selection.get() == 0

        presenter.set_shortcut_output_settings(ShortcutOutputSettingsState(True, message="已儲存"))
        assert dialog._selection.get() == 1
        assert dialog._message.cget("text") == "已儲存"
        assert dialog._preview.cget("state") == "normal"
        dialog._request_close()
        assert isinstance(commands[-1], CloseShortcutOutputSettings)
        presenter.close_shortcut_output_settings()
        assert not dialog.is_open()
        presenter.show_shortcut_output_settings(ShortcutOutputSettingsState(True))
        assert dialog._selection.get() == 1
    finally:
        presenter.stop()
        presenter._destroy_root()
