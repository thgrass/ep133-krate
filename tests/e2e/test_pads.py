"""
E2E tests for the pad-assignment view (krate pads / client.read_pad_map).

Run against the emulator with: pytest -m e2e --emulator tests/e2e/test_pads.py
"""
import pytest

from core.pads import (
    GROUP_LABELS,
    PADS_PER_GROUP,
    project_node,
    pad_node,
)

pytestmark = pytest.mark.e2e


class TestPadMap:
    def test_list_projects(self, ep133_client):
        projects = ep133_client.list_projects()
        assert projects == list(range(1, 10))

    def test_active_project(self, ep133_client):
        assert ep133_client.get_active_project() == 1

    def test_read_pad_map_active_project(self, ep133_client):
        pm = ep133_client.read_pad_map(1)
        assert pm.project == 1
        assert pm.node_id == project_node(1)
        assert [g.label for g in pm.groups] == list(GROUP_LABELS)
        for g, group in enumerate(pm.groups):
            assert len(group.pads) == PADS_PER_GROUP
            for i, pad in enumerate(group.pads, 1):
                assert pad.index == i
                assert pad.node_id == pad_node(group.node_id, i)
                # emulator default: project 1 group g pad i -> slot g*12 + i
                assert pad.slot == g * PADS_PER_GROUP + i

    def test_pad_keypad_mapping(self, ep133_client):
        pm = ep133_client.read_pad_map(1)
        assert pm.pad("A", 1).keypad == "7"
        assert pm.pad("A", 12).keypad == "enter"

    def test_higher_project_partially_assigned(self, ep133_client):
        # emulator has 120 samples: project 3 maps to slots 97-144, so only
        # slots up to 120 are assigned (group A 97-108, group B 109-120)
        pm = ep133_client.read_pad_map(3)
        assert pm.pad("A", 1).slot == 97
        assert pm.pad("B", 12).slot == 120
        assert pm.pad("C", 1).slot is None
        assert pm.pad("D", 1).slot is None

    def test_read_pad_map_rejects_bad_project(self, ep133_client):
        with pytest.raises(Exception):
            ep133_client.read_pad_map(0)
        with pytest.raises(Exception):
            ep133_client.read_pad_map(10)
