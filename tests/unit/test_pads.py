"""
Tests for the pad-assignment view: core.pads addressing, client.read_pad_map,
cmd_pads command wiring, and View.render_pad_map implementations.
"""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import cli.cmd_pads
from cli.display import View, TerminalView, JsonView
from core.client import EP133Client
from core.pads import (
    PROJECTS_NODE,
    MAX_PROJECTS,
    GROUP_LABELS,
    PADS_PER_GROUP,
    KEYPAD_KEYS,
    PadMap,
    PadGroup,
    PadAssignment,
    assigned_pads,
    clear_all_pads,
    project_node,
    project_from_node,
    groups_dir_node,
    group_node,
    pad_node,
)


# ---------------------------------------------------------------------------
# core.pads addressing
# ---------------------------------------------------------------------------

def test_node_addressing():
    assert PROJECTS_NODE == 2000
    assert project_node(1) == 3000
    assert project_node(7) == 9000
    assert project_node(9) == 11000
    assert project_from_node(3000) == 1
    assert project_from_node(9000) == 7
    assert project_from_node(2000) is None
    assert project_from_node(2500) is None
    assert project_from_node(12000) is None
    # project 7 layout matches the captured sniffer evidence (9200 group A, 9502 pad D2)
    assert groups_dir_node(9000) == 9100
    assert group_node(9000, 0) == 9200
    assert group_node(9000, 3) == 9500
    assert pad_node(9200, 1) == 9201
    assert pad_node(9500, 2) == 9502
    assert pad_node(9200, 12) == 9212


def test_keypad_keys_cover_all_pads():
    assert sorted(KEYPAD_KEYS) == list(range(1, PADS_PER_GROUP + 1))
    # PROTOCOL.md keypad mapping: 7 8 9 -> pads 1-3, . 0 enter -> pads 10-12
    assert KEYPAD_KEYS[1] == "7"
    assert KEYPAD_KEYS[3] == "9"
    assert KEYPAD_KEYS[7] == "1"
    assert KEYPAD_KEYS[10] == "."
    assert KEYPAD_KEYS[11] == "0"
    assert KEYPAD_KEYS[12] == "enter"


def test_pad_map_used_slots():
    pm = PadMap(project=1, node_id=3000, groups=[
        PadGroup(label="A", node_id=3200, pads=[
            PadAssignment(index=1, node_id=3201, slot=5),
            PadAssignment(index=2, node_id=3202, slot=None),
            PadAssignment(index=3, node_id=3203, slot=5),
        ]),
    ])
    assert pm.used_slots() == [5]
    assert pm.pad("A", 2).slot is None
    assert pm.pad("B", 1) is None


# ---------------------------------------------------------------------------
# client.read_pad_map (stubbed transport-level methods)
# ---------------------------------------------------------------------------

def _stub_client(meta_by_node: dict[int, dict], dirs_by_node: dict[int, list[dict]] | None = None):
    client = EP133Client(transport=object())
    client.get_node_metadata = lambda node_id, _m=meta_by_node: _m.get(node_id)  # noqa: E731
    client.list_directory = lambda node_id=1000, _d=dirs_by_node or {}: _d.get(node_id, [])  # noqa: E731
    return client


def test_read_pad_map_parses_sym_and_trim():
    pnode = project_node(2)
    meta = {pnode: {"name": "project 2"}}
    for g in range(4):
        gnode = group_node(pnode, g)
        for i in range(1, 13):
            meta[pad_node(gnode, i)] = {
                "sym": 10 + g * 12 + i,
                "sample.start": 0,
                "sample.end": 8006,
            }
    client = _stub_client(meta)
    pm = client.read_pad_map(2)

    assert pm.project == 2
    assert pm.node_id == pnode
    assert pm.name == "project 2"
    assert [g.label for g in pm.groups] == list(GROUP_LABELS)
    group_a = pm.groups[0]
    assert len(group_a.pads) == PADS_PER_GROUP
    assert group_a.pads[0].slot == 11
    assert group_a.pads[2].end == 8006
    assert pm.pad("D", 12).slot == 10 + 3 * 12 + 12


