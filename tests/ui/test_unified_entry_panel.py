import tkinter as tk
from dataclasses import replace

import customtkinter as ctk
import pytest

from ClipAI.core.commands import (
    CloseEntryPanel,
    EntryPanelActionSelected,
    EntryPanelBack,
    EntryPanelSlotSelected,
    EntryPanelToggleDensity,
    RetryEntryPanelInput,
    UseEntryPanelClipboard,
)
from ClipAI.core.models import DisplayMetrics, EntryActionRef, EntryInputSourcePreview, EntryPanelOption, EntryPanelSnapshot, PopupBounds
from ClipAI.ui.base_dialog import ACTION_COLOR, ACTION_HOVER_COLOR, MODEL_COLOR
from ClipAI.ui.primary_surface import PrimarySurfaceHost, PrimarySurfaceSpec
from ClipAI.ui.unified_entry_panel import EntryPanelIntentAdapter, UnifiedEntryPanelDialog, _body_render_key, _source_preview_text
from ClipAI.services.entry_panel import EntryPanelCoordinator
from ClipAI.app.config_loader import load_config_bundle


def test_panel_enter_climbs_nested_ctk_widget_without_keyboard_confirm_settle():
    """Panel opens from a held Alt intent, so Enter has no Popup focus-settle gate."""
    from types import SimpleNamespace
    invoked = []
    dialog = UnifiedEntryPanelDialog.__new__(UnifiedEntryPanelDialog)
    dialog.is_primary_content_mounted = lambda: True
    button = SimpleNamespace(master=None, invoke=lambda: invoked.append(True))
    nested = SimpleNamespace(master=SimpleNamespace(master=button))
    assert dialog._on_enter(SimpleNamespace(widget=nested)) == "break"
    assert invoked == [True]


def test_recent_tile_tooltip_keeps_complete_copy_in_specified_order():
    from ClipAI.ui.unified_entry_panel import recent_tile_tooltip
    option = EntryPanelOption(1, "完整標題", "說明", action=EntryActionRef("a", "short"), long_action=EntryActionRef("a", "long"), long_label="深入分析", enabled=False, disabled_reason="目前無法使用")
    assert recent_tile_tooltip(option) == "完整標題\n說明\n長按:深入分析\n目前無法使用"


