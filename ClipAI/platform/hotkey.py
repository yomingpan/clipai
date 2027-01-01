from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import Callable

from ClipAI.core.hotkeys import GRAVE_KEY_ALIASES, GRAVE_KEY_TOKEN, RIGHT_ALT_TOKEN, canonicalize_hotkey, parse_hotkey_tokens
from ClipAI.core.commands import ShortcutDirectOrigin
from ClipAI.core.commands import EntryPanelDigitPressed, InterruptionRequested, OpenUnifiedEntryPanel, ShortcutAttemptRejected, ShortcutInputEvent, ShortcutKeyStateChanged, ShortcutPressEnded, ShortcutPressInvoked, ShortcutPressStarted, ShortcutPressThresholdReached
from ClipAI.core.models import ModifierHoldId, ShortcutObservationSnapshot, ShortcutPressId, ShortcutPressRef
from ClipAI.platform.keyboard_state import MODIFIER_KEYS, WINDOWS_OEM_KEY_TOKENS, windows_key_is_pressed
from ClipAI.platform.keyboard_menu import mask_alt_menu
from ClipAI.platform.selection_uia import capture_windows_source
from ClipAI.core.models import SelectionSource

logger = logging.getLogger("clipai.hotkey")

LONG_PRESS_SEC = 0.5
ENTRY_PANEL_HOLD_SEC = LONG_PRESS_SEC

_SHIFTED_DIGIT_MAP = {
    "!": "1",
    "@": "2",
    "#": "3",
    "$": "4",
    "%": "5",
    "^": "6",
    "&": "7",
    "*": "8",
    "(": "9",
    ")": "0",
}

_VK_DIGIT_MAP = {code: str(code - 48) for code in range(48, 58)}
_VK_NUMPAD_MAP = {code: str(code - 96) for code in range(96, 106)}
_VK_ALPHA_MAP = {code: chr(code).lower() for code in range(65, 91)}
_ENTRY_PANEL_CONFLICT_KEYS = frozenset({"altgr", "cmd", "tab", "f4", "space"})
_LLKHF_INJECTED = 0x10
_ESCAPE_MODIFIER_KEYS = (*MODIFIER_KEYS, "cmd")
_TRANSLATION_BINDING = frozenset({"ctrl", "alt", "2"})
_VK_TOP_ROW_2 = 0x32
_KEY_DOWN_MESSAGES = (0x0100, 0x0104)
_KEY_UP_MESSAGES = (0x0101, 0x0105)


def _describe_key(key) -> str:
    name = getattr(key, "name", None)
    char = getattr(key, "char", None)
    vk = getattr(key, "vk", None)
    return f"name={name!r} char={char!r} vk={vk!r} type={type(key).__name__}"


def _allow_physical_windows_key(_message, data) -> bool:
    """Keep SendInput events out of ClipAI intent state without suppressing them."""

    try:
        return not bool(int(data.flags) & _LLKHF_INJECTED)
    except (AttributeError, TypeError, ValueError):
        return True