def test_read_pad_map_treats_nonpositive_sym_as_empty():
    pnode = project_node(1)
    meta = {}
    for g in range(4):
        gnode = group_node(pnode, g)
        for i in range(1, 13):
            meta[pad_node(gnode, i)] = {"sym": -1} if i == 1 else {}
    client = _stub_client(meta)
    pm = client.read_pad_map(1)
    assert pm.pad("A", 1).slot is None
    assert pm.pad("A", 2).slot is None
    assert pm.used_slots() == []


def test_read_pad_map_rejects_bad_project():
    client = _stub_client({})
    with pytest.raises(Exception):
        client.read_pad_map(0)
    with pytest.raises(Exception):
        client.read_pad_map(MAX_PROJECTS + 1)


def test_set_pad_slot_writes_sym_on_pad_node():
    client = _stub_client({})
    calls = []
    client.set_node_metadata = lambda node, meta: calls.append((node, meta))  # noqa: E731
    client.set_pad_slot(2, 1, 3, 105)
    assert calls == [(pad_node(group_node(project_node(2), 1), 3), {"sym": 105})]


def test_set_pad_slot_none_clears_pad():
    client = _stub_client({})
    calls = []
    client.set_node_metadata = lambda node, meta: calls.append((node, meta))  # noqa: E731
    client.set_pad_slot(1, 0, 1, None)
    assert calls == [(pad_node(group_node(project_node(1), 0), 1), {"sym": 0})]


# ---------------------------------------------------------------------------
# core.pads.assigned_pads / clear_all_pads
# ---------------------------------------------------------------------------

def _pad_stub_client(assigned: dict[int, dict[tuple[int, int], int]]):
    """Client stub with all 9 projects present and the given pads assigned.

    *assigned* maps project -> {(group_idx, pad_index): slot}.
    """
    dirs = {
        PROJECTS_NODE: [
            {"is_dir": True, "node_id": project_node(p)} for p in range(1, MAX_PROJECTS + 1)
        ]
    }
    meta = {}
    for p, pads in assigned.items():
        for g in range(4):
            gnode = group_node(project_node(p), g)
            for i in range(1, PADS_PER_GROUP + 1):
                slot = pads.get((g, i))
                meta[pad_node(gnode, i)] = {"sym": slot} if slot else {}
    client = _stub_client(meta, dirs)
    calls = []
    client.set_node_metadata = lambda node, patch: calls.append((node, patch))  # noqa: E731
    client.calls = calls
    return client


def test_assigned_pads_lists_only_assigned_pads():
    client = _pad_stub_client({1: {(0, 1): 5, (3, 12): 60}, 9: {(1, 2): 7}})
    assert sorted(assigned_pads(client)) == [(1, 0, 1), (1, 3, 12), (9, 1, 2)]


def test_clear_all_pads_writes_sym_zero_to_assigned_pads_only():
    client = _pad_stub_client({1: {(0, 1): 5}, 2: {(2, 3): 40}})
    progress = []
    n = clear_all_pads(client, progress=lambda c, t, m: progress.append((c, t, m)))
    assert n == 2
    assert client.calls == [
        (pad_node(group_node(project_node(1), 0), 1), {"sym": 0}),
        (pad_node(group_node(project_node(2), 2), 3), {"sym": 0}),
    ]
    assert len(progress) == 2
    assert progress[-1][0] == progress[-1][1] == 2


def test_clear_all_pads_on_clean_device_writes_nothing():
    client = _pad_stub_client({})
    assert clear_all_pads(client) == 0
    assert client.calls == []