@pytest.mark.integration
def test_panel_dialog_builds_and_closes_cleanly(monkeypatch) -> None:
    """A native Panel surface must not leave a partial Toplevel on startup."""

    class NativeSurface:
        def activate(self, _window_id: int) -> bool:
            return True

        def hide_from_task_switcher(self, _window_id: int) -> None:
            pass

    class MetricsReader:
        def current(self):
            return DisplayMetrics(1.0, 0, 0, 1920, 1080, 420, 320)

    master = ctk.CTk()
    master.withdraw()
    dialog = None
    host = None
    commands = []
    try:
        host = PrimarySurfaceHost(
            master,
            PrimarySurfaceSpec(PopupBounds(268, 220, 400, 320)),
            NativeSurface(),
        )
        lease = host.acquire()
        dialog = UnifiedEntryPanelDialog(
            master,
            commands.append,
            NativeSurface(),
            MetricsReader(),
            primary_surface_host=host,
            primary_surface_lease=lease,
        )
        snapshot = EntryPanelSnapshot(
            "panel-1",
            "scene",
            source_preview=EntryInputSourcePreview("failed", "無法確認反白內容", True),
            options=(
                EntryPanelOption(
                    1,
                    "測試 Action",
                    action=EntryActionRef("shorten_content", "short"),
                ),
            ),
        )
        dialog.apply(snapshot)
        assert host.mount(lease, dialog) is True
        assert host.show(lease) is True
        dialog.reveal()
        header = dialog._shell.winfo_children()[0]
        title_label = next(
            child
            for child in header.winfo_children()
            if isinstance(child, ctk.CTkLabel) and child.cget("text") == "ClipAI"
        )
        master.update()

        assert not dialog._numeric_hint_label.winfo_ismapped()
        assert (
            dialog._source_preview_label.winfo_rooty()
            - (title_label.winfo_rooty() + title_label.winfo_height())
            < 24
        )
        assert dialog._escape_button.cget('text') == '\u00d7'
        assert dialog._escape_button.cget('width') == dialog._escape_button.cget('height') == 18
        assert dialog._escape_button.cget('corner_radius') == 9
        assert dialog._escape_button.cget('border_width') == 0
        assert dialog._escape_button.cget('text_color') == '#8A8A8A'
        assert dialog._back_button.cget('text_color') == '#8A8A8A'
        assert dialog._escape_tooltip.text == 'Esc 關閉'

        assert dialog._use_clipboard_button.winfo_ismapped()
        assert dialog._use_clipboard_button.cget("width") == 136
        assert dialog._first_focus_target() is dialog._use_clipboard_button
        dialog.reveal()
        master.update()
        assert dialog._use_clipboard_button.cget("text") == "使用剪貼簿（Enter）"
        focus = dialog._window.focus_get()
        focus.event_generate("<Return>")
        master.update()
        assert commands[-1] == UseEntryPanelClipboard("panel-1")
        dialog.apply(replace(snapshot, source_preview=None))
        master.update()
        assert dialog._use_clipboard_button.cget("text") == "使用剪貼簿"
        assert dialog._use_clipboard_button.cget("width") == 136
        focus = dialog._window.focus_get()
        while focus is not None:
            assert focus is not dialog._use_clipboard_button
            focus = getattr(focus, "master", None)
        assert (
            dialog._use_clipboard_button.winfo_rootx() + dialog._use_clipboard_button.winfo_width()
            <= dialog._window.winfo_rootx() + dialog._window.winfo_width()
        )

        for handle in (header._canvas, title_label._canvas):
            before = (dialog._window.winfo_x(), dialog._window.winfo_y())
            handle.event_generate("<ButtonPress-1>", x=5, y=5)
            handle.event_generate("<B1-Motion>", x=35, y=25)
            master.update()
            assert (dialog._window.winfo_x(), dialog._window.winfo_y()) == (
                before[0] + 30,
                before[1] + 20,
            )
        card = dialog._option_buttons[0]
        title = next(child for child in card.winfo_children() if child.cget("text"))

        assert title.cget("text") == "1  測試 Action"
        card._canvas.event_generate("<Enter>")
        master.update_idletasks()
        assert card.cget("fg_color") == "#303030"
        assert card.cget("border_color") == ACTION_HOVER_COLOR

        panel = EntryPanelCoordinator(load_config_bundle().entry_panel)
        panel.open("panel-1")
        write_scene = panel.select_digit("5").snapshot
        for density in ("compact", "detailed"):
            dialog.apply(replace(write_scene, density=density))
            master.update_idletasks()
            translation = dialog._option_buttons[0]
            labels = {
                child.cget("text"): child for child in translation.winfo_children()
                if isinstance(child, ctk.CTkLabel)
            }
            assert labels["開啟預覽"].winfo_ismapped()
            assert labels["開啟預覽"].grid_info()["row"] == labels["1  翻譯成英文"].grid_info()["row"]

        more = next(
            child for child in translation.winfo_children()
            if isinstance(child, ctk.CTkButton) and child.cget("text") == "⋯"
        )
        assert int(tk.Misc.cget(more, "takefocus")) == 1
        before = len(commands)
        bounds = host.current_bounds()
        more.focus_set()
        more.event_generate("<Return>")
        master.update()
        assert len(commands) == before
        menu = dialog._output_menu
        assert menu is not None
        assert menu.winfo_toplevel() is host.window
        assert host.current_bounds() == bounds
        buttons = [child for child in menu.winfo_children() if isinstance(child, ctk.CTkButton)]
        assert [button.cget("text").strip() for button in buttons] == [
            "✓  短按 預覽", "短按 直接貼上", "✓  長按 預覽", "長按 直接貼上",
        ]
        dual_width = menu.winfo_width()
        buttons[0].event_generate("<Down>")
        master.update()
        assert host.window.focus_get() is buttons[1]
        buttons[1].event_generate("<Return>")
        master.update()
        assert dialog._output_menu is None
        from ClipAI.core.commands import SetActionDirectPaste

        assert isinstance(commands[-1], SetActionDirectPaste)
        assert commands[-1].action == EntryActionRef("translate_to_english", "short")
        assert commands[-1].enabled

        single_option = replace(
            write_scene.options[0], long_action=None, long_label="", long_direct_paste_available=False,
        )
        dialog.apply(replace(write_scene, options=(single_option,)))
        master.update()
        more = next(
            child for child in dialog._option_buttons[0].winfo_children()
            if isinstance(child, ctk.CTkButton) and child.cget("text") == "⋯"
        )
        more.invoke()
        master.update()
        menu = dialog._output_menu
        assert menu is not None
        buttons = [child for child in menu.winfo_children() if isinstance(child, ctk.CTkButton)]
        assert len(buttons) == 2
        assert menu.winfo_width() == dual_width
        buttons[0].event_generate("<Escape>")
        master.update()
        assert dialog._output_menu is None
        assert host.current_bounds() == bounds

        recent_translation = panel.open("panel-1", recent=(EntryActionRef("translate_to_english", "short"),))
        dialog.apply(recent_translation)
        master.update_idletasks()
        recent_tile = dialog._option_buttons[0]
        route_label = next(
            child for child in recent_tile.winfo_children()
            if isinstance(child, ctk.CTkLabel) and child.cget("text") == "開啟預覽"
        )
        assert route_label.winfo_ismapped()
        assert route_label.winfo_y() + route_label.winfo_height() <= recent_tile.winfo_height()

        root_snapshot = EntryPanelSnapshot(
            "panel-1",
            "root",
            density="detailed",
            options=(
                *(EntryPanelOption(
                    slot,
                    f"最近 {slot}",
                    action=EntryActionRef("shorten_content", "short"),
                ) for slot in range(1, 4)),
                *(EntryPanelOption(
                    slot,
                    f"情境 {slot}",
                    category_id=f"category-{slot}",
                ) for slot in range(4, 8)),
            ),
        )
        titles = ("中文長標題" * 20, "日本語の長いタイトル" * 20, "Very long English title " * 20)
        root_snapshot = replace(root_snapshot, header_hint="數字已改:1–3 最近、4–7 分類", options=tuple(
            replace(option, label=titles[index], long_action=EntryActionRef("shorten_content", "long"), long_label="深入版本") if index < 3 else option
            for index, option in enumerate(root_snapshot.options)
        ))
        bounds_before = dialog._window.geometry()
        dialog.show(root_snapshot)
        master.update_idletasks()
        assert dialog._window.geometry() == bounds_before
        assert dialog._numeric_hint_label.cget("text") == "數字已改:1–3 最近、4–7 分類"
        recent_cards = dialog._option_buttons[:3]
        assert dialog._numeric_hint_label.winfo_ismapped()
        assert all(card.cget("height") == 80 for card in recent_cards)
        assert max(card.winfo_width() for card in recent_cards)-min(card.winfo_width() for card in recent_cards) <= 1
        assert len({card.winfo_y() for card in recent_cards}) == 1
        assert [card.winfo_x() for card in recent_cards] == sorted(card.winfo_x() for card in recent_cards)
        assert len({card._recent_title.winfo_y() for card in recent_cards}) == 1
        assert all(card._recent_title.cget("anchor") == "nw" for card in recent_cards)
        recent_cards[0].focus_set()
        master.update()
        assert recent_cards[0]._recent_tooltip._job is None
        assert recent_cards[0]._recent_tooltip._window is None
        assert recent_cards[0].cget("border_color") == "#454545"
        navigation_key = tk.Event()
        navigation_key.keysym = "Tab"
        navigation_key.char = ""
        dialog._on_key(navigation_key)
        recent_cards[1].focus_set()
        master.update()
        assert recent_cards[1].cget("border_color") == ACTION_COLOR
        for card, title in zip(recent_cards, titles):
            assert card.winfo_width() >= 60
            assert card._recent_badge.cget("width") == 14
            assert card._recent_badge.cget("fg_color") == "transparent"
            assert card._recent_badge.cget("text_color") == ACTION_COLOR
            assert card._recent_badge.winfo_x() < card.winfo_width() / 8
            assert card._recent_long_hint.winfo_y() == card._recent_badge.winfo_y()
            assert card._recent_long_hint.winfo_x() > card._recent_badge.winfo_x()
            assert card._recent_title.winfo_y() >= card._recent_badge.winfo_y() + card._recent_badge.winfo_height()
            assert card._recent_title.winfo_x() < card.winfo_width() / 8
            assert card._recent_title.cget("text").endswith("…")
            assert len(card._recent_title.cget("text").splitlines()) <= 2
            assert card._recent_long_hint.cget("text") == "長按"
            assert card._recent_tooltip.text.startswith(title+"\n")
            card.focus_set()
            master.update()
            assert card._recent_tooltip._job is None
            assert card._recent_tooltip._window is None
            card._canvas.event_generate("<Enter>")
            assert card._recent_tooltip._job is not None
            card._recent_tooltip._hide()
            assert dialog._window.geometry() == bounds_before
        dialog._hold_controllers[1]["begin"]()
        dialog._hold_controllers[1]["cancel"]()
        assert recent_cards[0]._recent_title.cget("text").endswith("…")
        dialog.apply(replace(root_snapshot, header_hint=""))
        master.update_idletasks()
        assert not dialog._numeric_hint_label.winfo_ismapped()
        recent_heading = next(child for child in dialog._body.winfo_children() if isinstance(child, ctk.CTkLabel) and child.cget("text") == "最近使用")
        title_to_source = dialog._source_preview_label.winfo_rooty() - (title_label.winfo_rooty() + title_label.winfo_height())
        source_to_recent = recent_heading.winfo_rooty() - (dialog._source_preview_label.winfo_rooty() + dialog._source_preview_label.winfo_height())
        assert 0 <= title_to_source <= 8
        assert 8 <= source_to_recent <= 24
        assert source_to_recent > title_to_source
        long_preview = EntryInputSourcePreview("selection_text", "很長的選取文字" * 30)
        dialog.apply(replace(root_snapshot, header_hint="", source_preview=long_preview))
        master.update_idletasks()
        source_label = dialog._source_preview_label
        assert source_label.winfo_rootx() + source_label.winfo_width() <= dialog._shell.winfo_rootx() + dialog._shell.winfo_width() - 12
        assert source_label.cget("text").endswith("…")
        assert "\n" not in source_label.cget("text")
        dialog.apply(replace(root_snapshot, header_hint="", source_preview=EntryInputSourcePreview("failed", "來源錯誤" * 30, True)))
        master.update_idletasks()
        assert source_label.winfo_rootx() + source_label.winfo_width() < dialog._retry_input_button.winfo_rootx()
        assert source_label.cget("text").endswith("…")
        divider = next(
            child
            for child in dialog._body.winfo_children()
            if child.cget("corner_radius") == 0 and child.winfo_height() <= 3
        )

        assert dialog._density.get() == 1
        assert divider.winfo_height() >= 2
        assert all(card.winfo_height() >= 48 for card in dialog._option_buttons)

        coordinator = EntryPanelCoordinator(load_config_bundle().entry_panel)
        coordinator.open("panel-1", preparing=True)
        waiting_message = coordinator.show_input_progress("waiting_for_window").message
        preparing = replace(
            root_snapshot, status="preparing", message="正在讀取來源內容…",
            options=tuple(replace(option, pending=option.action is not None) for option in root_snapshot.options),
        )
        dialog.apply(preparing)
        cards = tuple(dialog._option_buttons)
        assert all(card._recent_badge.cget("text_color") == MODEL_COLOR for card in cards[:3])
        dialog.apply(replace(preparing, message=waiting_message))
        master.update_idletasks()
        assert tuple(dialog._option_buttons) == cards
        assert dialog._message_label.cget("text") == waiting_message
        assert dialog._message_label.cget("text_color") != "#F6A9A9"
        dialog._escape_button.invoke()
        assert commands[-1] == CloseEntryPanel("panel-1")
        dialog.apply(root_snapshot)
        master.update_idletasks()
        assert dialog._message_label is None

        coordinator.open("panel-1")
        scene = coordinator.select_digit("6").snapshot
        dialog.show(scene)
        master.update()
        canvas = dialog._body.master
        cards = dialog._option_buttons
        assert len(cards) == 16
        assert not any(isinstance(child, (ctk.CTkButton, ctk.CTkEntry)) for child in dialog._body.winfo_children())
        assert canvas.yview()[0] == 0
        for following_card in cards[1:]:
            dialog._window.focus_get().event_generate("<Down>")
            master.update()
            focused = dialog._window.focus_get()
            while focused is not None and focused is not following_card:
                focused = focused.master
            assert focused is following_card
        assert canvas.yview()[0] > 0
        assert cards[-1].winfo_rooty() + cards[-1].winfo_height() <= canvas.winfo_rooty() + canvas.winfo_height() + 1
        dialog._window.focus_get().event_generate("<Return>")
        assert commands[-1] == EntryPanelActionSelected("panel-1", EntryActionRef("insight_engine", "short"))
    finally:
        if host is not None:
            host.close()
        try:
            master.destroy()
        except tk.TclError:
            pass


