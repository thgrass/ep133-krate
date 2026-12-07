from __future__ import annotations

from typing import Any

from rich.console import RenderableType
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, ScrollableContainer
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Checkbox, Static

from .state import FoldedRegion, SlotRow, VisibleRow
from core.models import Sample

# Rich hex colour palette per size band — parallel to TerminalView._ANSI_PALETTE
_RICH_PALETTE: list[list[str]] = [
    ["#113b11", "#155015"],
    ["#4a4511", "#665c14"],
    ["#8a601c", "#a86c14"],
    ["#8c3b17", "#a63a12"],
    ["#822515", "#58120c"],
    ["#58120c", "#340b07"],
]


def _rich_size_color(size_bytes: int) -> str:
    """Return a Rich markup background colour string based on file size."""
    result = Sample.size_band_for(size_bytes)
    if result is None:
        return ""
    band_idx, ratio = result
    palette = _RICH_PALETTE[band_idx]
    idx = min(len(palette) - 1, int(ratio * len(palette)))
    return f"on {palette[idx]}"

def table_row_values(row: VisibleRow, selected: bool = False, assigned: bool = False) -> tuple[Any, ...]:
    """One sample-library row, official EP sample tool style:
    marker, slot, name, duration (0.5S), size (44.0KB), assigned dot, actions."""
    from .tool_widgets import fmt_dur, fmt_size

    if isinstance(row, FoldedRegion):
        label = Text(
            f"── {row.count} empty slots ({row.start_slot}–{row.end_slot}) ──",
            style="dim italic",
        )
        empty = Text("", style="dim")
        return (empty, empty, label, empty, empty, empty, empty)

    marker = Text("●", style="bold green") if selected else Text(" ")

    if not row.loaded:
        q = Text("?", style="dim")
        return (marker, Text(f"{row.slot:03d}", style="dim"), q, q, q, Text(" ", style="dim"), Text("  ", style="dim"))

    if not row.exists:
        dash = Text("-", style="dim", justify="right")
        return (marker, Text(f"{row.slot:03d}", style="dim"), Text("(empty)", style="dim"), dash, dash, Text(" ", style="dim"), Text("  ", style="dim"))

    slot_txt = Text(f"{row.slot:03d}")
    name_txt = Text(row.name)

    sr = row.samplerate or 0
    ch = max(row.channels, 1)
    dur_str = fmt_dur(row.size_bytes / (sr * ch * 2)) if sr and row.size_bytes else "-"
    dur_txt = Text(dur_str, style="dim", justify="right")

    size_str = fmt_size(row.size_bytes)
    color_style = _rich_size_color(row.size_bytes)
    size_txt = Text(size_str, style=color_style, justify="right") if color_style else Text(size_str, justify="right")

    dot = Text("●", style="bold orange1") if assigned else Text(" ")
    acts = Text("↓x", style="dim")

    return (marker, slot_txt, name_txt, dur_txt, size_txt, dot, acts)


class TextInputModal(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, placeholder: str = "", initial: str = "", allow_empty: bool = False):
        super().__init__()
        self._title = title
        self._placeholder = placeholder
        self._initial = initial
        self._allow_empty = allow_empty

    def compose(self) -> ComposeResult:
        with Vertical(id="modal"):
            yield Label(self._title, id="modal_title")
            yield Input(value=self._initial, placeholder=self._placeholder, id="value")
            with Horizontal(id="modal_actions"):
                yield Button("Cancel", id="cancel")
                yield Button("OK", id="ok", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#value", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#ok")
    def _ok(self) -> None:
        value = self.query_one("#value", Input).value.strip()
        if value or self._allow_empty:
            self.dismiss(value)
        else:
            self.dismiss(None)

    @on(Input.Submitted, "#value")
    def _submit(self) -> None:
        self._ok()


class ConfirmModal(ModalScreen[bool]):
    BINDINGS = [
        Binding("escape", "cancel", "Cancel", priority=True),
        # Enter activates the focused button (Cancel is focused on open, so the
        # default answer is "no"). Non-priority so a focused Button handles it
        # first; this binding is the fallback that also keeps Enter from
        # leaking to the app's own enter bindings while the modal is open.
        Binding("enter", "default", show=False),
        Binding("q", "app.quit", "Quit", show=False, priority=True),
        Binding("left", "focus_cancel", show=False),
        Binding("right", "focus_ok", show=False),
    ]

    def __init__(self, message: str):
        super().__init__()
        self._message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="modal"):
            yield Label(self._message, id="modal_title")
            with Horizontal(id="modal_actions"):
                yield Button("Cancel", id="cancel")
                yield Button("Yes", id="ok", variant="error")

    def on_mount(self) -> None:
        self.query_one("#cancel", Button).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_ok(self) -> None:
        self.dismiss(True)

    def action_default(self) -> None:
        """Enter with no button handling it: activate the focused button.

        Cancel is focused when the modal opens, so a bare Enter answers "no".
        """
        focused = self.focused
        if focused is not None and getattr(focused, "id", None) == "ok":
            self.dismiss(True)
        else:
            self.dismiss(False)

    def action_focus_cancel(self) -> None:
        self.query_one("#cancel", Button).focus()

    def action_focus_ok(self) -> None:
        self.query_one("#ok", Button).focus()

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#ok")
    def _ok(self) -> None:
        self.dismiss(True)


