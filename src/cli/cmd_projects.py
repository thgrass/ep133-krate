"""
cli/cmd_projects.py - project management and whole-project / whole-device transfers.

Commands:
    projects            list projects (active marked)
    projects use N      switch the active project on the device
    projects rename N NAME
    get-project N       download an entire project as a TAR archive
    put-project N TAR   upload a project TAR (replaces + reloads the project)
    get-all [DIR]       download all files (all samples + all projects)
    put-all DIR         upload all files from a get-all directory
"""
from pathlib import Path

from core.client import EP133Client, EP133Error
from core.projects import (
    download_all,
    download_project,
    list_project_infos,
    upload_all,
    upload_project,
    validate_project,
)
from cli.display import View
from cli.prompts import confirm


def cmd_projects(args, view: View):
    action = getattr(args, "projects_action", None) or "list"

    with EP133Client(args.device) as client:
        if action == "use":
            project = validate_project(args.project)
            view.step(f"Switching active project to {project}...")
            try:
                active = client.set_active_project(project)
            except EP133Error as e:
                view.error(f"Error: {e}")
                return 1
            view.success(f"Active project is now {active}")
            return 0

        if action == "rename":
            project = validate_project(args.project)
            name = str(args.name)
            try:
                client.rename_project(project, name)
            except EP133Error as e:
                view.error(f"Error: {e}")
                return 1
            view.success(f"Project {project} renamed to '{name}'")
            return 0

        # list (default)
        try:
            infos = list_project_infos(client)
        except EP133Error as e:
            view.error(f"Error: {e}")
            return 1
        if not infos:
            view.info("No projects found on device")
            return 0
        view.section("Projects")
        view.info("")
        view.info(f"  {'Proj':>4}  {'Node':>5}  {'Name':<24}  Active")
        view.info(f"  {'-'*4}  {'-'*5}  {'-'*24}  {'-'*6}")
        for info in infos:
            marker = "*" if info.active else " "
            view.info(f"  {info.project:>4}  {info.node_id:>5}  {info.name:<24}  {marker}")
        view.info("")
        view.info("  (* = active project on device; switch with: krate projects use N)")
    return 0


def cmd_get_project(args, view: View):
    project = validate_project(args.project)
    output = Path(args.output) if getattr(args, "output", None) else None

    if output and output.exists() and not output.is_dir():
        if not confirm(f"File '{output}' already exists. Overwrite?", bool(getattr(args, "yes", False))):
            view.step("Cancelled")
            return 0

    with EP133Client(args.device) as client:
        try:
            view.step(f"Downloading project {project} (TAR)...")

            def _progress(curr, total, msg=""):
                view.progress(curr, total, f"project {project}")

            result = download_project(client, project, output, progress=_progress)
            view.success(f"Downloaded project {project} to {result} ({result.stat().st_size:,} bytes)")
        except EP133Error as e:
            view.error(f"Error: {e}")
            return 1
    return 0


def cmd_put_project(args, view: View):
    project = validate_project(args.project)
    tar_path = Path(args.file)
    if not tar_path.exists():
        view.error(f"File not found: {tar_path}")
        return 1

    if not confirm(
        f"Replace project {project} on the device with '{tar_path.name}' and reload it?",
        bool(getattr(args, "yes", False)),
    ):
        view.step("Cancelled")
        return 0

    with EP133Client(args.device) as client:
        try:
            view.step(f"Uploading {tar_path.name} → project {project}...")

            def _progress(curr, total):
                view.progress(curr, total, f"project {project}")

            upload_project(client, project, tar_path, progress=_progress)
            view.success(f"Uploaded project {project} from {tar_path.name} (reloaded + active)")
        except EP133Error as e:
            view.error(f"Error: {e}")
            return 1
        except ValueError as e:
            view.error(f"Invalid file: {e}")
            return 1
    return 0


def cmd_get_all(args, view: View):
    out_dir = Path(getattr(args, "output", None) or ".")
    if out_dir.exists() and not out_dir.is_dir():
        view.error(f"Not a directory: {out_dir}")
        return 1

    with EP133Client(args.device) as client:
        try:
            view.step(f"Downloading all files to {out_dir} ...")

            def _progress(curr, total, msg=""):
                view.progress(curr, total, msg)

            result = download_all(client, out_dir, progress=_progress)
            view.success(f"Downloaded all files to {result} (manifest.json, samples/, projects/)")
        except EP133Error as e:
            view.error(f"Error: {e}")
            return 1
    return 0


def cmd_put_all(args, view: View):
    src_dir = Path(args.directory)
    if not src_dir.is_dir():
        view.error(f"Directory not found: {src_dir}")
        return 1

    if not confirm(
        f"Upload all files from '{src_dir}' to the device?",
        bool(getattr(args, "yes", False)),
    ):
        view.step("Cancelled")
        return 0

    with EP133Client(args.device) as client:
        try:
            view.step(f"Uploading all files from {src_dir}...")

            def _progress(curr, total, msg=""):
                view.progress(curr, total, msg)

            summary = upload_all(client, src_dir, progress=_progress)
            view.success(
                f"Uploaded {len(summary['uploaded_slots'])} samples, "
                f"{len(summary['uploaded_projects'])} projects"
                + (f", skipped {len(summary['skipped'])}" if summary["skipped"] else "")
            )
            for rel in summary["skipped"]:
                view.warn(f"Skipped missing file: {rel}")
        except EP133Error as e:
            view.error(f"Error: {e}")
            return 1
        except ValueError as e:
            view.error(f"Invalid file: {e}")
            return 1
    return 0