def test_intent_adapter_emits_typed_mouse_and_keyboard_commands() -> None:
    commands = []
    adapter = EntryPanelIntentAdapter(commands.append)
    action = EntryActionRef("shorten_content", "short")
    snapshot = EntryPanelSnapshot(
        "panel-1",
        "scene",
        options=(EntryPanelOption(1, "縮短內容", action=action),),
    )
    adapter.apply(snapshot)

    adapter.select(snapshot.options[0])
    adapter.select_slot(2)
    adapter.toggle_density()
    adapter.retry_input()
    adapter.use_clipboard()
    adapter.back()
    adapter.close()

    assert commands == [
        EntryPanelActionSelected("panel-1", action),
        EntryPanelSlotSelected("panel-1", 2),
        EntryPanelToggleDensity("panel-1"),
        RetryEntryPanelInput("panel-1"),
        UseEntryPanelClipboard("panel-1"),
        EntryPanelBack("panel-1"),
        CloseEntryPanel("panel-1"),
    ]


@pytest.mark.parametrize(
    ("preview", "text"),
    [
        (EntryInputSourcePreview("preparing"), "正在讀取選取內容…"),
        (EntryInputSourcePreview("selection_text", "selected"), "選取文字：selected"),
        (EntryInputSourcePreview("clipboard_text", "copied"), "剪貼簿文字：copied"),
        (EntryInputSourcePreview("clipboard_image"), "剪貼簿圖片"),
        (EntryInputSourcePreview("clipboard_text", "copied", clipboard_override_available=True), "反白未確認 · 剪貼簿文字：copied"),
        (EntryInputSourcePreview("clipboard_image", clipboard_override_available=True), "反白未確認 · 剪貼簿圖片"),
        (EntryInputSourcePreview("workflow_selection", "chosen"), "Popup 選取文字：chosen"),
        (EntryInputSourcePreview("workflow_result", "result"), "目前結果：result"),
        (EntryInputSourcePreview("failed", "target changed"), "讀取失敗：target changed"),
    ],
)
def test_source_preview_has_stable_truthful_copy(preview, text) -> None:
    assert _source_preview_text(preview) == text


