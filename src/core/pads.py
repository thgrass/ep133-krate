"""
core/pads.py - EP-133 pad assignment model.

The EP-133 stores, per project, four groups (A-D) of twelve pads. Each pad
is a filesystem node whose ``sym`` metadata field points at a sample slot in
the shared /sounds library, plus ``sample.start`` / ``sample.end`` trim
points in frames. Node layout (see PROTOCOL.md, "Filesystem and projects"):

    2000              /projects
    2000 + 1000*P     project P (1-9)
    project + 100     groups directory
    project + 200 + 100*G   group G (A=0, B=1, C=2, D=3)
    group + index     pad, index 1-12 from the top left across each row

Pad index counts from the top left across each row, so the physical pad
grid is::

    1  2  3
    4  5  6
    7  8  9
    10 11 12

The numeric keypad maps onto pad indexes as (see PROTOCOL.md)::

    7 8 9     -> 01 02 03
    4 5 6     -> 04 05 06
    1 2 3     -> 07 08 09
    . 0 enter -> 10 11 12
"""
from __future__ import annotations

from dataclasses import dataclass, field

PROJECTS_NODE = 2000
MAX_PROJECTS = 9
GROUPS_PER_PROJECT = 4
GROUP_LABELS = ("A", "B", "C", "D")
PADS_PER_GROUP = 12

#: Keypad key that selects each pad index (1-12).
KEYPAD_KEYS = {
    1: "7", 2: "8", 3: "9",
    4: "4", 5: "5", 6: "6",
    7: "1", 8: "2", 9: "3",
    10: ".", 11: "0", 12: "enter",
}


def project_node(project: int) -> int:
    """Filesystem node of project P (1-9)."""
    return PROJECTS_NODE + 1000 * project


def project_from_node(node_id: int) -> int | None:
    """Project number for a project node, or None if not a project node."""
    if node_id > PROJECTS_NODE and (node_id - PROJECTS_NODE) % 1000 == 0:
        project = (node_id - PROJECTS_NODE) // 1000
        if 1 <= project <= MAX_PROJECTS:
            return project
    return None


def groups_dir_node(project_node_id: int) -> int:
    return project_node_id + 100


def group_node(project_node_id: int, group: int) -> int:
    """Node of group `group` (0-3 = A-D) inside a project node."""
    return project_node_id + 200 + 100 * group


def pad_node(group_node_id: int, index: int) -> int:
    """Node of pad `index` (1-12) inside a group node."""
    return group_node_id + index


@dataclass
class PadAssignment:
    """One pad: which sample slot it triggers, plus trim points."""

    index: int  # 1-12, top left across each row
    node_id: int
    slot: int | None = None  # sample slot from the pad's `sym` metadata
    start: int | None = None  # sample.start trim in frames
    end: int | None = None  # sample.end trim in frames

    @property
    def keypad(self) -> str:
        return KEYPAD_KEYS.get(self.index, "?")


@dataclass
class PadGroup:
    """One group (A-D) of twelve pads."""

    label: str  # "A".."D"
    node_id: int
    pads: list[PadAssignment] = field(default_factory=list)

    def pad(self, index: int) -> PadAssignment | None:
        for p in self.pads:
            if p.index == index:
                return p
        return None


@dataclass
class PadMap:
    """Full pad assignment for one project."""

    project: int  # 1-9
    node_id: int
    name: str = ""
    groups: list[PadGroup] = field(default_factory=list)

    def pad(self, group_label: str, index: int) -> PadAssignment | None:
        for g in self.groups:
            if g.label == group_label:
                return g.pad(index)
        return None

    def used_slots(self) -> list[int]:
        """Sorted sample slots referenced by any pad in this project."""
        return sorted({p.slot for g in self.groups for p in g.pads if p.slot})


def assigned_pads(client) -> list[tuple[int, int, int]]:
    """All pads currently assigned a sample, as (project, group_idx, pad index)."""
    projects = client.list_projects() or list(range(1, MAX_PROJECTS + 1))
    assigned: list[tuple[int, int, int]] = []
    for project in projects:
        pad_map = client.read_pad_map(project)
        for g, group in enumerate(pad_map.groups):
            for pad in group.pads:
                if pad.slot is not None:
                    assigned.append((project, g, pad.index))
    return assigned


def clear_all_pads(client, assigned: list[tuple[int, int, int]] | None = None, progress=None) -> int:
    """Clear every pad assignment in every project on the device.

    Reads each project's pad map first (unless *assigned* is given, see
    :func:`assigned_pads`) so only pads that are actually assigned get a
    write. Returns the number of pads cleared.
    """
    if assigned is None:
        assigned = assigned_pads(client)

    total = len(assigned)
    for k, (project, group, index) in enumerate(assigned, start=1):
        if progress:
            label = f"{GROUP_LABELS[group] if 0 <= group < len(GROUP_LABELS) else group}{index}"
            progress(k, total, f"Clearing pad {label} of project {project}")
        client.set_pad_slot(project, group, index, None)
    return total
