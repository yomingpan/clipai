from __future__ import annotations

from collections import deque
import math
import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass
from typing import Callable, Literal, Mapping, Protocol

from PIL import ImageTk
import customtkinter as ctk

from ClipAI.ui import voice_visuals as visuals
from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker

from ClipAI.core.models import ActionFeedbackContract, FeedbackOperationState, FeedbackOutcome, PasteTarget, PopupBounds, PresentationDocument, SpeechSpeed, SpeechTarget
from ClipAI.core.popup_presentation import POPUP_SPEED_PRESETS, PopupAudioModel, PopupPresentationModel

from ClipAI.ui.dialog_lifecycle import DialogLifecycle
from ClipAI.ui.keyboard_confirm_gate import KeyboardConfirmGate
from ClipAI.core.ports import KeyboardStateReader
from ClipAI.ui.primary_surface import PrimarySurfaceHost, PrimarySurfaceLease
from ClipAI.ui.presentation_render import RenderedContent, RenderSelectionSegment, build_popup_render_plan, project_selection_text
from ClipAI.ui.text_layout import DISPLAY_BREAK_HINT, add_display_break_hints, display_break_opportunity, strip_display_break_hint_boundaries, strip_display_break_hints

DialogState = Literal["idle", "success", "error", "warning"]
ResultActionId = Literal["speaker", "copy", "paste", "archive", "regenerate", "refine", "follow_up"]
SOURCE_PREVIEW_MAX_CHARS = 36
DISPLAY_BREAK_TAG = "display_break_hint"

# Compatibility names for existing UI adapter tests; ownership lives in the
# Tk-free presentation_render module.
_CanonicalSelectionSegment = RenderSelectionSegment
_canonical_selection_text = project_selection_text

_IME_MISMAPPED_KEYSYMS = frozenset({
    "Prior",
    "Next",
    "End",
    "Home",
    "Left",
    "Up",
    "Right",
    "Down",
    "Select",
    "Print",
    "Execute",
    "Snapshot",
    "Insert",
    "Delete",
    "Help",
    "Clear",
    "Begin",
    "Cancel",
})


def install_ime_halfwidth_punctuation_fix(widget) -> None:
    """Keep printable IME punctuation from being mistaken for navigation."""

    def insert_mismapped_character(event) -> str | None:
        char = getattr(event, "char", "")
        keysym = getattr(event, "keysym", "")
        if char and keysym in _IME_MISMAPPED_KEYSYMS and char.isprintable():
            widget.insert("insert", char)
            return "break"
        return None

    widget.bind("<KeyPress>", insert_mismapped_character, add="+")


def install_select_all_shortcut(widget) -> None:
    """Use the Windows Ctrl+A convention instead of Tk's class binding."""

    def select_all(_event) -> str:
        if hasattr(widget, "tag_add"):
            widget.tag_add("sel", "1.0", "end-1c")
            widget.mark_set("insert", "end-1c")
        else:
            widget.select_range(0, "end")
            widget.icursor("end")
        return "break"

    widget.bind("<Control-a>", select_all, add="+")
    widget.bind("<Control-A>", select_all, add="+")


def _writing_system_class(char: str) -> str:
    codepoint = ord(char)
    if char.isspace():
        return "space"
    if (
        0x3040 <= codepoint <= 0x30FF
        or 0x31F0 <= codepoint <= 0x31FF
        or 0x3400 <= codepoint <= 0x4DBF
        or 0x4E00 <= codepoint <= 0x9FFF
        or 0xAC00 <= codepoint <= 0xD7AF
        or 0xF900 <= codepoint <= 0xFAFF
        or 0x20000 <= codepoint <= 0x3134F
    ):
        return "cjk"
    if (
        char == "_"
        or char.isascii() and char.isalnum()
        or 0x00C0 <= codepoint <= 0x024F
        or 0x1E00 <= codepoint <= 0x1EFF
    ):
        return "latin"
    return "other"


def word_selection_bounds(text: str, index: int) -> tuple[int, int]:
    """Return the maximal run sharing one writing-system category."""
    if not text:
        return (0, 0)
    index = max(0, min(index, len(text) - 1))
    category = _writing_system_class(text[index])
    start = index
    end = index + 1
    while start > 0 and _writing_system_class(text[start - 1]) == category:
        start -= 1
    while end < len(text) and _writing_system_class(text[end]) == category:
        end += 1
    return (start, end)


def paragraph_selection_bounds(text: str, index: int) -> tuple[int, int]:
    """Select a paragraph delimited by blank lines, including one final newline."""
    if not text:
        return (0, 0)
    index = max(0, min(index, len(text) - 1))
    before = text.rfind("\n\n", 0, index + 1)
    start = 0 if before < 0 else before + 2
    after = text.find("\n\n", index)
    end = len(text) if after < 0 else after + 1
    return (start, end)


def install_script_aware_word_selection(
    widget,
    *,
    block_ranges: Callable[[], tuple[tuple[int, int], ...]] | None = None,
) -> None:
    """Keep double/triple-click selection and subsequent drag at one granularity."""

    selection_mode: str | None = None
    anchor: tuple[int, int] = (0, 0)

    def text_hit(event) -> tuple[str, int, int]:
        display = widget.get("1.0", "end-1c")
        raw_index = widget.index(f"@{event.x},{event.y}")
        raw_offset = len(widget.get("1.0", raw_index))
        canonical_offset = len(strip_display_break_hints(display[:raw_offset]))
        return display, raw_offset, canonical_offset

    def select_text(start: int, end: int, *, caret: int | None = None) -> None:
        widget.tag_remove("sel", "1.0", "end")
        widget.tag_add("sel", f"1.0+{start}c", f"1.0+{end}c")
        widget.mark_set("insert", f"1.0+{end if caret is None else caret}c")

    def word_bounds(display: str, canonical_offset: int) -> tuple[int, int]:
        canonical = strip_display_break_hints(display)
        start, end = word_selection_bounds(canonical, canonical_offset)
        return (
            canonical_caret_to_widget_offset(display, start),
            canonical_caret_to_widget_offset(display, end),
        )

    def paragraph_bounds(display: str, raw_offset: int, canonical_offset: int) -> tuple[int, int]:
        ranges = block_ranges() if block_ranges is not None else ()
        for start, end in ranges:
            if start <= raw_offset < end:
                return (start, end)
        canonical = strip_display_break_hints(display)
        start, end = paragraph_selection_bounds(canonical, canonical_offset)
        return (
            canonical_caret_to_widget_offset(display, start),
            canonical_caret_to_widget_offset(display, end),
        )

    def select_word(event) -> str:
        nonlocal selection_mode, anchor
        if hasattr(widget, "tag_add"):
            display, _raw_offset, canonical_offset = text_hit(event)
            anchor = word_bounds(display, canonical_offset)
            select_text(*anchor)
            selection_mode = "word"
        else:
            text = widget.get()
            start, end = word_selection_bounds(text, int(widget.index(f"@{event.x}")))
            widget.select_range(start, end)
            widget.icursor(end)
        return "break"

    widget.bind("<Double-Button-1>", select_word, add="+")
    if not hasattr(widget, "tag_add"):
        return

    def select_paragraph(event) -> str:
        nonlocal selection_mode, anchor
        display, raw_offset, canonical_offset = text_hit(event)
        anchor = paragraph_bounds(display, raw_offset, canonical_offset)
        select_text(*anchor)
        selection_mode = "paragraph"
        return "break"

    def reset_mode(_event) -> None:
        nonlocal selection_mode
        selection_mode = None

    def extend_selection(event) -> str | None:
        if selection_mode is None:
            return None
        display, raw_offset, canonical_offset = text_hit(event)
        current = (
            word_bounds(display, canonical_offset)
            if selection_mode == "word"
            else paragraph_bounds(display, raw_offset, canonical_offset)
        )
        if raw_offset < anchor[0]:
            select_text(current[0], anchor[1], caret=current[0])
        elif raw_offset >= anchor[1]:
            select_text(anchor[0], current[1])
        else:
            select_text(*anchor)
        return "break"

    widget.bind("<Button-1>", reset_mode, add="+")
    widget.bind("<Triple-Button-1>", select_paragraph, add="+")
    widget.bind("<B1-Motion>", extend_selection, add="+")


def canonical_caret_to_widget_offset(hinted: str, canonical_offset: int) -> int:
    """Map a canonical caret offset onto a break-hinted widget character index."""
    if canonical_offset <= 0:
        return 0
    counted = 0
    index = 0
    while index < len(hinted):
        if hinted.startswith(DISPLAY_BREAK_HINT, index):
            index += len(DISPLAY_BREAK_HINT)
            continue
        counted += 1
        index += 1
        if counted == canonical_offset:
            return index
    return len(hinted)


class _TextInserter(Protocol):
    def insert(self, index: str, text: str, tags: tuple[str, ...]) -> object: ...


def ellipsize_source_preview(text: str, limit: int = SOURCE_PREVIEW_MAX_CHARS) -> str:
    """Project source context onto one compact line without changing canonical content."""
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    if limit <= 3:
        return "." * max(limit, 0)
    return f"{compact[: limit - 3].rstrip()}..."


_COMPACT_ACTION_MESSAGES: Mapping[str, str] = {
    "No speech was recognized. Try again.": "No speech",
    "Voice Input cancelled.": "Cancelled",
    "此 Recipe 尚未啟用回饋": "尚無回饋",
    "請先停止語音輸入": "先停止語音",
    "已記錄回饋": "已記錄",
}


def compact_action_message(text: str) -> str:
    """Keep transient action feedback inside its reserved one-line slot."""
    compact = " ".join(text.split())
    mapped = _COMPACT_ACTION_MESSAGES.get(compact)
    if mapped is not None:
        return mapped
    limit = 5 if any(ord(char) >= 0x2E80 for char in compact) else 10
    return compact if len(compact) <= limit else f"{compact[:limit].rstrip()}…"


def paste_target_display_text(target: PasteTarget) -> str:
    title = " ".join(target.window_title.split())
    if len(title) > 36:
        title = f"{title[:35]}…"
    app = target.application_name.strip() or "Windows app"
    return f"{app} — {title}" if title and title.casefold() != app.casefold() else app


def action_contract_tooltip_text(contract: ActionFeedbackContract) -> str:
    return (
        f"AI 幫你\n{contract.ai_help_label}\n\n"
        f"AI 不做什麼\n{contract.ai_does_not_label}\n\n"
        "若結果不符合預期，可按右上角 ⓘ 回饋。"
    )


RGB = tuple[int, int, int]

DEFAULT_STATE_COLORS: dict[DialogState, RGB] = {
    "idle": (0, 119, 200),
    "success": (0, 176, 79),
    "error": (232, 17, 35),
    "warning": (255, 215, 0),
}

SURFACE_BG = "#2B2B2B"
ACTION_COLOR = "#1F6AA5"
ACTION_HOVER_COLOR = "#2879B8"
SPEAKER_ACTIVE_COLOR = "#7F1D1D"
SPEAKER_ACTIVE_HOVER_COLOR = "#991B1B"
FOLLOW_ACTIVE_COLOR = "#305B9C"
ANALYZING_COLOR = "#A6A9AE"
MODEL_COLOR = "#6E6C69"
CONTENT_COLOR = "#F0EEE9"
POPUP_ACTION_HOVER_COLOR = "#414347"
POPUP_SOURCE_COLOR = "#B6B9BE"
POPUP_ACTION_SUCCESS_COLOR = "#176B43"
TC_FONT_FAMILY = "Microsoft JhengHei UI"
ACTION_ICON_FONT_FAMILY = "Segoe MDL2 Assets"
POPUP_FONT_SIZES: Mapping[str, int] = {
    "auxiliary": 11,
    "model": 9,
    "interface": 12,
    "content": 14,
    "heading_3": 15,
    "heading_2": 16,
    "heading_1": 18,
    "tooltip": 12,
}
SPEAKER_ICON = "\uE767"
POPUP_SPEED_LABELS: dict[SpeechSpeed, str] = {
    "slow": "0.75×",
    "normal": "1×",
    "fast": "1.25×",
    "super_fast": "1.5×",
}
STOP_ICON = "\uE71A"
COPY_ICON = "\uE77F"
PASTE_ICON = "↪"
ARCHIVE_ICON = "▣"
FOLLOW_UP_ICON = "\uE8BD"
CHECK_ICON = "\uE73E"
PIN_ICON = "\uE718"
UNPIN_ICON = "\uE77A"


