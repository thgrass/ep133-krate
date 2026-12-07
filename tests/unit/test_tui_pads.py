"""
Tests for the TUI device faceplate panel (single-screen "EP sample tool"
layout): the worker "pad_map"/"assign_pads" ops and the always-visible
#pads grid — focus via Tab, g/G group cycling, digits 1-9 switching the
project only in device focus, and the pad actions (enter audition,
a assign, x clear, u upload+assign, r refresh).
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict
from queue import Queue

from textual.widgets import DataTable, Static

from tui import actions
from tui.app import TUIApp
from tui.keybar import KeyBar
from tui.pads_screen import PadGridWidget, PadViewState
from tui.tool_widgets import GroupsRow
from tui.worker import DeviceWorker, WorkerEvent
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


# ---------------------------------------------------------------------------
# worker op
# ---------------------------------------------------------------------------

def _pad_map(project: int = 1) -> PadMap:
    pnode = project_node(project)
    pm = PadMap(project=project, node_id=pnode, name=f"project {project}")
    for g, label in enumerate(GROUP_LABELS):
        gnode = group_node(pnode, g)
        group = PadGroup(label=label, node_id=gnode)
        for i in range(1, PADS_PER_GROUP + 1):
            group.pads.append(
                PadAssignment(
                    index=i,
                    node_id=pad_node(gnode, i),
                    slot=100 + g * 12 + i,
                    start=0,
                    end=8006,
                )
            )
        pm.groups.append(group)
    return pm


class FakePadsClient:
    def __init__(self, active=1):
        self.active = active
        self.calls = []

    def connect(self):
        pass

    def close(self):
        pass

    def get_active_project(self):
        self.calls.append("get_active_project")
        return self.active

    def list_projects(self):
        self.calls.append("list_projects")
        return [1, 2, 3]

    def list_sounds(self):
        self.calls.append("list_sounds")
        return {101: {"name": "101.pcm", "size": 100, "node_id": 101}}

    def read_pad_map(self, project, progress=None):
        self.calls.append(("read_pad_map", project))
        if progress:
            progress(1, 1, "done")
        return _pad_map(project)

    def set_pad_slot(self, project, group, index, slot):
        self.calls.append(("set_pad_slot", project, group, index, slot))


def _drain(event_queue: Queue):
    items = []
    while not event_queue.empty():
        items.append(event_queue.get_nowait())
    return items


def _make_worker(fake):
    req_q: Queue = Queue()
    evt_q: Queue = Queue()
    worker = DeviceWorker(
        device_name="EP-133",
        request_queue=req_q,
        event_queue=evt_q,
        client_factory=lambda *a, **k: fake,
    )
    return worker, evt_q


def test_worker_pad_map_active_project():
    fake = FakePadsClient(active=2)
    worker, evt_q = _make_worker(fake)

    worker._process_request(actions.pad_map())
    events = _drain(evt_q)
    kinds = [e.kind for e in events]

    assert "pad_map" in kinds
    assert ("read_pad_map", 2) in fake.calls
    ev = next(e for e in events if e.kind == "pad_map")
    assert ev.payload["project"] == 2
    assert ev.payload["projects"] == [1, 2, 3]
    pm = ev.payload["pad_map"]
    assert pm["project"] == 2
    assert [g["label"] for g in pm["groups"]] == list(GROUP_LABELS)
    assert pm["groups"][0]["pads"][0]["slot"] == 101
    assert ev.payload["slot_names"]["101"] == "101.pcm"
    # round-trips through asdict cleanly
    assert asdict(_pad_map(2))["groups"][3]["pads"][11]["node_id"] == pad_node(group_node(project_node(2), 3), 12)


def test_worker_pad_map_explicit_project_skips_active_lookup():
    fake = FakePadsClient(active=None)
    worker, evt_q = _make_worker(fake)

    worker._process_request(actions.pad_map(3))
    events = _drain(evt_q)

    assert ("read_pad_map", 3) in fake.calls
    assert "get_active_project" not in fake.calls
    assert any(e.kind == "pad_map" and e.payload["project"] == 3 for e in events)


def test_worker_pad_map_no_active_project_emits_error():
    fake = FakePadsClient(active=None)
    worker, evt_q = _make_worker(fake)

    worker._process_request(actions.pad_map())
    events = _drain(evt_q)

    assert any(e.kind == "error" for e in events)
    assert not any(e.kind == "pad_map" for e in events)


def test_worker_assign_pads_writes_sym_and_refreshes_map():
    fake = FakePadsClient(active=1)
    worker, evt_q = _make_worker(fake)

    worker._process_request(actions.assign_pads(2, [(0, 1, 105), (3, 12, None)]))
    events = _drain(evt_q)

    assert ("set_pad_slot", 2, 0, 1, 105) in fake.calls
    assert ("set_pad_slot", 2, 3, 12, None) in fake.calls
    assert any(e.kind == "success" for e in events)
    assert any(e.kind == "pad_map" and e.payload["project"] == 2 for e in events)


def test_worker_assign_pads_resolves_active_project():
    fake = FakePadsClient(active=2)
    worker, evt_q = _make_worker(fake)

    worker._process_request(actions.assign_pads(None, [(1, 4, 7)]))

    assert ("set_pad_slot", 2, 1, 4, 7) in fake.calls


def test_worker_activate_project(monkeypatch):
    class FakeActivateClient(FakePadsClient):
        def set_active_project(self, project):
            self.calls.append(("set_active_project", project))
            return project

    fake = FakeActivateClient(active=1)
    worker, evt_q = _make_worker(fake)
    worker._process_request(actions.activate_project(4))
    events = _drain(evt_q)
    assert ("set_active_project", 4) in fake.calls
    assert any(e.kind == "project_activated" and e.payload["project"] == 4 for e in events)
    assert any(e.kind == "success" for e in events)


# ---------------------------------------------------------------------------
# app integration: always-visible device panel, focus via Tab
# ---------------------------------------------------------------------------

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


def _request_ops(app: TUIApp) -> list[str]:
    worker = app._worker
    assert worker is not None
    return [r.op for r in worker.submitted]


def _pad_map_payload(project: int = 1) -> dict:
    return {
        "project": project,
        "projects": [1, 2],
        "slot_names": {"101": "101.pcm"},
        "pad_map": asdict(_pad_map(project)),
    }


def _make_ready(app: TUIApp, sounds: dict | None = None) -> None:
    app._handle_event(WorkerEvent(kind="idle", payload={"op": "refresh_inventory"}))
    if sounds is None:
        sounds = {101: {"name": "101.pcm", "size": 1200, "node_id": 101}}
    app._handle_event(WorkerEvent(kind="inventory", payload={"sounds": sounds}))


def _grid_text(app: TUIApp) -> str:
    return str(app.query_one("#pads", PadGridWidget).render())


def _reqs(app: TUIApp, op: str) -> list:
    return [r for r in app._worker.submitted if r.op == op]


async def _focus_device(pilot) -> None:
    """Tab (priority binding) moves focus to the device faceplate."""
    await pilot.press("tab")
    await pilot.pause()


def test_device_panel_always_visible_and_tab_toggles_focus(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            # both panels are visible from the start — there is no pad mode
            assert app.query_one("#pads", PadGridWidget).display is True
            assert app.query_one("#slots", DataTable).display is True
            assert app.focus_pane == "library"
            assert app.focused is app.query_one("#slots", DataTable)
            keybar = app.query_one("#keybar", KeyBar)
            assert keybar._mode == "library"

            await _focus_device(pilot)
            assert app.focus_pane == "device"
            assert app.focused is app.query_one("#pads", PadGridWidget)
            assert keybar._mode == "device"
            # the pad grid is still shown while the library table is focused too
            assert app.query_one("#pads", PadGridWidget).display is True

            await pilot.press("tab")
            await pilot.pause()
            assert app.focus_pane == "library"
            assert app.focused is app.query_one("#slots", DataTable)
            assert keybar._mode == "library"

    asyncio.run(_run())


def test_pad_map_event_renders_active_group_grid(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await _focus_device(pilot)
            app._handle_event(WorkerEvent(kind="pad_map", payload=_pad_map_payload(1)))
            await pilot.pause()

            assert app.pad_view.project == 1
            assert app.pad_view.projects == [1, 2]
            grid = _grid_text(app)
            # group A pad index 1 -> slot 101; pad index 12 gets the short "⏎" legend
            assert "[7] 101" in grid
            assert "[⏎] 112" in grid
            # names fall back to the slot label when no friendly name is known
            assert "slot 101" in grid
            # only the active group is rendered — no B/C/D slots
            assert "113" not in grid
            assert "125" not in grid
            assert "137" not in grid
            # the pad map fills the assigned-slot dots for the library table
            assert 101 in app._assigned_slots
            assert 148 in app._assigned_slots
            assert len(app._assigned_slots) == 4 * PADS_PER_GROUP
            # LCD status line (official style) + project line
            lcd_status = str(app.query_one("#lcd_status", Static).render())
            assert "[A] 7 101" in lcd_status
            project = str(app.query_one("#project", Static).render())
            assert "project 01" in project
            # selection marker shows on the pad whose slot is selected
            app.state.selected_slots = {103}
            app._pad_render()
            assert "●[9] 103" in _grid_text(app)

    asyncio.run(_run())


def test_g_and_G_cycle_groups(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await _focus_device(pilot)
            app._handle_event(WorkerEvent(kind="pad_map", payload=_pad_map_payload(1)))
            await pilot.pause()
            pv = app.pad_view
            groups = app.query_one("#groups", GroupsRow)
            assert pv.group_idx == 0
            assert groups._active == 0
            assert "[7] 101" in _grid_text(app)

            await pilot.press("g")
            await pilot.pause()
            assert pv.group_idx == 1
            assert groups._active == 1
            # group B pad 1 -> slot 113; group A no longer rendered
            assert "[7] 113" in _grid_text(app)
            assert "101" not in _grid_text(app)

            await pilot.press("G")
            await pilot.pause()
            assert pv.group_idx == 0
            # shift+g wraps backwards: A -> D
            await pilot.press("G")
            await pilot.pause()
            assert pv.group_idx == 3
            assert groups._active == 3
            # group D pad 1 -> slot 137
            assert "[7] 137" in _grid_text(app)

    asyncio.run(_run())


def test_arrow_keys_move_pad_cursor_clamped_within_group(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await _focus_device(pilot)
            app._handle_event(WorkerEvent(kind="pad_map", payload=_pad_map_payload(1)))
            await pilot.pause()
            pv = app.pad_view

            # down moves one row (3 pads) inside the group
            await pilot.press("down", "down", "down")
            await pilot.pause()
            assert pv.cursor == 9 and pv.group_idx == 0

            # bottom row: down clamps at pad 12 — NO cross-group wrap
            await pilot.press("down")
            await pilot.pause()
            assert pv.cursor == 11 and pv.group_idx == 0

            await pilot.press("up")
            await pilot.pause()
            assert pv.cursor == 8 and pv.group_idx == 0

            # left/right clamp within the row
            await pilot.press("left", "left", "left")
            await pilot.pause()
            assert pv.cursor == 6
            await pilot.press("left")
            await pilot.pause()
            assert pv.cursor == 6  # row start
            await pilot.press("right", "right", "right")
            await pilot.pause()
            assert pv.cursor == 8  # row end clamps
            assert pv.group_idx == 0  # never left group A

    asyncio.run(_run())


def test_digits_switch_project_only_in_device_focus(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            # library focus: digits do nothing
            await pilot.press("3")
            await pilot.pause()
            assert app.focus_pane == "library"
            assert not [r for r in _reqs(app, "pad_map") if r.payload["project"] == 3]
            assert app.pad_view.project is None

            # device focus: digit 3 requests project 3's pad map
            await _focus_device(pilot)
            await pilot.press("3")
            await pilot.pause()
            reqs = [r for r in _reqs(app, "pad_map") if r.payload["project"] == 3]
            assert len(reqs) == 1
            assert app.pad_view.project == 3
            # loading placeholder while no map is cached yet
            assert "Loading pad map for project 3" in _grid_text(app)

            app._handle_event(WorkerEvent(kind="pad_map", payload=_pad_map_payload(3)))
            await pilot.pause()
            assert app.pad_view.project == 3
            grid = _grid_text(app)
            assert "[7] 101" in grid
            assert "Loading" not in grid
            assert "project 03" in str(app.query_one("#project", Static).render())

    asyncio.run(_run())


def test_enter_on_device_auditions_pad_under_cursor(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(
            device_name="EP-133",
            debug=False,
        )
        async with app.run_test() as pilot:
            _make_ready(
                app,
                sounds={
                    101: {"name": "101.pcm", "size": 1200, "node_id": 101},
                    102: {"name": "102.pcm", "size": 2400, "node_id": 102},
                },
            )
            await _focus_device(pilot)
            app._handle_event(WorkerEvent(kind="pad_map", payload=_pad_map_payload(1)))
            await pilot.pause()

            # enter plays the pad under the cursor (group A pad 1 -> slot 101)
            await pilot.press("enter")
            await pilot.pause()
            aud = [r.payload["slot"] for r in _reqs(app, "audition")]
            assert aud == [101]

            # move right -> pad index 2 -> slot 102, enter again
            app._handle_event(WorkerEvent(kind="idle", payload={"op": "audition"}))
            await pilot.press("right")
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            aud = [r.payload["slot"] for r in _reqs(app, "audition")]
            assert aud == [101, 102]

            # space (app-level "Listen") also targets the pad under the cursor
            app._handle_event(WorkerEvent(kind="idle", payload={"op": "audition"}))
            await pilot.press("space")
            await pilot.pause()
            aud = [r.payload["slot"] for r in _reqs(app, "audition")]
            assert aud == [101, 102, 102]

    asyncio.run(_run())


def test_enter_on_empty_pad_does_not_audition(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await _focus_device(pilot)
            payload = _pad_map_payload(1)
            payload["pad_map"]["groups"][0]["pads"][0]["slot"] = None
            app._handle_event(WorkerEvent(kind="pad_map", payload=payload))
            await pilot.pause()

            assert "[7] ---" in _grid_text(app)
            await pilot.press("enter")
            await pilot.pause()
            assert _reqs(app, "audition") == []

    asyncio.run(_run())


def test_a_assigns_selected_or_current_slot_to_pad_under_cursor(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await _focus_device(pilot)
            app._handle_event(WorkerEvent(kind="pad_map", payload=_pad_map_payload(1)))
            await pilot.pause()

            # selected slot 105 goes to the pad under the cursor (A1)
            app.state.selected_slots = {105}
            await pilot.press("a")
            await pilot.pause()
            asg = _reqs(app, "assign_pads")
            assert len(asg) == 1
            assert asg[0].payload["project"] == 1
            assert asg[0].payload["assignments"] == [[0, 1, 105]]

            # no selection -> the pad's current slot is re-assigned (A2 -> 102)
            app._handle_event(WorkerEvent(kind="idle", payload={"op": "assign_pads"}))
            app.state.selected_slots = set()
            await pilot.press("right")
            await pilot.pause()
            await pilot.press("a")
            await pilot.pause()
            asg = _reqs(app, "assign_pads")
            assert asg[-1].payload["assignments"] == [[0, 2, 102]]

    asyncio.run(_run())


def test_x_clears_pad_under_cursor(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await _focus_device(pilot)
            app._handle_event(WorkerEvent(kind="pad_map", payload=_pad_map_payload(1)))
            await pilot.pause()

            # clear A1, then switch to group B and clear B1 — group idx flows through
            await pilot.press("x")
            await pilot.pause()
            asg = _reqs(app, "assign_pads")
            assert len(asg) == 1
            assert asg[0].payload["project"] == 1
            assert asg[0].payload["assignments"] == [[0, 1, None]]

            app._handle_event(WorkerEvent(kind="idle", payload={"op": "assign_pads"}))
            await pilot.press("g")
            await pilot.pause()
            await pilot.press("x")
            await pilot.pause()
            asg = _reqs(app, "assign_pads")
            assert asg[-1].payload["assignments"] == [[1, 1, None]]

    asyncio.run(_run())


def test_u_on_device_uploads_and_assigns_first_free_slot_to_pad(monkeypatch, tmp_path):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF....")

    async def fake_pick(app, force_modal=False):
        return [wav]

    monkeypatch.setattr("tui.app.pick_files", fake_pick)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await _focus_device(pilot)
            app._handle_event(WorkerEvent(kind="pad_map", payload=_pad_map_payload(1)))
            await pilot.pause()
            # cursor pad A1 has slot 101 (occupied) -> first free slot is 102
            await pilot.press("u")
            await pilot.pause()
            await pilot.pause()

            up = _reqs(app, "batch_upload")
            assert len(up) == 1
            assert up[0].payload["files_and_slots"] == [(str(wav), 102)]
            asg = _reqs(app, "assign_pads")
            assert len(asg) == 1
            assert asg[0].payload["project"] == 1
            assert asg[0].payload["assignments"] == [[0, 1, 102]]

    asyncio.run(_run())


def test_r_on_device_refreshes_pad_map_without_modal(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await _focus_device(pilot)
            app._handle_event(WorkerEvent(kind="pad_map", payload=_pad_map_payload(1)))
            await pilot.pause()
            n_before = len(_reqs(app, "pad_map"))

            await pilot.press("r")
            await pilot.pause()

            reqs = _reqs(app, "pad_map")
            assert len(reqs) == n_before + 1
            assert reqs[-1].payload["project"] == 1  # refresh the shown project
            assert app.pad_view.loading is True
            assert len(app.screen_stack) == 1  # no rename modal opened

    asyncio.run(_run())


def test_escape_and_tab_return_focus_to_library(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await _focus_device(pilot)
            app._handle_event(WorkerEvent(kind="pad_map", payload=_pad_map_payload(1)))
            await pilot.pause()
            assert app.focus_pane == "device"

            # escape on the faceplate goes back to the library
            await pilot.press("escape")
            await pilot.pause()
            assert app.focus_pane == "library"
            assert app.focused is app.query_one("#slots", DataTable)

            # tab toggles both ways (priority binding)
            await pilot.press("tab")
            await pilot.pause()
            assert app.focus_pane == "device"
            await pilot.press("tab")
            await pilot.pause()
            assert app.focus_pane == "library"

    asyncio.run(_run())


def test_worker_error_renders_in_pad_grid(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await _focus_device(pilot)
            app._handle_event(WorkerEvent(kind="error", payload={"op": "pad_map", "message": "boom"}))
            await pilot.pause()

            assert app.pad_view.error == "boom"
            assert "Error: boom" in _grid_text(app)
            status = str(app.query_one("#status_left", Static).render())
            assert "Error" in status

    asyncio.run(_run())


def test_pad_view_state_movement_is_clamped_within_group():
    """Pure state test: cursor moves clamp inside the active group (no wrap)."""
    pv = PadViewState(pad_map=asdict(_pad_map(1)))
    pv.move_down()
    pv.move_down()
    pv.move_down()
    assert pv.cursor == 9
    pv.move_down()
    assert pv.cursor == 11  # clamped at the last pad, group unchanged
    assert pv.group_idx == 0
    pv.move_up()
    assert pv.cursor == 8
    pv.cursor = 0
    pv.move_left()
    assert pv.cursor == 0  # row start
    for _ in range(4):
        pv.move_right()
    assert pv.cursor == 2  # row end clamps
    # group cycling wraps modulo the four groups
    pv.set_group(3)
    assert pv.group_idx == 3
    pv.set_group(-1)
    assert pv.group_idx == 3
    pv.set_group(4)
    assert pv.group_idx == 0
    # cursor_pad resolves through the active group
    pv.cursor = 0
    assert pv.cursor_pad()["slot"] == 101
    pv.set_group(1)
    assert pv.cursor_pad()["slot"] == 113
