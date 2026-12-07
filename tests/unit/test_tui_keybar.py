"""
Tests for the bottom key bar (tui/keybar.py) that replaces the stock Footer,
and its mode switching between the library, device faceplate and backup view.

The bar shows the primary keys of the active pane:
- library focus: LIB_KEYS (listen / rename / mark / upload / download / ...),
- device faceplate focus (Tab): DEV_KEYS (move / group / project / play / ...),
- backup & restore view (b): BACKUP_KEYS (activate / down tar / up tar / ...),
with `? Help` and `q Quit` pinned to the right edge at any width >= 80.
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict

from rich.cells import cell_len

from tui.app import TUIApp
from tui.keybar import BACKUP_KEYS, DEV_KEYS, LIB_KEYS, PINNED_KEYS, KeyBar, KeyEntry, _plan
from tui.ui import HELP_KEYBINDINGS
from tui.worker import WorkerEvent
from core.pads import (
    GROUP_LABELS,
    PADS_PER_GROUP,
    PadMap,
    PadGroup,
    PadAssignment,
    project_node,
    group_node,
    pad_node,
)


class StubWorker:
    def __init__(self, device_name, request_queue, event_queue, client_factory=None, debug_logger=None, waveform_cache_checker=None):
        self.request_queue = request_queue
        self.event_queue = event_queue
        self.submitted = []

    def start(self):
        return None

    def submit(self, request):
        self.submitted.append(request)

    def join(self, timeout=0):
        return None


def _pad_map(project: int = 1) -> PadMap:
    pnode = project_node(project)
    pm = PadMap(project=project, node_id=pnode, name=f"project {project}")
    for g, label in enumerate(GROUP_LABELS):
        gnode = group_node(pnode, g)
        group = PadGroup(label=label, node_id=gnode)
        for i in range(1, PADS_PER_GROUP + 1):
            group.pads.append(
                PadAssignment(index=i, node_id=pad_node(gnode, i), slot=100 + g * 12 + i, start=0, end=8006)
            )
        pm.groups.append(group)
    return pm


def _pad_map_event(project: int = 1) -> WorkerEvent:
    return WorkerEvent(
        kind="pad_map",
        payload={
            "project": project,
            "projects": [1, 2],
            "slot_names": {"101": "101.pcm"},
            "pad_map": asdict(_pad_map(project)),
        },
    )


def _make_ready(app: TUIApp) -> None:
    app._handle_event(WorkerEvent(kind="idle", payload={"op": "refresh_inventory"}))
    app._handle_event(
        WorkerEvent(kind="inventory", payload={"sounds": {101: {"name": "101.pcm", "size": 1200, "node_id": 101}}})
    )


def _bar_text(app: TUIApp) -> tuple[str, int]:
    bar = app.query_one("#keybar", KeyBar)
    text = bar.render()
    return text.plain, bar.content_size.width


# ---------------------------------------------------------------------------
# fitting logic (pure)
# ---------------------------------------------------------------------------

def test_plan_prefers_labels_then_compact_then_drops_by_priority():
    entries = (
        KeyEntry("enter", "Details", 1),
        KeyEntry("space", "Select", 1),
        KeyEntry("d", "Download", 2),
        KeyEntry("c", "Copy", 3),
    )
    wide = _plan(entries, avail=10_000, labels=True)
    assert wide == list(entries)
    narrow = _plan(entries, avail=10_000, labels=False)
    assert narrow == list(entries)
    # only the priority-1 entries survive a tight budget (16+15=31 <= 40 < 44)
    tiny = _plan(entries, avail=40, labels=True)
    assert tiny == [e for e in entries if e.priority == 1]
    # priority order: all p1 before any p2/p3
    mid = _plan(entries, avail=40, labels=False)
    prios = [e.priority for e in mid]
    assert prios == sorted(prios)
    assert mid[0].key == "enter"


def test_bar_shows_primary_keys_only():
    # the bar carries only the essential keys of each pane; everything else is in `?` Help
    assert {e.key for e in LIB_KEYS} == {"space", "enter", "m", "u", "d", "x", "a", "tab", "b"}
    assert {e.key for e in DEV_KEYS} == {"←↑↓→", "g", "1-9", "enter", "a", "u", "x", "tab"}
    assert {e.key for e in BACKUP_KEYS} == {"a", "d", "u", "B", "R", "F", "esc"}
    assert {e.key for e in PINNED_KEYS} == {"?", "q"}
    assert all(e.priority == 1 for e in DEV_KEYS + BACKUP_KEYS)
    # library: all primary keys are priority 1, the backup toggle drops first
    assert all(e.priority == 1 for e in LIB_KEYS if e.key != "b")
    assert next(e for e in LIB_KEYS if e.key == "b").priority == 2
    assert all(e.priority == 0 for e in PINNED_KEYS)


def test_secondary_bindings_live_in_help_overlay():
    help_text = " ".join(f"{key} {desc}" for key, desc in HELP_KEYBINDINGS)
    for desc in (
        "SPACE TO LISTEN (preview current sample on device)",
        "Rename current sample",
        "Toggle multi-select mark on row",
        "Select slots by expression (e.g. 1-10, 200)",
        "Upload: pick audio file(s) into free slots at cursor",
        "Download sample (arrow icon in the official tool)",
        "Delete sample (X icon) — asks first",
        "Move / copy current slot (Enter to drop)",
        "Assign selected slot to the active pad",
        "Optimize sample / all stereo samples",
        "Squash: fill all empty slots",
        "Fold / unfold empty slot runs",
        "Switch library tab (KICK..SFX)",
        "Switch focus: library <-> device pads",
        "Play the pad under the cursor",
        "backup & restore screen (projects, local backup, factory)",
        "Toggle log pane",
        "Reload inventory from device",
    ):
        assert desc in help_text


def test_dev_keys_fit_bare_at_minimum_width():
    # 80 cols is the assumed minimum; pinned help/quit keep their labels there
    # (they fit), so the remaining width for the pane keys is 80 - 18.
    pinned_w = sum(cell_len(e.key) + 3 + 1 + cell_len(e.label) for e in PINNED_KEYS)
    avail = 80 - pinned_w
    shown = _plan(DEV_KEYS, avail=avail, labels=False)
    assert shown  # at least the essentials survive
    assert shown[0].key == "←↑↓→"
    assert len(shown) == len(DEV_KEYS)  # all device keys fit bare at 80 cols


# ---------------------------------------------------------------------------
# app integration: mode switching (focus pane / backup view) and width adaptation
# ---------------------------------------------------------------------------

def test_keybar_switches_entries_with_focus_pane(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        # wide terminal: free space is used for full "key label" pairs
        async with app.run_test(size=(240, 50)) as pilot:
            _make_ready(app)
            await pilot.pause()
            bar = app.query_one("#keybar", KeyBar)
            assert bar._mode == "library"
            plain, width = _bar_text(app)
            assert width == 240
            assert cell_len(plain) <= width
            # library mode: primary library keys only, no device-only keys
            for label in ("Listen", "Rename", "Mark", "Upload", "Down", "Del", "Assign", "Device", "Backup"):
                assert label in plain
            assert "Group" not in plain
            assert "Play" not in plain
            assert "Project" not in plain
            # pinned right
            assert plain.rstrip().endswith("Quit")
            assert "Help" in plain

            # Tab moves focus to the device faceplate -> device key set
            await pilot.press("tab")
            await pilot.pause()
            assert app.focus_pane == "device"
            assert bar._mode == "device"
            app._handle_event(_pad_map_event(1))
            await pilot.pause()
            plain, width = _bar_text(app)
            assert width == 240
            assert cell_len(plain) <= width
            # device mode: essential pad keys with labels, no library-only keys
            for label in ("Move", "Group", "Project", "Play", "Assign", "Upload", "Clear", "Lib"):
                assert label in plain
            assert "Listen" not in plain
            assert "Rename" not in plain
            assert "Backup" not in plain
            assert "Mark" not in plain
            assert plain.rstrip().endswith("Quit")

            # Tab again returns to the library
            await pilot.press("tab")
            await pilot.pause()
            assert app.focus_pane == "library"
            assert bar._mode == "library"
            plain, _ = _bar_text(app)
            assert "Listen" in plain
            assert "Group" not in plain

    asyncio.run(_run())


def test_keybar_backup_mode_entries(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test(size=(240, 50)) as pilot:
            _make_ready(app)
            await pilot.pause()
            await pilot.press("b")
            await pilot.pause()
            assert app.backup_view is True
            bar = app.query_one("#keybar", KeyBar)
            assert bar._mode == "backup"
            plain, width = _bar_text(app)
            assert cell_len(plain) <= width
            for label in ("Activate", "Down tar", "Up tar", "Backup", "Restore", "Back"):
                assert label in plain
            assert "Listen" not in plain
            assert "Group" not in plain
            assert plain.rstrip().endswith("Quit")

            # Escape leaves the backup view and restores the pane key set
            await pilot.press("escape")
            await pilot.pause()
            assert app.backup_view is False
            assert bar._mode == "library"
            plain, _ = _bar_text(app)
            assert "Listen" in plain

    asyncio.run(_run())


def test_keybar_uses_bare_keys_at_minimum_width(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        # 80 cols (assumed minimum): labels do not fit, so the bar falls back
        # to bare keys and still shows every primary entry plus the pinned block
        async with app.run_test(size=(80, 24)) as pilot:
            _make_ready(app)
            await pilot.pause()
            # library mode at 80 cols
            plain, width = _bar_text(app)
            assert width == 80
            assert cell_len(plain) <= width
            assert "Listen" not in plain  # no labels at this width
            for token in ("space", "enter", "m", "u", "d", "x", "a", "tab", "b"):
                assert f" {token} " in plain
            assert plain.rstrip().endswith("Quit")
            assert "Help" in plain  # pinned block keeps its labels

            # device mode at 80 cols
            await pilot.press("tab")
            await pilot.pause()
            app._handle_event(_pad_map_event(1))
            await pilot.pause()
            plain, width = _bar_text(app)
            assert width == 80
            assert cell_len(plain) <= width
            assert "Group" not in plain  # no labels at this width
            for token in ("←↑↓→", "g", "1-9", "enter", "a", "u", "x", "tab"):
                assert f" {token} " in plain
            for gone in ("space", "m", "b"):  # library-only keys are not in the bar
                assert f" {gone} " not in plain
            assert plain.rstrip().endswith("Quit")

    asyncio.run(_run())


def test_keybar_stays_within_minimum_width_in_all_modes(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        for w, h in ((80, 24), (100, 30), (160, 50)):
            app = TUIApp(device_name="EP-133", debug=False)
            async with app.run_test(size=(w, h)) as pilot:
                _make_ready(app)
                await pilot.pause()
                # device mode
                await pilot.press("tab")
                await pilot.pause()
                app._handle_event(_pad_map_event(1))
                await pilot.pause()
                plain, width = _bar_text(app)
                assert width == w
                assert cell_len(plain) <= w, f"{w}x{h}: bar overflows: {plain!r}"
                # help/quit stay pinned at the right edge at any assumed-min width
                assert plain.rstrip().endswith("Quit")
                # essential pad keys always present (bare or labeled)
                assert "tab" in plain
                assert "enter" in plain
                # library mode
                await pilot.press("tab")
                await pilot.pause()
                plain, _ = _bar_text(app)
                assert cell_len(plain) <= w, f"{w}x{h} library: bar overflows: {plain!r}"
                assert plain.rstrip().endswith("Quit")
                assert "space" in plain

    asyncio.run(_run())
