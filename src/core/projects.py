"""
core/projects.py - Project management and whole-device file transfers.

Sits above the protocol/session layer (core/client.py): the client owns the
device conversation (metadata SET/GET, GET/PUT of files), this module owns the
workflows — listing/activating/renaming projects and downloading/uploading an
entire project or every file on the device.

Layout used by download_all/upload_all (a full device backup)::

    <dir>/manifest.json      {"slots": {"1": "samples/001_kick.wav", ...},
                              "projects": {"1": "projects/project_1.tar", ...},
                              "names": {"1": "kick", ...}}
    <dir>/samples/NNN_name.wav
    <dir>/projects/project_N.tar
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from .backup import sanitize_filename_part
from .client import EP133Client, EP133Error
from .pads import (
    GROUP_LABELS,
    MAX_PROJECTS,
    assigned_pads,
    clear_all_pads,
    group_node,
    pad_node,
    project_node,
)

MANIFEST_NAME = "manifest.json"
SAMPLES_DIR = "samples"
PROJECTS_DIR = "projects"


@dataclass
class ProjectInfo:
    project: int  # 1-9
    node_id: int
    name: str
    active: bool


def validate_project(project: Any) -> int:
    try:
        project = int(project)
    except (TypeError, ValueError):
        raise EP133Error(f"Project must be 1-{MAX_PROJECTS}, got {project!r}")
    if not 1 <= project <= MAX_PROJECTS:
        raise EP133Error(f"Project must be 1-{MAX_PROJECTS}, got {project}")
    return project


def default_project_name(project: int) -> str:
    """Factory default project name (matches a fresh device / list fallback)."""
    return f"project {validate_project(project)}"


def reset_projects(client: EP133Client, progress: Optional[Callable[[int, int, str], None]] = None) -> dict:
    """Reset every project on the device to factory-fresh state.

    Clears all pad assignments (sym=0), resets each group's active pad to
    pad 1, restores the default project name, and activates project 1.
    The project containers themselves are permanent on the EP-133 (there are
    always 9), so they are reset, not deleted.

    Returns {"pads_cleared": int, "projects_reset": int}.
    """
    projects = client.list_projects() or list(range(1, MAX_PROJECTS + 1))
    assigned = assigned_pads(client)
    extra = len(projects) * (len(GROUP_LABELS) + 1) + 1
    total = len(assigned) + extra
    state = {"done": 0}

    def _pad_progress(curr: int, _t: int, msg: str) -> None:
        if progress:
            progress(curr, total, msg)

    def _tick(msg: str) -> None:
        state["done"] += 1
        if progress:
            progress(state["done"], total, msg)

    clear_all_pads(client, assigned=assigned, progress=_pad_progress)
    state["done"] = len(assigned)

    for project in projects:
        pnode = project_node(project)
        for g, label in enumerate(GROUP_LABELS):
            gnode = group_node(pnode, g)
            _tick(f"Reset active pad of group {label} in project {project}")
            client.update_node_metadata(gnode, {"active": pad_node(gnode, 1)})
        _tick(f"Reset name of project {project}")
        client.rename_project(project, default_project_name(project))

    _tick("Activate project 1")
    client.set_active_project(1)

    return {"pads_cleared": len(assigned), "projects_reset": len(projects)}


def apply_factory_tar(client: EP133Client, tar_path, progress: Optional[Callable[[int, int, str], None]] = None) -> dict:
    """Upload a factory project TAR over every project on the device.

    Each PUT replaces the whole project archive (pads, patterns, scenes,
    settings, fx_settings) and reloads the project; afterwards project 1 is
    active again. Use a TAR captured from a fresh device of the same firmware
    (e.g. `krate get-project 1 factory.tar`) — archive members are
    firmware-specific. Returns {"projects": [...]}.
    """
    tar_path = Path(tar_path)
    if not tar_path.is_file():
        raise EP133Error(f"Factory TAR not found: {tar_path}")
    projects = client.list_projects() or list(range(1, MAX_PROJECTS + 1))
    total = len(projects) + 1
    done = 0
    for p in projects:
        done += 1
        if progress:
            progress(done, total, f"Upload factory TAR → project {p}")
        client.put_project(p, tar_path)
    done += 1
    if progress:
        progress(done, total, "Activate project 1")
    client.set_active_project(1)
    return {"projects": projects}


def list_project_infos(client: EP133Client) -> list[ProjectInfo]:
    """All projects on the device with name and active flag."""
    active = client.get_active_project()
    infos: list[ProjectInfo] = []
    for p in client.list_projects():
        meta = client.get_node_metadata(project_node(p))
        name = ""
        if isinstance(meta, dict):
            name = str(meta.get("name") or "")
        infos.append(
            ProjectInfo(
                project=p,
                node_id=project_node(p),
                name=name or f"project {p}",
                active=(p == active),
            )
        )
    return infos


def sample_filename(slot: int, name: str = "") -> str:
    """Filesystem-safe sample filename: NNN_name.wav."""
    safe = sanitize_filename_part(name) if name else ""
    base = f"{slot:03d}_{safe}" if safe else f"{slot:03d}"
    return base + ".wav"


def project_filename(project: int) -> str:
    return f"project_{validate_project(project)}.tar"


def _slot_from_filename(stem: str) -> int | None:
    m = re.match(r"^(\d{1,3})", stem)
    return int(m.group(1)) if m else None


def _project_from_filename(name: str) -> int | None:
    m = re.match(r"^project_(\d{1,2})\.tar$", name)
    if not m:
        return None
    try:
        return validate_project(int(m.group(1)))
    except EP133Error:
        return None


def download_project(
    client: EP133Client,
    project: int,
    output_path=None,
    progress: Optional[Callable[[int, int, str], None]] = None,
) -> Path:
    """Download one entire project as a TAR archive."""
    return client.download_project(validate_project(project), output_path, progress=progress)


def upload_project(
    client: EP133Client,
    project: int,
    tar_path,
    progress: Optional[Callable[[int, int], None]] = None,
) -> None:
    """Upload a project TAR (replaces the whole project and reloads it)."""
    client.put_project(validate_project(project), Path(tar_path), progress_callback=progress)


def download_all(
    client: EP133Client,
    out_dir,
    progress: Optional[Callable[[int, int, str], None]] = None,
) -> Path:
    """Download every file on the device: all samples (WAV) + all project TARs.

    Returns the output directory containing manifest.json, samples/ and
    projects/.
    """
    out_dir = Path(out_dir)
    samples_dir = out_dir / SAMPLES_DIR
    projects_dir = out_dir / PROJECTS_DIR
    samples_dir.mkdir(parents=True, exist_ok=True)
    projects_dir.mkdir(parents=True, exist_ok=True)

    manifest: dict[str, Any] = {"slots": {}, "projects": {}, "names": {}}

    sounds = client.list_sounds()
    slots = sorted(sounds)
    for i, slot in enumerate(slots, 1):
        entry = sounds[slot]
        node_id = int(entry.get("node_id") or slot)
        meta = client.get_node_metadata(node_id)
        name = ""
        if isinstance(meta, dict):
            name = str(meta.get("name") or "")
        if not name:
            name = str(entry.get("name") or "")
        fname = sample_filename(slot, name)
        if progress:
            progress(i, len(slots), f"slot {slot:03d}")
        # pass the listing entry so get() skips a full list_sounds() per slot
        client.get(slot, samples_dir / fname, node_entry=entry)
        manifest["slots"][str(slot)] = f"{SAMPLES_DIR}/{fname}"
        manifest["names"][str(slot)] = name

    projects = client.list_projects()
    for i, p in enumerate(projects, 1):
        fname = project_filename(p)
        if progress:
            progress(i, len(projects), f"project {p}")
        download_project(client, p, projects_dir / fname)
        manifest["projects"][str(p)] = f"{PROJECTS_DIR}/{fname}"

    (out_dir / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return out_dir


def upload_all(
    client: EP133Client,
    src_dir,
    progress: Optional[Callable[[int, int, str], None]] = None,
) -> dict[str, Any]:
    """Upload all files from a download_all directory back to the device.

    Reads manifest.json when present; otherwise scans samples/*.wav (slot from
    the NNN filename prefix) and projects/project_N.tar. Returns a summary
    {"uploaded_slots": [...], "uploaded_projects": [...], "skipped": [...]}.
    """
    src_dir = Path(src_dir)
    if not src_dir.is_dir():
        raise EP133Error(f"Directory not found: {src_dir}")

    manifest: dict[str, Any] = {}
    manifest_path = src_dir / MANIFEST_NAME
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise EP133Error(f"Cannot read {manifest_path}: {e}")

    slot_entries: dict[int, str] = {}
    for slot_str, rel in (manifest.get("slots") or {}).items():
        try:
            slot_entries[int(slot_str)] = str(rel)
        except (TypeError, ValueError):
            continue
    if not slot_entries:
        samples_dir = src_dir / SAMPLES_DIR
        if samples_dir.is_dir():
            for f in sorted(samples_dir.glob("*.wav")):
                slot = _slot_from_filename(f.stem)
                if slot:
                    slot_entries[slot] = f"{SAMPLES_DIR}/{f.name}"

    project_entries: dict[int, str] = {}
    for p_str, rel in (manifest.get("projects") or {}).items():
        try:
            project_entries[validate_project(int(p_str))] = str(rel)
        except (TypeError, ValueError, EP133Error):
            continue
    if not project_entries:
        projects_dir = src_dir / PROJECTS_DIR
        if projects_dir.is_dir():
            for f in sorted(projects_dir.glob("*.tar")):
                p = _project_from_filename(f.name)
                if p is not None:
                    project_entries[p] = f"{PROJECTS_DIR}/{f.name}"

    names = manifest.get("names") or {}

    summary: dict[str, Any] = {"uploaded_slots": [], "uploaded_projects": [], "skipped": []}
    total = len(slot_entries) + len(project_entries)
    done = 0

    for slot in sorted(slot_entries):
        rel = slot_entries[slot]
        path = src_dir / rel
        done += 1
        if not path.exists():
            summary["skipped"].append(rel)
            continue
        if progress:
            progress(done, total, f"slot {slot:03d}")
        name = names.get(str(slot)) or None
        client.put(path, slot, name=name)
        summary["uploaded_slots"].append(slot)

    for p in sorted(project_entries):
        rel = project_entries[p]
        path = src_dir / rel
        done += 1
        if not path.exists():
            summary["skipped"].append(rel)
            continue
        if progress:
            progress(done, total, f"project {p}")
        upload_project(client, p, path)
        summary["uploaded_projects"].append(p)

    return summary