def test_intent_adapter_emits_one_action_selection_until_projection_changes() -> None:
    commands = []
    adapter = EntryPanelIntentAdapter(commands.append)
    option = EntryPanelOption(
        0,
        "最近使用",
        action=EntryActionRef("shorten_content", "short"),
    )
    snapshot = EntryPanelSnapshot("panel-1", "root", options=(option,))
    adapter.apply(snapshot)

    adapter.select(option)
    adapter.select(option)

    assert commands == [
        EntryPanelActionSelected("panel-1", option.action),
    ]


def test_intent_adapter_selects_the_long_action_and_falls_back_to_short() -> None:
    commands = []
    adapter = EntryPanelIntentAdapter(commands.append)
    long_action = EntryActionRef("shorten_content", "long")
    with_long = EntryPanelOption(
        1,
        "Shorten",
        action=EntryActionRef("shorten_content", "short"),
        long_action=long_action,
        long_label="Shorten lightly",
    )
    without_long = EntryPanelOption(
        2,
        "Translate",
        action=EntryActionRef("translate_to_english", "short"),
    )
    snapshot = EntryPanelSnapshot(
        "panel-1",
        "scene",
        options=(with_long, without_long),
    )

    adapter.apply(snapshot)
    adapter.select(with_long, press="long")
    adapter.apply(replace(snapshot, message="selection settled"))
    adapter.select(without_long, press="long")

    assert commands == [
        EntryPanelActionSelected("panel-1", long_action),
        EntryPanelActionSelected("panel-1", without_long.action),
    ]


