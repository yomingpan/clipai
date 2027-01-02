from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from ClipAI.core.commands import InterruptionRequested, ShortcutKeyStateChanged, ShortcutPressInvoked, ShortcutPressStarted
from ClipAI.platform.hotkey import (
    _WindowsHotkeyEventFilter,
    create_hotkey_dispatcher,
    expand_hotkeys,
    register_hotkeys_with_long_press,
)


def test_configurable_inline_chord_never_suppresses_a_printable_m_trigger(monkeypatch):
    import ClipAI.platform.hotkey as module
    captured = {}
    class Listener:
        _WM_PROCESS = 0x410
        _message_loop = SimpleNamespace(post=lambda *_args: None)
        def __init__(self, **kwargs): captured.update(kwargs)
        def start(self): pass
        def stop(self): pass
        def suppress_event(self): raise AssertionError("printable M must not be suppressed")
    monkeypatch.setattr("pynput.keyboard.Listener", Listener)
    monkeypatch.setattr(module, "windows_key_is_pressed", lambda _key: True)
    original_filter = module._WindowsHotkeyEventFilter
    monkeypatch.setattr(module, "_WindowsHotkeyEventFilter", lambda *args, **kwargs: original_filter(*args, key_is_pressed=lambda _key: True, **kwargs))
    register_hotkeys_with_long_press({"inline": {"hotkey": "ctrl+alt+m"}}, lambda _event: None, modifier_mode="ctrl_alt")
    callback = captured["win32_event_filter"]
    assert callback(0x0100, SimpleNamespace(vkCode=0x4D, flags=0x20)) is True
    assert callback(0x0101, SimpleNamespace(vkCode=0x4D, flags=0)) is True


def test_inline_chord_m_passes_native_filter_without_swallowing_normal_typing() -> None:
    events = []
    dispatcher = create_hotkey_dispatcher({"inline": {"hotkey": "ctrl+alt+m"}}, events.append, modifier_mode="ctrl_alt", timer_factory=FakeTimer)
    event_filter = _WindowsHotkeyEventFilter(dispatcher, key_is_pressed=lambda _key: True)
    event_filter.bind_listener(SimpleNamespace(suppress_event=lambda: (_ for _ in ()).throw(AssertionError("printable key suppressed"))))
    for message in (0x0100, 0x0100, 0x0101):
        assert event_filter(message, SimpleNamespace(vkCode=0x4D, flags=0x20)) is True
    dispatcher.on_press(FakeKey(name="ctrl_l"))
    dispatcher.on_press(FakeKey(name="alt_l"))
    dispatcher.on_press(FakeKey(char="m", vk=0x4D))
    dispatcher.on_release(FakeKey(char="m", vk=0x4D))
    assert len([event for event in events if isinstance(event, ShortcutPressStarted)]) == 1
    assert len([event for event in events if isinstance(event, ShortcutPressInvoked)]) == 1
    assert event_filter(0x0100, SimpleNamespace(vkCode=0x4D, flags=0x10)) is False


def test_inline_chord_alt_flag_never_suppresses_the_printable_trigger() -> None:
    dispatcher = create_hotkey_dispatcher(
        {"inline": {"hotkey": "ctrl+alt+m"}}, lambda _event: None,
        modifier_mode="ctrl_alt", timer_factory=FakeTimer,
    )
    event_filter = _WindowsHotkeyEventFilter(
        dispatcher,
        key_is_pressed=lambda key: key == "ctrl",
    )

    class Suppressed(Exception):
        pass

    listener = SimpleNamespace(
        _WM_PROCESS=0x410,
        _message_loop=SimpleNamespace(post=lambda *_args: None),
        suppress_event=lambda: (_ for _ in ()).throw(Suppressed()),
    )
    event_filter.bind_listener(listener)
    assert event_filter(0x0104, SimpleNamespace(vkCode=0x4D, flags=0x20)) is True


