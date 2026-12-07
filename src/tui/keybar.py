"""
tui/keybar.py - Bottom key bar for the single-screen "EP sample tool" layout.

Replaces the stock Textual Footer (which lists every active binding and
overflows). KeyBar shows only the primary keys of the active focus pane:

- library focus: listen / rename / mark / upload / download / delete / assign,
- device focus (faceplate pads): move / group / project / play / assign,
- backup & restore screen: back / activate / download / upload.

Secondary bindings live in the `?` Help overlay.

The bar adapts to the available width ("use the free space"): with a wide
terminal every entry is a full `key label` pair, on narrow terminals it falls
back to bare keys and drops trailing entries (lowest priority first).
`? Help` and `q Quit` stay pinned to the right edge.

Designed for a reasonable minimum terminal size of 80x24; below that the bar
still degrades gracefully (bare keys, then truncation) instead of wrapping.
"""
from __future__ import annotations

from dataclasses import dataclass

from rich.cells import cell_len
from rich.text import Text
from textual import events
from textual.widgets import Static


@dataclass(frozen=True)
class KeyEntry:
    """One bar entry. Lower priority = dropped first when space runs out."""

    key: str
    label: str
    priority: int = 2


#: Primary keys shown with the library focused (official sample tool keys).
LIB_KEYS: tuple[KeyEntry, ...] = (
    KeyEntry("space", "Listen", 1),
    KeyEntry("enter", "Rename", 1),
    KeyEntry("m", "Mark", 1),
    KeyEntry("u", "Upload", 1),
    KeyEntry("d", "Down", 1),
    KeyEntry("x", "Del", 1),
    KeyEntry("a", "Assign", 1),
    KeyEntry("tab", "Device", 1),
    KeyEntry("b", "Backup", 2),
)

#: Essential keys shown with the device faceplate focused.
DEV_KEYS: tuple[KeyEntry, ...] = (
    KeyEntry("←↑↓→", "Move", 1),
    KeyEntry("g", "Group", 1),
    KeyEntry("1-9", "Project", 1),
    KeyEntry("enter", "Play", 1),
    KeyEntry("a", "Assign", 1),
    KeyEntry("u", "Upload", 1),
    KeyEntry("x", "Clear", 1),
    KeyEntry("tab", "Lib", 1),
)

#: Keys shown on the backup & restore screen.
BACKUP_KEYS: tuple[KeyEntry, ...] = (
    KeyEntry("a", "Activate", 1),
    KeyEntry("d", "Down tar", 1),
    KeyEntry("u", "Up tar", 1),
    KeyEntry("B", "Backup", 1),
    KeyEntry("R", "Restore", 1),
    KeyEntry("F", "Factory", 1),
    KeyEntry("esc", "Back", 1),
)

#: Always pinned to the right edge of the bar.
PINNED_KEYS: tuple[KeyEntry, ...] = (
    KeyEntry("?", "Help", 0),
    KeyEntry("q", "Quit", 0),
)

#: Fallback width when the widget has not been laid out yet.
_DEFAULT_WIDTH = 80


def _entry_width(entry: KeyEntry, labels: bool) -> int:
    """Rendered width of one entry: ` key ` plus optional ` label`, plus 1 separator."""
    w = cell_len(entry.key) + 2 + 1
    if labels:
        w += 1 + cell_len(entry.label)
    return w


def _plan(entries: tuple[KeyEntry, ...], avail: int, labels: bool) -> list[KeyEntry]:
    """Greedily take entries in priority order while they fit into *avail* cols."""
    order = sorted(range(len(entries)), key=lambda i: (entries[i].priority, i))
    shown: list[KeyEntry] = []
    used = 0
    for i in order:
        w = _entry_width(entries[i], labels)
        if used + w > avail:
            break
        used += w
        shown.append(entries[i])
    return shown


class KeyBar(Static):
    """Single-line, mode-aware key bar docked at the bottom of the screen."""

    DEFAULT_CSS = """
    KeyBar {
        height: 1;
        width: 1fr;
        dock: bottom;
        background: $footer-background;
        color: $footer-foreground;
        scrollbar-size: 0 0;
    }
    KeyBar .keybar-key {
        color: $footer-key-foreground;
        background: $footer-key-background;
        text-style: bold;
    }
    KeyBar .keybar-label {
        color: $footer-description-foreground;
    }
    """

    COMPONENT_CLASSES = {"keybar-key", "keybar-label"}

    can_focus = False

    def __init__(self, **kwargs) -> None:
        super().__init__("", **kwargs)
        self._mode = "library"  # "library" | "device" | "backup"

    def set_mode(self, mode: str) -> None:
        if mode != self._mode:
            self._mode = mode
            self.refresh()

    def on_resize(self, event: events.Resize) -> None:
        self.refresh()

    def render(self) -> Text:
        width = self.content_size.width or self.size.width or _DEFAULT_WIDTH
        if self._mode == "device":
            entries = DEV_KEYS
        elif self._mode == "backup":
            entries = BACKUP_KEYS
        else:
            entries = LIB_KEYS

        key_style = self.get_component_rich_style("keybar-key")
        label_style = self.get_component_rich_style("keybar-label")

        # Pinned right block: keep labels while they fit, else bare keys.
        pinned = list(PINNED_KEYS)
        pinned_labels = sum(_entry_width(e, True) for e in pinned) <= width
        pinned_width = sum(_entry_width(e, pinned_labels) for e in pinned)
        avail = max(10, width - pinned_width)

        # Prefer full labels; if that hides entries, try bare keys instead.
        labels = True
        shown = _plan(entries, avail, labels=True)
        if len(shown) < len(entries):
            compact = _plan(entries, avail, labels=False)
            if len(compact) > len(shown):
                shown = compact
                labels = False

        out = Text()
        for entry in shown:
            out.append(f" {entry.key} ", style=key_style)
            if labels:
                out.append(f" {entry.label}", style=label_style)
            out.append(" ")

        # Pad the middle so the pinned block sits at the right edge.
        pad = width - pinned_width - cell_len(out.plain)
        if pad > 0:
            out.append(" " * pad)
        else:
            out.append(" ")

        for entry in pinned:
            out.append(f" {entry.key} ", style=key_style)
            if pinned_labels:
                out.append(f" {entry.label}", style=label_style)
            out.append(" ")

        # Hard fallback for very narrow terminals: truncate instead of wrap.
        if width > 0 and cell_len(out.plain) > width:
            out.truncate(width - 1)
            out.append("…")
        return out