def test_set_pad_slot_validates_ranges():
    client = _stub_client({})
    client.update_node_metadata = lambda node, patch: None  # noqa: E731
    with pytest.raises(Exception):
        client.set_pad_slot(0, 0, 1, 5)
    with pytest.raises(Exception):
        client.set_pad_slot(1, 4, 1, 5)
    with pytest.raises(Exception):
        client.set_pad_slot(1, 0, 13, 5)


def test_list_projects_and_active_project():
    dirs = {
        PROJECTS_NODE: [
            {"node_id": project_node(p), "is_dir": True, "name": str(p), "flags": 0x02, "size": 0}
            for p in (1, 2, 7)
        ]
    }
    meta = {PROJECTS_NODE: {"active": project_node(7)}}
    client = _stub_client(meta, dirs)
    assert client.list_projects() == [1, 2, 7]
    assert client.get_active_project() == 7

    client2 = _stub_client({PROJECTS_NODE: {}})
    assert client2.get_active_project() is None


# ---------------------------------------------------------------------------
# cmd_pads wiring (FakeClient + Mock(spec=View))
# ---------------------------------------------------------------------------

def _args(**kwargs):
    base = {"device": None, "yes": True, "project": None, "all": False, "set": []}
    base.update(kwargs)
    return SimpleNamespace(**base)


class FakePadsClient:
    def __init__(self):
        self._pnode = project_node(1)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def list_projects(self):
        return [1, 2]

    def get_active_project(self):
        return 1

    def list_sounds(self):
        return {5: {"name": "005.pcm", "size": 100, "node_id": 5}}

    def get_node_metadata(self, node_id):
        if node_id == 5:
            return {"name": "kick"}
        return None

    def read_pad_map(self, project, progress=None):
        self.calls.append(project)
        if progress:
            progress(1, 1, "done")
        pm = PadMap(project=project, node_id=project_node(project), name=f"project {project}")
        for g, label in enumerate(GROUP_LABELS):
            gnode = group_node(project_node(project), g)
            group = PadGroup(label=label, node_id=gnode)
            for i in range(1, PADS_PER_GROUP + 1):
                group.pads.append(
                    PadAssignment(
                        index=i,
                        node_id=pad_node(gnode, i),
                        slot=5 if i == 1 else None,
                    )
                )
            pm.groups.append(group)
        return pm


def _make_view() -> Mock:
    return Mock(spec=View)


def test_cmd_pads_defaults_to_active_project(monkeypatch):
    client = FakePadsClient()
    monkeypatch.setattr(cli.cmd_pads, "EP133Client", lambda *_: client)
    view = _make_view()

    assert cli.cmd_pads.cmd_pads(_args(), view) == 0
    assert client.calls == [1]
    view.render_pad_map.assert_called_once()
    pm, names = view.render_pad_map.call_args[0]
    assert pm.project == 1
    assert names == {5: "kick"}


def test_cmd_pads_explicit_project(monkeypatch):
    client = FakePadsClient()
    monkeypatch.setattr(cli.cmd_pads, "EP133Client", lambda *_: client)
    view = _make_view()

    assert cli.cmd_pads.cmd_pads(_args(project=2), view) == 0
    assert client.calls == [2]


def test_cmd_pads_all_projects(monkeypatch):
    client = FakePadsClient()
    monkeypatch.setattr(cli.cmd_pads, "EP133Client", lambda *_: client)
    view = _make_view()

    assert cli.cmd_pads.cmd_pads(_args(all=True), view) == 0
    assert client.calls == [1, 2]
    assert view.render_pad_map.call_count == 2


def test_cmd_pads_rejects_invalid_project(monkeypatch):
    client = FakePadsClient()
    monkeypatch.setattr(cli.cmd_pads, "EP133Client", lambda *_: client)
    view = _make_view()

    assert cli.cmd_pads.cmd_pads(_args(project=0), view) == 1
    assert cli.cmd_pads.cmd_pads(_args(project=10), view) == 1
    view.error.assert_called()
    assert not client.calls