def test_inline_escape_is_consumed_only_during_owned_interaction() -> None:
    events = []
    dispatcher = create_hotkey_dispatcher({}, events.append, timer_factory=FakeTimer)
    owner = {"active": False}
    modifiers = {"ctrl": False, "alt": False, "shift": False, "cmd": False}
    event_filter = _WindowsHotkeyEventFilter(
        dispatcher,
        inline_escape_owner=lambda: owner["active"],
        key_is_pressed=lambda key: modifiers[key],
    )

    class Suppressed(Exception):
        pass

    posted = []
    event_filter.bind_listener(SimpleNamespace(
        _WM_PROCESS=0x410,
        _message_loop=SimpleNamespace(post=lambda *args: posted.append(args)),
        suppress_event=lambda: (_ for _ in ()).throw(Suppressed()),
    ))
    escape = SimpleNamespace(vkCode=0x1B, flags=0)
    assert event_filter(0x0100, escape) is True
    owner["active"] = True
    modifiers["ctrl"] = True
    assert event_filter(0x0100, escape) is True
    modifiers["ctrl"] = False
    with pytest.raises(Suppressed):
        event_filter(0x0100, escape)
    owner["active"] = False  # cancellation can settle before physical release
    with pytest.raises(Suppressed):
        event_filter(0x0101, escape)
    assert posted == [(0x410, 0x0100, 0x1B), (0x410, 0x0101, 0x1B)]
    dispatcher.on_press(FakeKey(name="esc"))
    dispatcher.on_release(FakeKey(name="esc"))
    assert len([event for event in events if isinstance(event, InterruptionRequested)]) == 1
    assert event_filter(0x0100, escape) is True


def test_popup_escape_owner_suppresses_unmodified_press_and_matching_release() -> None:
    events = []
    dispatcher = create_hotkey_dispatcher({}, events.append, timer_factory=FakeTimer)
    owner = {"active": False}
    modifiers = {"ctrl": False, "alt": False, "shift": False, "cmd": False}
    posted = []

    class Suppressed(Exception):
        pass

    event_filter = _WindowsHotkeyEventFilter(
        dispatcher,
        popup_escape_owner=lambda: owner["active"],
        key_is_pressed=lambda key: modifiers[key],
    )
    event_filter.bind_listener(SimpleNamespace(
        _WM_PROCESS=0x410,
        _message_loop=SimpleNamespace(post=lambda *args: posted.append(args)),
        suppress_event=lambda: (_ for _ in ()).throw(Suppressed()),
    ))
    escape = SimpleNamespace(vkCode=0x1B, flags=0)
    assert event_filter(0x0100, escape) is True
    owner["active"] = True
    modifiers["shift"] = True
    assert event_filter(0x0100, escape) is True
    modifiers["shift"] = False
    with pytest.raises(Suppressed):
        event_filter(0x0100, escape)
    owner["active"] = False
    with pytest.raises(Suppressed):
        event_filter(0x0101, escape)
    assert posted == [(0x410, 0x0100, 0x1B), (0x410, 0x0101, 0x1B)]
    for _, message, _ in posted:
        (dispatcher.on_press if message == 0x0100 else dispatcher.on_release)(FakeKey(name="esc"))
    assert len([event for event in events if isinstance(event, InterruptionRequested)]) == 1


def test_popup_escape_owner_does_not_consume_windows_chord_or_modified_repeat() -> None:
    dispatcher = create_hotkey_dispatcher({}, lambda _event: None, timer_factory=FakeTimer)
    modifiers = {"ctrl": False, "alt": False, "shift": False, "cmd": True}

    class Suppressed(Exception):
        pass

    event_filter = _WindowsHotkeyEventFilter(
        dispatcher, popup_escape_owner=lambda: True,
        key_is_pressed=lambda key: modifiers[key],
    )
    event_filter.bind_listener(SimpleNamespace(
        _WM_PROCESS=0x410,
        _message_loop=SimpleNamespace(post=lambda *_args: None),
        suppress_event=lambda: (_ for _ in ()).throw(Suppressed()),
    ))
    escape = SimpleNamespace(vkCode=0x1B, flags=0)
    assert event_filter(0x0100, escape) is True
    modifiers["cmd"] = False
    with pytest.raises(Suppressed):
        event_filter(0x0100, escape)
    modifiers["shift"] = True
    assert event_filter(0x0100, escape) is True
    with pytest.raises(Suppressed):
        event_filter(0x0101, escape)


@dataclass
class FakeKey:
    name: str | None = None
    char: str | None = None
    vk: int | None = None


class FakeTimer:
    timers: list["FakeTimer"] = []

    def __init__(self, interval: float, callback) -> None:
        self.interval = interval
        self.callback = callback
        self.cancelled = False
        self.started = False
        self.daemon = False
        FakeTimer.timers.append(self)

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        if not self.cancelled:
            self.callback()


def setup_function() -> None:
    FakeTimer.timers.clear()


def semantic_recorder(events):
    def record(event) -> None:
        if isinstance(event, ShortcutPressInvoked):
            events.append((event.shortcut_id, event.press_type))
        elif isinstance(event, InterruptionRequested):
            events.append(("", f"interrupt_{event.scope}"))

    return record


