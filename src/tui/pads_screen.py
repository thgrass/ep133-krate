"""
tui/pads_screen.py - Device faceplate pad grid for the TUI.

The pad grid is the left panel of the single-screen "EP sample tool" layout:
like the official web tool's device faceplate it shows ONE group (A-D) of
twelve pads at a time, with the key legend on each pad (7 8 9 / 4 5 6 /
1 2 3 / . 0 ⏎), the slot number and the sample name. Data comes from the
device worker via the "pad_map" op (client.read_pad_map); this module only
renders.

The grid is size-aware: the cell width shrinks so the 3x4 grid always fits
the panel width (smart size calculation, minimum terminal 80x24).

Keys (when the grid has focus): arrows move the pad cursor within the group,
g/shift+g cycle group A-D, 1-9 switch project, enter auditions the pad's
sample, a assigns the library's selected slot to the pad under the cursor,
x clears that pad, u picks file(s) to upload+assign, r refreshes the pad
map, esc/tab back to the library.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from rich.cells import cell_len
from rich.console import RenderableType
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.widgets import Static

from core.pads import GROUP_LABELS, KEYPAD_KEYS, PADS_PER_GROUP

_CELL_W_MAX = 24
_CELL_W_MIN = 10
#: Height in lines of the compact 3x4 grid (top border + 4 rows of 2 lines + bottom border).
_GRID_H = 10

#: Key legends as printed on the EP-133 pads (official tool: 7 8 9 / 4 5 6 /
#: 1 2 3 / . 0 ⏎), with the long "enter" legend shortened to ⏎.
KEY_DISPLAY = {**KEYPAD_KEYS, 12: "⏎"}


def _cell_w_for(width: int) -> int:
    """Cell width that makes one group grid (3*w + 6 cols) fit into *width*."""
    if width <= 0:
        return _CELL_W_MAX
    return max(_CELL_W_MIN, min(_CELL_W_MAX, (width - 6) // 3 - 1))


def _fit(text: str, width: int) -> str:
    if cell_len(text) > width:
        out = ""
        used = 0
        for ch in text:
            w = cell_len(ch)
            if used + w > width - 1:
                break
            out += ch
            used += w
        text = out + "…"
    # pad by cells, not chars
    pad = width - cell_len(text)
    return text + " " * max(0, pad)


def _border(left: str, mid: str, right: str, w: int) -> str:
    return "  " + left + (f"{'─' * w}{mid}") * 2 + f"{'─' * w}{right}"


def _cell(
    pad: dict[str, Any] | None,
    pos: int,
    cursor: int,
    slot_names: dict[int, str],
    selected_slots: set[int] | None = None,
    dim: bool = False,
) -> tuple[str, str, str]:
    """Return (head_line, name_line, style) for one pad cell."""
    if pad is None:
        return "", "", ""
    index = int(pad.get("index") or 0)
    slot = pad.get("slot")
    key = KEY_DISPLAY.get(index, KEYPAD_KEYS.get(index, "?"))
    head = f"[{key}] {int(slot):03d}" if slot else f"[{key}] ---"
    selected = bool(slot and selected_slots and int(slot) in selected_slots)
    if selected:
        head = "●" + head
    name = slot_names.get(int(slot), "") if slot else "(empty)"
    if pos == cursor:
        style = "reverse"
    elif selected:
        style = "bold yellow"
    elif not slot:
        style = "dim"
    else:
        style = ""
    if dim and style == "":
        style = "dim"
    return head, name, style


def render_single_group_grid(
    pad_map: dict[str, Any] | None,
    group_idx: int,
    cursor: int,
    slot_names: dict[int, str],
    selected_slots: set[int] | None = None,
    cell_w: int = _CELL_W_MAX,
) -> Text:
    """Render one 3x4 group grid, compact (no row separators): 10 lines tall."""
    out = Text()
    groups = (pad_map or {}).get("groups") or []
    group = groups[group_idx] if group_idx < len(groups) else None
    if not group:
        # No device data: still draw the faceplate with 12 empty pads.
        pads = [{"index": i + 1, "slot": None} for i in range(PADS_PER_GROUP)]
    else:
        pads = group.get("pads") or []
    out.append(_border("┌", "┬", "┐", cell_w) + "\n")
    for row in range(4):
        head = Text("  │")
        name = Text("  │")
        for col in range(3):
            pos = row * 3 + col
            pad = pads[pos] if pos < len(pads) else None
            h, n, style = _cell(pad, pos, cursor, slot_names, selected_slots)
            head.append(_fit(h, cell_w), style=style)
            head.append("│")
            name.append(_fit(n, cell_w), style=style)
            name.append("│")
        out.append_text(head)
        out.append("\n")
        out.append_text(name)
        out.append("\n")
    out.append(_border("└", "┴", "┘", cell_w))
    return out


def render_pad_view(
    view: "PadViewState",
    slots: dict[int, Any],
    selected_slots: set[int] | None,
    width: int,
    height: int,
) -> Text:
    """Render the device faceplate pad area: just the active group's grid."""
    out = Text()
    project = view.project
    if view.loading and not view.pad_map:
        out.append(f"Loading pad map for project {project or '…'}...\n")
    elif view.error and not view.pad_map:
        out.append(f"Error: {view.error}\n", style="bold red")
    cell_w = _cell_w_for(width)
    out.append_text(
        render_single_group_grid(
            view.pad_map,
            view.group_idx,
            view.cursor,
            view.slot_names,
            selected_slots,
            cell_w=cell_w,
        )
    )
    return out


