"""
cli/cmd_pads.py - `krate pads`: show which sample each pad triggers.

Renders the pad grid of a project (groups A-D, twelve pads each) like the
official EP sample tool: every pad cell shows the keypad key that triggers
it and the assigned sample slot + name. With --set GROUP PAD SLOT it instead
assigns a sample slot to a pad (SLOT 0 clears it) and exits.
"""

from core.client import EP133Client
from core.pads import GROUP_LABELS, MAX_PROJECTS
from cli.display import View
from cli.naming import choose_display_name


def _slot_display_names(client, sounds: dict[int, dict], slots: list[int]) -> dict[int, str]:
    """Resolve display names for the given slots (node metadata preferred)."""
    names: dict[int, str] = {}
    for slot in slots:
        entry = sounds.get(slot) or {}
        fs_name = str(entry.get("name") or "")
        node_name = None
        node_id = int(entry.get("node_id") or 0)
        if node_id:
            try:
                meta = client.get_node_metadata(node_id)
                if meta:
                    node_name = meta.get("name") or meta.get("sym")
            except Exception:
                node_name = None
        names[slot] = choose_display_name(fs_name, None, node_name, slot, "auto")
    return names


def cmd_pads(args, view: View):
    project = getattr(args, "project", None)
    show_all = bool(getattr(args, "all", False))
    sets = getattr(args, "set", None) or []

    if project is not None:
        project = int(project)
        if not 1 <= project <= MAX_PROJECTS:
            view.error(f"Project must be 1-{MAX_PROJECTS}")
            return 1

    with EP133Client(args.device) as client:
        if sets:
            target = project
            if target is None:
                target = client.get_active_project()
                if target is None:
                    view.error("Could not determine the active project; use --project N")
                    return 1
            for group_label, index_str, slot_str in sets:
                try:
                    group = GROUP_LABELS.index(str(group_label).upper())
                    index = int(index_str)
                    slot = int(slot_str)
                except ValueError:
                    view.error(f"Invalid --set {group_label} {index_str} {slot_str}: group A-D, pad 1-12, slot 0-999")
                    return 1
                client.set_pad_slot(target, group, index, slot if slot > 0 else None)
                label = f"{str(group_label).upper()}{index}"
                if slot > 0:
                    view.success(f"Project {target} pad {label} -> slot {slot:03d}")
                else:
                    view.success(f"Project {target} pad {label} cleared")
            return 0

        if show_all:
            projects = client.list_projects() or list(range(1, MAX_PROJECTS + 1))
        elif project is not None:
            projects = [project]
        else:
            active = client.get_active_project()
            if active is None:
                view.error("Could not determine the active project; use --project N or --all")
                return 1
            projects = [active]

        view.step(f"Reading pad assignments (project {'/'.join(str(p) for p in projects)})...")

        pad_maps = []
        for p in projects:
            pad_map = client.read_pad_map(p, progress=view.progress)
            pad_maps.append(pad_map)

        sounds = client.list_sounds()
        used = sorted({slot for pm in pad_maps for slot in pm.used_slots()})
        slot_names = _slot_display_names(client, sounds, used)

        for pad_map in pad_maps:
            view.render_pad_map(pad_map, slot_names)

    return 0
