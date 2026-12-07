"""
tui/tool_widgets.py - widgets for the single-screen "EP sample tool" layout.

Mirrors the official Teenage Engineering EP Sample Tool web app
(https://teenage.engineering/apps/ep-sample-tool): a device faceplate on the
left (LCD with waveform + status line, group buttons A-D, 12 pads, project
button) and the sample library on the right (header with storage meter, paged
slot list, right-edge tab strip), plus a top connection bar and bottom bar.

Sizing is smart: every widget derives its geometry from the space it is given
(see TUIApp.on_resize), assuming a reasonable minimum terminal of 80x24.
"""
from __future__ import annotations

from typing import Any

from rich.text import Text
from textual.containers import Vertical
from textual.widgets import Static

from .waveform_widget import WaveformWidget

#: The official tool's ten library tabs: (label, first slot, last slot).
LIBRARY_TABS: list[tuple[str, int, int]] = [
    ("KICK", 1, 99),
    ("SNARE", 100, 199),
    ("CYMB", 200, 299),
    ("PERC", 300, 399),
    ("BASS", 400, 499),
    ("MELOD", 500, 599),
    ("LOOP", 600, 699),
    ("USER 1", 700, 799),
    ("USER 2", 800, 899),
    ("SFX", 900, 999),
]

#: Device sample memory used for the storage meter (EP-133 K.O. II).
DEVICE_TOTAL_BYTES = 64 * 1024 * 1024

#: Pie-chart glyphs for the storage meter, empty -> full.
_PIE_GLYPHS = ("○", "◔", "◑", "◕", "●")


def fmt_size(size_bytes: int) -> str:
    """Official-tool size format: 1000-based, e.g. 44.0KB / 1.23MB."""
    n = int(size_bytes or 0)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}MB"
    if n >= 1_000:
        return f"{n / 1_000:.1f}KB"
    return f"{n}B"


def fmt_dur(seconds: float) -> str:
    """Official-tool duration format: one decimal + S, e.g. 0.5S."""
    return f"{max(0.0, float(seconds)):.1f}S"


def clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, value))


class LcdWidget(Vertical):
    """The device LCD: mode line, waveform, and the pad status line.

    Like the official tool's SOUND EDIT display: the top line shows the mode,
    the middle shows the current sample's waveform (kept from krate), and the
    bottom line shows ``[A] 5 001 kick 0.5S 44.0KB``.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            Static("MULTI VIEW", id="lcd_mode"),
            WaveformWidget(id="waveform"),
            Static("", id="lcd_status"),
            **kwargs,
        )

    def set_mode(self, mode: str) -> None:
        self.query_one("#lcd_mode", Static).update(mode)

    def set_status(self, text: str) -> None:
        # Wrap in Text so "[A]" is not parsed as Rich markup.
        self.query_one("#lcd_status", Static).update(Text(str(text)))


class GroupsRow(Static):
    """The A B C D group buttons of the device faceplate."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self._active = 0

    def set_active(self, idx: int) -> None:
        self._active = idx % 4
        self.refresh()

    def render(self) -> Text:
        out = Text()
        for i, label in enumerate("ABCD"):
            cell = f" {label} "
            out.append(cell, style="reverse" if i == self._active else "bold")
            if i < 3:
                out.append(" ")
        return out


class LibHead(Static):
    """Sample library header: title, storage pie + used, sound count, TX/RX."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self._used = 0
        self._total = DEVICE_TOTAL_BYTES
        self._count = 0
        self._active = False

    def set_stats(self, used_bytes: int, count: int, total_bytes: int = DEVICE_TOTAL_BYTES, active: bool = False) -> None:
        self._used = int(used_bytes)
        self._count = int(count)
        self._total = int(total_bytes) or DEVICE_TOTAL_BYTES
        self._active = bool(active)
        self.refresh()

    def render(self) -> Text:
        pct = (100 * self._used / self._total) if self._total else 0
        pie = _PIE_GLYPHS[clamp(int(pct // 25), 0, 4)]
        txrx = " ⇅" if self._active else ""
        right = f"{pie} {fmt_size(self._used)}  {self._count:03d}{txrx}"
        width = max(20, self.content_size.width or 40)
        title = "sample library"
        pad = max(1, width - len(title) - len(right))
        return Text(title + " " * pad + right)


class TabsStrip(Static):
    """Right-edge vertical tab strip of the library (KICK..SFX)."""

    can_focus = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self._current = 0

    def set_current(self, idx: int) -> None:
        self._current = idx % len(LIBRARY_TABS)
        self.refresh()

    def render(self) -> Text:
        out = Text()
        for i, (label, _lo, _hi) in enumerate(LIBRARY_TABS):
            style = "reverse" if i == self._current else ""
            out.append(f" {label:<6}", style=style)
            if i < len(LIBRARY_TABS) - 1:
                out.append("\n")
        return out


class BackupPanel(Static):
    """Right-panel content for the official tool's "backup & restore" screen."""

    can_focus = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self._projects: list[int] = []
        self._active: int | None = None
        self._cursor = 0
        self._error: str | None = None

    def set_view(
        self,
        projects: list[int],
        active: int | None,
        cursor: int,
        error: str | None = None,
    ) -> None:
        self._projects = list(projects)
        self._active = active
        self._cursor = cursor
        self._error = error
        self.refresh()

    def render(self) -> Text:
        out = Text()
        out.append("backup & restore\n", style="bold")
        out.append("─" * 20 + "\n")
        if not self._projects:
            out.append("(no projects — press r to load)\n", style="dim")
        for i, p in enumerate(self._projects):
            marker = "●" if p == self._active else " "
            style = "reverse" if i == self._cursor else ("bold yellow" if p == self._active else "")
            out.append(f"{marker} PROJECT {p:02d}\n", style=style)
        if self._error:
            out.append(f"error: {self._error}\n", style="bold red")
        out.append("\n")
        out.append("a activate · d download tar · u upload tar\n", style="dim")
        out.append("r rename · b backup local · R restore local\n", style="dim")
        out.append("F restore factory · esc back", style="dim")
        return out