@dataclass
class PadViewState:
    """State of the pad view; rendered into a PadGridWidget by the app."""

    project: int | None = None  # None = active project on device
    projects: list[int] = field(default_factory=list)
    pad_map: dict[str, Any] | None = None
    slot_names: dict[int, str] = field(default_factory=dict)
    group_idx: int = 0  # active group: 0-3 = A-D
    cursor: int = 0  # pad position within the active group: 0-11
    loading: bool = False
    error: str | None = None

    def cursor_pad(self) -> dict[str, Any] | None:
        if not self.pad_map:
            return None
        groups = self.pad_map.get("groups") or []
        if self.group_idx >= len(groups):
            return None
        pads = groups[self.group_idx].get("pads") or []
        if self.cursor >= len(pads):
            return None
        return pads[self.cursor]

    def set_group(self, group_idx: int) -> None:
        self.group_idx = group_idx % len(GROUP_LABELS)
        self.cursor = min(self.cursor, PADS_PER_GROUP - 1)

    def move_left(self) -> None:
        if self.cursor % 3 != 0:
            self.cursor -= 1

    def move_right(self) -> None:
        if self.cursor % 3 != 2:
            self.cursor += 1

    def move_up(self) -> None:
        # One group is shown at a time (like the device faceplate): clamp.
        self.cursor = max(0, self.cursor - 3)

    def move_down(self) -> None:
        self.cursor = min(PADS_PER_GROUP - 1, self.cursor + 3)

    def merged_names(self, worker_names: dict[str, str], slots: dict[int, Any]) -> dict[int, str]:
        """Prefer friendly names already hydrated in the main slot table."""
        names: dict[int, str] = {}
        for k, v in worker_names.items():
            try:
                slot = int(k)
            except (TypeError, ValueError):
                continue
            nm = str(v).strip()
            # generic fs filenames carry no info beyond the slot number
            if not nm or nm.lower().endswith(".pcm") or nm.isdigit():
                nm = f"slot {slot:03d}"
            names[slot] = nm
        if self.pad_map:
            for group in self.pad_map.get("groups", []):
                for pad in group.get("pads", []):
                    slot = pad.get("slot")
                    if not slot:
                        continue
                    slot = int(slot)
                    row = slots.get(slot)
                    if row and row.exists:
                        nm = (row.name or "").strip()
                        if nm and nm != "(empty)" and not nm.lower().endswith(".pcm"):
                            names[slot] = nm
                    if slot not in names or not names[slot]:
                        names[slot] = f"slot {slot:03d}"
        return names

    def render(
        self,
        slots: dict[int, Any],
        selected_slots: set[int] | None = None,
        width: int = 0,
        height: int = 0,
    ) -> Text:
        """Render the tab line (project + groups A-D) plus the group grid(s).

        *width*/*height* are the pane dimensions; 0 means unknown, which
        renders the single active group at full cell width.
        """
        return render_pad_view(self, slots, selected_slots, width, height)


class PadGridWidget(Static):
    """The device faceplate pad grid (left panel, always visible).

    Shows the active group's 12 pads like the official EP sample tool.
    Bindings live on the widget so they win while the grid has focus; they
    route to the app. Rendering is size-aware: the cell width adapts to the
    widget's current content width.
    """

    can_focus = True

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self._view: PadViewState | None = None
        self._slots: dict[int, Any] = {}
        self._selected: set[int] | None = None

    def set_view(
        self,
        view: PadViewState,
        slots: dict[int, Any],
        selected_slots: set[int] | None = None,
    ) -> None:
        self._view = view
        self._slots = slots
        self._selected = selected_slots
        self.refresh()

    def on_resize(self, event: events.Resize) -> None:
        self.refresh()

    def render(self) -> RenderableType:
        if self._view is None:
            return super().render()
        size = self.content_size
        return render_pad_view(self._view, self._slots, self._selected, size.width, size.height)

    BINDINGS = [
        Binding("g", "app.pad_next_group", "Group"),
        Binding("G", "app.pad_prev_group", show=False),
        Binding("left", "app.pad_cursor_left", show=False),
        Binding("right", "app.pad_cursor_right", show=False),
        Binding("up", "app.pad_cursor_up", show=False),
        Binding("down", "app.pad_cursor_down", show=False),
        Binding("enter", "app.pad_audition", "Play pad"),
        Binding("escape", "app.pad_back", "Back", show=False),
        Binding("tab", "app.pad_back", show=False),
        Binding("a", "app.pad_assign_slot", "Assign"),
        Binding("x", "app.pad_clear", "Clear pad", show=False),
        Binding("u", "app.pad_upload", "Upload", show=False),
        Binding("r", "app.pad_refresh", "Refresh", show=False),
    ]