class _WindowsHotkeyEventFilter:
    """Mask native menu activation and consume keys owned by ClipAI.

    No second hold registry: the dispatcher owns whether this release belongs
    to a consumed Entry Panel hold. Injected mask keys pass to Windows, but are
    excluded from ClipAI intent processing by the existing injected-event gate.
    """

    def __init__(
        self,
        dispatcher: _HotkeyDispatcher,
        mask_menu: Callable[[], None] = mask_alt_menu,
        *,
        key_is_pressed: Callable[[str], bool | None] = windows_key_is_pressed,
        inline_escape_owner: Callable[[], bool] = lambda: False,
        popup_escape_owner: Callable[[], bool] = lambda: False,
    ) -> None:
        self._dispatcher = dispatcher
        self._mask_menu = mask_menu
        self._key_is_pressed = key_is_pressed
        self._inline_escape_owner = inline_escape_owner
        self._popup_escape_owner = popup_escape_owner
        self._listener = None
        self._esc_suppressed = False
        # None until down, otherwise remember both pass-through and consumed
        # presses so auto-repeat cannot change ownership mid-press.
        self._translation_trigger_consumed: bool | None = None
        self._translation_presses: deque[tuple[bool, SelectionSource | None]] = deque()

    @property
    def holds_translation_trigger(self) -> bool:
        return self._translation_trigger_consumed is True

    def bind_listener(self, listener) -> None:
        self._listener = listener

    def _suppress_trigger_event(self, message: int, vk: int, *, forward: bool = True) -> None:
        listener = self._listener
        if listener is None:
            return
        # Keep pynput's ordered semantic queue intact before the hook prevents
        # the physical trigger from reaching the foreground application.
        if forward:
            listener._message_loop.post(listener._WM_PROCESS, message, vk)
        listener.suppress_event()

    def _claim_translation_trigger(self) -> bool:
        return (
            self._listener is not None
            and self._dispatcher.can_consume_translation_trigger
            and self._key_is_pressed("ctrl") is True
            and self._key_is_pressed("alt") is True
            and all(self._key_is_pressed(key) is False for key in ("altgr", "shift", "cmd", "top_row_2"))
        )

    def take_translation_press(self, key) -> tuple[bool, SelectionSource | None]:
        if getattr(key, "vk", None) == _VK_TOP_ROW_2 and self._translation_presses:
            return self._translation_presses.popleft()
        return False, None

    def _mask_consumed_alt_menu(self) -> None:
        try:
            self._mask_menu()
        except Exception:
            # A failed mask must not interrupt the original key lifecycle.
            logger.warning("[clipai] Alt menu mask failed", exc_info=True)

    def __call__(self, message, data) -> bool:
        if not _allow_physical_windows_key(message, data):
            return False
        vk = int(getattr(data, "vkCode", 0))
        if vk == _VK_TOP_ROW_2:
            if message in _KEY_DOWN_MESSAGES:
                first_down = self._translation_trigger_consumed is None
                if first_down:
                    self._translation_trigger_consumed = self._claim_translation_trigger()
                if not self.holds_translation_trigger or first_down:
                    source = capture_windows_source() if self.holds_translation_trigger else None
                    self._translation_presses.append((self.holds_translation_trigger, source))
                if self.holds_translation_trigger:
                    if first_down:
                        # Keep native menus from seeing a bare Alt gesture.
                        self._mask_consumed_alt_menu()
                    self._suppress_trigger_event(message, vk, forward=first_down)
            elif message in _KEY_UP_MESSAGES:
                consumed = self.holds_translation_trigger
                self._translation_trigger_consumed = None
                if consumed:
                    self._suppress_trigger_event(message, vk)
        if vk == 0x1B:  # VK_ESCAPE
            if message in (0x0100, 0x0104):
                if (
                    all(self._key_is_pressed(key) is False for key in _ESCAPE_MODIFIER_KEYS)
                    and (self._esc_suppressed or self._inline_escape_owner() or self._popup_escape_owner())
                ):
                    self._esc_suppressed = True
                    self._suppress_trigger_event(message, vk)
            elif message in (0x0101, 0x0105) and self._esc_suppressed:
                self._esc_suppressed = False
                self._suppress_trigger_event(message, vk)
        if message in (0x0101, 0x0105) and vk in (0x12, 0xA4, 0xA5):
            entry_claimed = self._dispatcher.consume_entry_alt_release()
            solo_claimed = self._dispatcher.consume_solo_release() if vk == 0xA5 else False
            if entry_claimed or solo_claimed:
                self._mask_consumed_alt_menu()
        return True


def _normalize_key(key) -> str | None:
    name = getattr(key, "name", None)
    if name:
        if name in {"alt_gr", "alt_r"}:
            return RIGHT_ALT_TOKEN
        if name.startswith("alt"):
            return "alt"
        if name.startswith("shift"):
            return "shift"
        if name.startswith("ctrl"):
            return "ctrl"
        return str(name).lower()

    vk = getattr(key, "vk", None)
    if vk == 0xA5:
        return RIGHT_ALT_TOKEN
    if vk in WINDOWS_OEM_KEY_TOKENS:
        return WINDOWS_OEM_KEY_TOKENS[vk]
    if isinstance(vk, int):
        if vk in _VK_DIGIT_MAP:
            return _VK_DIGIT_MAP[vk]
        if vk in _VK_NUMPAD_MAP:
            return _VK_NUMPAD_MAP[vk]
        if vk in _VK_ALPHA_MAP:
            return _VK_ALPHA_MAP[vk]

    char = getattr(key, "char", None)
    if char:
        normalized = str(char).lower()
        if normalized in GRAVE_KEY_ALIASES:
            return GRAVE_KEY_TOKEN
        return _SHIFTED_DIGIT_MAP.get(normalized, normalized)
    return None


def _parse_hotkey(hotkey: str) -> set[str]:
    return set(parse_hotkey_tokens(hotkey))


