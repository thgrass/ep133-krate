from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class WorkerRequest:
    op: str
    payload: dict[str, Any] = field(default_factory=dict)


def refresh_inventory() -> WorkerRequest:
    return WorkerRequest(op="refresh_inventory")


def fetch_details(slot: int) -> WorkerRequest:
    return WorkerRequest(op="fetch_details", payload={"slot": int(slot)})


def download(slot: int, output_path: str) -> WorkerRequest:
    return WorkerRequest(op="download", payload={"slot": int(slot), "output_path": output_path})


def upload(slot: int, input_path: str, name: str | None = None) -> WorkerRequest:
    return WorkerRequest(
        op="upload",
        payload={"slot": int(slot), "input_path": input_path, "name": name},
    )


def copy(src: int, dst: int) -> WorkerRequest:
    return WorkerRequest(op="copy", payload={"src": int(src), "dst": int(dst)})


def move(src: int, dst: int) -> WorkerRequest:
    return WorkerRequest(op="move", payload={"src": int(src), "dst": int(dst)})


def rename(slot: int, new_name: str) -> WorkerRequest:
    return WorkerRequest(op="rename", payload={"slot": int(slot), "new_name": new_name})


def delete(slot: int) -> WorkerRequest:
    return WorkerRequest(op="delete", payload={"slot": int(slot)})


def bulk_delete(slots: list[int]) -> WorkerRequest:
    return WorkerRequest(op="bulk_delete", payload={"slots": [int(s) for s in slots]})


def squash(start: int = 1, end: int = 999) -> WorkerRequest:
    return WorkerRequest(op="squash", payload={"start": start, "end": end})


def optimize_all(min_size: int = 0) -> WorkerRequest:
    return WorkerRequest(op="optimize_all", payload={"min_size": min_size})


def optimize(slots: list[int], mono: bool = True, rate: int | None = None, speed: float | None = None, pitch: float = 0.0) -> WorkerRequest:
    return WorkerRequest(op="optimize", payload={
        "slots": [int(s) for s in slots],
        "mono": mono,
        "rate": rate,
        "speed": speed,
        "pitch": pitch,
    })


def waveform(slot: int, width: int = 320, height: int = 24) -> WorkerRequest:
    return WorkerRequest(op="waveform", payload={"slot": int(slot), "width": int(width), "height": int(height)})


def audition(slot: int, duration_s: float = 0.0) -> WorkerRequest:
    return WorkerRequest(op="audition", payload={"slot": int(slot), "duration_s": float(duration_s)})


def pad_map(project: int | None = None) -> WorkerRequest:
    """Read the pad -> sample assignment. project=None means the active project."""
    return WorkerRequest(op="pad_map", payload={"project": project})


def activate_project(project: int) -> WorkerRequest:
    """Switch the active project on the device (metadata SET on /projects)."""
    return WorkerRequest(op="activate_project", payload={"project": int(project)})


def assign_pads(project: int | None, assignments: list[tuple[int, int, int | None]]) -> WorkerRequest:
    """Assign sample slots to pads: (group_idx 0-3, pad index 1-12, slot); None clears the pad."""
    return WorkerRequest(
        op="assign_pads",
        payload={
            "project": project,
            "assignments": [
                [int(g), int(i), None if s is None else int(s)] for g, i, s in assignments
            ],
        },
    )


def download_project(project: int, output_path: str) -> WorkerRequest:
    """Download one entire project as its TAR archive."""
    return WorkerRequest(op="download_project", payload={"project": int(project), "output_path": str(output_path)})


def put_project(project: int, tar_path: str) -> WorkerRequest:
    """Upload a project TAR (replaces + reloads the project)."""
    return WorkerRequest(op="put_project", payload={"project": int(project), "tar_path": str(tar_path)})


def rename_project(project: int, name: str) -> WorkerRequest:
    """Rename a project on the device."""
    return WorkerRequest(op="rename_project", payload={"project": int(project), "name": str(name)})


def reset_projects() -> WorkerRequest:
    """Reset every project on the device to factory-fresh state (clear pads, default names, project 1 active)."""
    return WorkerRequest(op="reset_projects")


def apply_factory_tar(tar_path: str) -> WorkerRequest:
    """Upload a factory project TAR over every project on the device."""
    return WorkerRequest(op="apply_factory_tar", payload={"tar_path": str(tar_path)})


def batch_upload(files_and_slots: list[tuple[Path | str, int]]) -> WorkerRequest:
    return WorkerRequest(
        op="batch_upload",
        payload={"files_and_slots": [(str(p), int(s)) for p, s in files_and_slots]},
    )


def backup_all(output_dir: str) -> WorkerRequest:
    """Download every file on the device (all samples + all projects) into a directory."""
    return WorkerRequest(op="backup_all", payload={"output_dir": str(output_dir)})


def restore_all(src_dir: str) -> WorkerRequest:
    """Upload all files from a backup directory (made by backup_all / get-all) back to the device."""
    return WorkerRequest(op="restore_all", payload={"src_dir": str(src_dir)})


def stop() -> WorkerRequest:
    return WorkerRequest(op="stop")