def test_expand_hotkeys_adds_default_modifier_prefix() -> None:
    assert expand_hotkeys("8", modifier_mode="ctrl_alt") == ["ctrl+alt+8"]


def test_short_press_triggers_action_once() -> None:
    events: list[tuple[str, str]] = []
    dispatcher = create_hotkey_dispatcher(
        {"explain_word": {"hotkey": "ctrl+alt+8"}},
        semantic_recorder(events),
        modifier_mode="ctrl_alt",
        timer_factory=FakeTimer,
    )

    dispatcher.on_press(FakeKey(name="ctrl_l"))
    dispatcher.on_press(FakeKey(name="alt_l"))
    dispatcher.on_press(FakeKey(char="8"))
    dispatcher.on_release(FakeKey(char="8"))
    assert events == [("explain_word", "short")]
    dispatcher.on_release(FakeKey(name="alt_l"))
    assert events == [("explain_word", "short")]
    dispatcher.on_release(FakeKey(name="ctrl_l"))

    assert events == [("explain_word", "short")]
    assert len(FakeTimer.timers) == 1
    assert FakeTimer.timers[0].cancelled is True


def test_short_press_matches_action_key_release_by_virtual_key() -> None:
    events: list[tuple[str, str]] = []
    dispatcher = create_hotkey_dispatcher(
        {"speech": {"hotkey": "ctrl+alt+q"}},
        semantic_recorder(events),
        modifier_mode="ctrl_alt",
        timer_factory=FakeTimer,
    )

    dispatcher.on_press(FakeKey(name="ctrl_l"))
    dispatcher.on_press(FakeKey(name="alt_l"))
    dispatcher.on_press(FakeKey(char="q", vk=0x51))
    dispatcher.on_release(FakeKey(char="\x11", vk=0x51))
    FakeTimer.timers[0].fire()

    assert events == [("speech", "short")]


@pytest.mark.parametrize(
    "action_key",
    [
        pytest.param(FakeKey(char="`"), id="unshifted-character"),
        pytest.param(FakeKey(char="~"), id="shifted-character"),
        pytest.param(FakeKey(char="輸", vk=192), id="windows-oem-key-under-ime"),
    ],
)
def test_grave_physical_key_triggers_tilde_shortcut_across_input_states(action_key: FakeKey) -> None:
    events: list[tuple[str, str]] = []
    dispatcher = create_hotkey_dispatcher(
        {"dictation_editor": {"hotkey": "ctrl+alt+~"}},
        semantic_recorder(events),
        modifier_mode="ctrl_alt",
        timer_factory=FakeTimer,
    )

    dispatcher.on_press(FakeKey(name="ctrl_l"))
    dispatcher.on_press(FakeKey(name="alt_l"))
    dispatcher.on_press(action_key)
    dispatcher.on_release(action_key)
    dispatcher.on_release(FakeKey(name="alt_l"))
    dispatcher.on_release(FakeKey(name="ctrl_l"))

    assert events == [("dictation_editor", "short")]
    assert len(FakeTimer.timers) == 1
    assert FakeTimer.timers[0].cancelled is True


def test_long_press_triggers_long_without_release_short() -> None:
    events: list[tuple[str, str]] = []
    dispatcher = create_hotkey_dispatcher(
        {"explain_word": {"hotkey": "ctrl+alt+8"}},
        semantic_recorder(events),
        modifier_mode="ctrl_alt",
        timer_factory=FakeTimer,
    )

    dispatcher.on_press(FakeKey(name="ctrl_l"))
    dispatcher.on_press(FakeKey(name="alt_l"))
    dispatcher.on_press(FakeKey(char="8"))
    FakeTimer.timers[0].fire()
    assert events == [("explain_word", "long")]
    dispatcher.on_release(FakeKey(char="8"))
    assert events == [("explain_word", "long")]
    dispatcher.on_release(FakeKey(name="alt_l"))
    dispatcher.on_release(FakeKey(name="ctrl_l"))

    assert events == [("explain_word", "long")]


