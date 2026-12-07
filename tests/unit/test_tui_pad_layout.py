"""
Tests for the size-aware device faceplate pad grid (tui/pads_screen.py):
adaptive cell width clamped to 10..24 and the single-group render used by
the always-visible #pads panel of the single-screen layout.
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict

from rich.cells import cell_len

from textual.widgets import DataTable

from tui.app import TUIApp
from tui.pads_screen import (
    PadGridWidget,
    PadViewState,
    _cell_w_for,
    render_pad_view,
    render_single_group_grid,
)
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


def _view(group_idx: int = 0, project: int = 1) -> PadViewState:
    return PadViewState(
        project=project,
        projects=[1, 2],
        pad_map=asdict(_pad_map(project)),
        slot_names={100 + g * 12 + i: f"s{100 + g * 12 + i}" for g in range(4) for i in range(1, 13)},
        group_idx=group_idx,
    )


def _lines(text) -> list[str]:
    return str(text).split("\n")


# group A pads 1-12 = slots 101-112, B = 113-124, C = 125-136, D = 137-148


def test_cell_width_fits_pane_and_clamps():
    assert _cell_w_for(0) == 24  # unknown width -> max cell
    assert _cell_w_for(200) == 24
    assert _cell_w_for(53) == 14
    assert 3 * _cell_w_for(53) + 6 <= 53
    assert _cell_w_for(30) == 10  # bottoms out at the new minimum of 10
    assert _cell_w_for(36) == 10
    assert _cell_w_for(42) == 11
    assert _cell_w_for(78) == 23
    assert _cell_w_for(81) == 24
    for w in (10, 30, 36, 40, 53, 80, 120, 200):
        cw = _cell_w_for(w)
        assert 10 <= cw <= 24
        if w >= 36:  # the panel never gets narrower than 36 (device min-width)
            assert 3 * cw + 6 <= w


def test_render_shows_only_the_active_group_at_any_size():
    # the faceplate shows ONE group, however much space the pane has
    for w, h in [(36, 10), (53, 10), (80, 24), (120, 60), (200, 40)]:
        text = render_pad_view(_view(), {}, None, width=w, height=h)
        s = str(text)
        for i in range(1, PADS_PER_GROUP + 1):
            assert f"{100 + i:03d}" in s  # all 12 slots of group A
        assert "s101" in s  # names rendered
        assert "113" not in s  # group B not shown
        assert "125" not in s
        assert "137" not in s
        lines = _lines(text)
        assert len(lines) == 10  # compact grid: 1 border + 4x2 + 1 border
        assert max(cell_len(line) for line in lines) <= 3 * _cell_w_for(w) + 6


def test_render_follows_active_group_idx():
    s = str(render_pad_view(_view(group_idx=2), {}, None, width=80, height=24))
    assert "125" in s and "136" in s  # group C
    assert "101" not in s and "113" not in s and "137" not in s
    s = str(render_pad_view(_view(group_idx=3), {}, None, width=80, height=24))
    assert "137" in s and "148" in s  # group D
    assert "101" not in s


def test_single_group_grid_shape_and_marks():
    v = _view()
    v.cursor = 5
    text = render_single_group_grid(v.pad_map, v.group_idx, v.cursor, v.slot_names, {103}, cell_w=14)
    lines = _lines(text)
    assert len(lines) == 10
    assert max(cell_len(line) for line in lines) == 3 * 14 + 6
    s = str(text)
    assert "[7] 101" in s
    assert "[⏎] 112" in s  # pad index 12 short legend
    assert "●[9] 103" in s  # selected slot gets the marker on its pad head
    # empty pad renders as ---
    pm = asdict(_pad_map(1))
    pm["groups"][0]["pads"][0]["slot"] = None
    s = str(render_single_group_grid(pm, 0, 0, {}, None, cell_w=14))
    assert "[7] ---" in s


def test_render_zero_size_uses_max_cell_width():
    lines = _lines(render_pad_view(_view(), {}, None, 0, 0))
    assert max(cell_len(line) for line in lines) == 3 * 24 + 6  # 78


def test_loading_and_error_states():
    pv = PadViewState(project=2, loading=True)
    assert "Loading pad map for project 2" in str(render_pad_view(pv, {}, None, 80, 24))
    pv = PadViewState(project=None, error="boom")
    assert "Error: boom" in str(render_pad_view(pv, {}, None, 80, 24))
    # an error with an already-loaded map still renders the grid
    pv = PadViewState(project=1, error="boom", pad_map=asdict(_pad_map(1)))
    assert "101" in str(render_pad_view(pv, {}, None, 80, 24))


# ---------------------------------------------------------------------------
# app-level: the #pads widget renders the active group from its live size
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


def _make_ready(app: TUIApp) -> None:
    app._handle_event(WorkerEvent(kind="idle", payload={"op": "refresh_inventory"}))
    app._handle_event(
        WorkerEvent(kind="inventory", payload={"sounds": {101: {"name": "101.pcm", "size": 1200, "node_id": 101}}})
    )


def _pad_map_payload(project: int = 1) -> dict:
    return {
        "project": project,
        "projects": [1, 2],
        "slot_names": {"101": "101.pcm"},
        "pad_map": asdict(_pad_map(project)),
    }


def test_pad_widget_renders_active_group_at_large_terminal(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test(size=(160, 50)) as pilot:
            _make_ready(app)
            # device panel is visible without any mode toggle; no Tab needed
            assert app.query_one("#pads", PadGridWidget).display is True
            assert app.query_one("#slots", DataTable).display is True
            app._handle_event(WorkerEvent(kind="pad_map", payload=_pad_map_payload(1)))
            await pilot.pause()
            grid = str(app.query_one("#pads", PadGridWidget).render())
            assert "[7] 101" in grid  # group A (active)
            assert "113" not in grid  # still only ONE group, even at 160 cols
            assert "137" not in grid
            lines = grid.split("\n")
            assert len(lines) == 10
            # device panel is clamp(36..56, 45% of 160) = 56 wide -> cell 15
            assert max(cell_len(line) for line in lines) <= 3 * 15 + 6

    asyncio.run(_run())


def test_pad_widget_fits_minimum_terminal(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test(size=(80, 24)) as pilot:
            _make_ready(app)
            app._handle_event(WorkerEvent(kind="pad_map", payload=_pad_map_payload(1)))
            await pilot.pause()
            grid = str(app.query_one("#pads", PadGridWidget).render())
            assert "[7] 101" in grid
            assert "113" not in grid
            lines = grid.split("\n")
            assert len(lines) == 10
            # device panel is 36 wide at 80 cols -> cell clamps to 10 -> grid 36
            assert max(cell_len(line) for line in lines) <= 36

    asyncio.run(_run())