def test_keyboard_number_hold_uses_one_controller_across_auto_repeat() -> None:
    events = []

    class Window:
        def __init__(self) -> None:
            self.jobs = []

        def after(self, _delay, callback):
            self.jobs.append(callback)
            return callback

        def after_cancel(self, callback) -> None:
            if callback in self.jobs:
                self.jobs.remove(callback)

    controller = {
        "begin": lambda: events.append("begin"),
        "settle": lambda: events.append("settle") or True,
        "select": lambda reached: events.append(("select", reached)),
        "cancel": lambda: events.append("cancel"),
    }
    dialog = UnifiedEntryPanelDialog.__new__(UnifiedEntryPanelDialog)
    dialog._window = Window()
    dialog._primary_surface_host = None
    dialog._primary_surface_lease = None
    dialog._hold_controllers = {1: controller}
    dialog._key_hold = None
    dialog._key_release_job = None
    dialog._intent = type("Intent", (), {"select_slot": lambda _self, slot: events.append(("slot", slot))})()
    event = type("Event", (), {"char": "1", "keysym": "1"})()

    dialog._on_key(event)
    dialog._on_key_release(event)
    dialog._on_key(event)
    dialog._on_key_release(event)
    dialog._window.jobs.pop()()

    assert events == ["begin", "settle", ("select", True)]


def test_disabled_option_does_not_emit_action_intent() -> None:
    commands = []
    adapter = EntryPanelIntentAdapter(commands.append)
    option = EntryPanelOption(
        1,
        "Unavailable",
        action=EntryActionRef("shorten_content", "short"),
        enabled=False,
        disabled_reason="Provider is busy",
    )
    adapter.apply(EntryPanelSnapshot("panel-1", "scene", options=(option,)))

    adapter.select(option)

    assert commands == []


def test_pending_option_does_not_emit_action_intent_even_while_enabled() -> None:
    commands = []
    adapter = EntryPanelIntentAdapter(commands.append)
    option = EntryPanelOption(
        1,
        "Preparing",
        action=EntryActionRef("shorten_content", "short"),
        enabled=True,
        pending=True,
    )
    adapter.apply(EntryPanelSnapshot("panel-1", "scene", options=(option,)))

    adapter.select(option)

    assert commands == []


def test_body_render_key_ignores_option_lifecycle_but_tracks_visible_detail() -> None:
    action = EntryActionRef("shorten_content", "short")
    baseline = EntryPanelSnapshot(
        "panel-1",
        "scene",
        options=(EntryPanelOption(1, "Shorten", "Description", action=action),),
    )
    lifecycle = EntryPanelSnapshot(
        "panel-1",
        "scene",
        options=(EntryPanelOption(
            1,
            "Shorten",
            "Description",
            action=action,
            enabled=False,
            pending=True,
            disabled_reason="Blocked",
        ),),
    )

    assert _body_render_key(baseline) == _body_render_key(lifecycle)
    assert _body_render_key(baseline) != _body_render_key(
        EntryPanelSnapshot(
            "panel-1",
            "scene",
            density="compact",
            options=baseline.options,
        )
    )