class OptimizeModal(ModalScreen[tuple[bool, int | None, float | None, float] | None]):
    BINDINGS = [
        Binding("escape", "cancel", "Cancel", priority=True),
        Binding("enter", "ok", "Optimize", priority=True),
        Binding("q", "app.quit", "Quit", show=False, priority=True),
    ]

    def __init__(self, message: str):
        super().__init__()
        self._message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="modal"):
            yield Label(self._message, id="modal_title")
            
            # TODO: We can later load defaults from a config file
            yield Checkbox("Unstereo (Stereo -> Mono)", value=True, id="opt_mono")
            yield Checkbox("Downsample to 22.05 kHz", value=False, id="opt_22k")
            yield Checkbox("Downsample to 11.025 kHz", value=False, id="opt_11k")
            yield Checkbox("Time-stretch 2x (with -12.0 pitch correction)", value=False, id="opt_fast")

            with Horizontal(id="modal_actions"):
                yield Button("Cancel", id="cancel")
                yield Button("Optimize", id="ok", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#opt_mono", Checkbox).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_ok(self) -> None:
        self._ok()

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#ok")
    def _ok(self) -> None:
        mono = self.query_one("#opt_mono", Checkbox).value
        opt_22k = self.query_one("#opt_22k", Checkbox).value
        opt_11k = self.query_one("#opt_11k", Checkbox).value
        opt_fast = self.query_one("#opt_fast", Checkbox).value
        
        rate = None
        if opt_11k:
            rate = 11025
        elif opt_22k:
            rate = 22050

        speed = 2.0 if opt_fast else None
        pitch = -12.0 if opt_fast else 0.0

        self.dismiss((mono, rate, speed, pitch))


# All keybindings shown in the help overlay.  Each entry is (key_display, description).
HELP_KEYBINDINGS: list[tuple[str, str]] = [
    # Library navigation (official sample tool keys)
    ("↑ / ↓  (j / k)", "MOVE UP & DOWN WITH KEYBOARD ARROWS"),
    ("← / →  (PgUp / PgDn)", "Switch library tab (KICK..SFX)"),
    ("Home / End", "First / last row in tab"),
    ("Space", "SPACE TO LISTEN (preview current sample on device)"),
    ("Enter", "Rename current sample"),
    ("m", "Toggle multi-select mark on row"),
    ("v", "Select slots by expression (e.g. 1-10, 200)"),
    # Sample operations
    ("u", "Upload: pick audio file(s) into free slots at cursor"),
    ("d", "Download sample (arrow icon in the official tool)"),
    ("x / Del", "Delete sample (X icon) — asks first"),
    ("M / c", "Move / copy current slot (Enter to drop)"),
    ("a", "Assign selected slot to the active pad"),
    ("o / O", "Optimize sample / all stereo samples"),
    ("s", "Squash: fill all empty slots"),
    ("f / F", "Fold / unfold empty slot runs"),
    # Device faceplate (left panel, focus with Tab)
    ("Tab", "Switch focus: library <-> device pads"),
    ("arrows (device)", "Move pad cursor in the active group"),
    ("g / G (device)", "Switch group A-D"),
    ("1-9 (device)", "Show project 1-9 on the faceplate"),
    ("Enter (device)", "Play the pad under the cursor"),
    ("a / x (device)", "Assign selected slot to / clear the pad"),
    ("u (device)", "Upload file(s) and assign to the pad"),
    # View
    ("b", "backup & restore screen (projects, local backup, factory)"),
    ("l", "Toggle log pane"),
    ("Ctrl+R", "Reload inventory from device"),
    ("?", "Show this help overlay"),
    ("q", "Quit"),
]


class HelpModal(ModalScreen[None]):
    """Read-only keybinding reference overlay."""

    DEFAULT_CSS = """
    HelpModal > Vertical {
        width: 72;
        height: auto;
        max-height: 90vh;
        padding: 1 2;
        border: round $accent;
        background: $panel;
    }
    HelpModal #help_title {
        text-style: bold;
        margin-bottom: 1;
    }
    HelpModal ScrollableContainer {
        height: auto;
        max-height: 36;
    }
    HelpModal .help_row {
        height: 1;
    }
    HelpModal .help_key {
        width: 24;
        color: $text;
        text-style: bold;
    }
    HelpModal .help_desc {
        width: 1fr;
        color: $text-muted;
    }
    HelpModal #help_footer {
        margin-top: 1;
        color: $text-muted;
    }
    """

    BINDINGS = [
        Binding("escape", "dismiss_help", "Close", show=False),
        Binding("q", "app.quit", "Quit", show=False, priority=True),
    ]

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Keyboard shortcuts", id="help_title")
            with ScrollableContainer():
                for key, desc in HELP_KEYBINDINGS:
                    with Horizontal(classes="help_row"):
                        yield Static(key, classes="help_key")
                        yield Static(desc, classes="help_desc")
            yield Static("Press Escape to close · q quits the app", id="help_footer")

    def action_dismiss_help(self) -> None:
        self.dismiss(None)