def test_cmd_pads_errors_when_no_active_project(monkeypatch):
    client = FakePadsClient()
    client.get_active_project = lambda: None
    monkeypatch.setattr(cli.cmd_pads, "EP133Client", lambda *_: client)
    view = _make_view()

    assert cli.cmd_pads.cmd_pads(_args(), view) == 1
    view.error.assert_called_once()
    assert "--project" in view.error.call_args[0][0]


# ---------------------------------------------------------------------------
# View.render_pad_map implementations
# ---------------------------------------------------------------------------

def _sample_pad_map() -> PadMap:
    pm = PadMap(project=7, node_id=9000, name="gig set")
    for g, label in enumerate(GROUP_LABELS):
        gnode = group_node(9000, g)
        group = PadGroup(label=label, node_id=gnode)
        for i in range(1, PADS_PER_GROUP + 1):
            slot = 70 + i if label == "A" else None
            group.pads.append(
                PadAssignment(
                    index=i,
                    node_id=pad_node(gnode, i),
                    slot=slot,
                    start=0,
                    end=8006,
                )
            )
        pm.groups.append(group)
    return pm


def test_terminal_view_renders_grid(capsys):
    view = TerminalView()
    view.render_pad_map(_sample_pad_map(), {71: "kick", 72: "snare"})
    out = capsys.readouterr().out

    assert "Project 7" in out
    assert "gig set" in out
    for label in GROUP_LABELS:
        assert f"Group {label}" in out
    # pad headers show keypad key and slot
    assert "[7] 071" in out
    assert "[enter] ---" in out
    # sample names resolved from slot_names
    assert "kick" in out
    assert "snare" in out
    assert "(empty)" in out
    # grid borders drawn (4 pad rows -> 5 horizontal lines per group)
    assert out.count("┌") == 4
    assert out.count("└") == 4


def test_json_view_renders_structured_output(capsys):
    view = JsonView()
    view.render_pad_map(_sample_pad_map(), {71: "kick"})
    data = json.loads(capsys.readouterr().out)

    assert data["project"] == 7
    assert data["node_id"] == 9000
    assert data["name"] == "gig set"
    assert [g["label"] for g in data["groups"]] == ["A", "B", "C", "D"]
    group_a = data["groups"][0]
    pad1 = group_a["pads"][0]
    assert pad1["index"] == 1
    assert pad1["keypad"] == "7"
    assert pad1["slot"] == 71
    assert pad1["name"] == "kick"
    assert pad1["sample.end"] == 8006
    assert data["groups"][1]["pads"][0]["slot"] is None
    assert data["groups"][1]["pads"][0]["name"] is None


def test_cmd_pads_set_assigns_and_clears(monkeypatch):
    class SetClient(FakePadsClient):
        def set_pad_slot(self, project, group, index, slot):
            self.calls.append(("set_pad_slot", project, group, index, slot))

    client = SetClient()
    monkeypatch.setattr(cli.cmd_pads, "EP133Client", lambda *_: client)
    view = Mock(spec=View)

    rc = cli.cmd_pads.cmd_pads(_args(project=2, set=[["A", "3", "105"], ["b", "1", "0"]]), view)

    assert rc == 0
    assert ("set_pad_slot", 2, 0, 3, 105) in client.calls
    assert ("set_pad_slot", 2, 1, 1, None) in client.calls  # slot 0 clears
    view.render_pad_map.assert_not_called()


def test_cmd_pads_set_rejects_bad_group(monkeypatch):
    client = FakePadsClient()
    monkeypatch.setattr(cli.cmd_pads, "EP133Client", lambda *_: client)
    view = Mock(spec=View)

    rc = cli.cmd_pads.cmd_pads(_args(project=1, set=[["Z", "1", "5"]]), view)

    assert rc == 1
    view.error.assert_called_once()