def test_option_card_callback_reads_latest_option_after_in_place_update(monkeypatch) -> None:
    class Widget:
        def __init__(self, _parent=None, **_kwargs) -> None:
            self.bindings = {}

        def grid_columnconfigure(self, *_args, **_kwargs) -> None:
            pass

        def bind(self, sequence, callback, add=None) -> None:
            self.bindings[sequence] = callback

        def configure(self, **_kwargs) -> None:
            pass

        def grid(self, **_kwargs) -> None:
            pass

        def grid_configure(self, **_kwargs) -> None:
            pass

        def grid_forget(self) -> None:
            pass

        def after_idle(self, callback) -> None:
            callback()

    selected = []
    monkeypatch.setattr(tk.Misc, "bind", Widget.bind)
    monkeypatch.setattr("ClipAI.ui.unified_entry_panel.ctk.CTkFrame", Widget)
    monkeypatch.setattr("ClipAI.ui.unified_entry_panel.ctk.CTkLabel", Widget)
    monkeypatch.setattr("ClipAI.ui.unified_entry_panel.ctk.CTkFont", lambda **_kwargs: object())
    dialog = UnifiedEntryPanelDialog.__new__(UnifiedEntryPanelDialog)
    dialog._intent = type("Intent", (), {"select": lambda _self, option: selected.append(option)})()
    dialog._option_fonts = {}
    dialog._option_buttons = []
    dialog._option_updaters = []
    action = EntryActionRef("shorten_content", "short")
    initial = EntryPanelOption(1, "Shorten", action=action, enabled=False)
    latest = EntryPanelOption(1, "Shorten", action=action, enabled=True)

    card = dialog._create_option_card(
        object(),
        initial,
        EntryPanelSnapshot("panel-1", "scene"),
    )
    dialog._option_updaters[0](latest)
    card.bindings["<Button-1>"]()

    assert selected == [latest]


def test_option_card_release_selects_short_or_long_and_ignores_orphan_release(monkeypatch) -> None:
    class Widget:
        jobs = []

        def __init__(self, _parent=None, **_kwargs) -> None:
            self.bindings = {}

        def grid_columnconfigure(self, *_args, **_kwargs) -> None: pass
        def bind(self, sequence, callback, add=None) -> None: self.bindings[sequence] = callback
        def configure(self, **_kwargs) -> None: pass
        def grid(self, **_kwargs) -> None: pass
        def grid_configure(self, **_kwargs) -> None: pass
        def grid_forget(self) -> None: pass
        def after_idle(self, callback) -> None: callback()
        def place(self, **_kwargs) -> None: pass
        def place_configure(self, **_kwargs) -> None: pass
        def destroy(self) -> None: pass

        def after(self, _delay, callback):
            self.jobs.append(callback)
            return callback

        def after_cancel(self, callback) -> None:
            if callback in self.jobs:
                self.jobs.remove(callback)

    selected = []
    monkeypatch.setattr(tk.Misc, "bind", Widget.bind)
    monkeypatch.setattr("ClipAI.ui.unified_entry_panel.ctk.CTkFrame", Widget)
    monkeypatch.setattr("ClipAI.ui.unified_entry_panel.ctk.CTkLabel", Widget)
    monkeypatch.setattr("ClipAI.ui.unified_entry_panel.ctk.CTkFont", lambda **_kwargs: object())
    dialog = UnifiedEntryPanelDialog.__new__(UnifiedEntryPanelDialog)
    dialog._intent = type(
        "Intent",
        (),
        {"select": lambda _self, option, *, press="short": selected.append((option, press))},
    )()
    dialog._option_fonts = {}
    dialog._option_buttons = []
    dialog._option_updaters = []
    dialog._hold_controllers = {}
    option = EntryPanelOption(
        1,
        "Shorten",
        action=EntryActionRef("shorten_content", "short"),
        long_action=EntryActionRef("shorten_content", "long"),
        long_label="Shorten lightly",
    )
    card = dialog._create_option_card(
        object(),
        option,
        EntryPanelSnapshot("panel-1", "scene"),
    )

    card.bindings["<ButtonRelease-1>"]()
    card.bindings["<ButtonPress-1>"]()
    for _ in range(12):
        Widget.jobs.pop(0)()
    card.bindings["<ButtonRelease-1>"]()
    card.bindings["<ButtonPress-1>"]()
    card.bindings["<ButtonRelease-1>"]()

    assert selected == [(option, "long"), (option, "short")]


def test_projection_text_respects_density_and_keeps_disabled_reason() -> None:
    option = EntryPanelOption(
        1,
        "縮短內容",
        "保留意思並縮短篇幅",
        enabled=False,
        disabled_reason="AI 正在回答",
    )

    detailed = UnifiedEntryPanelDialog._option_text(
        option,
        EntryPanelSnapshot("panel-1", "scene", density="detailed"),
    )
    compact = UnifiedEntryPanelDialog._option_text(
        option,
        EntryPanelSnapshot("panel-1", "scene", density="compact"),
    )

    assert "保留意思並縮短篇幅" in detailed
    assert "保留意思並縮短篇幅" not in compact
    assert "AI 正在回答" in detailed
    assert "AI 正在回答" in compact