def _canonicalize_modifier_prefix(hotkey: str, modifier_mode: str) -> str:
    return canonicalize_hotkey(hotkey, modifier_mode)


def expand_hotkeys(hotkey: str, modifier_mode: str = "ctrl_alt") -> list[str]:
    normalized = hotkey.strip().lower()
    if not normalized:
        return []
    return [_canonicalize_modifier_prefix(normalized, modifier_mode)]


def build_hotkey_bindings(shortcut_map: dict[str, dict], *, modifier_mode: str = "alt_shift") -> list[tuple[str, set[str]]]:
    hotkeys: list[tuple[str, set[str]]] = []
    for shortcut_id, definition in shortcut_map.items():
        hotkey = str(definition.get("hotkey") or "").strip()
        for variant in expand_hotkeys(hotkey, modifier_mode=modifier_mode):
            hotkeys.append((shortcut_id, _parse_hotkey(variant)))
    return hotkeys


@dataclass
class _HotkeyState:
    timer_generation: int
    press_id: ShortcutPressId
    shortcut_id: str
    binding_tokens: frozenset[str]
    timer: threading.Timer | None = None
    long_fired: bool = False


@dataclass
class _ModifierHoldState:
    timer_generation: int
    hold_id: ModifierHoldId
    timer: threading.Timer | None = None
    opened: bool = False
    native_release_seen: bool = False


@dataclass
class _SoloPressState:
    timer_generation: int
    press_id: ShortcutPressId
    shortcut_id: str
    started_at: float
    timer: threading.Timer | None = None
    threshold_reached: bool = False
    chorded: bool = False
    native_released_at: float | None = None


class _ShortcutObservationLease:
    def __init__(
        self,
        dispatcher: _HotkeyDispatcher,
        token: int,
        snapshot: ShortcutObservationSnapshot,
    ) -> None:
        self._dispatcher = dispatcher
        self._token = token
        self._snapshot = snapshot
        self._closed = False

    @property
    def snapshot(self) -> ShortcutObservationSnapshot:
        return self._snapshot

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._dispatcher.close_observation(self._token)


class HotkeyListener:
    def __init__(self, listener, dispatcher: _HotkeyDispatcher) -> None:
        self._listener = listener
        self._dispatcher = dispatcher
        self.running = True

    def stop(self) -> None:
        if not self.running:
            return
        self.running = False
        self._dispatcher.stop()
        self._listener.stop()

    def observe(self) -> _ShortcutObservationLease:
        return self._dispatcher.observe()

    def settle_entry_panel_hold(self, hold_id: ModifierHoldId) -> None:
        self._dispatcher.settle_entry_panel_hold(hold_id)