def test_escape_interrupts_current_immediately_then_escalates_after_threshold() -> None:
    events: list[tuple[str, str]] = []
    dispatcher = create_hotkey_dispatcher(
        {},
        semantic_recorder(events),
        timer_factory=FakeTimer,
    )

    dispatcher.on_press(FakeKey(name="esc"))
    assert events == [("", "interrupt_current")]
    assert len(FakeTimer.timers) == 1

    FakeTimer.timers[0].fire()
    assert events == [("", "interrupt_current"), ("", "interrupt_all")]

    dispatcher.on_release(FakeKey(name="esc"))
    dispatcher.on_press(FakeKey(name="esc"))
    dispatcher.on_release(FakeKey(name="esc"))
    assert FakeTimer.timers[-1].cancelled is True
    assert events[-1] == ("", "interrupt_current")


def test_escape_key_repeat_does_not_duplicate_current_interrupt() -> None:
    events: list[str] = []
    dispatcher = create_hotkey_dispatcher(
        {},
        lambda event: events.append(f"interrupt_{event.scope}") if isinstance(event, InterruptionRequested) else None,
        timer_factory=FakeTimer,
    )

    dispatcher.on_press(FakeKey(name="esc"))
    dispatcher.on_press(FakeKey(name="esc"))

    assert events == ["interrupt_current"]
    assert len(FakeTimer.timers) == 1


def test_held_composer_fires_before_action_key_is_released() -> None:
    events: list[tuple[str, str]] = []
    dispatcher = create_hotkey_dispatcher(
        {
            "friend": {"hotkey": "ctrl+alt+6"},
            "speech": {"hotkey": "ctrl+alt+q"},
        },
        semantic_recorder(events),
        modifier_mode="ctrl_alt",
        timer_factory=FakeTimer,
    )

    dispatcher.on_press(FakeKey(name="ctrl_l"))
    dispatcher.on_press(FakeKey(name="alt_l"))
    dispatcher.on_press(FakeKey(char="q"))
    FakeTimer.timers[0].fire()
    dispatcher.on_press(FakeKey(char="6"))

    assert events == [("speech", "long")]

    dispatcher.on_release(FakeKey(char="6"))
    assert events == [("speech", "long"), ("friend", "short")]
    dispatcher.on_release(FakeKey(char="q"))
    dispatcher.on_release(FakeKey(name="alt_l"))
    dispatcher.on_release(FakeKey(name="ctrl_l"))

    assert events == [("speech", "long"), ("friend", "short")]


def test_observation_reports_key_state_and_active_press_identity() -> None:
    events = []
    dispatcher = create_hotkey_dispatcher(
        {"english": {"hotkey": "ctrl+alt+8"}},
        events.append,
        modifier_mode="ctrl_alt",
        timer_factory=FakeTimer,
    )
    lease = dispatcher.observe()

    dispatcher.on_press(FakeKey(name="ctrl_l"))
    dispatcher.on_press(FakeKey(name="alt_l"))
    dispatcher.on_press(FakeKey(char="8"))
    dispatcher.on_release(FakeKey(char="8"))
    dispatcher.on_release(FakeKey(name="alt_l"))
    dispatcher.on_release(FakeKey(name="ctrl_l"))

    key_states = [event.pressed_keys for event in events if isinstance(event, ShortcutKeyStateChanged)]
    starts = [event for event in events if isinstance(event, ShortcutPressStarted)]
    assert lease.snapshot.pressed_keys == frozenset()
    assert key_states[0] == frozenset({"ctrl"})
    assert key_states[-1] == frozenset()
    assert len(starts) == 1


def test_injected_keys_never_appear_in_observation() -> None:
    events = []
    dispatcher = create_hotkey_dispatcher(
        {"english": {"hotkey": "ctrl+alt+8"}},
        events.append,
        modifier_mode="ctrl_alt",
        timer_factory=FakeTimer,
    )
    dispatcher.observe()

    dispatcher.on_press(FakeKey(name="ctrl_l"), injected=True)
    dispatcher.on_press(FakeKey(name="alt_l"), injected=True)
    dispatcher.on_press(FakeKey(char="8"), injected=True)

    assert events == []


def test_registered_windows_listener_filters_injected_keys_before_dispatch(
    monkeypatch,
) -> None:
    captured: dict[str, object] = {}

    class Listener:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

        def start(self) -> None:
            captured["started"] = True

        def stop(self) -> None:
            pass

    monkeypatch.setattr("pynput.keyboard.Listener", Listener)

    register_hotkeys_with_long_press(
        {"copilot": {"hotkey": "ctrl+alt+c"}},
        lambda _event: None,
        modifier_mode="ctrl_alt",
    )

    event_filter = captured["win32_event_filter"]
    assert callable(event_filter)
    assert event_filter(0, SimpleNamespace(flags=0x10)) is False
    assert event_filter(0, SimpleNamespace(flags=0)) is True
    assert captured["started"] is True


