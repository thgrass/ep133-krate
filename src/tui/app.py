from __future__ import annotations

import re
import time
from queue import Empty, Queue
from typing import Any, Iterable, cast

from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import DataTable, Static, TextArea


class _LogView(TextArea, can_focus=False):
    """Read-only log pane that allows mouse text selection without stealing keyboard focus."""

from . import actions
from .debug_log import DebugLogger
from .file_picker import pick_files
from .dialog_log import DialogLogger
from .keybar import KeyBar
from .pads_screen import PadGridWidget, PadViewState
from core.waveform_store import WaveformStore
from .tool_widgets import (
    LIBRARY_TABS, BackupPanel, GroupsRow, LcdWidget, LibHead, TabsStrip, clamp, fmt_size,
)
from .waveform_widget import WaveformWidget
from core.models import MAX_SAMPLE_RATE
from core.pads import GROUP_LABELS, KEYPAD_KEYS, MAX_PROJECTS
from .selectors import parse_selector
from .state import FoldedRegion, SlotRow, TuiState, build_visible_rows, find_empty_runs
from .ui import ConfirmModal, HelpModal, OptimizeModal, TextInputModal, table_row_values
from .worker import DeviceWorker, WorkerEvent

#: App version shown in the top bar (mirrors pyproject.toml).
APP_VERSION = "0.1.0"

#: Reasonable minimum terminal size; below this the layout degrades gracefully.
MIN_TERMINAL = (80, 24)