class _VoiceWaveIndicator(tk.Canvas):
    """Render the authoritative Voice Input level without owning audio state."""

    BASE_WIDTH = 82
    BASE_HEIGHT = 22
    FRAME_DELAY_MS = visuals.FRAME_MS
    AMPLITUDE_EASING = 0.24
    FONT_BASE_PX = 10

    _DISABLED_PILL = visuals.BODY
    _ACTIVE_PILL = visuals.BODY
    _DEFAULT_PILL = visuals.BODY
    _DISABLED_LINE = visuals.MUTED
    _SILENCE_LINE = visuals.MUTED
    _ACTIVE_LINE = visuals.WHITE
    _DEFAULT_LINE = visuals.WHITE

    def __init__(
        self,
        parent: tk.Misc,
        *,
        lifecycle: DialogLifecycle,
        font_family: str,
    ) -> None:
        super().__init__(
            parent,
            width=self.BASE_WIDTH,
            height=self.BASE_HEIGHT,
            bg=SURFACE_BG,
            bd=0,
            highlightthickness=0,
            takefocus=True,
        )
        self._lifecycle = lifecycle
        self._font_family = font_family
        self._font: tkfont.Font | None = None
        self._font_px: int | None = None
        self._word = "語音"
        self._listening = False
        self._silence = False
        self._countdown_seconds: int | None = None
        self._enabled = False
        self._active = False
        self._command: Callable[[], None] | None = None
        self._target_amplitude = 0.0
        self._amplitude = 0.0
        self._phase = 0.0
        self._finishing = False
        self._photo = None
        self._job: str | None = None
        self.bind("<Button-1>", self._invoke, add="+")
        self.bind("<Return>", self._invoke, add="+")
        self.bind("<space>", self._invoke, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._render()

    def update_state(
        self,
        *,
        word: str,
        level: float,
        listening: bool,
        silence: bool,
        enabled: bool,
        active: bool,
        command: Callable[[], None] | None,
        countdown_seconds: int | None = None,
        finishing: bool = False,
    ) -> None:
        self._finishing = finishing
        self._word = word
        self._listening = listening
        self._silence = silence
        self._countdown_seconds = countdown_seconds
        self._enabled = enabled
        self._active = active
        self._command = command if enabled else None
        normalized_level = max(0.0, min(1.0, float(level)))
        self._target_amplitude = normalized_level if listening and not silence else 0.0
        if self._target_amplitude <= .002:
            self._amplitude = 0.0
        try:
            self.configure(cursor="hand2" if self._command is not None else "")
        except tk.TclError:
            return
        self._render()
        self._ensure_animation()

    def _invoke(self, _event: object | None = None) -> str:
        if self._enabled and self._command is not None:
            self._command()
        return "break"

    def _ensure_animation(self) -> None:
        if self._lifecycle.is_closed:
            return
        animate = getattr(self, "_finishing", False) or self._listening and not self._silence and self._target_amplitude > .002
        if not animate and self._job is not None:
            self._lifecycle.cancel(self._job)
            self._job = None
        if animate and self._job is None:
            self._job = self._lifecycle.schedule(self.FRAME_DELAY_MS, self._tick)

    def _tick(self) -> None:
        self._job = None
        if self._lifecycle.is_closed:
            return
        delta = self._target_amplitude - self._amplitude
        self._amplitude += delta * self.AMPLITUDE_EASING
        if abs(delta) < 0.005:
            self._amplitude = self._target_amplitude
        if getattr(self, "_finishing", False) or self._listening and self._amplitude > 0.002:
            self._phase = (self._phase + 0.42) % math.tau
        try:
            self._render()
        except tk.TclError:
            return
        self._ensure_animation()

    def _on_destroy(self, event: object) -> None:
        if getattr(event, "widget", None) is not self or self._job is None:
            return
        self._lifecycle.cancel(self._job)
        self._job = None

    def _widget_scaling(self) -> float:
        try:
            return max(0.1, float(ScalingTracker.get_widget_scaling(self)))
        except Exception:
            return 1.0

    def _scaled_font(self, scaling: float) -> tkfont.Font:
        font_px = max(1, round(self.FONT_BASE_PX * scaling))
        if self._font is None or self._font_px != font_px:
            self._font = tkfont.Font(
                root=self,
                family=self._font_family,
                size=-font_px,
            )
            self._font_px = font_px
        return self._font

    def _colors(self) -> tuple[str, str, str]:
        color = visuals.MUTED if not self._enabled or self._silence else visuals.WHITE
        return visuals.BODY, color, visuals.CONFIRM if self._enabled else visuals.MUTED

    def _render(self) -> None:
        scaling = self._widget_scaling()
        width, height = round(self.BASE_WIDTH*scaling), round(self.BASE_HEIGHT*scaling)
        self.configure(width=width, height=height)
        self.delete("all")
        font = self._scaled_font(scaling)
        remaining = self._countdown_seconds
        display_word = visuals.SILENCE_WORD if self._silence else self._word
        if remaining is not None:
            minutes, seconds = divmod(max(0, remaining), 60)
            display_word = f"{minutes}:{seconds:02d}"
        wave_width = max(1, (width-font.measure(display_word))/scaling-21)
        bitmap = visuals.draw_voice_capsule(
            width=width, height=height, scale=scaling, wave_width=wave_width,
            level=self._amplitude, listening=self._listening, silence=self._silence,
            finishing=self._finishing, enabled=self._enabled,
            countdown=remaining is not None and remaining <= 30,
            frame=round(self._phase/.42), background=SURFACE_BG,
        )
        self._photo = ImageTk.PhotoImage(bitmap, master=self)
        self.create_image(0, 0, image=self._photo, anchor="nw")
        self.create_text(width-7*scaling, height/2, text=display_word,
                         fill=visuals.AMBER if remaining is not None and remaining <= 30 else self._colors()[2],
                         font=font, anchor="e")

    def redraw(self) -> None:
        try:
            self._render()
        except tk.TclError:
            pass

PRESENTATION_TAG_STYLES: dict[str, dict[str, object]] = {
    "heading_1": {"foreground": CONTENT_COLOR, "spacing1": 12, "spacing3": 5},
    "heading_2": {"foreground": CONTENT_COLOR, "spacing1": 10, "spacing3": 4},
    "heading_3": {"foreground": POPUP_SOURCE_COLOR, "spacing1": 8, "spacing3": 4},
    "bold": {"foreground": "#FFFFFF"},
    "italic": {"foreground": "#AFC0D2"},
    "strikethrough": {"overstrike": True},
    "paragraph": {"spacing3": 10},
    "list": {"spacing1": 1, "spacing3": 4},
    "retrieval_spacer": {"spacing1": 0, "spacing3": 0},
}
TITLE_COLOR = PRESENTATION_TAG_STYLES["heading_1"]["foreground"]

PRESENTATION_TAG_FONTS: dict[str, tuple[str, int, str]] = {
    "heading_1": (TC_FONT_FAMILY, POPUP_FONT_SIZES["heading_1"], "bold"),
    "heading_2": (TC_FONT_FAMILY, POPUP_FONT_SIZES["heading_2"], "bold"),
    "heading_3": (TC_FONT_FAMILY, POPUP_FONT_SIZES["heading_3"], "bold"),
    "bold": (TC_FONT_FAMILY, POPUP_FONT_SIZES["content"], "bold"),
    "italic": (TC_FONT_FAMILY, POPUP_FONT_SIZES["content"], "italic"),
}


def apply_widget_font_scaling(widget: object, font: tuple[str, int] | tuple[str, int, str]) -> tuple:
    """Apply CustomTkinter's owning-widget font scale before crossing into Tk."""
    apply_scaling = getattr(widget, "_apply_font_scaling", None)
    if not callable(apply_scaling):
        raise AttributeError("widget does not expose CustomTkinter font scaling")
    scaled = apply_scaling(font)
    if len(scaled) == 3 and isinstance(scaled[2], tuple):
        return (*scaled[:2], *scaled[2])
    return scaled


def configure_presentation_typography(textbox: object) -> bool:
    """Apply font variants at the concrete Tk adapter seam."""
    tk_text = getattr(textbox, "_textbox", None)
    if tk_text is None or not hasattr(tk_text, "tag_configure"):
        return False
    try:
        for tag, font in PRESENTATION_TAG_FONTS.items():
            tk_text.tag_configure(tag, font=apply_widget_font_scaling(textbox, font))
    except (tk.TclError, ValueError, AttributeError):
        return False
    return True


def configure_display_break_typography(textbox: object) -> bool:
    """Keep Tk-recognized ASCII break spaces visually negligible."""
    tk_text = getattr(textbox, "_textbox", None)
    if tk_text is None or not hasattr(tk_text, "tag_configure"):
        return False
    try:
        tk_text.tag_configure(DISPLAY_BREAK_TAG, font=(TC_FONT_FAMILY, -1))
    except (tk.TclError, ValueError, AttributeError):
        return False
    return True


def insert_display_text(textbox: _TextInserter, index: str, text: str, tags: str | tuple[str, ...]) -> None:
    """Insert transformed text while tagging only its synthetic break spaces."""
    base_tags = (tags,) if isinstance(tags, str) else tags
    parts = add_display_break_hints(text).split(DISPLAY_BREAK_HINT)
    native_text = getattr(textbox, "_textbox", None)
    if native_text is not None and hasattr(native_text, "insert"):
        arguments: list[object] = []
        for part_index, part in enumerate(parts):
            if part:
                arguments.extend((part, base_tags))
            if part_index + 1 < len(parts):
                arguments.extend((DISPLAY_BREAK_HINT, (*base_tags, DISPLAY_BREAK_TAG)))
        if arguments:
            native_text.insert(index, *arguments)
        return
    for part_index, part in enumerate(parts):
        if part:
            textbox.insert(index, part, base_tags)
        if part_index + 1 < len(parts):
            textbox.insert(index, DISPLAY_BREAK_HINT, (*base_tags, DISPLAY_BREAK_TAG))


def configure_hanging_indent(textbox: object, tag: str, prefix: str) -> bool:
    """Measure the actual scaled marker prefix for list continuation lines."""
    tk_text = getattr(textbox, "_textbox", None)
    if tk_text is None or not hasattr(tk_text, "tag_configure"):
        return False
    try:
        font = tkfont.Font(root=tk_text, font=apply_widget_font_scaling(textbox, (TC_FONT_FAMILY, POPUP_FONT_SIZES["content"])))
        tk_text.tag_configure(tag, lmargin1=0, lmargin2=font.measure(prefix))
    except (tk.TclError, ValueError, AttributeError):
        return False
    return True


class _PresentationTextbox(ctk.CTkTextbox):
    """CTk textbox that reapplies native Tk tag fonts after DPI changes."""

    def _set_scaling(self, *args, **kwargs):
        super()._set_scaling(*args, **kwargs)
        if hasattr(self, "_textbox"):
            configure_presentation_typography(self)
            configure_display_break_typography(self)
            callback = getattr(self, "_on_scaling_changed", None)
            if callable(callback):
                callback()


def rgb_to_hex(color: RGB) -> str:
    if len(color) != 3:
        raise ValueError("RGB color must contain exactly three values")
    for value in color:
        if not isinstance(value, int) or value < 0 or value > 255:
            raise ValueError("RGB color values must be integers from 0 to 255")
    return "#{:02X}{:02X}{:02X}".format(*color)


@dataclass(frozen=True)
class SurfaceStateColors:
    idle: RGB = DEFAULT_STATE_COLORS["idle"]
    success: RGB = DEFAULT_STATE_COLORS["success"]
    error: RGB = DEFAULT_STATE_COLORS["error"]
    warning: RGB = DEFAULT_STATE_COLORS["warning"]

    @classmethod
    def from_mapping(cls, values: Mapping[str, RGB] | None) -> SurfaceStateColors:
        if not values:
            return cls()
        allowed = {key: values[key] for key in DEFAULT_STATE_COLORS if key in values}
        return cls(**allowed)

    def hex(self, state: DialogState) -> str:
        return rgb_to_hex(getattr(self, state))


class SurfaceFlashController:
    def __init__(
        self,
        *,
        colors: SurfaceStateColors,
        apply_color: Callable[[str], None],
        schedule: Callable[[int, Callable[[], None]], str],
        cancel: Callable[[str], None],
    ) -> None:
        self._colors = colors
        self._apply_color = apply_color
        self._schedule = schedule
        self._cancel = cancel
        self._reset_job: str | None = None
        self.state: DialogState = "idle"
        self._idle_color = colors.hex("idle")

    def reset(self) -> None:
        self._reset_job = None
        self.state = "idle"
        self._apply_color(self._idle_color)

    def set_state(self, state: DialogState) -> None:
        self._cancel_pending_reset()
        self.state = state
        self._apply_color(self._idle_color if state == "idle" else self._colors.hex(state))

    def set_idle_color(self, color: str) -> None:
        self._idle_color = color
        if self.state == "idle":
            self._apply_color(color)

    def redraw(self) -> None:
        """Repaint the current state without changing its pending lifecycle."""
        self._apply_color(self._idle_color if self.state == "idle" else self._colors.hex(self.state))

    def flash(self, state: DialogState) -> None:
        if state == "idle":
            self.set_state("idle")
            return

        self._cancel_pending_reset()
        self.state = state
        self._apply_color(self._colors.hex(state))
        duration_ms = 1000 if state == "success" else 3000
        self._reset_job = self._schedule(duration_ms, self.reset)

    def _cancel_pending_reset(self) -> None:
        if self._reset_job is not None:
            self._cancel(self._reset_job)
            self._reset_job = None


class RoundedSurfacePainter:
    def __init__(
        self,
        canvas,
        *,
        width: int,
        height: int,
        background_color: str,
        surface_color: str,
        radius: int = 18,
        inset: int = 4,
    ) -> None:
        self._canvas = canvas
        self._width = width
        self._height = height
        self._background_color = background_color
        self._surface_color = surface_color
        self._radius = radius
        self._inset = inset

    def draw(self, border_color: str) -> None:
        self._canvas.delete("surface")
        self._canvas.create_rectangle(
            0,
            0,
            self._width,
            self._height,
            fill=self._background_color,
            outline=self._background_color,
            tags="surface",
        )
        self._draw_round_rect(0, 0, self._width, self._height, self._radius, border_color)
        self._draw_round_rect(
            self._inset,
            self._inset,
            self._width - self._inset,
            self._height - self._inset,
            max(1, self._radius - self._inset),
            self._surface_color,
        )
        self._canvas.tag_lower("surface")

    def resize(self, width: int, height: int, *, radius: int | None = None, inset: int | None = None) -> None:
        self._width = width
        self._height = height
        if radius is not None:
            self._radius = radius
        if inset is not None:
            self._inset = inset

    def _draw_round_rect(self, x1: int, y1: int, x2: int, y2: int, radius: int, color: str) -> None:
        options = {"fill": color, "outline": color, "tags": "surface"}
        self._canvas.create_rectangle(x1 + radius, y1, x2 - radius, y2, **options)
        self._canvas.create_rectangle(x1, y1 + radius, x2, y2 - radius, **options)
        self._canvas.create_oval(x1, y1, x1 + radius * 2, y1 + radius * 2, **options)
        self._canvas.create_oval(x2 - radius * 2, y1, x2, y1 + radius * 2, **options)
        self._canvas.create_oval(x1, y2 - radius * 2, x1 + radius * 2, y2, **options)
        self._canvas.create_oval(x2 - radius * 2, y2 - radius * 2, x2, y2, **options)


class BaseDialog:
    def __init__(
        self,
        *,
        title: str,
        width: int,
        height: int,
        position: str = "center",
        state_colors: Mapping[str, RGB] | None = None,
        border_color: str | None = None,
        background_color: str = "#E9EDF3",
        surface_color: str = "#FFFFFF",
        frameless: bool = False,
        transparent_background: bool = False,
        surface_inset: int = 8,
        corner_radius: int = 18,
        track_dialog_state: bool = True,
        master: tk.Misc | None = None,
        topmost: bool = True,
        x: int | None = None,
        y: int | None = None,
        minimum_width: int | None = None,
        minimum_height: int | None = None,
        hide_from_task_switcher: bool = False,
        show_on_create: bool = True,
        on_close_request: Callable[[], None] | None = None,
        primary_surface_host: PrimarySurfaceHost | None = None,
        primary_surface_lease: PrimarySurfaceLease | None = None,
        mount_primary_content: bool = True,
        unbound: bool = False,
    ) -> None:
        del track_dialog_state
        if unbound and on_close_request is not None:
            raise ValueError("unbound dialog cannot have a close callback")
        self._unbound = unbound
        self.pending_tasks: list[str] = []
        self._valid = True
        self.width = width
        self.height = height
        self.pinned = False
        self._on_close_request = on_close_request
        if primary_surface_host is None or primary_surface_lease is None:
            raise ValueError("BaseDialog requires a primary surface host and lease")
        self._primary_surface_host = primary_surface_host
        self._primary_surface_lease = primary_surface_lease
        self._state_colors = SurfaceStateColors.from_mapping(state_colors)
        self._surface_inset = surface_inset
        self._corner_radius = corner_radius
        self._border_inset = max(1, surface_inset // 3)
        self._focus_active = False
        self._countdown_warning = False

        try:
            self.root = primary_surface_host.window

            self.canvas = tk.Canvas(
                self.root,
                bg=background_color,
                highlightthickness=0,
                bd=0,
            )
            self._painter = RoundedSurfacePainter(
                self.canvas,
                width=width,
                height=height,
                background_color=background_color,
                surface_color=surface_color,
                radius=corner_radius,
                inset=self._border_inset,
            )
            idle_color = border_color or self._state_colors.hex("idle")
            self._painter.draw(idle_color)

            self.surface = tk.Frame(self.canvas, bg=surface_color, bd=0, highlightthickness=0)
            # Canvas window items defer child sizing until the canvas maps.
            # Place the child so Tk can lay out the withdrawn surface.
            self._place_surface(width, height, surface_inset)
            self.canvas.bind("<Configure>", self._on_canvas_configure, add="+")
            self.main_frame = self.surface

            self.lifecycle = primary_surface_host.lifecycle
            self._flash_controller = SurfaceFlashController(
                colors=self._state_colors,
                apply_color=self._painter.draw,
                schedule=self.lifecycle.schedule,
                cancel=self.lifecycle.cancel,
            )
            self.root.protocol("WM_DELETE_WINDOW", self.request_close)
            self.root.bind("<Escape>", lambda _event: self.request_close())
            self.enable_drag(self.canvas, self.surface)
            if mount_primary_content:
                if not primary_surface_host.mount(primary_surface_lease, self):
                    raise RuntimeError("primary surface content could not be mounted")
                if show_on_create and not self._unbound:
                    primary_surface_host.show(primary_surface_lease)
        except Exception:
            self._valid = False
            raise
    def is_valid(self) -> bool:
        return self._valid

    def is_alive(self) -> bool:
        if not self._valid or self.lifecycle.is_closed:
            return False
        try:
            return bool(self.root.winfo_exists())
        except tk.TclError:
            return False

    def contains_screen_point(self, x: int, y: int) -> bool:
        """Return whether a screen-coordinate point is inside this popup."""
        try:
            self.root.update_idletasks()
            left = int(self.root.winfo_rootx())
            top = int(self.root.winfo_rooty())
            width = int(self.root.winfo_width())
            height = int(self.root.winfo_height())
        except (AttributeError, TypeError, ValueError, tk.TclError):
            return False
        return left <= x < left + width and top <= y < top + height

    def is_visible(self) -> bool:
        if not self.is_primary_content_mounted():
            return False
        try:
            return bool(self.root.winfo_viewable())
        except (AttributeError, tk.TclError):
            return False

    @property
    def primary_surface_host(self) -> PrimarySurfaceHost:
        return self._primary_surface_host

    @property
    def primary_surface_lease(self) -> PrimarySurfaceLease:
        return self._primary_surface_lease

    def is_primary_content_mounted(self) -> bool:
        return self._primary_surface_host.is_mounted(self._primary_surface_lease)

    def show(self) -> bool:
        """Reveal a fully built dialog after a withdrawn construction."""
        if self._unbound:
            return False
        return self._primary_surface_host.show(self._primary_surface_lease)

    def current_bounds(self) -> PopupBounds | None:
        return self._primary_surface_host.current_bounds()

    def flash(self, state: DialogState) -> None:
        self._flash_controller.flash(state)

    def set_focus_active(self, active: bool) -> None:
        self._focus_active = active
        self._refresh_idle_border()

    def set_countdown_warning(self, enabled: bool) -> None:
        self._countdown_warning = enabled
        self._refresh_idle_border()

    def _refresh_idle_border(self) -> None:
        if self._countdown_warning:
            color = "#F2C94C"
        else:
            color = self._state_colors.hex("idle") if self._focus_active else "#5F6B78"
        self._flash_controller.set_idle_color(color)

    def set_pinned(self, pinned: bool) -> None:
        self.pinned = pinned

    def toggle_pin(self) -> bool:
        self.pinned = not self.pinned
        return self.pinned

    def close(self) -> None:
        self._primary_surface_host.close(self._primary_surface_lease)

    def mount_primary_content(self) -> bool:
        try:
            self.canvas.pack(fill="both", expand=True)
        except tk.TclError:
            return False
        return True

    def unmount_primary_content(self) -> None:
        try:
            self.canvas.pack_forget()
        except tk.TclError:
            pass

    def apply_external_output_visibility(
        self,
        visibility: Literal["hidden", "visible_activate", "visible_no_activate"],
    ) -> bool:
        if self._unbound:
            return False
        return self._primary_surface_host.apply_visibility(visibility)

    def native_owns_foreground(self) -> bool:
        return self._primary_surface_host.owns_foreground()

    def _activate_native_window(self, window: tk.Misc) -> bool:
        del window
        return self._primary_surface_host.lifecycle.focus()

    def _hide_from_task_switcher(self) -> bool:
        return self._primary_surface_host.hide_from_task_switcher()

    @property
    def is_unbound(self) -> bool:
        return self._unbound

    def bind_close_request(self, callback: Callable[[], None]) -> None:
        if not self._unbound:
            raise RuntimeError("dialog already bound")
        self._on_close_request = callback
        self._unbound = False

    def request_close(self) -> str | None:
        """Emit the semantic close request; only the presenter destroys views."""
        if self._unbound:
            return "break"
        if not self.is_primary_content_mounted():
            return None
        if self._on_close_request is not None:
            self._on_close_request()
        else:
            self.close()
        return "break"

    def enable_drag(self, *widgets) -> None:
        self._primary_surface_host.bind_drag(*widgets)

    def resize(self, width: int, height: int, *, x: int | None = None, y: int | None = None) -> None:
        if width == self.width and height == self.height and x is None and y is None:
            return
        self.width, self.height = width, height
        self._primary_surface_host.resize(width, height, x=x, y=y)

    def _on_canvas_configure(self, event) -> None:
        self._layout_surface(int(event.width), int(event.height))

    def layout_withdrawn_content(self) -> None:
        self.root.update_idletasks()
        self._layout_surface(self.canvas.winfo_width(), self.canvas.winfo_height())
        self.root.update_idletasks()

    def _layout_surface(self, width: int, height: int) -> None:
        actual_width = max(1, width)
        actual_height = max(1, height)
        width_scale = actual_width / self.width if self.width else 1.0
        height_scale = actual_height / self.height if self.height else 1.0
        observed_scale = max(0.1, min(width_scale, height_scale))
        surface_inset = max(1, round(self._surface_inset * observed_scale))
        corner_radius = max(1, round(self._corner_radius * observed_scale))
        border_inset = max(1, round(self._border_inset * observed_scale))
        self._painter.resize(
            actual_width,
            actual_height,
            radius=corner_radius,
            inset=border_inset,
        )
        self._place_surface(actual_width, actual_height, surface_inset)
        self._flash_controller.redraw()

    def _place_surface(self, width: int, height: int, inset: int) -> None:
        self.surface.place(x=inset, y=inset, width=max(1, width - inset * 2), height=max(1, height - inset * 2))

    def run_dialog(self) -> None:
        self.lifecycle.run_dialog()


class _Tooltip:
    def __init__(
        self, widget, text: str, lifecycle: DialogLifecycle, delay_ms: int = 350, *,
        show_on_focus: bool = True, can_show: Callable[[], bool] | None = None,
    ) -> None:
        self.widget = widget
        self.text = text
        self.lifecycle = lifecycle
        self.delay_ms = delay_ms
        self._can_show = can_show
        self._window: tk.Toplevel | None = None
        self._job: str | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        if show_on_focus:
            widget.bind("<FocusIn>", self._schedule, add="+")
            widget.bind("<FocusOut>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None) -> None:
        self._cancel()
        self._job = self.lifecycle.schedule(self.delay_ms, self._show)

    def _show(self) -> None:
        self._job = None
        if self._window is not None or (self._can_show is not None and not self._can_show()):
            return
        try:
            if not self.widget.winfo_viewable():
                return
        except tk.TclError:
            return
        x = self.widget.winfo_rootx() + self.widget.winfo_width() // 2
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 8
        window = tk.Toplevel(self.widget)
        try:
            window.wm_overrideredirect(True)
            configure_tooltip_layer(window, self.widget.winfo_toplevel())
            window.wm_geometry(f"+{x}+{y}")
            label = tk.Label(
                window,
                text=self.text,
                bg="#0F172A",
                fg="#FFFFFF",
                padx=8,
                pady=4,
                font=self._font(),
                justify="left",
            )
            label.pack()
        except Exception:
            window.destroy()
            raise
        self._window = window

    def _font(self) -> tuple:
        apply_scaling = getattr(self.widget, "_apply_font_scaling", None)
        if callable(apply_scaling):
            return apply_widget_font_scaling(
                self.widget,
                (TC_FONT_FAMILY, POPUP_FONT_SIZES["tooltip"]),
            )
        try:
            scaling = max(0.1, float(ScalingTracker.get_widget_scaling(self.widget)))
        except Exception:
            scaling = 1.0
        return (TC_FONT_FAMILY, -max(1, round(POPUP_FONT_SIZES["tooltip"] * scaling)))

    def set_text(self, text: str) -> None:
        self.text = text
        if self._window is None:
            return
        for child in self._window.winfo_children():
            if isinstance(child, tk.Label):
                child.configure(text=text)

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self._window is not None:
            self._window.destroy()
            self._window = None

    def _cancel(self) -> None:
        if self._job is not None:
            self.lifecycle.cancel(self._job)
            self._job = None


def configure_tooltip_layer(window: object, owner: object) -> None:
    """Keep tooltips above the always-on-top popup without taking focus."""
    try:
        window.wm_transient(owner)  # type: ignore[attr-defined]
        window.attributes("-topmost", True)  # type: ignore[attr-defined]
        window.lift(owner)  # type: ignore[attr-defined]
    except (tk.TclError, AttributeError):
        pass


@dataclass(frozen=True)
class ResultActionSpec:
    slot_id: ResultActionId
    icon: str
    tooltip: str
    active_icon: str | None = None
    active_tooltip: str | None = None
    active_color: str = ACTION_COLOR
    active_hover_color: str = ACTION_HOVER_COLOR


STANDARD_RESULT_ACTIONS: tuple[ResultActionSpec, ...] = (
    ResultActionSpec(
        slot_id="speaker",
        icon=SPEAKER_ICON,
        tooltip="Speak result (Ctrl+Q)",
        active_icon=STOP_ICON,
        active_tooltip="Stop speaking (Ctrl+Q)",
        active_color=SPEAKER_ACTIVE_COLOR,
        active_hover_color=SPEAKER_ACTIVE_HOVER_COLOR,
    ),
    ResultActionSpec(
        slot_id="copy",
        icon=COPY_ICON,
        tooltip="Copy result (Ctrl+C)",
        active_icon=CHECK_ICON,
        active_tooltip="Copy accepted (Ctrl+C)",
        active_color=POPUP_ACTION_SUCCESS_COLOR,
        active_hover_color=POPUP_ACTION_SUCCESS_COLOR,
    ),
    ResultActionSpec(slot_id="paste", icon=PASTE_ICON, tooltip="Paste result to target"),
    ResultActionSpec(
        slot_id="archive",
        icon=ARCHIVE_ICON,
        tooltip="Archive result (Ctrl+S)",
        active_icon=CHECK_ICON,
        active_tooltip="Archive accepted (Ctrl+S)",
        active_color=POPUP_ACTION_SUCCESS_COLOR,
        active_hover_color=POPUP_ACTION_SUCCESS_COLOR,
    ),
    ResultActionSpec(
        slot_id="regenerate",
        icon="↻",
        tooltip="Regenerate result (Ctrl+R)",
    ),
    ResultActionSpec(
        slot_id="refine",
        icon="\uE70F",
        tooltip="Refine dictation (Ctrl+P)",
    ),
    ResultActionSpec(
        slot_id="follow_up",
        icon=FOLLOW_UP_ICON,
        tooltip="Ask follow-up (Ctrl+/)",
        active_tooltip="Close follow-up (Ctrl+/)",
        active_color=FOLLOW_ACTIVE_COLOR,
        active_hover_color=ACTION_HOVER_COLOR,
    ),
)


def _popup_header_group(model: PopupPresentationModel) -> tuple[object, ...]:
    return (
        model.title,
        model.model,
        model.source_preview,
        model.pinned,
        model.back,
        model.contract,
        model.input_source,
    )


class StandardResultActions:
    def __init__(self, surface: BaseResultSurface) -> None:
        self._surface = surface
        self._specs = {spec.slot_id: spec for spec in STANDARD_RESULT_ACTIONS}
        self._pulse_jobs: dict[ResultActionId, str] = {}
        self._baseline_enabled = {
            spec.slot_id: False for spec in STANDARD_RESULT_ACTIONS
        }
        self._operation_enabled = {
            spec.slot_id: True for spec in STANDARD_RESULT_ACTIONS
        }
        self._has_command = {
            spec.slot_id: False for spec in STANDARD_RESULT_ACTIONS
        }
        self._buttons = {
            spec.slot_id: surface.add_action_slot(
                spec.slot_id,
                spec.icon,
                None,
                width=24,
                tooltip=spec.tooltip,
                button_type=(lambda master, **options: _CopyButton(
                    master, surface=surface.root, lifecycle=surface.dialog.lifecycle, **options,
                )) if spec.slot_id == "copy" else None,
                overflow=spec.slot_id in {"paste", "archive", "regenerate", "refine"},
                state="disabled",
            )
            for spec in STANDARD_RESULT_ACTIONS
        }

    def configure(
        self,
        *,
        on_speak: Callable[[], None] | None = None,
        on_copy: Callable[[], None] | None = None,
        on_paste: Callable[[], None] | None = None,
        on_archive: Callable[[], None] | None = None,
        on_regenerate: Callable[[], None] | None = None,
        on_refine: Callable[[], None] | None = None,
        on_follow_up: Callable[[], None] | None = None,
        enable_bound_actions: bool = True,
    ) -> None:
        commands: dict[ResultActionId, Callable[[], None] | None] = {
            "speaker": on_speak, "copy": on_copy, "paste": on_paste, "archive": on_archive,
            "regenerate": on_regenerate, "refine": on_refine, "follow_up": on_follow_up,
        }
        for slot_id, command in commands.items():
            self._buttons[slot_id].configure(command=command)
            self._has_command[slot_id] = command is not None
            if enable_bound_actions:
                self._baseline_enabled[slot_id] = command is not None
            self._apply_enabled(slot_id)

    def set_speaker_active(self, active: bool) -> None:
        self._set_active("speaker", active)

    def set_follow_up_active(self, active: bool) -> None:
        self._set_active("follow_up", active)

    def pulse(self, slot_id: ResultActionId, duration_ms: int = 1000) -> None:
        previous_job = self._pulse_jobs.pop(slot_id, None)
        if previous_job is not None:
            self._surface.dialog.lifecycle.cancel(previous_job)
        self._set_active(slot_id, True)

        def reset() -> None:
            self._pulse_jobs.pop(slot_id, None)
            self._set_active(slot_id, False)

        self._pulse_jobs[slot_id] = self._surface.dialog.lifecycle.schedule(duration_ms, reset)

    def pulse_error(self, slot_id: ResultActionId, duration_ms: int = 1000) -> None:
        button = self._buttons[slot_id]
        button.configure(text="!", fg_color="#E81123", hover_color="#E81123", text_color=CONTENT_COLOR)
        self._surface.dialog.lifecycle.schedule(duration_ms, lambda: self._set_active(slot_id, False))

    def set_enabled(self, slot_id: ResultActionId, enabled: bool) -> None:
        self._operation_enabled[slot_id] = enabled
        self._apply_enabled(slot_id)

    def set_available(self, enabled_actions: tuple[str, ...]) -> None:
        available = frozenset(enabled_actions)
        for slot_id in self._buttons:
            self._baseline_enabled[slot_id] = slot_id in available
            self._apply_enabled(slot_id)

    def _apply_enabled(self, slot_id: ResultActionId) -> None:
        enabled = (
            self._has_command[slot_id]
            and self._baseline_enabled[slot_id]
            and self._operation_enabled[slot_id]
        )
        state = "normal" if enabled else "disabled"
        button = self._buttons[slot_id]
        if button.cget("state") != state:
            button.configure(state=state)

    def _set_active(self, slot_id: ResultActionId, active: bool) -> None:
        spec = self._specs[slot_id]
        self._buttons[slot_id].configure(**self.style_for(spec, active))
        tooltip = spec.active_tooltip if active and spec.active_tooltip else spec.tooltip
        self._surface.set_action_tooltip(slot_id, tooltip)

    @staticmethod
    def style_for(spec: ResultActionSpec, active: bool) -> dict[str, str]:
        if not active:
            return {
                "text": spec.icon,
                "fg_color": "transparent",
                "hover_color": POPUP_ACTION_HOVER_COLOR,
                "text_color": CONTENT_COLOR,
            }
        return {
            "text": spec.active_icon or spec.icon,
            "fg_color": spec.active_color,
            "hover_color": spec.active_hover_color,
            "text_color": CONTENT_COLOR,
        }


class _PopupActionButton(ctk.CTkButton):
    """Expose the action to Tk keyboard traversal with a visible focus ring."""

    def __init__(self, master, **kwargs) -> None:
        super().__init__(master, border_color="#8EC5FF", **kwargs)
        takefocus = self.register(lambda _path: int(self.cget("state") == "normal"))
        tk.Frame.configure(self, takefocus=takefocus)
        tk.Misc.bind(self, "<FocusIn>", lambda _event: self.configure(border_width=2), add="+")
        tk.Misc.bind(self, "<FocusOut>", lambda _event: self.configure(border_width=0), add="+")
        for key in ("<Return>", "<KP_Enter>", "<space>"):
            tk.Misc.bind(self, key, self._invoke_from_keyboard, add="+")

    def _invoke_from_keyboard(self, _event) -> str:
        self.invoke()
        return "break"


class _HoldChoiceButton(_PopupActionButton):
    """One press lifecycle for toolbar actions that offer a hold-and-slide choice."""

    labels: tuple[str, ...]
    cell_width = 39
    hint: str

    def __init__(self, master, *, surface, lifecycle, **kwargs) -> None:
        super().__init__(master, **kwargs)
        self._surface = surface
        self._lifecycle = lifecycle
        self._press_x: int | None = None
        self._drag_started = False
        self._hold_job: str | None = None
        self._slider: ctk.CTkFrame | None = None
        self._stops: list[ctk.CTkLabel] = []
        self._track: list[ctk.CTkFrame] = []
        self._preview = 0
        self.tooltip = _Tooltip(
            self, self.hint, lifecycle, can_show=lambda: not self.gesture_active,
        )
        self.bind("<B1-Motion>", self._drag, add="+")
        self.bind("<ButtonRelease-1>", self._release, add="+")
        tk.Misc.bind(self, "<Escape>", self._escape, add="+")
        tk.Misc.bind(self, "<FocusOut>", lambda _event: self.cancel_gesture(), add="+")
        tk.Misc.bind(self, "<Destroy>", lambda _event: self.cancel_gesture(), add="+")

    @property
    def gesture_active(self) -> bool:
        return self._press_x is not None

    def _choices_available(self) -> bool:
        return True

    def _clicked(self, event=None) -> None:
        if not self._choices_available():
            super()._clicked(event)
            return
        if event is None or self.cget("state") != "normal" or self._press_x is not None:
            return
        self._press_x = event.x_root
        self.tooltip._hide()
        # CTkButton.focus_set targets its label, bypassing the frame key bindings.
        tk.Misc.focus_set(self)
        self._hold_job = self._lifecycle.schedule(350, self._show_slider)

    def _show_slider(self) -> None:
        self._hold_job = None
        if self._press_x is None or self.cget("state") != "normal":
            return
        slider = ctk.CTkFrame(self._surface, width=1, height=1, fg_color=SURFACE_BG,
                              border_width=1, border_color=POPUP_ACTION_HOVER_COLOR, corner_radius=6)
        self._slider = slider
        for index, label in enumerate(self.labels):
            stop = ctk.CTkLabel(slider, text=label, width=self.cell_width, height=22, corner_radius=4,
                                font=ctk.CTkFont(family=TC_FONT_FAMILY, size=11))
            stop.grid(row=0, column=index, padx=2, pady=(3, 1))
            track = ctk.CTkFrame(slider, width=1, height=2, corner_radius=0)
            track.grid(row=1, column=index, padx=1, pady=(0, 4), sticky="ew")
            self._stops.append(stop)
            self._track.append(track)
        self._highlight(self._start_index())
        slider.update_idletasks()
        if self._slider is not slider:
            return
        x = self._press_x - self._surface.winfo_rootx() - self._slider_anchor_x(slider)
        y = self.winfo_rooty() - self._surface.winfo_rooty() + self.winfo_height() + 3
        max_x = self._surface.winfo_width() - slider.winfo_reqwidth()
        tk.Place.place_configure(slider, x=max(0, min(x, max_x)), y=y)
        slider.lift()

    def _slider_anchor_x(self, slider) -> int:
        cell_x, _, width, _ = slider.grid_bbox(self._start_index(), 0)
        return cell_x + width // 2

    def _start_index(self) -> int:
        return 0

    def _commit(self, index: int) -> None:
        raise NotImplementedError

    def _highlight(self, index: int) -> None:
        self._preview = index
        for slot, stop in enumerate(self._stops):
            stop.configure(fg_color="#325779" if slot == index else "transparent")
            self._track[slot].configure(
                fg_color="#8EC5FF" if slot == index else POPUP_ACTION_HOVER_COLOR,
            )

    def _drag(self, event) -> None:
        if self._slider is None or self._press_x is None:
            return
        if not self._drag_started and abs(event.x_root - self._press_x) < 3:
            return
        self._drag_started = True
        pointer_x = event.x_root - self._slider.winfo_rootx()

        def distance(index: int) -> float:
            cell_x, _, width, _ = self._slider.grid_bbox(index, 0)
            return abs(pointer_x - (cell_x + width / 2))

        self._highlight(min(range(len(self._stops)), key=distance))

    def _release(self, event) -> None:
        if self._press_x is None:
            return
        was_held = self._slider is not None
        self._drag(event)
        index, moved = self._preview, self._drag_started
        self.cancel_gesture()
        if self.cget("state") != "normal":
            return
        if was_held:
            if moved and index >= 0:
                self._commit(index)
        elif self.winfo_rootx() <= event.x_root < self.winfo_rootx() + self.winfo_width():
            if self.winfo_rooty() <= event.y_root < self.winfo_rooty() + self.winfo_height():
                self.invoke()

    def _escape(self, _event) -> str | None:
        if self._press_x is not None:
            self.cancel_gesture()
            return "break"
        return None

    def cancel_gesture(self) -> None:
        self._press_x = None
        self._drag_started = False
        if self._hold_job is not None:
            self._lifecycle.cancel(self._hold_job)
            self._hold_job = None
        if self._slider is not None:
            self._slider.destroy()
            self._slider = None
        self._stops.clear()
        self._track.clear()


class _SpeechSpeedButton(_HoldChoiceButton):
    labels = tuple(POPUP_SPEED_LABELS[preset] for preset in POPUP_SPEED_PRESETS)
    hint = "按一下切換朗讀速度"

    def __init__(self, master, **kwargs) -> None:
        super().__init__(master, **kwargs)
        self._selected: SpeechSpeed | None = None
        self._set_speed: Callable[[SpeechSpeed], None] | None = None

    def set_preset(self, selected: SpeechSpeed | None, callback: Callable[[SpeechSpeed], None]) -> None:
        if selected != self._selected:
            self.cancel_gesture()
        self._selected = selected
        self._set_speed = callback

    def _start_index(self) -> int:
        return POPUP_SPEED_PRESETS.index(self._selected) if self._selected is not None else 0

    def _commit(self, index: int) -> None:
        preset = POPUP_SPEED_PRESETS[index]
        if preset != self._selected and self._set_speed is not None:
            self._set_speed(preset)


class _CopyButton(_HoldChoiceButton):
    labels = ("複製全部", "只複製成稿")
    cell_width = 80
    hint = "Copy result (Ctrl+C)"
    choice_hint = "短按複製選取文字或全部 (Ctrl+C)\n按住左右滑選全部或成稿，放開複製\n鍵盤 ↓ 展開，← → 選擇，Enter 確認，Esc 取消"

    def __init__(self, master, **kwargs) -> None:
        super().__init__(master, **kwargs)
        self.step_id: str | None = None
        self.on_choice: Callable[[str, bool], None] | None = None
        self._keyboard = False
        for key in ("<Down>", "<Left>", "<Right>"):
            tk.Misc.bind(self, key, self._choose_key, add="+")
        tk.Misc.bind(self, "<Unmap>", lambda _event: self.cancel_gesture(), add="+")
        for chord in ("<Control-c>", "<Control-C>"):
            tk.Misc.bind(self, chord, self._cancel_before_copy, add="+")

    def _cancel_before_copy(self, _event) -> None:
        # Let the normal window shortcut run, but never commit again on release.
        self.cancel_gesture()

    def set_step(self, step_id: str | None) -> None:
        if self.step_id != step_id:
            self.cancel_gesture()
            self.step_id = step_id
            self.tooltip.set_text(self.choice_hint if step_id else self.hint)

    def configure(self, **kwargs):
        if kwargs.get("state") == "disabled" and self.gesture_active:
            self.cancel_gesture()
        return super().configure(**kwargs)

    def _choices_available(self) -> bool:
        return self.step_id is not None

    def _slider_anchor_x(self, slider) -> int:
        return slider.winfo_reqwidth() // 2

    def _start_index(self) -> int:
        return 0 if self._keyboard else -1

    def _commit(self, index: int) -> None:
        if self.step_id is not None and self.on_choice is not None:
            self.on_choice(self.step_id, index == 1)

    def _choose_key(self, event) -> str | None:
        if self.step_id is None or self.cget("state") != "normal":
            return None
        if not self.gesture_active:
            self._keyboard = True
            self._press_x = self.winfo_rootx() + self.winfo_width() // 2
            self.tooltip._hide()
            self._show_slider()
        if self._keyboard and event.keysym in ("Left", "Right"):
            self._highlight(int(event.keysym == "Right"))
        return "break"

    def _invoke_from_keyboard(self, event) -> str:
        if not self.gesture_active:
            return super()._invoke_from_keyboard(event)
        if self._keyboard:
            index = self._preview
            self.cancel_gesture()
            self._commit(index)
        return "break"

    def _release(self, event) -> None:
        if not self._keyboard:
            super()._release(event)

    def cancel_gesture(self) -> None:
        self._keyboard = False
        super().cancel_gesture()


class BaseResultSurface:
    def __init__(
        self, dialog: BaseDialog, *,
        key_state_reader: KeyboardStateReader = lambda _token: None,
        deferred: bool = False,
    ) -> None:
        self.dialog = dialog
        self.root = dialog.surface
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_rowconfigure(4, weight=1)
        self._action_buttons: dict[str, tk.Widget] = {}
        self._action_tooltips: dict[str, _Tooltip] = {}
        self.follow_up_visible = False
        self.overflow_expanded = False
        self._feedback_submit: Callable[[FeedbackOutcome, str, str, bool], None] | None = None
        self._feedback_available = False
        self._feedback_state: FeedbackOperationState = "idle"
        self._feedback_overlay_open = False
        self._feedback_contract: ActionFeedbackContract | None = None
        self._feedback_success_job: str | None = None
        self._feedback_pending_payload: tuple[FeedbackOutcome, str, str, bool] | None = None
        self._guidance_job: str | None = None
        self._action_message_job: str | None = None
        self._action_message_revision = 0
        self._rendered_pinned_state: bool | None = None
        self._last_model: PopupPresentationModel | None = None
        self._clipboard_choice: Callable[[str], None] | None = None
        self._clipboard_confirmed_ids: set[str] = set()
        self._keyboard_opacity_point: tuple[int, int] | None = None
        self._content_menu_posting = False
        self._keyboard_confirm = KeyboardConfirmGate(
            key_down_reader=lambda: key_state_reader("enter") is not False,
        )
        self.pending_build_steps = deque(self._build_steps())
        self._keyboard_confirm_installed = False
        if not deferred:
            self.finish_deferred_build()

    def build_next_step(self) -> None:
        self.pending_build_steps.popleft()()

    def finish_deferred_build(self) -> None:
        while self.pending_build_steps:
            self.build_next_step()
        if not self._keyboard_confirm_installed:
            self._install_keyboard_confirm()
            self._keyboard_confirm_installed = True

    @staticmethod
    def _descendant(widget: object, parent: object) -> bool:
        while widget is not None:
            if widget is parent:
                return True
            widget = getattr(widget, "master", None)
        return False

    def note_opacity_keypress(self, _event=None) -> None:
        if self.dialog.is_primary_content_mounted():
            self._keyboard_opacity_point = self.dialog.root.winfo_pointerxy()

    def update_popup_opacity(
        self, percent: int, *, capturing: bool = False, owned_dialog: bool = False,
    ) -> None:
        dialog = self.dialog
        if not dialog.is_primary_content_mounted():
            return
        host, lease = dialog.primary_surface_host, dialog.primary_surface_lease
        if percent == 100 or capturing or owned_dialog or self._content_menu_posting:
            host.set_opacity(lease, 100)
            return
        window = dialog.root
        try:
            x, y = point = window.winfo_pointerxy()
            left, top = window.winfo_rootx(), window.winfo_rooty()
            hovered = left <= x < left + window.winfo_width() and top <= y < top + window.winfo_height()
            focused = window.focus_displayof()
            focus_inside = focused is window or self._descendant(focused, self.root)
            if not focus_inside or point != self._keyboard_opacity_point:
                self._keyboard_opacity_point = None
            editing = (
                focus_inside
                and isinstance(focused, (tk.Entry, tk.Text))
                and focused.cget("state") == "normal"
            )
            menu_open = self._content_context_menu.winfo_ismapped()
        except (KeyError, tk.TclError):
            host.set_opacity(lease, 100)
            return
        clear = hovered or editing or menu_open or self._keyboard_opacity_point is not None
        host.set_opacity(lease, 100 if clear else percent)

    def _refresh_keyboard_focus(self) -> None:
        try:
            focused = self.dialog.root.focus_get()
            inside = self.dialog.is_primary_content_mounted() and (focused is self.dialog.root or self._descendant(focused, self.root))
        except tk.TclError:
            inside = False
        self._keyboard_confirm.focus_changed(inside)

    def _install_keyboard_confirm(self) -> None:
        tag = f"ClipAIRecoveryConfirm{id(self)}"
        sequences = ("<KeyPress>", "<KeyPress-Return>", "<KeyRelease-Return>", "<KeyPress-KP_Enter>", "<KeyRelease-KP_Enter>", "<FocusIn>", "<FocusOut>")
        def press(event):
            self.note_opacity_keypress(event)
            self._refresh_keyboard_focus()
            self._keyboard_confirm.press(state=event.state)
            return "break" if self._clipboard_available() else None
        def release(event):
            self._refresh_keyboard_focus()
            accepted = self._keyboard_confirm.release(state=event.state)
            if accepted and self._clipboard_available():
                self._choose_clipboard()
            return "break" if self._clipboard_available() else None
        interpreter_root = self.root._root()
        commands: list[tuple[str, str]] = []
        focus_job: str | None = None

        def refresh_focus():
            nonlocal focus_job
            focus_job = None
            self._refresh_keyboard_focus()

        def focus_changed(_event):
            nonlocal focus_job
            if focus_job is None:
                focus_job = self.root.after_idle(refresh_focus)

        def cleanup(event):
            if event.widget is not self.root:
                return
            if focus_job is not None:
                self.root.after_cancel(focus_job)
            for sequence, funcid in commands:
                try:
                    interpreter_root.unbind_class(tag, sequence)
                    interpreter_root.deletecommand(funcid)
                except tk.TclError:
                    pass

        self.root.bind("<Destroy>", cleanup, add="+")
        for sequence in sequences:
            if sequence == "<KeyPress>":
                callback = self.note_opacity_keypress
            elif "KeyPress" in sequence:
                callback = press
            elif "KeyRelease" in sequence:
                callback = release
            else:
                callback = focus_changed
            commands.append((sequence, self.root.bind_class(tag, sequence, callback)))

        def attach(widget):
            widget.bindtags((tag, *widget.bindtags()))
            for child in widget.winfo_children():
                attach(child)

        attach(self.root)

    def _clipboard_available(self) -> bool:
        model = self._last_model
        return bool(model is not None and model.input_recovery_id and model.clipboard_choice_available and self.dialog.is_primary_content_mounted())

    def bind_clipboard_choice(self, callback: Callable[[str], None]) -> None:
        self._clipboard_choice = callback

    def _choose_clipboard(self) -> None:
        model = self._last_model
        if self._clipboard_available() and model.input_recovery_id not in self._clipboard_confirmed_ids and self._clipboard_choice is not None:
            self._clipboard_confirmed_ids.add(model.input_recovery_id)
            self.clipboard_choice_button.configure(state="disabled", text="正在接續…")
            self._clipboard_choice(model.input_recovery_id)

    def _dismiss_practice(self) -> None:
        if self._practice_frame is not None:
            self._practice_frame.destroy()
            self._practice_frame = None

    def _open_practice(self, sentence: str) -> None:
        if self._practice_frame is not None:
            return
        frame = self._practice_frame = ctk.CTkFrame(self.content_text, fg_color=SURFACE_BG)
        frame.place(x=0, y=0, relwidth=1, relheight=1)
        frame.lift()

        def back() -> None:
            self._dismiss_practice()
            if self._practice_button is not None and self._practice_button.winfo_exists():
                self._practice_button.focus_set()

        check = _PopupActionButton(frame, text="回詞卡核對", height=26, command=back)
        check.pack(side="bottom", pady=4)
        ctk.CTkLabel(frame, text="回想空格中的詞，再換個情境說一次。", text_color=POPUP_SOURCE_COLOR).pack()
        prompt = ctk.CTkTextbox(frame, wrap="word", fg_color=SURFACE_BG, text_color=CONTENT_COLOR,
                                font=(TC_FONT_FAMILY, POPUP_FONT_SIZES["content"]))
        prompt.insert("1.0", sentence)
        prompt.configure(state="disabled")
        prompt.pack(fill="both", expand=True)
        check.focus_set()

    def render_audio_controls(
        self,
        audio: PopupAudioModel | None,
        play: Callable[[SpeechTarget], None],
        speed: Callable[[SpeechSpeed], None],
    ) -> None:
        speaking = self._last_model is not None and self._last_model.speaking
        sentence = audio.practice_sentence if audio is not None else None
        practice = self._practice_button
        if practice is None or not practice.winfo_exists() or not sentence or speaking:
            self._dismiss_practice()
        if practice is not None and practice.winfo_exists() and not sentence:
            practice.destroy()
            self._practice_button = None
        if audio is None:
            self.audio_speed_button.cancel_gesture()
            self.audio_speed_button.pack_forget()
            for button in self.audio_targets.values():
                button.pack_forget()
            return
        learning, segments = audio.learning, audio.segments
        if getattr(self, "_last_model", None) is not None and not self._last_model.speaking:
            self.set_action_tooltip("speaker", "朗讀選取文字或重聽單字與例句 (Ctrl+Q)" if learning else "朗讀選取文字或全文 (Ctrl+Q)")
        textbox = self.content_text._textbox
        inline_targets = set()
        start = "1.0"
        for target, segment in zip(("word", "example"), segments):
            match = textbox.search(add_display_break_hints(segment), start, stopindex="end")
            if not match:
                continue
            end = textbox.index(f"{match} lineend")
            start = textbox.index(f"{end} +1c")
            inline = self.inline_audio.get(target)
            if inline is None or not inline.winfo_exists():
                inline = _PopupActionButton(
                    textbox,
                    text=SPEAKER_ICON,
                    width=22,
                    height=20,
                    corner_radius=5,
                    bg_color=SURFACE_BG,
                    fg_color="transparent",
                    hover_color=POPUP_ACTION_HOVER_COLOR,
                    text_color=POPUP_SOURCE_COLOR,
                    font=ctk.CTkFont(family=ACTION_ICON_FONT_FAMILY, size=11),
                )
                tooltip = _Tooltip(
                    inline, "聽單字" if target == "word" else "聽例句",
                    self.dialog.lifecycle, show_on_focus=False,
                )
                tk.Misc.bind(inline, "<FocusIn>", tooltip._schedule, add="+")
                tk.Misc.bind(inline, "<FocusOut>", tooltip._hide, add="+")
                tk.Misc.bind(inline, "<Destroy>", tooltip._hide, add="+")
                textbox.configure(state="normal")
                textbox.window_create(end, window=inline, padx=4, align="center")
                textbox.configure(state="disabled")
                self.inline_audio[target] = inline
            inline.configure(command=lambda value=target: play(value))
            inline_targets.add(target)
            if target == "example" and sentence:
                if self._practice_button is None or not self._practice_button.winfo_exists():
                    self._practice_button = _PopupActionButton(
                        textbox, text="練一句", width=50, height=20, corner_radius=5,
                        fg_color=POPUP_ACTION_HOVER_COLOR, hover_color=ACTION_HOVER_COLOR,
                        text_color=CONTENT_COLOR, font=(TC_FONT_FAMILY, POPUP_FONT_SIZES["interface"]),
                    )
                    textbox.configure(state="normal")
                    textbox.window_create(f"{match} lineend", window=self._practice_button, padx=2, align="center")
                    textbox.configure(state="disabled")
                self._practice_button.configure(
                    command=lambda value=sentence: self._open_practice(value),
                    text="朗讀中" if speaking else "練一句",
                    state="disabled" if speaking else "normal",
                )
        shown_speed = audio.shown_speed
        next_speed = audio.next_speed
        self.audio_speed_button.set_preset(audio.selected_speed, speed)
        self.audio_speed_button.configure(
            text=POPUP_SPEED_LABELS[shown_speed] if shown_speed is not None else "語速",
            command=lambda: speed(next_speed),
            state="disabled" if audio.saving else "normal",
        )
        self.set_action_tooltip(
            "audio_speed",
            "正在儲存語速" if audio.saving else f"按一下切換至 {POPUP_SPEED_LABELS[next_speed]}，按住可拖曳調速",
        )
        self.audio_speed_button.pack(
            side="left", after=self._action_buttons["speaker"], padx=(0, 5),
        )

        for target, button in self.audio_targets.items():
            if learning and segments and target not in inline_targets:
                button.configure(command=lambda value=target: play(value))
                button.pack(side="left", padx=(0, 3))
            else:
                button.pack_forget()

    def render(self, model: PopupPresentationModel) -> None:
        """Render the content-free Popup model through field-group diffs."""
        previous = self._last_model
        if previous is None or (previous.input_recovery_id, previous.clipboard_choice_available) != (model.input_recovery_id, model.clipboard_choice_available):
            gate = getattr(self, "_keyboard_confirm", None)
            if gate is not None:
                self._refresh_keyboard_focus()
                gate.restart()
            if model.clipboard_choice_available:
                confirmed = model.input_recovery_id in getattr(self, "_clipboard_confirmed_ids", set())
                self.clipboard_choice_button.configure(state="disabled" if confirmed else "normal", text="正在接續…" if confirmed else "使用剪貼簿執行（Enter）")
                self.clipboard_choice_button.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 2))
            else:
                if gate is not None and self._descendant(self.dialog.root.focus_get(), self.clipboard_choice_button):
                    self.content_text.focus_set()
                self.clipboard_choice_button.grid_remove()
        if previous is None or _popup_header_group(previous) != _popup_header_group(model):
            self.set_pinned_state(model.pinned)
            self._set_title(model.title)
            self._set_source_preview(model.source_preview)
            self._set_model(model.model)
            self._set_back_available(model.back)
            self._configure_action_contract(model.contract, model.input_source)
        if (previous.output_preview_reason if previous else "") != model.output_preview_reason:
            self._set_output_preview_reason(model.output_preview_reason)
        if previous is None or previous.enabled_actions != model.enabled_actions:
            self._set_available_actions(model.enabled_actions)
        if (previous.rewrite_copy_step if previous else None) != model.rewrite_copy_step:
            self._action_buttons["copy"].set_step(model.rewrite_copy_step)
        if previous is None or previous.speaking != model.speaking:
            self._set_speaker_active(model.speaking)
        if previous is None or previous.feedback != model.feedback:
            if model.feedback is None:
                self._hide_feedback()
            else:
                self._configure_feedback(
                    model.feedback.contract,
                    model.feedback.state,
                    model.feedback.message,
                    self._feedback_submit,
                )
        if model.guidance and (previous is None or not previous.guidance):
            self._show_action_guidance_hint()
        elif previous is not None and previous.guidance and not model.guidance:
            self._hide_action_guidance_hint()
        self._last_model = model

    def _build_steps(self) -> tuple[Callable[[], None], ...]:
        return (
            self._build_header, self._build_actions, self._build_content,
            self._build_footer, self._build_feedback, self._build_follow_up,
        )

    def _build_header(self) -> None:
        self.header = ctk.CTkFrame(self.root, fg_color=SURFACE_BG)
        self.header.grid(row=0, column=0, sticky="ew", padx=9, pady=(3, 0))
        self.header.grid_columnconfigure(0, weight=1)

        self.title_area = ctk.CTkFrame(self.header, fg_color=SURFACE_BG)
        self.title_area.grid(row=0, column=0, sticky="w")
        self.title_label = ctk.CTkLabel(
            self.title_area,
            text="",
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["interface"], weight="bold"),
            text_color=TITLE_COLOR,
            wraplength=330,
        )
        self.title_label.pack(anchor="w")

        self.output_preview_label = ctk.CTkLabel(
            self.header,
            text="",
            anchor="w",
            justify="left",
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["interface"]),
            text_color=POPUP_SOURCE_COLOR,
            wraplength=300,
        )

        self.window_actions = ctk.CTkFrame(self.header, fg_color=SURFACE_BG)
        self.window_actions.grid(row=0, column=1, sticky="ne")
        self.info_button = ctk.CTkButton(
            self.window_actions,
            text="ⓘ",
            width=18,
            height=18,
            corner_radius=9,
            fg_color=SURFACE_BG,
            hover_color="#3A3A3A",
            text_color="#8A8A8A",
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["interface"]),
            command=self.toggle_feedback_overlay,
        )
        self._info_tooltip = _Tooltip(self.info_button, "", self.dialog.lifecycle)
        self.guidance_coachmark = ctk.CTkFrame(
            self.root,
            fg_color="#0F172A",
            border_width=1,
            border_color="#36516F",
            corner_radius=8,
        )
        self.guidance_coachmark_label = ctk.CTkLabel(
            self.guidance_coachmark,
            text="",
            anchor="w",
            justify="left",
            wraplength=285,
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["auxiliary"]),
        )
        self.guidance_coachmark_label.pack(fill="x", padx=9, pady=7)
        self.close_button = ctk.CTkButton(
            self.window_actions,
            text="×",
            width=18,
            height=18,
            corner_radius=9,
            fg_color=SURFACE_BG,
            hover_color="#3A3A3A",
            text_color="#8A8A8A",
            font=ctk.CTkFont(family=ACTION_ICON_FONT_FAMILY, size=10, weight="bold"),
            command=self.dialog.request_close,
        )
        self.close_button.pack(side="left", padx=(0, 4))
        self.pin_button = ctk.CTkButton(
            self.window_actions,
            text=PIN_ICON,
            width=18,
            height=18,
            corner_radius=9,
            fg_color=SURFACE_BG,
            hover_color="#3A3A3A",
            text_color="#8A8A8A",
            font=ctk.CTkFont(family=ACTION_ICON_FONT_FAMILY, size=10),
            command=None if self.dialog.is_unbound else self.toggle_pin,
        )
        self.pin_button.pack(side="left")
        self._pin_tooltip = _Tooltip(self.pin_button, "Keep open (Ctrl+E or double-click header)", self.dialog.lifecycle)
        self.dialog.enable_drag(self.header, self.title_area, self.title_label)

    def _build_actions(self) -> None:
        self.actions = ctk.CTkFrame(self.root, fg_color=SURFACE_BG)
        self.actions.grid(row=1, column=0, sticky="ew", padx=9, pady=(0, 0))
        self.overflow_actions = ctk.CTkFrame(self.root, fg_color=SURFACE_BG)
        self._back_button = self.add_action_slot("back", "←", None, width=24, tooltip="Previous result (Ctrl + Z)")
        self._back_button.pack_forget()
        self.standard_actions = StandardResultActions(self)
        self._edit_button = self.add_action_slot(
            "edit", "編輯", None, width=36, icon=False, tooltip="編輯（Ctrl+Enter）",
        )
        self._edit_button.pack_forget()
        self.voice_input_button = _VoiceWaveIndicator(
            self.actions,
            lifecycle=self.dialog.lifecycle,
            font_family=TC_FONT_FAMILY,
        )
        self._action_buttons["voice_input"] = self.voice_input_button
        self._action_tooltips["voice_input"] = _Tooltip(
            self.voice_input_button,
            "Voice Input is unavailable",
            self.dialog.lifecycle,
        )
        self._overflow_button = self.add_action_slot(
            "overflow",
            "▶",
            self.toggle_overflow,
            width=24,
            tooltip="More actions",
            side="right",
            padx=(12, 0),
        )
        self.action_status_label = ctk.CTkLabel(
            self.actions,
            text="",
            width=68,
            height=22,
            anchor="w",
            text_color="#A9BACB",
            font=ctk.CTkFont(
                family=TC_FONT_FAMILY,
                size=POPUP_FONT_SIZES["auxiliary"],
            ),
        )
        self._action_status_tooltip = _Tooltip(
            self.action_status_label,
            "",
            self.dialog.lifecycle,
        )

    def _build_content(self) -> None:
        self.source_label = ctk.CTkLabel(
            self.root,
            text="",
            anchor="w",
            justify="left",
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["interface"]),
            text_color=POPUP_SOURCE_COLOR,
            wraplength=0,
        )
        self.source_label.grid(row=3, column=0, sticky="ew", padx=12, pady=(3, 2))

        self.content_text = _PresentationTextbox(
            self.root,
            fg_color=SURFACE_BG,
            border_width=0,
            border_spacing=0,
            corner_radius=0,
            wrap="word",
            exportselection=False,
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["content"]),
            text_color=CONTENT_COLOR,
            scrollbar_button_color="#4A4A4A",
            scrollbar_button_hover_color="#5A5A5A",
            height=170,
            pady=0,
            spacing2=3,
        )
        install_ime_halfwidth_punctuation_fix(self.content_text)
        install_select_all_shortcut(self.content_text)
        self._rendered_content = RenderedContent()
        install_script_aware_word_selection(
            self.content_text,
            block_ranges=lambda: self._rendered_content.block_ranges,
        )
        self._install_content_context_menu()
        self.content_text.grid(row=4, column=0, sticky="nsew", padx=12, pady=(0, 2))
        self.content_text.tag_config("heading", foreground=CONTENT_COLOR)
        self.content_text.tag_config("body", foreground=CONTENT_COLOR)
        self.content_text.tag_config("loading", foreground=ANALYZING_COLOR)
        for tag, style in PRESENTATION_TAG_STYLES.items():
            self.content_text.tag_config(tag, **style)
        configure_presentation_typography(self.content_text)
        configure_display_break_typography(self.content_text)
        self._list_indent_prefixes: dict[str, str] = {}
        self.content_text._on_scaling_changed = self._reapply_list_indents
        self._editable_content_changed: Callable[[str], None] | None = None

    def _build_footer(self) -> None:
        self.footer = ctk.CTkFrame(self.root, fg_color=SURFACE_BG)
        self.inline_audio = {}
        self._practice_button: _PopupActionButton | None = None
        self._practice_frame: ctk.CTkFrame | None = None
        self.audio_speed_button = self.add_action_slot(
            "audio_speed", "1×", None, width=36,
            icon=False,
            button_type=lambda master, **options: _SpeechSpeedButton(
                master, surface=self.root, lifecycle=self.dialog.lifecycle, **options,
            ),
        )
        self._action_tooltips["audio_speed"] = self.audio_speed_button.tooltip
        self.audio_speed_button.pack_forget()
        self.audio_targets = {}
        for target, label in (("word", "聽單字"), ("example", "聽例句")):
            button = self.add_action_slot(
                f"audio_{target}", label, None, width=40, overflow=True, icon=False,
            )
            button.pack_forget()
            self.audio_targets[target] = button
        self.footer.grid(row=5, column=0, sticky="ew", padx=12, pady=(0, 2))
        self.footer.grid_columnconfigure(0, weight=1)

        self.clipboard_choice_button = ctk.CTkButton(
            self.footer, text="使用剪貼簿執行", height=28,
            command=self._choose_clipboard,
        )

        self.paste_target_label = ctk.CTkLabel(
            self.footer,
            text="尚未選擇貼上目標",
            anchor="w",
            height=11,
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["model"]),
            text_color=MODEL_COLOR,
        )
        self.paste_target_label.grid(row=0, column=0, sticky="w")

        self.model_label = ctk.CTkLabel(
            self.footer,
            text="",
            anchor="e",
            height=11,
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["model"]),
            text_color=MODEL_COLOR,
        )
        self.model_label.grid(row=0, column=1, sticky="e", padx=(8, 0))

    def _build_feedback(self) -> None:
        self.feedback_frame = ctk.CTkFrame(
            self.root,
            fg_color="#252525",
            border_width=1,
            border_color="#454545",
            corner_radius=9,
        )
        feedback_header = ctk.CTkFrame(self.feedback_frame, fg_color="transparent")
        feedback_header.pack(fill="x", padx=10, pady=(9, 4))
        self.feedback_prompt = ctk.CTkLabel(
            feedback_header,
            text="這次結果符合預期嗎？",
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["interface"], weight="bold"),
            text_color=CONTENT_COLOR,
        )
        self.feedback_prompt.pack(side="left")
        self.feedback_close_button = ctk.CTkButton(
            feedback_header,
            text="×",
            width=20,
            height=20,
            corner_radius=10,
            fg_color="transparent",
            hover_color="#3A3A3A",
            text_color="#A9BACB",
            command=self.close_feedback_overlay,
        )
        self.feedback_close_button.pack(side="right")
        feedback_choices = ctk.CTkFrame(self.feedback_frame, fg_color="transparent")
        feedback_choices.pack(fill="x", padx=10, pady=(2, 5))
        self.feedback_buttons: list[ctk.CTkButton] = []
        for label, outcome, width in (("符合預期", "helpful", 72), ("需要調整", "needs_adjustment", 72)):
            button = ctk.CTkButton(
                feedback_choices,
                text=label,
                height=22,
                width=width,
                corner_radius=6,
                fg_color="#3A3A3A",
                hover_color="#4A4A4A",
                font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["auxiliary"]),
                command=(lambda selected=outcome: self._choose_feedback(selected)),
            )
            button.pack(side="left", padx=(0, 5))
            self.feedback_buttons.append(button)
        self.feedback_save_case = tk.BooleanVar(master=self.root, value=False)
        self.feedback_case_checkbox = ctk.CTkCheckBox(
            self.feedback_frame,
            text="保留這次案例（包含原文與結果）",
            variable=self.feedback_save_case,
            text_color=CONTENT_COLOR,
            border_color="#8A8A8A",
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["auxiliary"]),
        )
        self.feedback_case_checkbox.pack(anchor="w", padx=10, pady=(2, 5))
        self.feedback_status = ctk.CTkLabel(
            self.feedback_frame,
            text="",
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["auxiliary"]),
            text_color=ANALYZING_COLOR,
        )
        self.feedback_status.pack(anchor="w", padx=10, pady=(0, 7))
        self.feedback_retry_button = ctk.CTkButton(
            self.feedback_frame,
            text="重試",
            width=48,
            height=24,
            command=self._retry_feedback,
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["auxiliary"]),
        )

        self.feedback_detail = ctk.CTkFrame(self.feedback_frame, fg_color="transparent")
        self.feedback_reason_buttons = ctk.CTkFrame(self.feedback_detail, fg_color="transparent")
        self.feedback_reason_buttons.pack(fill="x")
        self.feedback_other = ctk.CTkFrame(self.feedback_detail, fg_color="transparent")
        self.feedback_note = ctk.CTkEntry(
            self.feedback_other,
            placeholder_text="請補充一句具體情況",
            height=28,
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["auxiliary"]),
        )
        install_ime_halfwidth_punctuation_fix(self.feedback_note)
        install_select_all_shortcut(self.feedback_note)
        install_script_aware_word_selection(self.feedback_note)
        self.feedback_note.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.feedback_submit_button = ctk.CTkButton(
            self.feedback_other,
            text="送出",
            width=48,
            height=28,
            command=self._submit_other,
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["auxiliary"]),
        )
        self.feedback_submit_button.pack(side="left")

        # Feedback is a transient layer. It must never consume a grid row or
        # reduce the canonical result area's height.
        self.dialog.root.bind("<Escape>", self._handle_escape)

    def _build_follow_up(self) -> None:
        self.follow_row = ctk.CTkFrame(self.root, fg_color=SURFACE_BG)
        self.follow_row.grid_columnconfigure(0, weight=1)
        self.follow_entry = ctk.CTkEntry(
            self.follow_row,
            placeholder_text="想知道什麼？",
            exportselection=False,
            height=30,
            corner_radius=9,
            border_width=1,
            border_color="#4A4A4A",
            fg_color=SURFACE_BG,
            text_color=CONTENT_COLOR,
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["interface"]),
        )
        install_ime_halfwidth_punctuation_fix(self.follow_entry)
        install_select_all_shortcut(self.follow_entry)
        install_script_aware_word_selection(self.follow_entry)
        self.follow_entry.grid(row=0, column=0, sticky="ew", padx=(0, 7))
        self.follow_send_button = ctk.CTkButton(
            self.follow_row,
            text="Send",
            width=49,
            height=30,
            corner_radius=9,
            fg_color=ACTION_COLOR,
            hover_color=ACTION_HOVER_COLOR,
            font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["interface"]),
            state="disabled",
        )
        self.follow_send_button.grid(row=0, column=1, sticky="e")

    def _set_title(self, title: str) -> None:
        self.title_label.configure(text=title)

    def _set_source_preview(self, text: str) -> None:
        self.source_label.configure(text=ellipsize_source_preview(text))

    def _set_output_preview_reason(self, text: str) -> None:
        self.output_preview_label.configure(text=text)
        if text:
            self.output_preview_label.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 3))
            self.source_label.grid_remove()
        else:
            self.output_preview_label.grid_remove()
            self.source_label.grid()

    def _set_model(self, model: str) -> None:
        self.model_label.configure(text=f"model: {model}")

    def set_paste_focus_state(
        self,
        focused: bool,
        target: PasteTarget | None,
        *,
        voice_draft_editing: bool | None = None,
    ) -> None:
        self.dialog.set_focus_active(focused)
        if voice_draft_editing is not None:
            mode = "編輯模式" if voice_draft_editing else "閱讀模式"
            next_mode = "閱讀" if voice_draft_editing else "編輯"
            if not focused:
                self.paste_target_label.configure(
                    text=f"{mode}｜未聚焦；Ctrl+V 使用原剪貼簿",
                )
                self.set_action_tooltip("paste", "Popup 未聚焦；Ctrl+V 會使用原剪貼簿內容")
                return
            if target is not None:
                destination = paste_target_display_text(target)
                self.paste_target_label.configure(
                    text=f"{mode}｜Ctrl+V → {destination}｜Ctrl+Enter {next_mode}",
                )
                self.set_action_tooltip(
                    "paste",
                    f"{mode}：Ctrl+V 貼上目前內容到 {destination}；Ctrl+Enter 切換{next_mode}模式",
                )
                return
            self.paste_target_label.configure(
                text=f"{mode}｜Ctrl+V 無外部目標｜Ctrl+Enter {next_mode}",
            )
            self.set_action_tooltip(
                "paste",
                f"{mode}：找不到外部貼上目標；Ctrl+Enter 切換{next_mode}模式",
            )
            return
        if focused and target is not None:
            destination = paste_target_display_text(target)
            self.paste_target_label.configure(
                text=f"貼到：{destination}",
            )
            self.set_action_tooltip("paste", f"貼上目前內容到 {destination}")
            return
        if focused:
            self.paste_target_label.configure(
                text="尚未選擇貼上目標",
            )
            self.set_action_tooltip("paste", "找不到貼上目標；請先選取外部視窗")
            return
        self.paste_target_label.configure(
            text="未聚焦｜Ctrl+V 使用原剪貼簿",
        )
        self.set_action_tooltip("paste", "Popup 未聚焦；Ctrl+V 會使用原剪貼簿內容")

    def _configure_action_contract(self, contract: ActionFeedbackContract | None, input_source: str) -> None:
        if contract is None:
            self.info_button.pack_forget()
            self._feedback_contract = None
            self.close_feedback_overlay()
            return
        self._feedback_contract = contract
        self._info_tooltip.set_text(action_contract_tooltip_text(contract))
        if not self.info_button.winfo_manager():
            self.info_button.pack(side="left", padx=(0, 4), before=self.close_button)

    def _show_action_guidance_hint(self) -> None:
        if self._feedback_contract is not None and self.info_button.winfo_manager():
            if self._guidance_job is not None:
                self.dialog.lifecycle.cancel(self._guidance_job)
            self.guidance_coachmark_label.configure(text=action_contract_tooltip_text(self._feedback_contract))
            self.guidance_coachmark.place(relx=0.97, y=30, anchor="ne", relwidth=0.82)
            self.guidance_coachmark.lift()
            self._guidance_job = self.dialog.lifecycle.schedule(3500, self._hide_action_guidance_hint)

    def _hide_action_guidance_hint(self) -> None:
        self.guidance_coachmark.place_forget()
        if self._guidance_job is not None:
            self.dialog.lifecycle.cancel(self._guidance_job)
            self._guidance_job = None

    def _configure_feedback(
        self,
        contract: ActionFeedbackContract | None,
        state: FeedbackOperationState,
        message: str,
        on_submit: Callable[[FeedbackOutcome, str, str, bool], None] | None,
    ) -> None:
        if contract is None or on_submit is None:
            self._hide_feedback()
            return
        self._feedback_available = True
        self._feedback_submit = on_submit
        self._feedback_contract = contract
        self._feedback_state = state
        if getattr(self, "_rendered_feedback_contract", None) != contract:
            for child in self.feedback_reason_buttons.winfo_children():
                child.destroy()
            for reason in contract.reasons:
                button = ctk.CTkButton(
                    self.feedback_reason_buttons,
                    text=reason.label,
                    anchor="w",
                    height=25,
                    fg_color="#3A3A3A",
                    hover_color="#4A4A4A",
                    font=ctk.CTkFont(family=TC_FONT_FAMILY, size=POPUP_FONT_SIZES["auxiliary"]),
                    command=lambda reason_id=reason.id: self._choose_reason(reason_id),
                )
                button.pack(fill="x", pady=(0, 4))
            self._rendered_feedback_contract = contract
        enabled = state not in {"pending", "succeeded"}
        for button in self.feedback_buttons:
            button.configure(state="normal" if enabled else "disabled")
        for button in self.feedback_reason_buttons.winfo_children():
            button.configure(state="normal" if enabled else "disabled")
        self.feedback_submit_button.configure(state="normal" if enabled else "disabled")
        self.feedback_case_checkbox.configure(state="normal" if enabled else "disabled")
        self.feedback_status.configure(
            text=message or ("正在儲存…" if state == "pending" else ""),
            text_color="#00B04F" if state == "succeeded" else "#E81123" if state == "failed" else ANALYZING_COLOR,
        )
        self.feedback_retry_button.pack_forget()
        if state == "failed" and self._feedback_pending_payload is not None:
            self.feedback_retry_button.pack(anchor="w", padx=10, pady=(0, 8))
        if state == "succeeded":
            self.feedback_detail.pack_forget()
            if self._feedback_overlay_open:
                if self._feedback_success_job is not None:
                    self.dialog.lifecycle.cancel(self._feedback_success_job)
                self._feedback_success_job = self.dialog.lifecycle.schedule(700, self.close_feedback_overlay)

    def bind_feedback_submit(
        self,
        callback: Callable[[FeedbackOutcome, str, str, bool], None],
    ) -> None:
        self._feedback_submit = callback

    def _hide_feedback(self) -> None:
        self.close_feedback_overlay()
        self._feedback_available = False
        self._feedback_state = "idle"

    def toggle_feedback_overlay(self) -> bool:
        if not self._feedback_available or self._feedback_submit is None:
            return False
        if self._feedback_state == "succeeded":
            self.show_action_message("已記錄回饋")
            return True
        self._hide_action_guidance_hint()
        if self._feedback_overlay_open:
            self.close_feedback_overlay()
            return True
        self.feedback_save_case.set(False)
        self.feedback_note.delete(0, "end")
        self.feedback_detail.pack_forget()
        self.feedback_other.pack_forget()
        self.feedback_retry_button.pack_forget()
        if self._feedback_state not in {"pending", "failed", "succeeded"}:
            self.feedback_status.configure(text="")
        self.feedback_frame.place(relx=0.5, rely=0.5, anchor="center", relwidth=0.9)
        self.feedback_frame.lift()
        self._feedback_overlay_open = True
        return True

    def close_feedback_overlay(self) -> None:
        self.feedback_frame.place_forget()
        self._feedback_overlay_open = False
        if self._feedback_success_job is not None:
            self.dialog.lifecycle.cancel(self._feedback_success_job)
            self._feedback_success_job = None

    def _handle_escape(self, _event=None) -> str | None:
        is_mounted = getattr(self.dialog, "is_primary_content_mounted", lambda: True)
        if not is_mounted():
            return None
        return "break"

    def _choose_feedback(self, outcome: FeedbackOutcome) -> None:
        if outcome == "needs_adjustment":
            self.feedback_detail.pack(fill="x", padx=10, pady=(0, 7), before=self.feedback_case_checkbox)
            return
        self._send_feedback(outcome, "", "")

    def _choose_reason(self, reason: str) -> None:
        if reason == "other":
            self.feedback_other.pack(fill="x", pady=(2, 0))
            self.dialog.lifecycle.focus(self.feedback_note)
            return
        self._send_feedback("needs_adjustment", reason, "")

    def _submit_other(self) -> None:
        note = self.feedback_note.get().strip()
        if not note:
            self.feedback_status.configure(text="請補充一句具體情況", text_color="#E81123")
            return
        self._send_feedback("needs_adjustment", "other", note)

    def _send_feedback(self, outcome: FeedbackOutcome, reason: str, note: str) -> None:
        if self._feedback_submit is None:
            return
        payload = (outcome, reason, note, bool(self.feedback_save_case.get()))
        self._feedback_pending_payload = payload
        self._show_local_feedback_pending()
        self._feedback_submit(*payload)

    def _retry_feedback(self) -> None:
        if self._feedback_submit is not None and self._feedback_pending_payload is not None:
            self._show_local_feedback_pending()
            self._feedback_submit(*self._feedback_pending_payload)

    def _show_local_feedback_pending(self) -> None:
        self._feedback_state = "pending"
        for button in (*self.feedback_buttons, *self.feedback_reason_buttons.winfo_children()):
            button.configure(state="disabled")
        self.feedback_submit_button.configure(state="disabled")
        self.feedback_case_checkbox.configure(state="disabled")
        self.feedback_retry_button.pack_forget()
        self.feedback_status.configure(text="正在儲存…", text_color=ANALYZING_COLOR)

    def configure_standard_actions(
        self,
        *,
        on_speak: Callable[[], None] | None = None,
        on_copy: Callable[[], None] | None = None,
        on_paste: Callable[[], None] | None = None,
        on_archive: Callable[[], None] | None = None,
        on_regenerate: Callable[[], None] | None = None,
        on_refine: Callable[[], None] | None = None,
        on_follow_up: Callable[[], None] | None = None,
        enable_bound_actions: bool = True,
    ) -> None:
        self.standard_actions.configure(
            on_speak=on_speak,
            on_copy=on_copy,
            on_paste=on_paste,
            on_archive=on_archive,
            on_regenerate=on_regenerate,
            on_refine=on_refine,
            on_follow_up=on_follow_up,
            enable_bound_actions=enable_bound_actions,
        )

    def _set_available_actions(self, enabled_actions: tuple[str, ...]) -> None:
        self.standard_actions.set_available(enabled_actions)

    def configure_voice_action(
        self,
        *,
        word: str,
        level: float,
        listening: bool,
        silence: bool,
        enabled: bool,
        active: bool,
        command: Callable[[], None] | None,
        tooltip: str,
        countdown_seconds: int | None = None,
        finishing: bool = False,
        visible: bool = True,
    ) -> None:
        self.voice_input_button.update_state(
            word=word,
            level=level,
            listening=listening,
            silence=silence,
            command=command,
            enabled=enabled and visible,
            active=active,
            countdown_seconds=countdown_seconds,
            finishing=finishing,
        )
        if not visible:
            self.voice_input_button.pack_forget()
            self._action_tooltips["voice_input"]._hide()
            return
        if not self.voice_input_button.winfo_manager():
            self.voice_input_button.pack(side="left", padx=(0, 5), after=self._overflow_button)
        self.set_action_tooltip("voice_input", tooltip)

    def insert_follow_up_text(self, text: str) -> None:
        if not text:
            return
        self.show_follow_up()
        self.follow_entry.insert("insert", text)

    def set_follow_up_send_enabled(self, enabled: bool) -> None:
        self.follow_send_button.configure(state="normal" if enabled else "disabled")

    def bind_back_action(self, command: Callable[[], None]) -> None:
        self._back_button.configure(command=command)

    def _set_back_available(self, enabled: bool) -> None:
        self._back_button.configure(state="normal" if enabled else "disabled")
        if not enabled:
            self._back_button.pack_forget()
        elif not self._back_button.winfo_manager():
            self._back_button.pack(side="left", padx=(0, 5), before=self.standard_actions._buttons["speaker"])

    def configure_back_action(self, command: Callable[[], None] | None) -> None:
        if command is not None:
            self.bind_back_action(command)
        self._set_back_available(command is not None)

    def bind_back_shortcut(self, callback: Callable[[object], str]) -> None:
        self.content_text.bind("<Control-z>", callback, add="+")

    def _set_speaker_active(self, active: bool) -> None:
        self.standard_actions.set_speaker_active(active)

    def set_follow_up_active(self, active: bool) -> None:
        self.standard_actions.set_follow_up_active(active)

    def set_standard_action_enabled(self, slot_id: ResultActionId, enabled: bool) -> None:
        self.standard_actions.set_enabled(slot_id, enabled)

    def pulse_standard_action(self, slot_id: ResultActionId, duration_ms: int = 1000) -> None:
        self.standard_actions.pulse(slot_id, duration_ms)

    def pulse_standard_action_error(self, slot_id: ResultActionId, duration_ms: int = 1000) -> None:
        self.standard_actions.pulse_error(slot_id, duration_ms)

    def show_action_message(self, text: str, duration_ms: int = 1000) -> None:
        if self._action_message_job is not None:
            self.dialog.lifecycle.cancel(self._action_message_job)
            self._action_message_job = None
        self._action_message_revision += 1
        revision = self._action_message_revision
        self.action_status_label.configure(text=compact_action_message(text))
        self._action_status_tooltip.set_text(text)
        self.action_status_label.pack(side="right", padx=(4, 0))
        self._action_message_job = self.dialog.lifecycle.schedule(
            duration_ms,
            lambda expected=revision: self._hide_action_message(expected),
        )

    def _hide_action_message(self, expected_revision: int) -> None:
        if expected_revision != self._action_message_revision:
            return
        self._action_message_job = None
        self.action_status_label.pack_forget()
        self.action_status_label.configure(text="")
        self._action_status_tooltip.set_text("")

    def add_action_slot(
        self,
        slot_id: str,
        label: str,
        command: Callable[[], None] | None,
        *,
        width: int,
        tooltip: str | None = None,
        text_color: str = CONTENT_COLOR,
        overflow: bool = False,
        icon: bool = True,
        side: Literal["left", "right"] = "left",
        padx: tuple[int, int] = (0, 5),
        button_type: Callable[..., _PopupActionButton] | None = None,
        state: Literal["normal", "disabled"] = "normal",
    ) -> ctk.CTkButton:
        button = (button_type or _PopupActionButton)(
            self.overflow_actions if overflow else self.actions,
            text=label,
            width=width,
            height=22,
            corner_radius=6,
            fg_color="transparent",
            hover_color=POPUP_ACTION_HOVER_COLOR,
            text_color=text_color,
            font=ctk.CTkFont(
                family=ACTION_ICON_FONT_FAMILY if icon else TC_FONT_FAMILY,
                size=10,
            ),
            command=command,
            state=state,
        )
        button.pack(side=side, padx=padx)
        if tooltip:
            self._action_tooltips[slot_id] = (
                button.tooltip if isinstance(button, _CopyButton)
                else _Tooltip(button, tooltip, self.dialog.lifecycle)
            )
        self._action_buttons[slot_id] = button
        return button

    def toggle_overflow(self) -> bool:
        self.overflow_expanded = not self.overflow_expanded
        if self.overflow_expanded:
            self.overflow_actions.grid(row=2, column=0, sticky="w", padx=12, pady=(2, 2))
        else:
            self.overflow_actions.grid_forget()
        self._overflow_button.configure(text="▼" if self.overflow_expanded else "▶")
        self.set_action_tooltip("overflow", "Hide extra actions" if self.overflow_expanded else "More actions")
        return self.overflow_expanded

    def collapse_overflow(self) -> None:
        if self.overflow_expanded:
            self.toggle_overflow()

    def set_action_tooltip(self, slot_id: str, text: str) -> None:
        tooltip = self._action_tooltips.get(slot_id)
        if tooltip is not None:
            if (slot_id == "copy" and text == _CopyButton.hint
                    and self._action_buttons[slot_id].step_id is not None):
                text = _CopyButton.choice_hint
            tooltip.set_text(text)

    def set_loading(self, text: str = "Loading result...") -> None:
        self.set_content_chunks([(text, "loading")])

    def set_sections(self, sections: list[tuple[str, str]]) -> None:
        chunks: list[tuple[str, str]] = []
        for heading, body in sections:
            chunks.extend([(f"{heading}\n", "heading"), (f"{body}\n\n", "body")])
        self.set_content_chunks(chunks)

    def set_content_chunks(self, chunks: list[tuple[str, str]]) -> None:
        self._editable_content_changed = None
        self.content_text.unbind("<<Modified>>")
        self._rendered_content = RenderedContent.from_chunks(chunks)
        self.content_text.configure(state="normal")
        self.content_text.delete("1.0", "end")
        for text, tag in chunks:
            insert_display_text(self.content_text, "end", text, tag)
        self.content_text.configure(state="disabled")

    def set_editable_content(
        self,
        text: str,
        on_changed: Callable[[str], None],
        *,
        caret_offset: int | None = None,
    ) -> None:
        """Render canonical Voice draft text and apply explicit insertion placement."""
        self._rendered_content = RenderedContent.editable(text)
        self._editable_content_changed = on_changed
        self.content_text.unbind("<<Modified>>")
        self.content_text.configure(state="normal")
        try:
            current = self.content_text.get("1.0", "end-1c")
        except (tk.TclError, AttributeError):
            current = ""
        preserved_caret = None
        if current != text and caret_offset is None:
            try:
                preserved_caret = self.content_text.index("insert")
            except (tk.TclError, AttributeError):
                pass
        if current != text:
            self.content_text.delete("1.0", "end")
            self.content_text.insert("1.0", text, "body")
        if caret_offset is not None and 0 <= caret_offset <= len(text):
            try:
                self.content_text.tag_remove("sel", "1.0", "end")
                self.content_text.mark_set("insert", f"1.0 + {caret_offset} chars")
            except (tk.TclError, AttributeError):
                pass
        elif preserved_caret is not None:
            try:
                self.content_text.mark_set("insert", preserved_caret)
            except (tk.TclError, AttributeError):
                pass
        try:
            self.content_text.edit_modified(False)
        except (tk.TclError, AttributeError):
            pass
        self.content_text.bind("<<Modified>>", self._notify_editable_content_changed)

    def configure_edit_action(self, command: Callable[[], None] | None, *, editing: bool = False) -> None:
        button = self._edit_button
        if command is None:
            button.pack_forget()
            self._action_tooltips["edit"]._hide()
            return
        label = "閱讀" if editing else "編輯"
        button.configure(text=label, command=command)
        self.set_action_tooltip("edit", f"{label}（Ctrl+Enter）")
        if not button.winfo_manager():
            button.pack(side="left", padx=(0, 5), before=self._overflow_button)

    @property
    def body_editable(self) -> bool:
        return self.content_text._textbox.cget("state") == "normal"

    def body_editor_focused(self) -> bool:
        textbox = self.content_text._textbox
        return self.body_editable and textbox.focus_displayof() is textbox

    def begin_result_editing(self, on_changed: Callable[[str], None]) -> None:
        widget = self.content_text
        content = self._rendered_content
        start, end = self.selection_range()
        caret = len(strip_display_break_hint_boundaries(widget.get("1.0", "insert"), trailing=True))
        top = len(strip_display_break_hint_boundaries(widget.get("1.0", "@0,0"), trailing=True))
        if content.selection_segments:
            start, end, caret, top = (
                len(content.project_selection(0, offset)) for offset in (start, end, caret, top)
            )
        self.set_editable_content(content.canonical_text, on_changed, caret_offset=caret)
        if start != end:
            widget.tag_add("sel", f"1.0 + {start} chars", f"1.0 + {end} chars")
        widget.update_idletasks()
        widget.yview(f"1.0 + {top} chars")
        self.dialog.lifecycle.focus(widget)

    def insert_body_dictation(self, start: int, end: int, text: str) -> None:
        widget = self.content_text._textbox
        first, last = f"1.0 + {start} chars", f"1.0 + {end} chars"
        widget.replace(first, last, text, ("body",))

    def follow_up_selection(self) -> tuple[int, int]:
        entry = self.follow_entry
        try:
            start, end = entry.index("sel.first"), entry.index("sel.last")
        except tk.TclError:
            start = end = entry.index("insert")
        text = entry.get()
        tcl = entry._entry.tk
        return (
            len(tcl.call("string", "range", text, 0, start - 1)),
            len(tcl.call("string", "range", text, 0, end - 1)),
        )

    def insert_follow_up_dictation(self, start: int, end: int, text: str) -> None:
        entry = self.follow_entry
        original = entry.get()
        tcl = entry._entry.tk
        first = int(tcl.call("string", "length", original[:start]))
        last = int(tcl.call("string", "length", original[:end]))
        entry.delete(first, last)
        entry.insert(first, text)

    def set_voice_draft_editing(self, editing: bool) -> None:
        """Switch the rendered Voice Draft between editable and reading presentation."""
        if editing:
            self.content_text.configure(state="normal")
            self._strip_break_hints_for_editing()
            if self._editable_content_changed is not None:
                self.content_text.unbind("<<Modified>>")
                self.content_text.bind("<<Modified>>", self._notify_editable_content_changed)
            return
        self.content_text.unbind("<<Modified>>")
        self._apply_break_hints_for_reading()
        self.content_text.configure(state="disabled")

    def _strip_break_hints_for_editing(self) -> None:
        try:
            raw = self.content_text.get("1.0", "end-1c")
            canonical = strip_display_break_hints(raw)
            if raw == canonical:
                return
            start, end = self.selection_range()
            scroll = self.content_text.yview()[0]
            caret = len(strip_display_break_hints(self.content_text.get("1.0", "insert")))
            self.content_text.delete("1.0", "end")
            self.content_text.insert("1.0", canonical, "body")
            self.content_text.mark_set("insert", f"1.0 + {min(caret, len(canonical))} chars")
            if start != end:
                self.content_text.tag_add("sel", f"1.0 + {start} chars", f"1.0 + {end} chars")
            self.content_text.update_idletasks()
            self.content_text.yview_moveto(scroll)
            self.content_text.edit_modified(False)
        except (tk.TclError, AttributeError):
            return

    def _apply_break_hints_for_reading(self) -> None:
        try:
            raw = self.content_text.get("1.0", "end-1c")
            canonical = strip_display_break_hints(raw)
            hinted = add_display_break_hints(canonical)
            if raw == hinted:
                return
            self.content_text.delete("1.0", "end")
            insert_display_text(self.content_text, "1.0", canonical, "body")
        except (tk.TclError, AttributeError):
            return

    def semantic_content(self) -> str:
        if getattr(self, '_editable_content_changed', None) is None:
            return getattr(self, '_rendered_content', RenderedContent()).canonical_text
        try:
            return strip_display_break_hints(self.content_text.get("1.0", "end-1c"))
        except (tk.TclError, AttributeError):
            return ""

    def selection_range(self) -> tuple[int, int]:
        """Return the editable draft selection, or its current caret, as text offsets."""
        try:
            start = self.content_text.index("sel.first")
            end = self.content_text.index("sel.last")
        except (tk.TclError, AttributeError):
            try:
                start = end = self.content_text.index("insert")
            except (tk.TclError, AttributeError):
                return (0, 0)
        try:
            return (
                len(strip_display_break_hint_boundaries(self.content_text.get("1.0", start), trailing=True)),
                len(strip_display_break_hint_boundaries(self.content_text.get("1.0", end), trailing=True)),
            )
        except (tk.TclError, AttributeError):
            return (0, 0)

    def _notify_editable_content_changed(self, _event=None) -> None:
        try:
            if not self.content_text.edit_modified():
                return
            self.content_text.edit_modified(False)
        except (tk.TclError, AttributeError):
            pass
        callback = self._editable_content_changed
        if callback is not None:
            text = self.semantic_content()
            self._rendered_content = RenderedContent.editable(text)
            callback(text)

    def append_content_text(self, text: str, tag: str = "body") -> None:
        if not text:
            return
        self._rendered_content = getattr(self, '_rendered_content', RenderedContent()).appended(text)
        try:
            at_bottom = self.content_text.yview()[1] >= 0.999
        except (tk.TclError, AttributeError, IndexError):
            at_bottom = True
        self.content_text.configure(state="normal")
        insert_display_text(self.content_text, "end-1c", text, tag)
        self.content_text.configure(state="disabled")
        if at_bottom:
            try:
                self.content_text.see("end")
            except (tk.TclError, AttributeError):
                pass

    def set_presentation_document(self, document: PresentationDocument) -> None:
        scroll_top = self.content_text.yview()[0]
        self._editable_content_changed = None
        self.content_text.configure(state="normal")
        self.content_text.delete("1.0", "end")
        self._list_indent_prefixes.clear()
        try:
            plan = build_popup_render_plan(document)
            for tag, prefix in plan.indent_prefixes:
                self._list_indent_prefixes[tag] = prefix
                configure_hanging_indent(self.content_text, tag, prefix)
            for step in plan.steps:
                self.content_text.insert("end", step.text, step.tags)
        except (tk.TclError, ValueError):
            plan = None
            self.content_text.delete("1.0", "end")
            insert_display_text(self.content_text, "end", document.fallback_text, "body")
        self._rendered_content = RenderedContent.from_plan(document, plan)
        self.content_text.configure(state="disabled")
        if scroll_top:
            self.content_text.update_idletasks()
            self.content_text.yview_moveto(scroll_top)

    def _reapply_list_indents(self) -> None:
        for tag, prefix in self._list_indent_prefixes.items():
            configure_hanging_indent(self.content_text, tag, prefix)

    def selected_text(self) -> str | None:
        try:
            selected_display = strip_display_break_hint_boundaries(
                self.content_text.get("sel.first", "sel.last"),
                leading=True,
                trailing=True,
            )
            content = getattr(self, '_rendered_content', RenderedContent())
            if content.selection_segments:
                before_selection = strip_display_break_hint_boundaries(
                    self.content_text.get("1.0", "sel.first"),
                    trailing=True,
                )
                selected = content.project_selection(
                    len(before_selection),
                    len(before_selection) + len(selected_display),
                )
            else:
                selected = selected_display
        except (tk.TclError, AttributeError):
            return None
        return selected if selected.strip() else None

    def bind_copy_choices(self, callback: Callable[[str, bool], None]) -> None:
        self._action_buttons["copy"].on_choice = callback

    def bind_content_context_copy(self, callback: Callable[[], None]) -> None:
        self._content_context_copy = callback

    def _install_content_context_menu(self) -> None:
        self._content_context_copy: Callable[[], None] | None = None
        self._content_context_menu = tk.Menu(self.content_text._textbox, tearoff=False)
        self._content_context_menu.add_command(label="複製", command=self._copy_from_context_menu)
        self._content_context_menu.add_command(label="全選", command=self._select_all_content)
        self.content_text.bind("<Button-3>", self._show_content_context_menu, add="+")

    def _copy_from_context_menu(self) -> None:
        if self.selected_text() is not None and self._content_context_copy is not None:
            self._content_context_copy()

    def _select_all_content(self) -> None:
        self.content_text.tag_add("sel", "1.0", "end-1c")
        self.content_text.mark_set("insert", "end-1c")

    def _show_content_context_menu(self, event) -> str:
        self._content_context_menu.entryconfigure(
            0,
            state="normal" if self.selected_text() is not None and self._content_context_copy is not None else "disabled",
        )
        self._content_menu_posting = True
        try:
            self.update_popup_opacity(100)
            self._content_context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._content_menu_posting = False
            self._content_context_menu.grab_release()
        return "break"

    def bind_header_double_click(self, callback: Callable) -> None:
        for widget in (self.header, self.title_area, self.title_label):
            widget.bind("<Double-Button-1>", callback, add="+")

    def bind_voice_draft_mode_toggle(self, callback: Callable) -> None:
        self.content_text.bind("<Control-Return>", callback, add="+")
        self.content_text.bind("<Control-KP_Enter>", callback, add="+")

    def bind_voice_draft_paste(self, callback: Callable) -> None:
        """Bind before Tk's Text class handler can perform native paste."""
        self.content_text.bind("<Control-v>", callback, add="+")

    def bind_copy_shortcut(self, callback: Callable) -> None:
        """Route content copy before Tk's native clipboard class handler."""
        self.content_text.bind("<Control-c>", callback, add="+")
        self.content_text.bind("<Control-C>", callback, add="+")

    def focus_content(self) -> bool:
        """Focus the content widget and report verified toolkit focus truth."""
        return self.dialog.lifecycle.focus(self.content_text)

    def set_pinned_state(self, pinned: bool) -> None:
        self.dialog.set_pinned(pinned)
        if getattr(self, "_rendered_pinned_state", None) is pinned:
            return
        self.pin_button.configure(
            text=UNPIN_ICON if pinned else PIN_ICON,
            fg_color=ACTION_HOVER_COLOR if pinned else SURFACE_BG,
            hover_color="#2F8DCE" if pinned else "#3A3A3A",
            text_color=CONTENT_COLOR if pinned else "#8A8A8A",
        )
        self._pin_tooltip.set_text(
            "Unpin (Ctrl+E or double-click header)" if pinned else "Keep open (Ctrl+E or double-click header)"
        )
        self._rendered_pinned_state = pinned

    def toggle_pin(self) -> bool:
        pinned = self.dialog.toggle_pin()
        self.set_pinned_state(pinned)
        return pinned

    def show_follow_up(self, initial_text: str = "") -> None:
        if not self.follow_up_visible:
            self.follow_row.grid(row=5, column=0, sticky="ew", padx=12, pady=(0, 12))
            self.follow_up_visible = True
        if initial_text:
            self.follow_entry.delete(0, "end")
            self.follow_entry.insert(0, initial_text)
        self.dialog.lifecycle.focus(self.follow_entry)

    def hide_follow_up(self) -> None:
        if self.follow_up_visible:
            self.follow_row.grid_forget()
            self.follow_up_visible = False

    def clear_follow_up_text(self) -> None:
        self.follow_entry.delete(0, "end")