def test_show_never_changes_primary_host_geometry() -> None:
    class Host:
        def is_mounted(self, _lease) -> bool:
            return True

    class Lifecycle:
        def focus(self, _target: object) -> None:
            pass

    dialog = UnifiedEntryPanelDialog.__new__(UnifiedEntryPanelDialog)
    dialog._primary_surface_host = Host()
    dialog._primary_surface_lease = "lease"
    dialog._lifecycle = Lifecycle()
    dialog._snapshot = None
    dialog.apply = lambda snapshot: setattr(dialog, "_snapshot", snapshot)
    dialog._first_focus_target = lambda: None

    dialog.show(EntryPanelSnapshot("panel-1", "root"))
    dialog.show(EntryPanelSnapshot("panel-1", "root", density="compact"))


def test_preparing_show_and_reveal_do_not_request_focus() -> None:
    focused = []

    class Host:
        def is_mounted(self, _lease) -> bool:
            return True

    class Lifecycle:
        def focus(self, target: object) -> None:
            focused.append(target)

    dialog = UnifiedEntryPanelDialog.__new__(UnifiedEntryPanelDialog)
    dialog._primary_surface_host = Host()
    dialog._primary_surface_lease = "lease"
    dialog._lifecycle = Lifecycle()
    dialog._snapshot = None
    dialog.apply = lambda snapshot: setattr(dialog, "_snapshot", snapshot)
    dialog._first_focus_target = lambda: "first-option"
    preparing = EntryPanelSnapshot("panel-1", "root", status="preparing")

    dialog.show(preparing)
    dialog.reveal()

    assert focused == []

    dialog.show(EntryPanelSnapshot("panel-1", "root"))

    assert focused == ["first-option"]


def test_show_does_not_rebuild_an_unchanged_projection() -> None:
    class Window:
        def geometry(self, _value: str) -> None:
            pass

        def update_idletasks(self) -> None:
            pass

        def winfo_id(self) -> int:
            return 42

        def deiconify(self) -> None:
            pass

    class NativeSurface:
        def hide_from_task_switcher(self, _window_id: int) -> None:
            pass

    class Lifecycle:
        def focus(self, _target: object) -> None:
            pass

    class Host:
        def is_mounted(self, _lease) -> bool:
            return True

    dialog = UnifiedEntryPanelDialog.__new__(UnifiedEntryPanelDialog)
    dialog._window = Window()
    dialog._native_window_surface = NativeSurface()
    dialog._display_metrics = object()
    dialog._lifecycle = Lifecycle()
    dialog._primary_surface_host = Host()
    dialog._primary_surface_lease = "lease"
    dialog._placed_panel_id = None
    dialog._snapshot = None
    applied = []

    def apply(snapshot) -> None:
        applied.append(snapshot)
        dialog._snapshot = snapshot

    dialog.apply = apply
    dialog._first_focus_target = lambda: None
    snapshot = EntryPanelSnapshot("panel-1", "root")

    dialog.show(snapshot, anchor=PopupBounds(120, 80, 400, 320))
    dialog.show(snapshot, anchor=PopupBounds(120, 80, 400, 320))

    assert applied == [snapshot]


def test_preparing_projection_keeps_existing_option_widgets_alive() -> None:
    class Intent:
        def apply(self, _snapshot) -> None:
            pass

    class EscapeButton:
        def configure(self, **_kwargs) -> None:
            pass

        def grid(self) -> None:
            pass

        def grid_remove(self) -> None:
            pass

    class DensitySwitch:
        def select(self) -> None:
            pass

        def deselect(self) -> None:
            pass

    class Tooltip:
        def set_text(self, _text: str) -> None:
            pass

    option = EntryPanelOption(
        1,
        "縮短內容",
        action=EntryActionRef("shorten_content", "short"),
    )
    idle = EntryPanelSnapshot("panel-1", "scene", options=(option,))
    preparing = EntryPanelSnapshot(
        "panel-1",
        "scene",
        options=(option,),
        status="preparing",
        message="Preparing input…",
    )
    rebuilt: list[str] = []
    messages: list[str] = []
    dialog = UnifiedEntryPanelDialog.__new__(UnifiedEntryPanelDialog)
    dialog._snapshot = None
    dialog._intent = Intent()
    dialog._escape_button = EscapeButton()
    dialog._back_button = EscapeButton()
    dialog._density = DensitySwitch()
    dialog._density_tooltip = Tooltip()
    dialog._rebuild_body = lambda snapshot: rebuilt.append(snapshot.status)
    dialog._update_option_cards = lambda _options: None
    dialog._render_message = lambda snapshot: messages.append(snapshot.message)

    dialog.apply(idle)
    dialog.apply(preparing)

    assert rebuilt == ["idle"]
    assert messages == ["Preparing input…"]