class _HotkeyDispatcher:
    def __init__(
        self,
        hotkeys: list[tuple[str, set[str]]],
        on_event: Callable[[ShortcutInputEvent], None],
        *,
        long_press_sec: float = LONG_PRESS_SEC,
        timer_factory: Callable[..., threading.Timer] = threading.Timer,
        diagnostics_enabled: Callable[[str], bool] = lambda _flag: False,
        key_is_pressed: Callable[[str], bool | None] | None = None,
        entry_panel_enabled: bool = False,
        entry_panel_hold_sec: float = ENTRY_PANEL_HOLD_SEC,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._hotkeys = [(shortcut_id, frozenset(tokens)) for shortcut_id, tokens in hotkeys]
        self._translation_trigger_registered = ("translate_to_english", _TRANSLATION_BINDING) in self._hotkeys
        self._solo_shortcut_id = next((sid for sid, tokens in self._hotkeys if tokens == {RIGHT_ALT_TOKEN}), None)
        self._hotkeys = [(sid, tokens) for sid, tokens in self._hotkeys if tokens != {RIGHT_ALT_TOKEN}]
        self._solo: _SoloPressState | None = None
        self._clock = clock
        self._on_event = on_event
        self._long_press_sec = long_press_sec
        self._timer_factory = timer_factory
        self._diagnostics_enabled = diagnostics_enabled
        self._key_is_pressed = key_is_pressed
        self._entry_panel_enabled = entry_panel_enabled
        self._entry_panel_hold_sec = entry_panel_hold_sec
        self._tracked_tokens = frozenset(
            {
                *MODIFIER_KEYS,
                "esc",
                *({RIGHT_ALT_TOKEN} if self._solo_shortcut_id is not None else ()),
                *(token for _, tokens in self._hotkeys for token in tokens),
                *("0123456789" if entry_panel_enabled else ""),
                *(_ENTRY_PANEL_CONFLICT_KEYS if entry_panel_enabled else ()),
            }
        )
        self._pressed: set[str] = set()
        self._active: dict[str, _HotkeyState] = {}
        self._escape: _HotkeyState | None = None
        self._timer_generation = 0
        self._press_generation = 0
        self._hold_generation = 0
        self._entry_hold: _ModifierHoldState | None = None
        self._observation_generation = 0
        self._observers: set[int] = set()
        self._lock = threading.RLock()
        self._stopped = False

    @property
    def can_consume_translation_trigger(self) -> bool:
        hold = self._entry_hold
        return self._translation_trigger_registered and not self._stopped and not (hold and hold.opened)

    def _start_solo(self) -> None:
        assert self._solo_shortcut_id is not None
        self._timer_generation += 1
        state = _SoloPressState(self._timer_generation, self._next_press_id(), self._solo_shortcut_id, self._clock())
        self._solo = state
        self._emit(ShortcutPressStarted(state.press_id, state.shortcut_id))

        def preview() -> None:
            with self._lock:
                current = self._solo
                if (self._stopped or current is not state or current.chorded
                    or current.threshold_reached or current.native_released_at is not None):
                    return
                current.threshold_reached = True
                self._emit(ShortcutPressThresholdReached(current.press_id, current.shortcut_id))

        state.timer = self._timer_factory(self._long_press_sec, preview)
        state.timer.daemon = True
        state.timer.start()

    def _emit(self, event: ShortcutInputEvent) -> None:
        if not self._stopped:
            self._on_event(event)

    def _report_key_state(self) -> None:
        if self._observers:
            self._emit(ShortcutKeyStateChanged(frozenset(self._pressed)))

    def _next_press_id(self) -> ShortcutPressId:
        self._press_generation += 1
        return ShortcutPressId(self._press_generation)

    def observe(self) -> _ShortcutObservationLease:
        with self._lock:
            if self._stopped:
                return _ShortcutObservationLease(
                    self,
                    0,
                    ShortcutObservationSnapshot(),
                )
            self._observation_generation += 1
            token = self._observation_generation
            self._observers.add(token)
            active = tuple(
                ShortcutPressRef(state.press_id, state.shortcut_id)
                for state in self._active.values()
            )
            if self._solo is not None and not self._solo.chorded:
                active += (ShortcutPressRef(self._solo.press_id, self._solo.shortcut_id),)
            return _ShortcutObservationLease(
                self,
                token,
                ShortcutObservationSnapshot(frozenset(self._pressed), active),
            )

    def close_observation(self, token: int) -> None:
        with self._lock:
            self._observers.discard(token)

    def settle_entry_panel_hold(self, hold_id: ModifierHoldId) -> None:
        """End one consumed Panel hold without guessing from Alt auto-repeat."""
        with self._lock:
            state = self._entry_hold
            if state is None or state.hold_id != hold_id:
                return
            if state.timer is not None:
                state.timer.cancel()
            self._entry_hold = None
            self._pressed.discard("alt")
            self._report_key_state()

    def consume_entry_alt_release(self) -> bool:
        """Claim native cleanup once, before the queued semantic release."""
        with self._lock:
            state = self._entry_hold
            if self._stopped or state is None or state.native_release_seen:
                return False
            state.native_release_seen = True
            return state.opened

    def consume_solo_release(self) -> bool:
        """Claim one physical Right Alt-up, before semantic release is queued."""
        with self._lock:
            state = self._solo
            if self._stopped or state is None or state.native_released_at is not None:
                return False
            state.native_released_at = self._clock()
            return not state.chorded

    def stop(self) -> None:
        with self._lock:
            if self._stopped:
                return
            solo, self._solo = self._solo, None
            if solo is not None and solo.timer is not None:
                solo.timer.cancel()
            active = tuple(self._active.values())
            for state in active:
                if state.timer:
                    state.timer.cancel()
            if self._escape is not None and self._escape.timer is not None:
                self._escape.timer.cancel()
            if self._entry_hold is not None and self._entry_hold.timer is not None:
                self._entry_hold.timer.cancel()
            self._pressed.clear()
            self._active.clear()
            self._escape = None
            self._entry_hold = None
            self._observers.clear()
            self._stopped = True
        for state in active:
            self._on_event(ShortcutPressEnded(state.press_id, state.shortcut_id, "cancelled"))
        if solo is not None and not solo.chorded:
            self._on_event(ShortcutPressEnded(solo.press_id, solo.shortcut_id, "cancelled"))

    def _update_entry_hold_on_press(self, token: str) -> None:
        if not self._entry_panel_enabled:
            return
        state = self._entry_hold
        if state is not None:
            if not state.opened:
                if token != "alt":
                    if state.timer is not None:
                        state.timer.cancel()
                    self._entry_hold = None
                return
            digit_claim = (
                token in set("0123456789")
                and "alt" in self._pressed
            )
            modifier_joined = token in MODIFIER_KEYS and "alt" in self._pressed
            if not digit_claim and not modifier_joined:
                if state.timer is not None:
                    state.timer.cancel()
                self._entry_hold = None
            return
        if self._pressed != {"alt"}:
            return
        self._timer_generation += 1
        self._hold_generation += 1
        state = _ModifierHoldState(
            self._timer_generation,
            ModifierHoldId(self._hold_generation),
        )

        def fire(
            hold_id=state.hold_id,
            timer_generation=state.timer_generation,
        ) -> None:
            with self._lock:
                current = self._entry_hold
                if (
                    self._stopped
                    or current is None
                    or current.hold_id != hold_id
                    or current.timer_generation != timer_generation
                    or current.native_release_seen
                    or self._pressed != {"alt"}
                ):
                    return
                current.opened = True
                self._emit(OpenUnifiedEntryPanel(hold_id))

        state.timer = self._timer_factory(self._entry_panel_hold_sec, fire)
        state.timer.daemon = True
        state.timer.start()
        self._entry_hold = state

    def _release_entry_hold(self, token: str) -> None:
        state = self._entry_hold
        if state is None or token != "alt":
            return
        if state.timer is not None:
            state.timer.cancel()
        self._entry_hold = None

    def _claim_entry_digit(self, token: str) -> bool:
        state = self._entry_hold
        if state is None or not state.opened or token not in set("0123456789"):
            return False
        self._emit(EntryPanelDigitPressed(state.hold_id, token))
        return True

    def _fire_long(
        self,
        action_id: str,
        press_id: ShortcutPressId,
        timer_generation: int,
    ) -> None:
        with self._lock:
            if self._stopped:
                return
            state = self._active.get(action_id)
            if (
                state is None
                or state.timer_generation != timer_generation
                or state.press_id != press_id
            ):
                return
            trigger_tokens = state.binding_tokens.difference(MODIFIER_KEYS)
            released_tokens = {
                token
                for token in trigger_tokens
                if self._key_is_pressed is not None
                and self._key_is_pressed(token) is False
            }
            if released_tokens:
                self._active.pop(action_id, None)
                self._pressed.difference_update(released_tokens)
                self._report_key_state()
                self._emit(
                    ShortcutPressEnded(
                        state.press_id,
                        state.shortcut_id,
                        "cancelled",
                    )
                )
                return
            state.long_fired = True
            logger.info(
                "[clipai] Shortcut press invoked: shortcut_id=%s press_id=%s press_type=long",
                action_id,
                press_id,
            )
            self._emit(ShortcutPressInvoked(press_id, action_id, "long"))

    def _discard_stale_pressed_state(self, preserve: frozenset[str] = frozenset()) -> set[str]:
        if self._key_is_pressed is None:
            return set()
        stale_tokens = {
            token
            for token in self._pressed
            if token not in preserve and self._key_is_pressed(token) is False
        }
        # Windows can report Alt as released while its low-level hook is still
        # delivering the press lifecycle. A live Entry Panel hold therefore
        # owns Alt until the listener observes a semantic transition itself.
        if self._entry_hold is not None:
            stale_tokens.discard("alt")
        if self._solo is not None:
            stale_tokens.discard(RIGHT_ALT_TOKEN)
        if not stale_tokens:
            return set()

        affected_actions = {
            action_id
            for action_id, state in self._active.items()
            if not state.binding_tokens.isdisjoint(stale_tokens)
        }
        logger.info(
            "[clipai] Discarding stale hotkey state after missing key releases: tokens=%s actions=%s pressed=%s",
            sorted(stale_tokens),
            sorted(affected_actions),
            sorted(self._pressed),
        )
        for action_id in affected_actions:
            state = self._active.pop(action_id, None)
            if state is not None and state.timer:
                state.timer.cancel()
            if state is not None:
                self._emit(
                    ShortcutPressEnded(
                        state.press_id,
                        state.shortcut_id,
                        "cancelled",
                    )
                )
        self._pressed.difference_update(stale_tokens)
        self._report_key_state()
        return stale_tokens

    def on_press(self, key, injected: bool = False, *, owned_translation: bool = False) -> None:
        # Windows low-level keyboard hooks identify events created through
        # SendInput (including pynput.Controller and external macro tools).
        # Synthetic input must never become a ClipAI user intent or mutate the
        # physical-key state used to resolve short and long presses.
        if injected:
            if _normalize_key(key) == "esc":
                logger.info("[clipai] Escape press ignored: injected")
            if self._diagnostics_enabled("hotkey_raw_events"):
                logger.debug("[clipai] Ignored injected key press: %s", _describe_key(key))
            return

        token = _normalize_key(key)
        if not token:
            if self._diagnostics_enabled("hotkey_raw_events"):
                logger.debug("[clipai] Ignored key press: %s", _describe_key(key))
            return

        with self._lock:
            if self._stopped:
                return
            preserve = _TRANSLATION_BINDING if owned_translation else frozenset()
            stale_tokens = self._discard_stale_pressed_state(preserve)
            if owned_translation:
                # The native hook already confirmed these modifiers at keydown.
                self._pressed.update(("ctrl", "alt"))
            solo = self._solo
            if solo is not None and token != RIGHT_ALT_TOKEN and not solo.chorded:
                solo.chorded = True
                if solo.timer is not None:
                    solo.timer.cancel()
                self._emit(ShortcutPressEnded(solo.press_id, solo.shortcut_id, "cancelled"))
            if token not in self._tracked_tokens and self._solo_shortcut_id is None:
                # The global hook observes ordinary typing too. Retaining an
                # unbound character after its release is missed can poison the
                # exact Alt entry hold indefinitely because Windows cannot
                # report the physical state of every printable character.
                # It still cancels a pending hold and reports an invalid attempt
                # under modifiers, but is not part of owned shortcut state.
                self._update_entry_hold_on_press(token)
                if (
                    not stale_tokens
                    and (self._observers or not self._pressed.isdisjoint(MODIFIER_KEYS))
                ):
                    self._emit(ShortcutAttemptRejected())
                self._report_key_state()
                return
            if token == "esc":
                if self._pressed:
                    logger.info("[clipai] Escape press ignored as chord: pressed=%s", sorted(self._pressed))
                    # Esc participates in native Alt/Ctrl/Shift combinations.
                    # Only exact Esc is ClipAI's progressive interruption
                    # gesture; observing a chord must remain passive.
                    self._update_entry_hold_on_press(token)
                    self._report_key_state()
                    return
                if self._escape is not None:
                    logger.info("[clipai] Escape press ignored: repeated")
                    return
                for state in tuple(self._active.values()):
                    if state.timer is not None:
                        state.timer.cancel()
                    self._emit(
                        ShortcutPressEnded(
                            state.press_id,
                            state.shortcut_id,
                            "cancelled",
                        )
                    )
                self._active.clear()
                self._pressed.add(token)
                self._timer_generation += 1
                state = _HotkeyState(
                    self._timer_generation,
                    ShortcutPressId(0),
                    "",
                    frozenset({"esc"}),
                )

                def fire_all(generation=state.timer_generation) -> None:
                    with self._lock:
                        current = self._escape
                        if (
                            self._stopped
                            or current is None
                            or current.timer_generation != generation
                        ):
                            return
                        current.long_fired = True
                        self._emit(InterruptionRequested("all"))

                state.timer = self._timer_factory(self._long_press_sec, fire_all)
                state.timer.daemon = True
                state.timer.start()
                self._escape = state
                self._report_key_state()
                logger.info("[clipai] Escape interruption requested: current")
                self._emit(InterruptionRequested("current"))
                return
            if token in self._pressed:
                # Windows emits repeated Alt key-down callbacks while one
                # physical hold remains active. Only an observed release or an
                # identity-scoped Panel settlement may start a new hold.
                return
            if token == RIGHT_ALT_TOKEN and self._solo_shortcut_id is not None and not self._pressed:
                self._pressed.add(token)
                self._start_solo()
                self._report_key_state()
                return
            self._pressed.add(token)
            self._update_entry_hold_on_press(token)
            if self._claim_entry_digit(token):
                self._report_key_state()
                return
            matched = False
            if self._diagnostics_enabled("hotkey_raw_events") and (token in {"ctrl", "alt", "shift"} or len(self._pressed) > 1):
                logger.debug("[clipai] Key press token=%s raw=(%s) pressed=%s", token, _describe_key(key), sorted(self._pressed))
            for action_id, tokens in self._hotkeys:
                if action_id in self._active:
                    continue
                if tokens.issubset(self._pressed):
                    matched = True
                    logger.debug(
                        "[clipai] Hotkey matched on press: action=%s tokens=%s pressed=%s",
                        action_id,
                        sorted(tokens),
                        sorted(self._pressed),
                    )
                    self._timer_generation += 1
                    press_id = self._next_press_id()
                    state = _HotkeyState(
                        self._timer_generation,
                        press_id,
                        action_id,
                        tokens,
                    )
                    state.timer = self._timer_factory(
                        self._long_press_sec,
                        lambda aid=action_id, pid=press_id, generation=state.timer_generation: self._fire_long(aid, pid, generation),
                    )
                    state.timer.daemon = True
                    state.timer.start()
                    self._active[action_id] = state
                    self._emit(ShortcutPressStarted(press_id, action_id))
            if not matched and not stale_tokens and token not in {"ctrl", "alt", "shift"}:
                if self._observers or not self._pressed.isdisjoint(MODIFIER_KEYS):
                    self._emit(ShortcutAttemptRejected())
            self._report_key_state()

    def on_release(self, key, injected: bool = False) -> None:
        if injected:
            if self._diagnostics_enabled("hotkey_raw_events"):
                logger.debug("[clipai] Ignored injected key release: %s", _describe_key(key))
            return

        token = _normalize_key(key)
        if not token:
            if self._diagnostics_enabled("hotkey_raw_events"):
                logger.debug("[clipai] Ignored key release: %s", _describe_key(key))
            return

        events: list[ShortcutInputEvent] = []
        with self._lock:
            if self._stopped:
                return
            if token not in self._tracked_tokens and token not in self._pressed:
                return
            if token == RIGHT_ALT_TOKEN and self._solo is not None:
                state, self._solo = self._solo, None
                self._pressed.discard(token)
                if state.timer is not None:
                    state.timer.cancel()
                if not state.chorded:
                    released_at = state.native_released_at if state.native_released_at is not None else self._clock()
                    press_type = "long" if released_at - state.started_at >= self._long_press_sec else "short"
                    self._emit(ShortcutPressInvoked(state.press_id, state.shortcut_id, press_type))
                    self._emit(ShortcutPressEnded(state.press_id, state.shortcut_id, "released"))
                self._report_key_state()
                return
            if token == "esc":
                state, self._escape = self._escape, None
                self._pressed.discard(token)
                if state is not None and state.timer is not None:
                    state.timer.cancel()
                self._report_key_state()
                return
            if self._diagnostics_enabled("hotkey_raw_events") and (token in {"ctrl", "alt", "shift"} or len(self._pressed) > 1):
                logger.debug(
                    "[clipai] Key release token=%s raw=(%s) pressed_before=%s",
                    token,
                    _describe_key(key),
                    sorted(self._pressed),
                )
            self._pressed.discard(token)
            self._release_entry_hold(token)
            for action_id, tokens in self._hotkeys:
                if action_id not in self._active:
                    continue
                trigger_tokens = tokens.difference(MODIFIER_KEYS)
                if not trigger_tokens.isdisjoint(self._pressed):
                    continue
                state = self._active.pop(action_id)
                if state.timer:
                    state.timer.cancel()
                if not state.long_fired:
                    logger.debug(
                        "[clipai] Hotkey matched on release: action=%s released=%s remaining_pressed=%s",
                        action_id,
                        token,
                        sorted(self._pressed),
                    )
                    events.append(
                        ShortcutPressInvoked(
                            state.press_id,
                            state.shortcut_id,
                            "short",
                        )
                    )
                events.append(
                    ShortcutPressEnded(
                        state.press_id,
                        state.shortcut_id,
                        "released",
                    )
                )

            for event in events:
                self._emit(event)
            self._report_key_state()


def create_hotkey_dispatcher(
    shortcut_map: dict[str, dict],
    on_event: Callable[[ShortcutInputEvent], None],
    *,
    modifier_mode: str = "alt_shift",
    long_press_sec: float = LONG_PRESS_SEC,
    timer_factory: Callable[..., threading.Timer] = threading.Timer,
    diagnostics_enabled: Callable[[str], bool] = lambda _flag: False,
    key_is_pressed: Callable[[str], bool | None] | None = None,
    entry_panel_enabled: bool = False,
    entry_panel_hold_sec: float = ENTRY_PANEL_HOLD_SEC,
    clock: Callable[[], float] = time.monotonic,
) -> _HotkeyDispatcher:
    return _HotkeyDispatcher(
        build_hotkey_bindings(shortcut_map, modifier_mode=modifier_mode),
        on_event,
        long_press_sec=long_press_sec,
        timer_factory=timer_factory,
        diagnostics_enabled=diagnostics_enabled,
        key_is_pressed=key_is_pressed,
        entry_panel_enabled=entry_panel_enabled,
        entry_panel_hold_sec=entry_panel_hold_sec,
        clock=clock,
    )


def register_hotkeys_with_long_press(
    shortcut_map: dict[str, dict],
    on_event: Callable[[ShortcutInputEvent], None],
    *,
    modifier_mode: str = "alt_shift",
    long_press_sec: float = LONG_PRESS_SEC,
    diagnostics_enabled: Callable[[str], bool] = lambda _flag: False,
    entry_panel_enabled: bool = False,
    inline_escape_owner: Callable[[], bool] = lambda: False,
    popup_escape_owner: Callable[[], bool] = lambda: False,
    capture_direct_origin: Callable[[str, SelectionSource | None], ShortcutDirectOrigin | None] | None = None,
):
    try:
        from pynput import keyboard
    except ImportError as exc:
        raise RuntimeError("pynput is required for desktop hotkey mode") from exc

    hotkeys = build_hotkey_bindings(shortcut_map, modifier_mode=modifier_mode)
    for shortcut_id, tokens in hotkeys:
        logger.info("[clipai] Registered hotkey %s -> %s", "+".join(sorted(tokens)), shortcut_id)

    logger.info("[clipai] Hotkey listener modifier_mode=%s long_press_sec=%s", modifier_mode, long_press_sec)

    def physical_key_state(token: str) -> bool | None:
        # Windows may report a suppressed key as released throughout its hold.
        if token == "2" and event_filter.holds_translation_trigger:
            return True
        return windows_key_is_pressed(token)

    direct_origins: dict[ShortcutPressId, ShortcutDirectOrigin] = {}
    translation_sources: dict[ShortcutPressId, SelectionSource] = {}
    owned_translation = False
    translation_source = None

    def on_press(key) -> None:
        nonlocal owned_translation, translation_source
        owned_translation, translation_source = event_filter.take_translation_press(key)
        try:
            dispatcher.on_press(key, owned_translation=owned_translation)
        finally:
            owned_translation, translation_source = False, None

    def forward(event: ShortcutInputEvent) -> None:
        if isinstance(event, ShortcutPressStarted):
            claimed = owned_translation and event.shortcut_id == "translate_to_english"
            source = translation_source if claimed else None
            if source is not None:
                translation_sources[event.press_id] = source
            if capture_direct_origin is not None:
                # A failed trigger-time snapshot must not rebind to a later editor.
                origin = (
                    ShortcutDirectOrigin(None) if claimed and source is None
                    else capture_direct_origin(event.shortcut_id, source)
                )
                if origin is not None:
                    direct_origins[event.press_id] = origin
        if isinstance(event, ShortcutPressInvoked):
            origin = direct_origins.pop(event.press_id, None)
            source = translation_sources.pop(event.press_id, None)
            event = replace(event, direct_origin=origin, editor_source=source)
        if isinstance(event, ShortcutPressEnded):
            direct_origins.pop(event.press_id, None)
            translation_sources.pop(event.press_id, None)
        on_event(event)

    dispatcher = _HotkeyDispatcher(
        hotkeys,
        forward,
        long_press_sec=long_press_sec,
        diagnostics_enabled=diagnostics_enabled,
        key_is_pressed=physical_key_state,
        entry_panel_enabled=entry_panel_enabled,
    )
    event_filter = _WindowsHotkeyEventFilter(
        dispatcher,
        inline_escape_owner=inline_escape_owner,
        popup_escape_owner=popup_escape_owner,
    )
    listener = keyboard.Listener(
        on_press=on_press,
        on_release=dispatcher.on_release,
        win32_event_filter=event_filter,
    )
    event_filter.bind_listener(listener)
    listener.start()
    return HotkeyListener(listener, dispatcher)