def test_registered_configurable_inline_chord_keeps_one_physical_hold(
    monkeypatch,
) -> None:
    captured: dict[str, object] = {}
    events = []

    class Listener:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

    monkeypatch.setattr("pynput.keyboard.Listener", Listener)
    monkeypatch.setattr(
        "ClipAI.platform.hotkey.windows_key_is_pressed",
        lambda token: True,
    )
    listener = register_hotkeys_with_long_press(
        {"inline_dictation": {"hotkey": "ctrl+alt+m"}},
        events.append,
        modifier_mode="ctrl_alt",
        long_press_sec=10,
    )
    try:
        press = captured["on_press"]
        release = captured["on_release"]
        press(FakeKey(name="ctrl_l"))
        press(FakeKey(name="alt_l"))
        press(FakeKey(char="m", vk=0x4D))
        for _ in range(5):
            press(FakeKey(char="m", vk=0x4D))
        state = listener._dispatcher._active["inline_dictation"]
        state.timer.function()
        release(FakeKey(char="m", vk=0x4D))
    finally:
        listener.stop()

    invoked = [event for event in events if isinstance(event, ShortcutPressInvoked)]
    assert [(event.shortcut_id, event.press_type) for event in invoked] == [
        ("inline_dictation", "long"),
    ]


@pytest.mark.parametrize("long_press,queued", [(False, False), (True, False), (False, True)])
@pytest.mark.parametrize("alt_first", [False, True])
@pytest.mark.parametrize(("shortcut_id", "token", "vk"), [
    ("translate_to_english", "2", 0x32),
    ("open_input_popup", "w", 0x57),
    ("shorten_content", "x", 0x58),
    ("english_companion", "8", 0x38),
    ("voice_draft", "grave", 0xC0),
])
def test_translation_consumes_exact_physical_press_through_registrar(
    monkeypatch, long_press, queued, alt_first, shortcut_id, token, vk,
):
    from ClipAI.core.models import ExternalWindowRef, SelectionSource

    source = SelectionSource(ExternalWindowRef("hwnd:10", 1, 0), "hwnd:11")
    monkeypatch.setattr("ClipAI.platform.hotkey.capture_windows_source", lambda: source)
    import ClipAI.platform.hotkey as module
    from ClipAI.core.commands import ShortcutDirectOrigin, ShortcutPressEnded

    class Suppressed(Exception):
        pass

    class Listener:
        _WM_PROCESS = 0x410

        def __init__(self, **kwargs):
            self.filter = kwargs["win32_event_filter"]
            self.press = kwargs["on_press"]
            self.release = kwargs["on_release"]
            self.pending = []
            self._message_loop = SimpleNamespace(post=lambda *args: self.pending.append(args))
            listeners.append(self)

        def start(self):
            pass

        def stop(self):
            pass

        def suppress_event(self):
            raise Suppressed

        def drain(self):
            for _, message, vk in self.pending:
                handler = self.press if message in (0x100, 0x104) else self.release
                handler(FakeKey(char=token, vk=vk))
            self.pending.clear()

    listeners, events, menu_masks = [], [], []
    physical = {"ctrl": True, "alt": True}
    monkeypatch.setattr("pynput.keyboard.Listener", Listener)
    monkeypatch.setattr(module, "windows_key_is_pressed", lambda key: physical.get(key, False))
    original_filter = module._WindowsHotkeyEventFilter
    monkeypatch.setattr(module, "_WindowsHotkeyEventFilter", lambda *args, **kwargs: original_filter(
        *args, **kwargs, key_is_pressed=module.windows_key_is_pressed,
        mask_menu=lambda: menu_masks.append("mask"),
    ))
    dispatcher_class = module._HotkeyDispatcher
    monkeypatch.setattr(module, "_HotkeyDispatcher", lambda *args, **kwargs: dispatcher_class(
        *args, **kwargs, timer_factory=FakeTimer,
    ))
    hotkeys = {shortcut_id: {"hotkey": f"ctrl+alt+{token}"}}
    expected_source = source if shortcut_id == "translate_to_english" else None
    frozen = ShortcutDirectOrigin(source)
    captures = []

    def capture_origin(shortcut_id, editor):
        captures.append((shortcut_id, editor))
        return frozen

    handle = register_hotkeys_with_long_press(
        hotkeys, events.append, modifier_mode="ctrl_alt", capture_direct_origin=capture_origin,
    )
    listener = listeners[0]

    def native(message, vk, flags=0):
        return listener.filter(message, SimpleNamespace(vkCode=vk, flags=flags))

    try:
        modifiers = [(0xA3, "ctrl_r"), (0xA4, "alt_l")]
        if alt_first:
            modifiers.reverse()
        for modifier_vk, name in modifiers:
            assert native(0x100, modifier_vk) is True
            if not queued:
                listener.press(FakeKey(name=name))
        with pytest.raises(Suppressed):
            native(0x104, vk)
        assert menu_masks == ["mask"]
        if not queued:
            listener.drain()
        # Holding a blocked 2 is invisible to Windows async key polling.
        assert not physical.get("2", False)
        if long_press:
            FakeTimer.timers[-1].fire()

        physical.clear()
        if queued:
            # The message loop observes keydown only after physical release.
            for _, name in modifiers:
                listener.press(FakeKey(name=name))
            listener.drain()
        for modifier_vk, name in modifiers:
            assert native(0x105, modifier_vk) is True
            listener.release(FakeKey(name=name))
        with pytest.raises(Suppressed):
            native(0x100, vk)
        assert not listener.pending
        with pytest.raises(Suppressed):
            native(0x101, vk)
        listener.drain()
        assert menu_masks == ["mask"]
        starts = [event for event in events if isinstance(event, ShortcutPressStarted)]
        assert len(starts) == 1
        assert captures == [(shortcut_id, expected_source)]
        assert [event for event in events if isinstance(event, ShortcutPressInvoked)] == [
            ShortcutPressInvoked(starts[0].press_id, shortcut_id, "long" if long_press else "short",
                                 editor_source=expected_source, direct_origin=frozen)
        ]
        assert [event for event in events if isinstance(event, ShortcutPressEnded)] == [
            ShortcutPressEnded(starts[0].press_id, shortcut_id, "released")
        ]
    finally:
        handle.stop()
    physical.update(ctrl=True, alt=True)
    assert native(0x104, vk) is True
    assert native(0x105, vk) is True