def test_current_bounds_is_projected_by_primary_host() -> None:
    class Host:
        def current_bounds(self):
            return PopupBounds(135, 95, 440, 330)

    dialog = UnifiedEntryPanelDialog.__new__(UnifiedEntryPanelDialog)
    dialog._primary_surface_host = Host()

    assert dialog.current_bounds() == PopupBounds(135, 95, 440, 330)


def test_reclaim_cancels_only_panel_scheduled_work_without_closing_shared_host() -> None:
    events = []
    dialog = UnifiedEntryPanelDialog.__new__(UnifiedEntryPanelDialog)
    dialog._snapshot = object()
    dialog._schedule_lifecycle = type(
        "ScheduleLifecycle",
        (),
        {"cancel_scheduled": lambda _self: events.append("panel-jobs-cancelled")},
    )()
    dialog._density_tooltip = type(
        "Tooltip",
        (),
        {"_hide": lambda _self: events.append("tooltip-hidden")},
    )()
    dialog._escape_tooltip = type(
        'Tooltip', (), {'_hide': lambda _self: events.append('escape-tooltip-hidden')}
    )()

    dialog.close()

    assert dialog._snapshot is None
    assert events == ["tooltip-hidden", 'escape-tooltip-hidden', "panel-jobs-cancelled"]


def test_close_releases_projection_without_destroying_shared_host() -> None:
    events: list[str] = []

    class Window:
        def withdraw(self) -> None:
            events.append("hidden")

    class Lifecycle:
        def close(self) -> None:
            events.append("destroyed")

    dialog = UnifiedEntryPanelDialog.__new__(UnifiedEntryPanelDialog)
    dialog._window = Window()
    dialog._lifecycle = Lifecycle()
    dialog._schedule_lifecycle = type(
        "ScheduleLifecycle", (), {"cancel_scheduled": lambda _self: events.append("cancelled")}
    )()
    dialog._density_tooltip = type(
        "Tooltip", (), {"_hide": lambda _self: events.append("tooltip-hidden")}
    )()
    dialog._escape_tooltip = type(
        'Tooltip', (), {'_hide': lambda _self: events.append('escape-tooltip-hidden')}
    )()
    dialog._snapshot = object()

    dialog.close()

    assert events == ["tooltip-hidden", 'escape-tooltip-hidden', "cancelled"]
    assert dialog._snapshot is None


def test_question_card_emits_panel_slot_intent_and_respects_pending():
    panel = EntryPanelCoordinator(load_config_bundle().entry_panel)
    snapshot = panel.open("question", preparing=True)
    commands = []
    adapter = EntryPanelIntentAdapter(commands.append)
    adapter.apply(snapshot)
    adapter.select(snapshot.options[-1])
    assert commands == []
    snapshot = panel.complete_input_preparation(EntryInputSourcePreview("selection_text", "text"))
    adapter.apply(snapshot)
    adapter.select(snapshot.options[-1])
    assert commands == [EntryPanelSlotSelected("question", 8)]


@pytest.mark.integration
def test_fixed_question_card_renders_last_and_dispatches_slot_eight():
    class NativeSurface:
        def activate(self, _window_id): return True
        def hide_from_task_switcher(self, _window_id): pass
    class MetricsReader:
        def current(self): return DisplayMetrics(1.0, 0, 0, 1920, 1080, 420, 320)
    master = ctk.CTk()
    master.withdraw()
    host = None
    dialog = None
    commands = []
    try:
        host = PrimarySurfaceHost(master, PrimarySurfaceSpec(PopupBounds(268, 220, 400, 600)), NativeSurface())
        lease = host.acquire()
        dialog = UnifiedEntryPanelDialog(
            master, commands.append, NativeSurface(), MetricsReader(),
            primary_surface_host=host, primary_surface_lease=lease,
        )
        panel = EntryPanelCoordinator(load_config_bundle().entry_panel)
        snapshot = panel.open("question-smoke", recent=(EntryActionRef("shorten_content", "short"),), preparing=True)
        dialog.apply(snapshot)
        assert host.mount(lease, dialog)
        assert host.show(lease)
        dialog.reveal()
        master.update()
        dialog._option_buttons[-1]._canvas.event_generate("<Button-1>", x=5, y=5)
        master.update()
        assert commands == []
        snapshot = panel.complete_input_preparation(EntryInputSourcePreview("selection_text", "frozen text"))
        dialog.apply(snapshot)
        master.update()
        question = dialog._option_buttons[-1]
        assert question.winfo_rooty() > dialog._option_buttons[-2].winfo_rooty()
        question._canvas.event_generate("<Button-1>", x=5, y=5)
        master.update()
        assert commands == [EntryPanelSlotSelected("question-smoke", 8)]
    finally:
        if dialog is not None:
            dialog.close()
        if host is not None:
            host.close()
        master.destroy()