class TUIApp(App[None]):
    CSS = """
    #topbar {
        height: 1;
        background: #16202e;
    }
    #topbar_left {
        width: 1fr;
        height: 1;
        padding: 0 1;
        background: transparent;
    }
    #topbar_right {
        width: auto;
        height: 1;
        padding: 0 1;
        background: transparent;
    }
    #main {
        height: 1fr;
    }
    #device {
        width: 38;
        min-width: 36;
        max-width: 56;
    }
    #lcd {
        border: round $accent;
        height: 9;
    }
    #lcd_mode {
        height: 1;
        padding: 0 1;
        color: $text-muted;
    }
    #lcd #waveform {
        border: none;
        padding: 0 1;
        height: 1fr;
    }
    #lcd_status {
        height: 1;
        padding: 0 1;
        overflow: hidden;
    }
    #groups {
        height: 1;
        padding: 0 1;
    }
    #pads {
        height: 10;
        padding: 0;
    }
    #project {
        height: 1;
        padding: 0 1;
    }
    #library {
        width: 1fr;
    }
    #libhead {
        height: 1;
        padding: 0 1;
        background: #16202e;
    }
    #libbody {
        height: 1fr;
    }
    #slots {
        width: 1fr;
        height: 1fr;
    }
    #tabs {
        width: 8;
        height: 1fr;
        padding: 0 0 0 1;
        border-left: solid $boost;
    }
    #backup {
        display: none;
        height: 1fr;
        padding: 0 1;
    }
    #status {
        height: 1;
        background: #16202e;
    }
    #status.active {
        background: #0d3251;
    }
    #status.error {
        background: #3d1515;
    }
    #status_left {
        width: 1fr;
        height: 1;
        padding: 0 1;
        background: transparent;
    }
    #status_right {
        width: auto;
        height: 1;
        padding: 0 1;
        background: transparent;
    }
    #logs {
        height: 10;
        border: round $boost;
    }
    #logs.hidden {
        display: none;
    }
    #modal {
        width: 70;
        height: auto;
        padding: 1 2;
        border: round $accent;
        background: $panel;
    }
    #modal_actions {
        height: auto;
        margin-top: 1;
        align: right middle;
    }
    Button {
        margin-left: 1;
    }
    """

    BINDINGS = [
        Binding("ctrl+r", "refresh", "Reload", show=False),
        Binding("tab", "toggle_focus", "Device", show=False, priority=True),
        Binding("shift+tab", "toggle_focus", show=False, priority=True),
        Binding("enter", "rename", "Rename"),
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("up", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
        Binding("left", "tab_prev", "Tab-", show=False),
        Binding("right", "tab_next", "Tab+", show=False),
        Binding("home", "first_row", show=False),
        Binding("end", "last_row", show=False),
        Binding("pageup", "tab_prev", show=False),
        Binding("pagedown", "tab_next", show=False),
        Binding("space", "audition", "Listen"),
        Binding("p", "audition", "Play", show=False),
        Binding("m", "toggle_select", "Mark", show=False),
        Binding("M", "start_move", "Move", show=False),
        Binding("c", "copy", "Copy", show=False),
        Binding("r", "rename", "Rename", show=False),
        Binding("d", "download", "Down"),
        Binding("x", "delete", "Delete"),
        Binding("backspace", "delete", "Delete", show=False),
        Binding("delete", "delete", "Delete", show=False),
        Binding("u", "upload", "Upload"),
        Binding("a", "assign_to_pad", "Assign", show=False),
        Binding("v", "select_expr", "Select Expr", show=False),
        Binding("f", "toggle_fold", "Fold", show=False),
        Binding("F", "fold_all", "Fold All", show=False),
        Binding("s", "squash", "Squash", show=False),
        Binding("o", "optimize", "Optimize", show=False),
        Binding("O", "optimize_all", "Optimize All", show=False),
        Binding("C", "clean_device", "Clean device", show=False),
        Binding("b", "backup_view", "Backup"),
        Binding("l", "toggle_logs", "Logs", show=False),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("q", "quit", "Quit"),
        Binding("question_mark", "help", "Help", show=False),
    ]

    def __init__(
        self,
        device_name: str | None = None,
        debug: bool = False,
        debug_log: str | None = None,
        dialog_log: str | None = None,
        alt_file_picker: bool = False,
        factory_tar: str | None = None,
    ):
        super().__init__()
        self.device_name = device_name
        self.debug_enabled = bool(debug)
        self.debug_log = debug_log
        self.dialog_log = dialog_log
        self.alt_file_picker = bool(alt_file_picker)
        self.factory_tar = factory_tar

        self.state = TuiState()
        self._request_queue: Queue[actions.WorkerRequest] = Queue()
        self._event_queue: Queue[WorkerEvent] = Queue()
        self._worker: DeviceWorker | None = None
        self._debug_logger: DebugLogger | None = None
        self._dialog_logger: DialogLogger | None = None
        self._col_keys: list = []
        self.moving_src: int | None = None
        self.copying_src: int | None = None
        self._device_online: bool | None = None  # None=unknown, True=online, False=error
        self._waveform_by_slot: dict[int, dict[str, Any]] = {}
        self._waveform_pending: set[int] = set()
        self._waveform_store = WaveformStore()
        self._waveform_precalc_active: bool = False
        self._logs_visible: bool = False  # log pane is an overlay; one screen by default
        self._folded_regions: set[tuple[int, int]] = set()
        self._visible_rows: list[FoldedRegion | SlotRow] = []
        self._log_lines: list[str] = []
        self._progress_current: int = 0
        self._progress_total: int = 0

        # Single-screen "EP sample tool" layout state
        self.focus_pane: str = "library"  # "library" | "device"
        self.tab_idx: int = 0              # active library tab (LIBRARY_TABS)
        self.backup_view: bool = False     # right panel shows backup & restore
        self._backup_cursor: int = 0       # highlighted project row in backup view
        self._assigned_slots: set[int] = set()  # slots assigned in the shown project

        # Playback cursor animation
        self._play_slot: int | None = None
        self._play_start: float = 0.0
        self._play_duration: float = 0.0
        self._play_timer: Any | None = None

        # Activity spinner
        _SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
        self._spinner_frames = _SPINNER_FRAMES
        self._spinner_idx: int = 0
        self._spinner_timer: Any | None = None

        # Device faceplate pad view (left panel, always visible)
        self.pad_view = PadViewState()

    def compose(self) -> ComposeResult:
        # Single screen mirroring the official EP sample tool:
        # top connection bar, device faceplate left, sample library right,
        # status line + key bar at the bottom, log pane as hidden overlay.
        with Horizontal(id="topbar"):
            yield Static(f"EP TOOL  v{APP_VERSION}", id="topbar_left")
            yield Static("USB ⚪ please connect!", id="topbar_right")
        with Horizontal(id="main"):
            with Vertical(id="device"):
                yield LcdWidget(id="lcd")
                yield GroupsRow(id="groups")
                yield PadGridWidget(id="pads")
                yield Static("project 01", id="project")
            with Vertical(id="library"):
                yield LibHead(id="libhead")
                with Horizontal(id="libbody"):
                    yield DataTable(id="slots")
                    yield TabsStrip(id="tabs")
                yield BackupPanel(id="backup")
        with Horizontal(id="status"):
            yield Static("", id="status_left")
            yield Static("", id="status_right")
        yield _LogView("", read_only=True, id="logs", show_line_numbers=False)
        yield KeyBar(id="keybar")

    def on_mount(self) -> None:
        self._init_table()
        self.query_one("#logs", _LogView).add_class("hidden")
        self._debug_logger = DebugLogger(
            enabled=self.debug_enabled,
            output_path=self.debug_log,
        )
        self._dialog_logger = DialogLogger(
            enabled=self.debug_enabled,
            output_path=self.dialog_log,
        )

        self._worker = DeviceWorker(
            device_name=self.device_name,
            request_queue=self._request_queue,
            event_queue=self._event_queue,
            debug_logger=self._debug_logger,
            waveform_cache_checker=self._has_cached_waveform,
        )
        self._worker.start()

        self.set_interval(0.05, self._drain_worker_events)

        self._update_status("IDLE")
        self._update_topbar()
        self._update_libhead()
        if self._debug_logger and self._debug_logger.path:
            self._log(f"Debug capture: {self._debug_logger.path}")
        if self._dialog_logger and self._dialog_logger.path:
            self._log(f"Dialog log: {self._dialog_logger.path}")
        self._queue_request(actions.refresh_inventory())
        self._queue_request(actions.pad_map(None))
        self.query_one("#slots", DataTable).focus()
        self._relayout()

    def on_unmount(self) -> None:
        self._shutdown_worker()

    def _shutdown_worker(self) -> None:
        if self._worker:
            self._worker.submit(actions.stop())
            self._worker.join(timeout=1.0)
            self._worker = None
        if self._debug_logger:
            self._debug_logger.close()
            self._debug_logger = None
        if self._dialog_logger:
            self._dialog_logger.close()
            self._dialog_logger = None

    def _init_table(self) -> None:
        table = self.query_one("#slots", DataTable)
        table.cursor_type = "row"
        self._col_keys: list = []
        self._layout_columns()
        self._refresh_table()

    def _layout_columns(self) -> None:
        """Smart column sizing: fixed official-style columns, name gets the rest."""
        from rich.text import Text
        table = self.query_one("#slots", DataTable)
        table.clear(columns=True)
        # marker, slot, name(flex), duration, size, assigned dot, actions
        fixed = 2 + 4 + 6 + 8 + 1 + 2 + 6  # incl. padding/separators
        table_w = max(20, table.content_size.width or table.size.width or 60)
        name_w = max(8, table_w - fixed)
        self._col_keys = [
            table.add_column(" ", width=2),
            table.add_column("Slot", width=4),
            table.add_column("Name", width=name_w),
            table.add_column(Text("Sec", justify="right"), width=6),
            table.add_column(Text("Size", justify="right"), width=8),
            table.add_column("●", width=1),
            table.add_column("↓x", width=2),
        ]

    def _relayout(self) -> None:
        """Smart size calculations for the single screen (min terminal 80x24).

        Left device panel takes ~45% of the width (clamped), the library tab
        strip hides on narrow terminals, the LCD flexes with the height, and
        the library columns are re-fit.
        """
        try:
            w, h = self.size.width, self.size.height
        except Exception:
            w, h = MIN_TERMINAL
        w = max(MIN_TERMINAL[0], w)
        h = max(MIN_TERMINAL[1], h)
        device_w = clamp(round(w * 0.45), 36, 56)
        self.query_one("#device").styles.width = device_w
        tabs = self.query_one("#tabs", TabsStrip)
        tabs.display = w >= 96
        logs_h = 10 if self._logs_visible else 0
        main_h = max(10, h - 3 - logs_h)  # topbar + status + keybar
        lcd_h = clamp(main_h - 12, 7, 16)  # groups(1) + pads(10) + project(1)
        self.query_one("#lcd", LcdWidget).styles.height = lcd_h
        self._layout_columns()
        self._refresh_table()
        self.query_one("#pads", PadGridWidget).refresh()
        self.query_one("#waveform", WaveformWidget).refresh()

    def _get_visual_row(self, slot: int) -> 'SlotRow':
        from copy import copy
        row = self.state.slots[slot]
        if self.moving_src is not None:
            dst = self.state.selected_slot
            if slot == self.moving_src and dst != self.moving_src:
                v = copy(self.state.slots[dst])
                v.slot = self.moving_src
                return v
            elif slot == dst and dst != self.moving_src:
                v = copy(self.state.slots[self.moving_src])
                v.slot = dst
                return v
        if self.copying_src is not None:
            dst = self.state.selected_slot
            if slot == dst and dst != self.copying_src:
                v = copy(self.state.slots[self.copying_src])
                v.slot = dst
                return v
        return row

    def _refresh_table(self) -> None:
        table = self.query_one("#slots", DataTable)
        prev_scroll_x = float(table.scroll_x)
        prev_scroll_y = float(table.scroll_y)

        table.clear(columns=False)

        # Reconcile folded regions with the current slot state:
        # - Drop folds where any slot in the range now has content.
        # - Expand folds whose empty run grew (e.g. after a deletion) so they
        #   track the full contiguous empty run they now belong to.
        all_runs = {(s, e) for s, e in find_empty_runs(self.state.slots)}
        new_regions: set[tuple[int, int]] = set()
        for (s, e) in self._folded_regions:
            for run_s, run_e in all_runs:
                if run_s <= s and e <= run_e:
                    new_regions.add((run_s, run_e))
                    break
        self._folded_regions = new_regions

        self._visible_rows = self._tab_visible_rows()
        for item in self._visible_rows:
            if isinstance(item, FoldedRegion):
                # Key for a folded region: "fold:<start>-<end>"
                key = f"fold:{item.start_slot}-{item.end_slot}"
                table.add_row(*table_row_values(item), key=key)
            else:
                slot = item.slot
                row = self._get_visual_row(slot)
                selected = slot in self.state.selected_slots
                assigned = slot in self._assigned_slots
                table.add_row(*table_row_values(row, selected, assigned), key=str(slot))

        # Find the table row index for the currently selected slot.
        cursor_row = self._slot_to_table_row(self.state.selected_slot)
        try:
            # Keep cursor on selected slot without forcing viewport jump.
            table.move_cursor(row=cursor_row, column=0, animate=False, scroll=False)
            table.scroll_to(
                x=prev_scroll_x,
                y=prev_scroll_y,
                animate=False,
                immediate=True,
                force=True,
            )
        except Exception:
            pass

    def _tab_range(self) -> tuple[int, int]:
        _label, lo, hi = LIBRARY_TABS[self.tab_idx % len(LIBRARY_TABS)]
        return lo, hi

    def _tab_visible_rows(self) -> list[FoldedRegion | SlotRow]:
        """Visible rows restricted to the active library tab's slot range."""
        lo, hi = self._tab_range()
        rows: list[FoldedRegion | SlotRow] = []
        for item in build_visible_rows(self.state.slots, self._folded_regions):
            if isinstance(item, FoldedRegion):
                if item.end_slot < lo or item.start_slot > hi:
                    continue
            elif not (lo <= item.slot <= hi):
                continue
            rows.append(item)
        return rows

    def _slot_to_table_row(self, slot: int) -> int:
        """Return the DataTable row index for *slot*, or the closest available row."""
        for i, item in enumerate(self._visible_rows):
            if isinstance(item, SlotRow) and item.slot == slot:
                return i
            if isinstance(item, FoldedRegion) and item.start_slot <= slot <= item.end_slot:
                return i
        return max(0, min(len(self._visible_rows) - 1, slot - 1))

    def _update_table_rows(self, slot_nums: Iterable[int]) -> None:
        # When folds are active the table may not have a 1:1 row-per-slot mapping,
        # so fall back to a full rebuild rather than cell-level patching.
        if self._folded_regions:
            self._refresh_table()
            return
        table = self.query_one("#slots", DataTable)
        lo, hi = self._tab_range()
        for slot in slot_nums:
            if slot not in self.state.slots:
                continue
            if not (lo <= slot <= hi):
                continue  # row lives on another library tab
            row = self._get_visual_row(slot)
            selected = slot in self.state.selected_slots
            assigned = slot in self._assigned_slots
            values = table_row_values(row, selected, assigned)
            try:
                for col_idx, val in enumerate(values):
                    table.update_cell(str(slot), self._col_keys[col_idx], val)
            except Exception:
                pass  # Row not on this tab / removed by fold/rebuild

    def _update_selection_display(self, prev_selected: set[int]) -> None:
        """Update the selection marker column only for rows whose state changed."""
        if self._folded_regions:
            # Selection markers may be hidden inside folded regions; full rebuild required.
            self._refresh_table()
            return
        table = self.query_one("#slots", DataTable)
        for slot in prev_selected.symmetric_difference(self.state.selected_slots):
            marker = "●" if slot in self.state.selected_slots else " "
            try:
                table.update_cell(str(slot), self._col_keys[0], marker)
            except Exception:
                pass

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if self.focus_pane != "library":
            return
        old_slot = self.state.selected_slot
        # Map DataTable row index back to a slot number.
        table_row_idx = event.cursor_row
        if 0 <= table_row_idx < len(self._visible_rows):
            item = self._visible_rows[table_row_idx]
            if isinstance(item, SlotRow):
                self.state.selected_slot = item.slot
            elif isinstance(item, FoldedRegion):
                self.state.selected_slot = item.start_slot
        else:
            self.state.selected_slot = table_row_idx + 1

        if self.moving_src is not None:
            # Re-render old and new position to reflect visual swap
            self._update_table_rows([self.moving_src, old_slot, self.state.selected_slot])
            self._update_status("Move mode (Esc to cancel, Enter to drop)")

        if self.copying_src is not None:
            self._update_table_rows([self.copying_src, old_slot, self.state.selected_slot])
            self._update_status("Copy mode (Esc to cancel, Enter to paste)")

        self._update_details(self.state.selected_slot)
        # Don't queue waveform downloads during move/copy preview — the worker
        # is single-threaded and a queued waveform download would delay the
        # move/copy operation that follows.
        if self.moving_src is None and self.copying_src is None:
            self._ensure_waveform(self.state.selected_slot)
        else:
            self._update_waveform(self.state.selected_slot)

    def on_resize(self, event: events.Resize | None = None) -> None:
        self._relayout()

    def on_key(self, event: events.Key) -> None:
        # Backup & restore screen: route its keys before any app bindings.
        if (
            self.backup_view
            and len(self.screen_stack) == 1
            and event.key in {"a", "d", "u", "r", "enter", "B", "R", "F"}
        ):
            action = {
                "a": "backup_activate", "enter": "backup_activate",
                "d": "backup_download", "u": "backup_upload", "r": "backup_rename",
                "B": "backup_local", "R": "backup_restore_local", "F": "backup_factory",
            }[event.key]
            getattr(self, f"action_{action}")()
            event.stop()
            event.prevent_default()
            return
        # With the device faceplate focused, 1-9 switch the project shown.
        if (
            self.focus_pane == "device"
            and len(self.screen_stack) == 1
            and event.key in {str(d) for d in range(1, MAX_PROJECTS + 1)}
        ):
            self.pad_view.project = int(event.key)
            self.pad_view.cursor = 0
            self._pad_request()
            event.stop()
            event.prevent_default()
            return
        if event.key not in {"up", "down", "enter", "left", "right", "home", "end"}:
            return
        # Don't intercept keys when a modal is active
        if len(self.screen_stack) > 1:
            return
        if self.focus_pane != "library":
            return  # device panel widget bindings handle its keys
        try:
            table = self.query_one("#slots", DataTable)
        except Exception:
            return
        if self.focused is not table:
            return
        if event.key == "enter":
            if self.moving_src is not None or self.copying_src is not None:
                self.action_view_details()
            else:
                self.action_rename()
        elif event.key == "up":
            self.action_cursor_up()
        elif event.key == "down":
            self.action_cursor_down()
        elif event.key == "left":
            self.action_tab_prev()
        elif event.key == "right":
            self.action_tab_next()
        elif event.key == "home":
            self.action_first_row()
        elif event.key == "end":
            self.action_last_row()
        event.stop()
        event.prevent_default()

    def _current_slot(self) -> int:
        if self.focus_pane == "device":
            pad = self.pad_view.cursor_pad()
            if pad and pad.get("slot"):
                return int(pad["slot"])
            return max(1, self.state.selected_slot)
        if self._folded_regions:
            # When folds are active the table row index no longer equals slot - 1.
            # Use the state's authoritative selected_slot instead.
            return max(1, self.state.selected_slot)
        table = self.query_one("#slots", DataTable)
        try:
            row = int(table.cursor_row)
        except Exception:
            row = self.state.selected_slot - 1
        # Map through visible rows (tab range + folds)
        if 0 <= row < len(self._visible_rows):
            item = self._visible_rows[row]
            if isinstance(item, SlotRow):
                return item.slot
            return item.start_slot
        return max(1, row + 1)

    def _queue_request(self, request: actions.WorkerRequest) -> None:
        op_label = self._human_op_label(request.op)
        if self.state.busy:
            self._log(f"Queued: {op_label} (waiting for current operation)")
        else:
            self.state.set_busy(True, f"Running {op_label}...")
            self._update_status(self.state.status)
        if self._worker:
            self._worker.submit(request)

    def _drain_worker_events(self) -> None:
        while True:
            try:
                event = self._event_queue.get_nowait()
            except Empty:
                break
            self._handle_event(event)

    def _handle_event(self, event: WorkerEvent) -> None:
        kind = event.kind
        payload = event.payload

        if kind == "pad_map":
            self._on_pad_map(cast(dict, payload))
            return

        if kind == "project_activated":
            self._pad_render()
            self._update_backup_panel()
            return

        if kind == "busy":
            if str(payload.get("op", "")) == "waveform":
                self._waveform_precalc_active = True
                self._update_status(self.state.status)
                return
            op = self._human_op_label(str(payload.get("op", "operation")))
            self.state.set_busy(True, f"Running {op}...")
            self._update_status(self.state.status)
            return

        if kind == "idle":
            if str(payload.get("op", "")) == "waveform":
                self._waveform_precalc_active = False
                self._update_status(self.state.status)
                return
            self.state.set_busy(False, "IDLE")
            self._progress_current = 0
            self._progress_total = 0
            # Keep the last OK/Error result visible instead of a bare IDLE.
            self._update_status(self.state.last_result or "IDLE")
            return

        if kind == "inventory":
            self._device_online = True
            sounds = cast(dict[int, dict], payload.get("sounds", {}))
            self._waveform_by_slot.clear()
            self._waveform_pending.clear()
            self.state.apply_inventory(sounds)
            self._update_table_rows(self.state.slots.keys())
            used = len(sounds)
            self._log(f"Inventory refreshed: {used} used slots")
            self._update_details(self.state.selected_slot)
            self._update_waveform(self.state.selected_slot)
            self._update_status(self.state.status)
            return

        if kind == "inventory_enriched":
            updates = cast(dict[int, dict], payload.get("updates", {}))
            if updates:
                self.state.apply_inventory_updates(updates)
                self._update_table_rows(updates.keys())
                self._update_details(self.state.selected_slot)
                self._update_waveform(self.state.selected_slot)
            return

        if kind == "slot_removed":
            slot = int(payload.get("slot") or 0)
            if slot:
                self._invalidate_waveform(slot)
                self.state.clear_slot(slot)
                self._update_table_rows([slot])
                if slot == self.state.selected_slot:
                    self._update_details(slot)
                    self._update_waveform(slot)
            return

        if kind == "details":
            slot = int(payload.get("slot") or self.state.selected_slot)
            details = cast(dict, payload.get("details", {}))
            preload = bool(payload.get("preload", False))
            self.state.apply_slot_details(slot, details)
            if preload:
                self._load_cached_waveform(slot)
                if slot == self.state.selected_slot:
                    self._update_details(slot)
                    self._update_waveform(slot)
                return
            self._invalidate_waveform(slot)
            self._update_table_rows([slot])
            self._update_details(slot)
            self._ensure_waveform(slot)
            self._log(f"Loaded details for slot {slot:03d}")
            return

        if kind == "slot_refresh":
            self._device_online = True
            slot = int(payload.get("slot") or self.state.selected_slot)
            details = cast(dict, payload.get("details", {}))
            self.state.apply_slot_details(slot, details)
            self._invalidate_waveform(slot)
            self._update_table_rows([slot])
            if slot == self.state.selected_slot:
                self._update_details(slot)
                self._update_waveform(slot)
            return

        if kind == "waveform_cancelled":
            slot = int(payload["slot"])
            self._waveform_pending.discard(slot)
            if slot == self.state.selected_slot:
                self._update_waveform(slot)
            return

        if kind == "waveform":
            self._device_online = True
            slot = int(payload.get("slot") or self.state.selected_slot)
            self._waveform_pending.discard(slot)
            bins = payload.get("bins")
            fp = payload.get("fp") if isinstance(payload.get("fp"), dict) else None
            if isinstance(bins, dict) and WaveformStore.is_valid_bins(bins):
                self._waveform_by_slot[slot] = bins
                sig = _waveform_signature(slot, self.state.slots)
                if sig is not None:
                    self._waveform_store.set_for_slot(slot, sig, bins, fingerprint=fp)
                    if fp and isinstance(fp.get("sha256"), str):
                        self._waveform_store.set_fingerprint(
                            str(fp.get("sha256")),
                            {
                                **fp,
                                "slot": int(slot),
                                "name": str(self.state.slots.get(slot).name if self.state.slots.get(slot) else ""),
                                "size_bytes": int(self.state.slots.get(slot).size_bytes if self.state.slots.get(slot) else 0),
                                "bins": bins,
                            },
                        )
            else:
                self._waveform_by_slot.pop(slot, None)
            if slot == self.state.selected_slot:
                self._update_waveform(slot)
            return

        if kind == "audition_started":
            slot = int(payload.get("slot") or 0)
            duration_s = float(payload.get("duration_s") or 0.0)
            if slot and duration_s > 0:
                self._start_playback_animation(slot, duration_s)
            return

        if kind == "success":
            self._device_online = True
            msg = str(payload.get("message", ""))
            self._log(f"OK: {msg}")
            self.state.last_result = f"OK: {msg}"
            if not self.state.busy:
                self._update_status(self.state.last_result)
            return

        if kind == "error":
            self._device_online = False
            self.state.set_busy(False, "Error")
            msg = str(payload.get("message", "Unknown error"))
            self.state.last_error = msg
            self.state.last_result = f"Error: {msg}"
            self._log(f"ERROR: {msg}")
            self.pad_view.loading = False
            self.pad_view.error = msg
            self._pad_render()
            self._update_status(f"Error: {msg}")
            return

        if kind == "progress":
            msg = str(payload.get("message", "")).strip()
            current = payload.get("current")
            total = payload.get("total")
            if isinstance(current, int) and isinstance(total, int) and total > 0:
                self._progress_current = current
                self._progress_total = total
            if msg:
                self.state.set_busy(True, msg)
                self._update_status(msg)
            return

        if kind == "op_timing":
            if str(payload.get("op", "")) == "waveform":
                return
            op = self._human_op_label(str(payload.get("op", "operation")))
            total_s = float(payload.get("total_s") or 0.0)
            p50_s = float(payload.get("p50_s") or 0.0)
            p95_s = float(payload.get("p95_s") or 0.0)
            count = int(payload.get("count") or 0)
            self._log(
                f"Timing: {op} took {total_s:.2f}s (p50 {p50_s:.2f}s, p95 {p95_s:.2f}s, n={count})"
            )
            phases = cast(dict, payload.get("phases") or {})
            if phases:
                phase_str = ", ".join(
                    f"{k}={v:.3f}s"
                    for k, v in sorted(phases.items(), key=lambda kv: -kv[1])
                )
                self._log(f"  phases: {phase_str}")
            return

        if kind == "log":
            message = str(payload.get("message", ""))
            if message:
                self._log(message)
            return

        if kind == "trace" and self.debug_enabled:
            trace = cast(dict, payload.get("trace", {}))
            message = self._format_trace_message(trace)
            if message:
                self._log(message)

    _DEVICE_ACTIONS = frozenset({
        "download", "upload", "copy", "start_move", "rename",
        "squash", "optimize", "optimize_all", "delete", "audition", "refresh",
        "backup_all", "restore_all", "clean_device",
        "assign_to_pad", "pad_upload", "pad_clear", "pad_audition", "pad_map",
        "backup_activate", "backup_download", "backup_upload", "backup_rename",
    })

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # Quit must always work (even with a modal open), so the pinned
        # `q Quit` in the key bar is never a dead key.
        if action == "quit":
            return True
        if len(self.screen_stack) > 1:
            return False
        if self.backup_view and action not in {
            "quit", "cancel", "backup_view", "cursor_up", "cursor_down",
            "toggle_logs", "help", "refresh", "toggle_focus",
        }:
            return False
        if self.state.busy and action in self._DEVICE_ACTIONS:
            msg = "Busy — wait for current operation to finish"
            self._log(msg)
            self.state.set_busy(True, msg)
            self._update_status(msg)
            return False
        return True

    def action_cancel(self) -> None:
        if self.backup_view:
            self.action_backup_view()
        elif self.copying_src is not None:
            self.action_cancel_copy()
        elif self.moving_src is not None:
            self.action_cancel_move()
        elif self.focus_pane == "device":
            self.action_toggle_focus()
        elif self.state.selected_slots:
            prev = set(self.state.selected_slots)
            self.state.selected_slots.clear()
            self._update_selection_display(prev)
            self._update_status(self.state.status)

    def _lcd_slot(self) -> int:
        """Slot shown on the device LCD: the active pad's sample if assigned,
        otherwise the library's selected row (official tool shows the active
        pad's sample in SOUND EDIT)."""
        pad = self.pad_view.cursor_pad()
        if pad and pad.get("slot"):
            return int(pad["slot"])
        return max(1, self.state.selected_slot)

    def _update_details(self, slot: int) -> None:
        """Update the LCD status line: [A] 5 001 kick 0.5S 44.0KB (official style)."""
        slot = max(1, min(slot, len(self.state.slots)))
        if self.focus_pane == "library":
            self.state.selected_slot = slot
        row = self.state.slots[slot]
        details = self.state.details_by_slot.get(slot)
        lcd = self.query_one("#lcd", LcdWidget)
        mode = "SOUND EDIT" if details else "MULTI VIEW"
        lcd.set_mode(mode)
        g = GROUP_LABELS[self.pad_view.group_idx] if self.pad_view.group_idx < len(GROUP_LABELS) else "A"
        key = KEYPAD_KEYS.get(self.pad_view.cursor + 1, "?")
        if row.exists:
            sr = row.samplerate or MAX_SAMPLE_RATE
            ch = max(row.channels, 1)
            dur = row.size_bytes / (sr * ch * 2) if row.size_bytes else 0.0
            from .tool_widgets import fmt_dur
            status = f"[{g}] {key} {slot:03d} {row.name} {fmt_dur(dur)} {fmt_size(row.size_bytes)}"
        else:
            status = f"[{g}] {key} {slot:03d} (empty)"
        lcd.set_status(status)
        proj = self.pad_view.project or 1
        self.query_one("#project", Static).update(f"project {proj:02d} ▾")

    def _start_spinner(self) -> None:
        if self._spinner_timer is None:
            self._spinner_idx = 0
            self._spinner_timer = self.set_interval(1 / 12, self._on_spinner_tick)

    def _stop_spinner(self) -> None:
        if self._spinner_timer is not None:
            self._spinner_timer.stop()
            self._spinner_timer = None

    def _on_spinner_tick(self) -> None:
        self._spinner_idx = (self._spinner_idx + 1) % len(self._spinner_frames)
        self._update_status(self.state.status)

    def _update_status(self, state_text: str) -> None:
        is_active = self.state.busy or self.moving_src is not None or self.copying_src is not None

        if self.state.busy:
            frame = self._spinner_frames[self._spinner_idx % len(self._spinner_frames)]
            circle = f"[bold yellow]{frame}[/]"
            if self._spinner_timer is None:
                self._start_spinner()
        else:
            if self._spinner_timer is not None:
                self._stop_spinner()
            if self._device_online is True:
                circle = "🟢"
            elif self._device_online is False:
                circle = "🔴"
            else:
                circle = "⚪"

        n_sel = len(self.state.selected_slots)
        sel_suffix = f"  {n_sel} selected" if n_sel else ""
        n_folds = len(self._folded_regions)
        fold_suffix = f"  [{n_folds} folded]" if n_folds else ""
        logs_suffix = "" if self._logs_visible else "  logs:hidden"
        wf_suffix = "  ⟳ waveforms" if self._waveform_precalc_active and not is_active else ""
        debug_suffix = ""
        if self._debug_logger and self._debug_logger.path:
            debug_suffix = f"  debug={self._debug_logger.path.name}"
        tab_label, tab_lo, tab_hi = LIBRARY_TABS[self.tab_idx % len(LIBRARY_TABS)]
        tab_suffix = f"  [{tab_label} {tab_lo:03d}-{tab_hi:03d}]"

        progress_bar = ""
        if self.state.busy and self._progress_total > 2:
            progress_bar = f"  {_render_progress_bar(self._progress_current, self._progress_total)}"

        left = f"{state_text}{progress_bar}{sel_suffix}{tab_suffix}{fold_suffix}{logs_suffix}{debug_suffix}{wf_suffix}"
        right = f"{self.device_name or 'EP-133'} {circle}"

        from textual.css.query import NoMatches
        try:
            self.query_one("#status_left", Static).update(left)
            self.query_one("#status_right", Static).update(right)

            status_bar = self.query_one("#status")
            status_bar.remove_class("active", "error")
            if is_active:
                status_bar.add_class("active")
            elif self._device_online is False:
                status_bar.add_class("error")
        except NoMatches:
            pass
        self._update_topbar()
        self._update_libhead()

    def _update_topbar(self) -> None:
        """Top connection bar: EP TOOL version left, USB status right."""
        from textual.css.query import NoMatches
        try:
            if self._device_online is True:
                usb = f"USB 🟢 {self.device_name or 'EP-133'}"
            elif self._device_online is False:
                usb = f"USB 🔴 {self.device_name or 'EP-133'}"
            else:
                usb = "USB ⚪ please connect!"
            if self.state.busy:
                usb += " ⇅"
            self.query_one("#topbar_right", Static).update(usb)
        except NoMatches:
            pass

    def _update_libhead(self) -> None:
        """Library header: sample library + storage pie + used + count + TX/RX."""
        from textual.css.query import NoMatches
        try:
            total_bytes = sum(row.size_bytes for row in self.state.slots.values() if row.exists)
            used = sum(1 for row in self.state.slots.values() if row.exists)
            self.query_one("#libhead", LibHead).set_stats(
                total_bytes, used, active=self.state.busy or self._waveform_precalc_active
            )
        except NoMatches:
            pass

    def _log(self, line: str) -> None:
        self._log_lines.append(line)
        ta = self.query_one("#logs", _LogView)
        ta.load_text("\n".join(self._log_lines))
        ta.move_cursor(ta.document.end, select=False)
        if self._dialog_logger:
            self._dialog_logger.record(line)

    def _human_op_label(self, op: str) -> str:
        key = op.strip().lower().replace(" ", "_")
        labels = {
            "refresh_inventory": "refresh inventory",
            "fetch_details": "load details",
            "download": "download",
            "upload": "upload",
            "copy": "copy",
            "move": "move",
            "rename": "rename",
            "delete": "delete",
            "bulk_delete": "delete",
            "batch_upload": "upload",
            "pad_map": "load pad map",
            "activate_project": "activate project",
            "backup_all": "backup entire device",
            "restore_all": "restore entire device",
            "squash": "squash",
            "optimize": "optimize",
            "optimize_all": "optimize",
            "stop": "stop",
        }
        return labels.get(key, op)

    def _format_trace_message(self, trace: dict) -> str | None:
        op = str(trace.get("op") or "").upper()
        if not op:
            return None

        # Chunk-level protocol chatter is noisy and not useful in the dialog pane.
        if op in {"GET_DATA", "PUT_DATA"}:
            return None

        direction = str(trace.get("dir") or "").upper()
        slot = self._trace_slot(trace)
        status = trace.get("status")
        status_suffix = ""
        if isinstance(status, int) and status != 0:
            status_suffix = f" (status 0x{status:02X})"

        slot_text = ""
        if slot is not None:
            slot_text = f" for slot {slot:03d}"
            friendly = self._friendly_slot_name(slot)
            if friendly:
                slot_text += f' "{friendly}"'

        node = trace.get("node")
        node_text = f" (node {int(node)})" if isinstance(node, int) else ""

        if op == "LIST":
            return "Debug: requesting sample list"
        if op == "LIST_RSP":
            return f"Debug: sample list received{status_suffix}"
        if op == "GET_INIT":
            return f"Debug: download requested{slot_text}"
        if op == "GET_INIT_RSP":
            return f"Debug: download ready{slot_text}{status_suffix}"
        if op == "PUT_INIT":
            return f"Debug: upload start{slot_text}"
        if op == "VERIFY":
            return f"Debug: verify upload{slot_text}{status_suffix}"
        if op == "META_GET":
            return f"Debug: metadata read{slot_text}{node_text}"
        if op == "META_SET":
            return f"Debug: metadata update{slot_text}{node_text}{status_suffix}"
        if op == "DELETE":
            return f"Debug: delete requested{slot_text}"

        # Keep unknown protocol events available in debug mode, but concise.
        dir_prefix = "sent" if direction == "TX" else "received" if direction == "RX" else "event"
        return f"Debug: {dir_prefix} {op}{slot_text}{status_suffix}"

    def _trace_slot(self, trace: dict) -> int | None:
        slot = trace.get("slot")
        if isinstance(slot, int):
            return slot
        name = str(trace.get("name") or "")
        m = re.match(r"^(\d{1,3})\.pcm$", name, flags=re.IGNORECASE)
        if m:
            try:
                return int(m.group(1))
            except Exception:
                return None
        return None

    def _friendly_slot_name(self, slot: int) -> str:
        row = self.state.slots.get(slot)
        if not row or not row.exists:
            return ""
        friendly = row.name.strip()
        if not friendly:
            return ""
        if friendly.lower() == f"{slot:03d}.pcm":
            return ""
        return friendly

    def _invalidate_waveform(self, slot: int) -> None:
        self._waveform_by_slot.pop(int(slot), None)
        self._waveform_pending.discard(int(slot))

    def _load_cached_waveform(self, slot: int) -> bool:
        slot = int(slot)
        if slot in self._waveform_by_slot:
            return True
        sig = _waveform_signature(slot, self.state.slots)
        if sig is None:
            return False
        cached = self._waveform_store.get_for_slot(slot, sig)
        if isinstance(cached, dict) and WaveformStore.is_valid_bins(cached):
            self._waveform_by_slot[slot] = cached
            return True
        return False

    def _has_cached_waveform(self, slot: int) -> bool:
        """Return True if valid waveform bins are already available for *slot*.

        Used as a cache-checker callback by DeviceWorker to skip MIDI traffic
        during precalc when the cache already holds valid data.
        """
        slot = int(slot)
        if slot in self._waveform_by_slot:
            bins = self._waveform_by_slot[slot]
            if WaveformStore.is_valid_bins(bins):
                return True
        sig = _waveform_signature(slot, self.state.slots)
        if sig is None:
            return False
        cached = self._waveform_store.get_for_slot(slot, sig)
        return isinstance(cached, dict) and WaveformStore.is_valid_bins(cached)

    def _ensure_waveform(self, slot: int) -> None:
        slot = int(slot)
        row = self.state.slots.get(slot)
        if not row or not row.exists:
            return
        if slot in self._waveform_by_slot or slot in self._waveform_pending:
            if slot == self.state.selected_slot:
                self._update_waveform(slot)
            return

        if self._load_cached_waveform(slot):
            if slot == self.state.selected_slot:
                self._update_waveform(slot)
            return

        self._waveform_pending.add(slot)
        if self._worker:
            self._worker.submit(actions.waveform(slot, width=320, height=24))
        if slot == self.state.selected_slot:
            self._update_waveform(slot)

    def _update_waveform(self, slot: int) -> None:
        widget = self.query_one("#waveform", WaveformWidget)
        row = self.state.slots.get(slot)
        if not row or not row.exists:
            widget.set_empty()
        elif slot in self._waveform_pending:
            widget.set_pending(slot)
        elif slot in self._waveform_by_slot:
            widget.set_bins(slot, self._waveform_by_slot[slot])
        else:
            widget.set_not_loaded(slot)

    def _start_playback_animation(self, slot: int, duration_s: float) -> None:
        self._stop_playback_animation()
        self._play_slot = slot
        self._play_start = time.monotonic()
        self._play_duration = duration_s
        self._play_timer = self.set_interval(1 / 60, self._on_playback_tick)

    def _stop_playback_animation(self) -> None:
        if self._play_timer is not None:
            self._play_timer.stop()
            self._play_timer = None
        try:
            widget = self.query_one("#waveform", WaveformWidget)
            widget.clear_cursor()
        except Exception:
            pass
        self._play_slot = None

    def _on_playback_tick(self) -> None:
        if self._play_slot is None or self._play_duration <= 0:
            self._stop_playback_animation()
            return
        elapsed = time.monotonic() - self._play_start
        fraction = elapsed / self._play_duration
        if fraction >= 1.0:
            self._stop_playback_animation()
            return
        if self._play_slot == self.state.selected_slot:
            try:
                widget = self.query_one("#waveform", WaveformWidget)
                widget.set_cursor(fraction)
            except Exception:
                pass

    def _with_friendly_trace_name(self, line: str, trace: dict) -> str:
        slot = trace.get("slot")
        raw_name = str(trace.get("name") or "")
        if slot is None and raw_name:
            m = re.match(r"^(\d{1,3})\.pcm$", raw_name, flags=re.IGNORECASE)
            if m:
                slot = int(m.group(1))
        if slot is None:
            return line
        row = self.state.slots.get(int(slot))
        if not row or not row.exists:
            return line
        friendly = row.name.strip()
        if not friendly:
            return line
        if raw_name and friendly.lower() == raw_name.lower():
            return line
        if raw_name and raw_name.lower().endswith(".pcm"):
            return f'{line} label="{friendly}"'
        return line

    def action_refresh(self) -> None:
        self._queue_request(actions.refresh_inventory())

    # --- pad view (replaces the slot table; everything else stays) ---

    # --- device faceplate (left panel, always visible) ---

    def action_toggle_focus(self) -> None:
        """Tab: switch focus between the sample library and the device pads."""
        if self.backup_view:
            return
        self.focus_pane = "device" if self.focus_pane == "library" else "library"
        if self.focus_pane == "device":
            self.query_one("#pads", PadGridWidget).focus()
        else:
            self.query_one("#slots", DataTable).focus()
        self.query_one("#keybar", KeyBar).set_mode(self.focus_pane)
        self.refresh_bindings()
        self._update_status(self.state.status)

    def _pad_request(self) -> None:
        self.pad_view.loading = True
        self.pad_view.error = None
        self._pad_render()
        self._queue_request(actions.pad_map(self.pad_view.project))

    def _pad_render(self) -> None:
        self.query_one("#pads", PadGridWidget).set_view(
            self.pad_view, self.state.slots, self.state.selected_slots
        )
        self.query_one("#groups", GroupsRow).set_active(self.pad_view.group_idx)
        self.query_one("#tabs", TabsStrip).set_current(self.tab_idx)
        proj = self.pad_view.project or 1
        self.query_one("#project", Static).update(f"project {proj:02d} ▾")
        self._update_status(self.state.status)

    def _pad_sync_lcd(self) -> None:
        """LCD shows the active pad's sample (SOUND EDIT), like the official tool."""
        slot = self._lcd_slot()
        self._update_details(slot)
        self._ensure_waveform(slot)

    def _on_pad_map(self, payload: dict[str, Any]) -> None:
        pv = self.pad_view
        pv.loading = False
        pv.error = None
        pv.project = int(payload.get("project") or pv.project or 1)
        pv.projects = [int(p) for p in payload.get("projects") or []]
        pv.pad_map = payload.get("pad_map") or {}
        pv.slot_names = pv.merged_names(payload.get("slot_names") or {}, self.state.slots)
        if pv.group_idx >= len(GROUP_LABELS):
            pv.group_idx = 0
        # orange dots in the library = slots assigned in the shown project
        self._assigned_slots = {
            int(p.get("slot"))
            for g in (pv.pad_map.get("groups") or [])
            for p in (g.get("pads") or [])
            if p.get("slot")
        }
        self._pad_render()
        self._pad_sync_lcd()
        self._update_table_rows(self._assigned_slots)
        self._update_backup_panel()

    def _pad_after_move(self) -> None:
        self._pad_render()
        self._pad_sync_lcd()

    def action_pad_next_group(self) -> None:
        self.pad_view.set_group(self.pad_view.group_idx + 1)
        self._pad_after_move()

    def action_pad_prev_group(self) -> None:
        self.pad_view.set_group(self.pad_view.group_idx - 1)
        self._pad_after_move()

    def action_pad_cursor_left(self) -> None:
        self.pad_view.move_left()
        self._pad_after_move()

    def action_pad_cursor_right(self) -> None:
        self.pad_view.move_right()
        self._pad_after_move()

    def action_pad_cursor_up(self) -> None:
        self.pad_view.move_up()
        self._pad_after_move()

    def action_pad_cursor_down(self) -> None:
        self.pad_view.move_down()
        self._pad_after_move()

    def action_pad_back(self) -> None:
        if self.focus_pane == "device":
            self.action_toggle_focus()

    def action_pad_refresh(self) -> None:
        self._pad_request()

    def action_pad_audition(self) -> None:
        """Enter on the faceplate: play the pad under the cursor."""
        pad = self.pad_view.cursor_pad()
        slot = int(pad.get("slot") or 0) if pad else 0
        if not slot:
            return
        row = self.state.slots.get(slot)
        sr = (row.samplerate if row else 0) or MAX_SAMPLE_RATE
        ch = max(row.channels, 1) if row else 1
        duration_s = row.size_bytes / (sr * ch * 2) if row and row.size_bytes > 0 else 0.0
        duration_s = self._perceptual_duration(slot, duration_s)
        self._queue_request(actions.audition(slot, duration_s=duration_s))

    @work
    async def action_pad_upload(self) -> None:
        """u on the faceplate: pick file(s), upload to free slots, assign the
        first to the pad under the cursor (official: drop files on a pad)."""
        files = await pick_files(self, force_modal=self.alt_file_picker)
        if not files:
            return
        project = int(self.pad_view.project or 0)
        if not project:
            self._log("No project shown — press 1-9 to pick one first")
            return
        cursor_slot = self._current_slot()
        free = [s for s in range(cursor_slot, 1000) if not self.state.slots.get(s, SlotRow(s)).exists]
        if not free:
            self._log(f"No free slots from slot {cursor_slot:03d}")
            return
        if len(free) < len(files):
            self._log(f"Not enough free slots: need {len(files)}, found {len(free)} from slot {cursor_slot:03d}")
            files = files[: len(free)]
        pairs = list(zip(files, free))
        self._queue_request(actions.batch_upload(pairs))
        self._queue_request(
            actions.assign_pads(
                project,
                [(self.pad_view.group_idx, self.pad_view.cursor + 1, free[0])],
            )
        )

    def action_pad_assign_slot(self) -> None:
        """a: assign the library's selected (or current) slot to the pad under
        the cursor (official: shift+click assigns the selected sample)."""
        project = int(self.pad_view.project or 0)
        if not project:
            self._log("No project shown — press 1-9 to pick one first")
            return
        slots = sorted(self.state.selected_slots) or [self._current_slot()]
        self._queue_request(
            actions.assign_pads(
                project,
                [(self.pad_view.group_idx, self.pad_view.cursor + 1, slots[0])],
            )
        )
        self._log(
            f"Assign slot {slots[0]:03d} -> pad "
            f"{GROUP_LABELS[self.pad_view.group_idx]}{self.pad_view.cursor + 1} (project {project})"
        )

    def action_assign_to_pad(self) -> None:
        self.action_pad_assign_slot()

    def action_pad_clear(self) -> None:
        """x on the faceplate: clear the pad under the cursor."""
        project = int(self.pad_view.project or 0)
        if not project:
            return
        self._queue_request(
            actions.assign_pads(project, [(self.pad_view.group_idx, self.pad_view.cursor + 1, None)])
        )

    def action_view_details(self) -> None:
        if self.moving_src is not None:
            src = self.moving_src
            dst = self.state.selected_slot
            # Clear moving_src AFTER _refresh_table so that any RowHighlighted
            # events fired during the rebuild still see moving_src set and don't
            # trigger waveform downloads ahead of the move request.
            self._refresh_table()
            self.moving_src = None
            self.refresh_bindings()
            if src != dst:
                self._queue_request(actions.move(src, dst))
            else:
                self._update_status(self.state.status)
            return

        if self.copying_src is not None:
            src = self.copying_src
            dst = self.state.selected_slot
            self._refresh_table()
            self.copying_src = None
            self.refresh_bindings()
            if src != dst and not self.state.slots[dst].exists:
                self._queue_request(actions.copy(src, dst))
            else:
                self._update_status(self.state.status)
            return

        slot = self._current_slot()
        # Render cached details immediately, then refresh from the device:
        # Enter must visibly load the slot's details even when they are already
        # cached (the inventory preload fills details_by_slot for every slot).
        if slot in self.state.details_by_slot:
            self._update_details(slot)
            self._ensure_waveform(slot)
        self._queue_request(actions.fetch_details(slot))

    def action_select_expr(self) -> None:
        n = len(self.state.selected_slots)
        if n:
            expr_list = self._format_selection_expr()
            title = f"Select slots  ({n} currently selected: {expr_list})"
        else:
            title = "Select slots"
        self.push_screen(
            TextInputModal(
                title=title,
                placeholder="200, 201-210, 500-599   (empty to clear)",
                allow_empty=True,
            ),
            callback=self._on_select_modal,
        )

    def action_toggle_fold(self) -> None:
        table = self.query_one("#slots", DataTable)
        row_idx = table.cursor_row
        if row_idx < 0 or row_idx >= len(self._visible_rows):
            return
        item = self._visible_rows[row_idx]
        if isinstance(item, FoldedRegion):
            # Unfold this region
            key = (item.start_slot, item.end_slot)
            self._folded_regions.discard(key)
            self.state.selected_slot = item.start_slot
            self._log(f"Unfolded slots {item.start_slot}–{item.end_slot}")
        elif isinstance(item, SlotRow) and not item.exists:
            # Find the contiguous empty run containing this slot and fold it
            run = self._find_empty_run(item.slot)
            if run:
                self._folded_regions.add(run)
                self.state.selected_slot = run[0]
                self._log(f"Folded slots {run[0]}–{run[1]}")
            else:
                return  # single empty slot, below min_run
        else:
            return  # occupied slot — no-op
        self._refresh_table()
        self._update_status(self.state.status)

    def action_fold_all(self) -> None:
        runs = find_empty_runs(self.state.slots)
        if self._folded_regions and self._folded_regions == set(runs):
            # Already all folded — unfold all
            self._folded_regions.clear()
            self._log("Unfolded all regions")
        else:
            self._folded_regions = set(runs)
            self._log(f"Folded {len(runs)} empty regions")
        self._refresh_table()
        self._update_status(self.state.status)

    def _find_empty_run(self, slot: int, min_run: int = 2) -> tuple[int, int] | None:
        """Find the contiguous empty run containing *slot*. Returns (start, end) or None."""
        slots = self.state.slots
        if slot not in slots or slots[slot].exists:
            return None
        start = slot
        while start - 1 in slots and not slots[start - 1].exists:
            start -= 1
        end = slot
        while end + 1 in slots and not slots[end + 1].exists:
            end += 1
        if end - start + 1 < min_run:
            return None
        return (start, end)

    def action_toggle_logs(self) -> None:
        logs = self.query_one("#logs", _LogView)
        self._logs_visible = not self._logs_visible
        if self._logs_visible:
            logs.remove_class("hidden")
        else:
            logs.add_class("hidden")
        self._update_status(self.state.status)

    def action_toggle_select(self) -> None:
        slot = self._current_slot()
        prev = set(self.state.selected_slots)
        was_selected = slot in self.state.selected_slots
        if slot in self.state.selected_slots:
            self.state.selected_slots.remove(slot)
        else:
            self.state.selected_slots.add(slot)
        
        self._update_selection_display(prev)
        self._pad_render()
        self._update_status(self.state.status)

        # Move down only when toggled on.
        if not was_selected and self.focus_pane == "library":
            table = self.query_one("#slots", DataTable)
            table.action_cursor_down()

    def action_cursor_down(self) -> None:
        if self.backup_view:
            self.action_backup_down()
            return
        if self.focus_pane == "device":
            self.action_pad_cursor_down()
            return
        table = self.query_one("#slots", DataTable)
        if table.row_count <= 0:
            return
        if self.copying_src is not None:
            self._copy_cursor_move(1)
            return
        if table.cursor_row >= table.row_count - 1:
            table.move_cursor(row=0, animate=False)
        else:
            table.action_cursor_down()

    def action_cursor_up(self) -> None:
        if self.backup_view:
            self.action_backup_up()
            return
        if self.focus_pane == "device":
            self.action_pad_cursor_up()
            return
        table = self.query_one("#slots", DataTable)
        if table.row_count <= 0:
            return
        if self.copying_src is not None:
            self._copy_cursor_move(-1)
            return
        if table.cursor_row <= 0:
            table.move_cursor(row=table.row_count - 1, animate=False)
        else:
            table.action_cursor_up()

    def _copy_cursor_move(self, direction: int) -> None:
        """Move cursor to next empty slot in the given direction (1=down, -1=up)."""
        if self._folded_regions:
            self._folded_regions.clear()
            self._refresh_table()
        table = self.query_one("#slots", DataTable)
        max_slot = len(self.state.slots)
        current = table.cursor_row + 1  # 1-based slot
        s = current + direction
        while 1 <= s <= max_slot:
            if not self.state.slots[s].exists:
                table.move_cursor(row=s - 1, animate=False)
                return
            s += direction

    def action_page_down(self) -> None:
        table = self.query_one("#slots", DataTable)
        step = max(1, table.size.height // 2)
        new_row = min(table.row_count - 1, table.cursor_row + step)
        table.move_cursor(row=new_row, animate=False)

    def action_page_up(self) -> None:
        table = self.query_one("#slots", DataTable)
        step = max(1, table.size.height // 2)
        new_row = max(0, table.cursor_row - step)
        table.move_cursor(row=new_row, animate=False)

    # --- library tabs (official tool: KICK..SFX, 100 slots each) ---

    def _switch_tab(self, delta: int) -> None:
        self.tab_idx = (self.tab_idx + delta) % len(LIBRARY_TABS)
        lo, hi = self._tab_range()
        self.state.selected_slot = clamp(self.state.selected_slot, lo, hi)
        self._refresh_table()
        self.query_one("#tabs", TabsStrip).set_current(self.tab_idx)
        label, _, _ = LIBRARY_TABS[self.tab_idx]
        self._update_status(f"Tab {label} ({lo:03d}-{hi:03d})")

    def action_tab_prev(self) -> None:
        if self.focus_pane == "device":
            self.action_pad_prev_group()
            return
        self._switch_tab(-1)

    def action_tab_next(self) -> None:
        if self.focus_pane == "device":
            self.action_pad_next_group()
            return
        self._switch_tab(1)

    def action_first_row(self) -> None:
        table = self.query_one("#slots", DataTable)
        if table.row_count > 0:
            table.move_cursor(row=0, animate=False)

    def action_last_row(self) -> None:
        table = self.query_one("#slots", DataTable)
        if table.row_count > 0:
            table.move_cursor(row=table.row_count - 1, animate=False)

    # --- backup & restore screen (official tool's bottom-right button) ---

    def action_backup_view(self) -> None:
        """b: toggle the right panel between sample library and backup & restore."""
        self.backup_view = not self.backup_view
        libhead = self.query_one("#libhead")
        libbody = self.query_one("#libbody")
        backup = self.query_one("#backup", BackupPanel)
        if self.backup_view:
            libhead.display = False
            libbody.display = False
            backup.display = True
            if not self.pad_view.projects:
                self._queue_request(actions.pad_map(self.pad_view.project))
            self.query_one("#keybar", KeyBar).set_mode("backup")
            self._update_backup_panel()
        else:
            libhead.display = True
            libbody.display = True
            backup.display = False
            self.query_one("#keybar", KeyBar).set_mode(self.focus_pane)
            self._update_status(self.state.status)
        self.refresh_bindings()

    def _backup_project(self) -> int:
        projects = self.pad_view.projects or list(range(1, MAX_PROJECTS + 1))
        if not projects:
            return 1
        return projects[clamp(self._backup_cursor, 0, len(projects) - 1)]

    def _update_backup_panel(self) -> None:
        try:
            self.query_one("#backup", BackupPanel).set_view(
                self.pad_view.projects or list(range(1, MAX_PROJECTS + 1)),
                self.pad_view.project,
                self._backup_cursor,
                self.pad_view.error,
            )
        except Exception:
            pass

    def action_backup_up(self) -> None:
        self._backup_cursor = max(0, self._backup_cursor - 1)
        self._update_backup_panel()

    def action_backup_down(self) -> None:
        n = len(self.pad_view.projects or list(range(1, MAX_PROJECTS + 1)))
        self._backup_cursor = min(n - 1, self._backup_cursor + 1)
        self._update_backup_panel()

    def action_backup_activate(self) -> None:
        self._queue_request(actions.activate_project(self._backup_project()))

    def action_backup_download(self) -> None:
        p = self._backup_project()
        self.push_screen(
            TextInputModal(
                title=f"Download project {p} (TAR)",
                placeholder="Output path",
                initial=f"project_{p}.tar",
            ),
            callback=lambda path: path and self._queue_request(actions.download_project(p, path)),
        )

    @work
    async def action_backup_upload(self) -> None:
        files = await pick_files(self, force_modal=self.alt_file_picker)
        if not files:
            return
        p = self._backup_project()
        self.push_screen(
            ConfirmModal(f"Replace project {p} on the device with '{files[0].name}' and reload it?"),
            callback=lambda ok: ok and self._queue_request(actions.put_project(p, str(files[0]))),
        )

    def action_backup_rename(self) -> None:
        p = self._backup_project()
        self.push_screen(
            TextInputModal(
                title=f"Rename project {p}",
                placeholder="New project name",
                initial=f"project {p}",
            ),
            callback=lambda name: name and self._queue_request(actions.rename_project(p, name)),
        )

    def action_backup_local(self) -> None:
        default_dir = time.strftime("ep133-backup-%Y%m%d-%H%M%S")
        self.push_screen(
            TextInputModal(
                title="backup local: save all samples and projects to a directory",
                placeholder="Output directory",
                initial=default_dir,
            ),
            callback=lambda path: path and self._queue_request(actions.backup_all(path)),
        )

    def action_backup_restore_local(self) -> None:
        self.push_screen(
            TextInputModal(
                title="restore local: restore samples and projects from a backup directory",
                placeholder="Backup directory (from b / get-all)",
                initial="ep133-backup",
            ),
            callback=self._on_restore_all_modal,
        )

    def action_backup_factory(self) -> None:
        if not self.factory_tar:
            self._log("No --factory-tar given; start the TUI with --factory-tar TAR to enable restore factory")
            return
        self.push_screen(
            ConfirmModal(
                "restore factory: permanently erase all content and overwrite with "
                f"factory content ('{self.factory_tar}')? Really sure?"
            ),
            callback=lambda ok: ok and self._queue_request(actions.apply_factory_tar(self.factory_tar)),
        )

    def _format_selection_expr(self) -> str:
        if not self.state.selected_slots:
            return ""
        slots = sorted(self.state.selected_slots)
        parts = []
        start = slots[0]
        prev = slots[0]
        for s in slots[1:]:
            if s == prev + 1:
                prev = s
            else:
                if start == prev:
                    parts.append(str(start))
                else:
                    parts.append(f"{start}-{prev}")
                start = s
                prev = s
        if start == prev:
            parts.append(str(start))
        else:
            parts.append(f"{start}-{prev}")
        
        full = ",".join(parts)
        if len(full) > 30:
            return full[:27] + "..."
        return full

    def _on_select_modal(self, expr: str | None) -> None:
        if expr is None:
            return  # modal was cancelled — leave selection unchanged
        prev = set(self.state.selected_slots)
        expr = expr.strip()
        if not expr:
            self.state.selected_slots = set()
            if prev:
                self._log("Selection cleared")
        else:
            try:
                selector = parse_selector(expr)
                self.state.selected_slots = selector.resolve(self.state.slots)
            except ValueError as exc:
                self._log(f"Invalid selection: {exc}")
                return
            n = len(self.state.selected_slots)
            self._log(f"Selected {n} slot{'s' if n != 1 else ''}")
        self._update_selection_display(prev)
        self._update_status(self.state.status)

    def action_start_move(self) -> None:
        slot = self._current_slot()
        if not self.state.slots[slot].exists:
            self._log(f"Slot {slot:03d} is empty")
            return
        self.state.selected_slots.clear()
        self.moving_src = slot
        self._refresh_table()
        self.refresh_bindings()
        self._update_status("Move mode (Esc to cancel, Enter to drop)")

    def action_cancel_move(self) -> None:
        if self.moving_src is not None:
            self.moving_src = None
            self._refresh_table()
            self.refresh_bindings()
            self._update_status(self.state.status)

    def action_download(self) -> None:
        if self.state.selected_slots:
            slots = sorted(self.state.selected_slots)
            for slot in slots:
                self._queue_request(actions.download(slot, f"slot{slot:03d}.wav"))
            self._log(f"Queued download of {len(slots)} slots → slot###.wav")
        else:
            slot = self._current_slot()
            default_name = f"slot{slot:03d}.wav"
            self.push_screen(
                TextInputModal(
                    title=f"Download slot {slot:03d}",
                    placeholder="Output path",
                    initial=default_name,
                ),
                callback=lambda path: self._on_download_modal(slot, path),
            )

    @work
    async def action_upload(self) -> None:
        cursor_slot = self._current_slot()
        files = await pick_files(self, force_modal=self.alt_file_picker)
        if not files:
            return
        if len(files) == 1:
            input_path = files[0]
            row = self.state.slots.get(cursor_slot)
            if row and row.exists:
                sample_name = row.name.strip() or f"Slot {cursor_slot:03d}"
                self.push_screen(
                    ConfirmModal(f"Slot {cursor_slot:03d} already has a sample ({sample_name}) — overwrite?"),
                    callback=lambda ok: ok and self._queue_request(actions.upload(cursor_slot, str(input_path))),
                )
            else:
                self._queue_request(actions.upload(cursor_slot, str(input_path)))
        else:
            free = [s for s in range(cursor_slot, 1000) if not self.state.slots.get(s, SlotRow(s)).exists]
            if not free:
                self._log(f"No free slots from slot {cursor_slot:03d}")
                return
            if len(free) < len(files):
                self._log(f"Not enough free slots: need {len(files)}, found {len(free)} from slot {cursor_slot:03d}")
                files = files[: len(free)]
            self._queue_request(actions.batch_upload(list(zip(files, free))))

    def action_copy(self) -> None:
        slot = self._current_slot()
        if not self.state.slots[slot].exists:
            self._log(f"Slot {slot:03d} is empty")
            return
        self.copying_src = slot
        # Jump to nearest empty slot
        self._jump_to_empty_slot(slot)
        self._refresh_table()
        self.refresh_bindings()
        self._update_status("Copy mode (Esc to cancel, Enter to paste)")

    def action_cancel_copy(self) -> None:
        if self.copying_src is not None:
            self.copying_src = None
            self._refresh_table()
            self.refresh_bindings()
            self._update_status(self.state.status)

    def _jump_to_empty_slot(self, from_slot: int) -> None:
        """Move cursor to the nearest empty slot, searching forward then backward."""
        if self._folded_regions:
            self._folded_regions.clear()
            self._refresh_table()
        table = self.query_one("#slots", DataTable)
        max_slot = len(self.state.slots)
        # Search forward first
        for s in range(from_slot + 1, max_slot + 1):
            if not self.state.slots[s].exists:
                row_idx = self._slot_to_table_row(s)
                table.move_cursor(row=row_idx, animate=False)
                return
        # Then backward
        for s in range(from_slot - 1, 0, -1):
            if not self.state.slots[s].exists:
                row_idx = self._slot_to_table_row(s)
                table.move_cursor(row=row_idx, animate=False)
                return
        self._log("No empty slots available")

    def action_rename(self) -> None:
        slot = self._current_slot()
        initial = self.state.slots[slot].name if self.state.slots[slot].exists else ""
        self.push_screen(
            TextInputModal(
                title=f"Rename slot {slot:03d}",
                placeholder="New sample name",
                initial=initial,
            ),
            callback=lambda new_name: self._on_rename_modal(slot, new_name),
        )

    def _on_download_modal(self, slot: int, path: str | None) -> None:
        if path:
            self._queue_request(actions.download(slot, path))

    def action_backup_all(self) -> None:
        default_dir = time.strftime("ep133-backup-%Y%m%d-%H%M%S")
        self.push_screen(
            TextInputModal(
                title="Backup entire device",
                placeholder="Output directory",
                initial=default_dir,
            ),
            callback=self._on_backup_all_modal,
        )

    def _on_backup_all_modal(self, path: str | None) -> None:
        if path:
            self._queue_request(actions.backup_all(path))

    def action_restore_all(self) -> None:
        self.push_screen(
            TextInputModal(
                title="Restore entire device",
                placeholder="Backup directory (from b / get-all)",
                initial="ep133-backup",
            ),
            callback=self._on_restore_all_modal,
        )

    def _on_restore_all_modal(self, path: str | None) -> None:
        if not path:
            return
        self.push_screen(
            ConfirmModal(
                f"Restore ALL files from '{path}' onto the device? "
                "Existing slots and projects may be overwritten."
            ),
            callback=lambda ok: ok and self._queue_request(actions.restore_all(path)),
        )

    def _on_rename_modal(self, slot: int, new_name: str | None) -> None:
        if new_name:
            self._queue_request(actions.rename(slot, new_name))

    def action_audition(self) -> None:
        slot = self._current_slot()
        row = self.state.slots.get(slot)
        if not row or not row.exists:
            return
        sr = row.samplerate or MAX_SAMPLE_RATE
        ch = max(row.channels, 1)
        duration_s = row.size_bytes / (sr * ch * 2) if row.size_bytes > 0 else 0.0
        duration_s = self._perceptual_duration(slot, duration_s)
        self._queue_request(actions.audition(slot, duration_s=duration_s))

    def _perceptual_duration(self, slot: int, full_duration_s: float) -> float:
        """Shorten animation duration by trimming inaudible tail using cached waveform bins."""
        bins = self._waveform_by_slot.get(slot)
        if not bins:
            return full_duration_s
        maxs = bins.get("maxs", [])
        mins = bins.get("mins", [])
        if not maxs or not mins:
            return full_duration_s
        n = len(maxs)
        # Find last bin with amplitude above quantization noise floor.
        threshold = 2  # int8-quantized; ~1.5% of full scale
        last_active = 0
        for i in range(n - 1, -1, -1):
            if max(abs(maxs[i]), abs(mins[i])) > threshold:
                last_active = i
                break
        # Map bin index to time, add a small tail for decay
        end_fraction = min(1.0, (last_active + 2) / n)
        return full_duration_s * end_fraction

    def action_delete(self) -> None:
        if self.state.selected_slots:
            slots = sorted(self.state.selected_slots)
            n = len(slots)
            slot_list = ", ".join(f"{s:03d}" for s in slots[:5])
            suffix = f", +{n - 5} more" if n > 5 else ""
            self.push_screen(
                ConfirmModal(f"Delete {n} slots: {slot_list}{suffix}?"),
                callback=lambda ok: self._on_bulk_delete_confirm(slots, ok),
            )
        else:
            slot = self._current_slot()
            name = self.state.slots[slot].name if self.state.slots[slot].exists else f"Slot {slot:03d}"
            self.push_screen(
                ConfirmModal(f"Delete slot {slot:03d} ({name})?"),
                callback=lambda ok: self._on_delete_confirm(slot, ok),
            )

    def _on_delete_confirm(self, slot: int, confirmed: bool) -> None:
        if confirmed:
            self._queue_request(actions.delete(slot))

    def _on_bulk_delete_confirm(self, slots: list[int], confirmed: bool) -> None:
        if confirmed:
            self.state.selected_slots = set()
            self._queue_request(actions.bulk_delete(slots))

    def action_clean_device(self) -> None:
        slots = sorted(s for s, row in self.state.slots.items() if row.exists)
        n = len(slots)
        tar_note = f" Factory TAR '{self.factory_tar}' is uploaded to every project." if self.factory_tar else ""
        if slots:
            msg = (
                f"Clean ENTIRE device? This deletes ALL {n} sample{'s' if n != 1 else ''} "
                f"(slots {slots[0]:03d}–{slots[-1]:03d}) AND resets all projects "
                f"(clears every pad, restores default names, activates project 1).{tar_note} Really sure?"
            )
        else:
            msg = (
                "Clean ENTIRE device? No samples present — resets all projects "
                f"(clears every pad, restores default names, activates project 1).{tar_note} Really sure?"
            )
        self.push_screen(
            ConfirmModal(msg),
            callback=lambda ok: self._on_clean_device_confirm(slots, ok),
        )

    def _on_clean_device_confirm(self, slots: list[int], confirmed: bool) -> None:
        if confirmed:
            self.state.selected_slots = set()
            self._queue_request(actions.reset_projects())
            if self.factory_tar:
                self._queue_request(actions.apply_factory_tar(self.factory_tar))
            if slots:
                self._queue_request(actions.bulk_delete(slots))

    def action_squash(self) -> None:
        selected = sorted(self.state.selected_slots)
        if selected:
            start, end = selected[0], selected[-1]
            msg = f"Squash gaps in slots {start}–{end}?"
        else:
            start, end = 1, 999
            msg = "Squash all gaps? (Move samples to fill empty slots)"
        self._squash_range = (start, end)
        self.push_screen(
            ConfirmModal(msg),
            callback=self._on_squash_confirm,
        )

    def _on_squash_confirm(self, confirmed: bool) -> None:
        if confirmed:
            start, end = getattr(self, "_squash_range", (1, 999))
            self._queue_request(actions.squash(start=start, end=end))

    def action_optimize(self) -> None:
        if self.state.selected_slots:
            slots = sorted(self.state.selected_slots)
            msg = f"Optimize {len(slots)} selected slots"
        else:
            slot = self._current_slot()
            slots = [slot]
            msg = f"Optimize slot {slot:03d}"

        self.push_screen(
            OptimizeModal(msg),
            callback=lambda result: self._on_optimize_modal(slots, result),
        )

    def _on_optimize_modal(self, slots: list[int], result: tuple[bool, int | None, float | None, float] | None) -> None:
        if result is None:
            return
        mono, rate, speed, pitch = result
        self.state.selected_slots = set()
        self._queue_request(actions.optimize(slots, mono=mono, rate=rate, speed=speed, pitch=pitch))

    def action_help(self) -> None:
        self.push_screen(HelpModal())

    def action_optimize_all(self) -> None:
        stereo_slots = [
            slot
            for slot, row in self.state.slots.items()
            if row.exists and row.channels > 1
        ]
        n_known = len(stereo_slots)
        if n_known:
            msg = f"Optimize all stereo samples? ({n_known} known stereo + any undetected stereo)"
        else:
            msg = "Optimize all stereo samples? (will scan all slots for stereo)"
        self.push_screen(
            ConfirmModal(msg),
            callback=self._on_optimize_all_confirm,
        )

    def _on_optimize_all_confirm(self, confirmed: bool) -> None:
        if confirmed:
            self._queue_request(actions.optimize_all())


    def action_quit(self) -> None:
        self._shutdown_worker()
        self.exit()


def _render_progress_bar(current: int, total: int, width: int = 16) -> str:
    """Render a text progress bar like [████████░░░░░░░░] 50%."""
    frac = min(1.0, current / total) if total > 0 else 0.0
    filled = int(width * frac)
    empty = width - filled
    pct = int(frac * 100)
    return f"[{'█' * filled}{'░' * empty}] {pct}%"


def _waveform_signature(slot: int, slots: dict[int, SlotRow]) -> dict[str, Any] | None:
    row = slots.get(int(slot))
    if not row or not row.exists or row.size_bytes <= 0:
        return None
    return {
        "name": str(row.name or ""),
        "size_bytes": int(row.size_bytes),
        "channels": int(row.channels or 0),
        "samplerate": int(row.samplerate or 0),
    }