@pytest.mark.parametrize("reason", [
    "unregistered", "plain_digit", "altgr", "shift", "cmd", "held_before_chord",
    "unpaired_release", "numpad", "unknown_ctrl", "injected",
])
def test_translation_leaves_unowned_events_with_windows(reason):
    physical = {"ctrl": True, "alt": True}
    if reason in {"altgr", "shift", "cmd"}:
        physical[reason] = True
    if reason == "plain_digit":
        physical.clear()
    if reason == "unknown_ctrl":
        physical["ctrl"] = None
    dispatch = create_hotkey_dispatcher(
        {} if reason == "unregistered" else {"translate_to_english": {"hotkey": "ctrl+alt+2"}},
        lambda _event: None, modifier_mode="ctrl_alt", timer_factory=FakeTimer,
    )
    hook = _WindowsHotkeyEventFilter(
        dispatch,
        key_is_pressed=lambda key: physical.get(key, False),
        mask_menu=lambda: pytest.fail("unowned shortcut masked Alt"),
    )
    hook.bind_listener(SimpleNamespace(suppress_event=lambda: pytest.fail("unowned key consumed")))
    data = SimpleNamespace(vkCode=0x62 if reason == "numpad" else 0x32, flags=0)
    if reason == "injected":
        data.flags = 0x10
        assert hook(0x104, data) is False
        assert not hook.holds_trigger("2")
        return
    if reason == "held_before_chord":
        physical["ctrl"] = False
        assert hook(0x100, data) is True
        physical["ctrl"] = True
    if reason != "unpaired_release":
        assert hook(0x104, data) is True
    assert hook(0x105, data) is True

def test_native_passthrough_cannot_trigger_on_late_modifiers():
    events = []
    dispatcher = create_hotkey_dispatcher(
        {"popup": {"hotkey": "ctrl+alt+w"}}, events.append,
        modifier_mode="ctrl_alt", timer_factory=FakeTimer,
    )
    key = FakeKey(char="w", vk=0x57)
    dispatcher.on_press(key, native_pass_through=True)
    dispatcher.on_press(FakeKey(name="ctrl_l"))
    dispatcher.on_press(FakeKey(name="alt_l"))
    dispatcher.on_release(key)
    assert not any(isinstance(event, ShortcutPressStarted) for event in events)
    dispatcher.on_press(key, owned_shortcut="popup")
    dispatcher.on_release(key)
    assert len([event for event in events if isinstance(event, ShortcutPressInvoked)]) == 1
