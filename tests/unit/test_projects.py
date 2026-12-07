"""
Tests for project management and whole-project / whole-device transfers:
core.projects workflows, client project methods, and the CLI commands
(projects / get-project / put-project / get-all / put-all).
"""
import json
import tarfile
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import cli.cmd_projects
from cli.display import View
from cli.parser import build_parser, validate_project
from core.client import EP133Client, EP133Error
from core.pads import MAX_PROJECTS, PROJECTS_NODE, group_node, pad_node, project_node, project_from_node
from core.projects import (
    MANIFEST_NAME,
    apply_factory_tar,
    default_project_name,
    download_all,
    download_project,
    list_project_infos,
    project_filename,
    reset_projects,
    sample_filename,
    upload_all,
    upload_project,
    validate_project as core_validate_project,
)


# ---------------------------------------------------------------------------
# validation + filename helpers
# ---------------------------------------------------------------------------

def test_validate_project():
    assert core_validate_project(1) == 1
    assert core_validate_project("9") == 9
    with pytest.raises(EP133Error):
        core_validate_project(0)
    with pytest.raises(EP133Error):
        core_validate_project(10)
    with pytest.raises(EP133Error):
        core_validate_project("x")
    with pytest.raises(Exception):
        validate_project(0)
    assert validate_project(5) == 5


def test_parser_new_commands():
    p = build_parser()
    a = p.parse_args(["projects"])
    assert a.command == "projects" and a.projects_action is None
    a = p.parse_args(["projects", "use", "3"])
    assert a.projects_action == "use" and a.project == 3
    a = p.parse_args(["projects", "rename", "2", "my proj"])
    assert a.projects_action == "rename" and a.name == "my proj"
    a = p.parse_args(["get-project", "4", "out.tar"])
    assert a.command == "get-project" and a.project == 4 and a.output == "out.tar"
    a = p.parse_args(["put-project", "4", "p.tar", "-y"])
    assert a.command == "put-project" and a.yes is True
    a = p.parse_args(["get-all", "bk/"])
    assert a.command == "get-all" and a.output == "bk/"
    a = p.parse_args(["get-all"])
    assert a.output == "."
    a = p.parse_args(["put-all", "bk/"])
    assert a.command == "put-all" and a.directory == "bk/"
    with pytest.raises(SystemExit):
        p.parse_args(["get-project", "0"])
    with pytest.raises(SystemExit):
        p.parse_args(["projects", "use", "10"])
    a = p.parse_args(["clean"])
    assert a.command == "clean" and a.factory_tar is None and a.yes is False
    a = p.parse_args(["clean", "--factory-tar", "f.tar", "-y"])
    assert a.command == "clean" and a.factory_tar == "f.tar" and a.yes is True
    a = p.parse_args(["tui", "--factory-tar", "f.tar"])
    assert a.command == "tui" and a.factory_tar == "f.tar"


# ---------------------------------------------------------------------------
# core.projects.reset_projects
# ---------------------------------------------------------------------------

def _reset_stub_client(assigned=None, names=None, active=3):
    """Client stub: 9 projects, given pads assigned / names overridden."""
    assigned = assigned or {}
    names = names or {}
    client = EP133Client(transport=object())
    meta = {PROJECTS_NODE: {"active": project_node(active)}}
    for p in range(1, MAX_PROJECTS + 1):
        meta[project_node(p)] = {"name": names.get(p, default_project_name(p))}
        for g in range(4):
            gnode = group_node(project_node(p), g)
            # non-default active pad (pad 5) so the reset is observable
            meta[gnode] = {"active": pad_node(gnode, 5)}
            for i in range(1, 13):
                slot = assigned.get(p, {}).get((g, i))
                meta[pad_node(gnode, i)] = {"sym": slot} if slot else {}
    dirs = {
        PROJECTS_NODE: [
            {"is_dir": True, "node_id": project_node(p)} for p in range(1, MAX_PROJECTS + 1)
        ]
    }
    client.get_node_metadata = lambda node_id, _m=meta: _m.get(node_id)  # noqa: E731
    client.list_directory = lambda node_id=1000, _d=dirs: _d.get(node_id, [])  # noqa: E731
    calls = []

    def update(node, patch):
        calls.append((node, dict(patch)))
        meta.setdefault(node, {}).update(patch)
        return meta[node]

    client.update_node_metadata = update  # noqa: E731
    client.set_node_metadata = lambda node, patch: calls.append((node, dict(patch)))  # noqa: E731
    client.calls = calls
    client.meta = meta
    return client


def test_default_project_name():
    assert default_project_name(1) == "project 1"
    assert default_project_name(9) == "project 9"
    with pytest.raises(EP133Error):
        default_project_name(0)


def test_reset_projects_clears_pads_and_restores_defaults():
    client = _reset_stub_client(
        assigned={1: {(0, 1): 5}, 2: {(3, 12): 60}},
        names={1: "my beat"},
        active=3,
    )
    progress = []
    summary = reset_projects(client, progress=lambda c, t, m: progress.append((c, t, m)))

    assert summary == {"pads_cleared": 2, "projects_reset": 9}

    # assigned pads got sym=0, on the right nodes
    pad_clears = sorted((n, p) for n, p in client.calls if p.get("sym") == 0)
    assert pad_clears == [
        (pad_node(group_node(project_node(1), 0), 1), {"sym": 0}),
        (pad_node(group_node(project_node(2), 3), 12), {"sym": 0}),
    ]
    # every group's active pad reset to pad 1 (36 groups)
    assert all(
        client.meta[group_node(project_node(p), g)]["active"] == pad_node(group_node(project_node(p), g), 1)
        for p in range(1, MAX_PROJECTS + 1)
        for g in range(4)
    )
    # all 9 names restored to default
    assert all(client.meta[project_node(p)]["name"] == default_project_name(p) for p in range(1, 9 + 1))
    # active project is back to 1
    assert client.meta[PROJECTS_NODE]["active"] == project_node(1)
    assert project_from_node(client.meta[PROJECTS_NODE]["active"]) == 1
    # progress reached 100%
    assert progress and progress[-1][0] == progress[-1][1]


def test_reset_projects_on_fresh_device_only_touches_defaults():
    client = _reset_stub_client(active=1)
    summary = reset_projects(client)
    assert summary == {"pads_cleared": 0, "projects_reset": 9}
    assert not [c for c in client.calls if c[1].get("sym") == 0]


# ---------------------------------------------------------------------------
# core.projects.apply_factory_tar
# ---------------------------------------------------------------------------

def test_apply_factory_tar_uploads_to_all_projects_and_activates_project_1(tmp_path):
    client = _reset_stub_client(active=3)
    tar = tmp_path / "factory.tar"
    tar.write_bytes(b"factory-tar-bytes")
    puts = []
    client.put_project = lambda p, path: puts.append((p, str(path)))  # noqa: E731

    progress = []
    summary = apply_factory_tar(client, tar, progress=lambda c, t, m: progress.append((c, t, m)))

    assert summary["projects"] == list(range(1, MAX_PROJECTS + 1))
    assert puts == [(p, str(tar)) for p in range(1, MAX_PROJECTS + 1)]
    assert client.meta[PROJECTS_NODE]["active"] == project_node(1)
    assert progress and progress[-1][0] == progress[-1][1]


def test_apply_factory_tar_missing_file_raises(tmp_path):
    client = _reset_stub_client()
    with pytest.raises(EP133Error):
        apply_factory_tar(client, tmp_path / "nope.tar")


def test_filename_helpers():
    assert sample_filename(7, "kick drum") == "007_kick drum.wav"
    assert sample_filename(7, "") == "007.wav"
    assert project_filename(3) == "project_3.tar"
    with pytest.raises(EP133Error):
        project_filename(0)


# ---------------------------------------------------------------------------
# fake client
# ---------------------------------------------------------------------------

class FakeClient:
    def __init__(self):
        self.sounds = {s: {"name": f"{s:03d}.pcm", "size": 2000, "node_id": s} for s in (1, 2, 50)}
        self.projects = [1, 2, 3]
        self.active = 1
        self.meta = {
            PROJECTS_NODE: {"active": project_node(1)},
            project_node(1): {"name": "project 1"},
            project_node(2): {"name": "second"},
            project_node(3): {"name": "project 3"},
            1: {"name": "kick"},
            2: {"name": "snare"},
            50: {"name": "pad"},
        }
        self.tars = {project_node(p): f"TAR-bytes-project-{p}".encode() for p in (1, 2, 3)}
        self.calls = []
        self.puts = []
        self.project_puts = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def list_sounds(self):
        return self.sounds

    def list_projects(self):
        return list(self.projects)

    def get_active_project(self):
        return self.active

    def get_node_metadata(self, node_id):
        return self.meta.get(node_id)

    def update_node_metadata(self, node_id, patch):
        self.calls.append(("update_meta", node_id, dict(patch)))
        cur = self.meta.setdefault(node_id, {})
        cur.update(patch)
        if node_id == PROJECTS_NODE and "active" in patch:
            from core.pads import project_from_node
            self.active = project_from_node(patch["active"])
        return dict(cur)

    def set_node_metadata(self, node_id, metadata):
        self.calls.append(("set_meta", node_id, dict(metadata)))

    def set_active_project(self, project):
        self.update_node_metadata(PROJECTS_NODE, {"active": project_node(project)})
        return self.active

    def rename_project(self, project, name):
        self.update_node_metadata(project_node(project), {"name": name})

    def reload_project(self, project):
        self.calls.append(("reload", project))
        return self.set_active_project(project)

    def get(self, slot, output_path=None, node_entry=None):
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"RIFF....WAVE")
        self.calls.append(("get", slot))
        return path

    def put(self, path, slot, name=None, progress_callback=None, pitch=0.0):
        self.puts.append((str(path), slot, name))

    def download_file(self, file_id, output_path, cancel_check=None, progress=None):
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.tars[file_id])
        self.calls.append(("download_file", file_id))
        return path

    def download_project(self, project, output_path=None, progress=None):
        if output_path is None:
            output_path = Path(f"project_{project}.tar")
        output_path = Path(output_path)
        if output_path.is_dir():
            output_path = output_path / f"project_{project}.tar"
        return self.download_file(project_node(project), output_path)

    def put_project(self, project, tar_path, progress_callback=None, reload=True):
        self.project_puts.append((project, str(tar_path)))
        self.tars[project_node(project)] = Path(tar_path).read_bytes()
        if reload:
            self.reload_project(project)


# ---------------------------------------------------------------------------
# core.projects workflows
# ---------------------------------------------------------------------------

def test_list_project_infos():
    client = FakeClient()
    infos = list_project_infos(client)
    assert [i.project for i in infos] == [1, 2, 3]
    assert infos[0].active is True and infos[1].active is False
    assert infos[1].name == "second"
    assert infos[0].node_id == project_node(1)


def test_download_project_writes_tar(tmp_path):
    client = FakeClient()
    out = download_project(client, 2, tmp_path / "p2.tar")
    assert out.read_bytes() == b"TAR-bytes-project-2"
    assert ("download_file", project_node(2)) in client.calls
    # default name + directory output
    out2 = download_project(client, 3, tmp_path)
    assert out2 == tmp_path / "project_3.tar"


def test_upload_project_calls_put_project(tmp_path):
    client = FakeClient()
    tar = tmp_path / "x.tar"
    tar.write_bytes(b"new-tar")
    upload_project(client, 2, tar)
    assert client.project_puts == [(2, str(tar))]
    assert client.tars[project_node(2)] == b"new-tar"


def test_download_all_and_upload_all_roundtrip(tmp_path):
    client = FakeClient()
    out = download_all(client, tmp_path / "bk")
    manifest = json.loads((out / MANIFEST_NAME).read_text())
    assert set(manifest["slots"]) == {"1", "2", "50"}
    assert set(manifest["projects"]) == {"1", "2", "3"}
    assert manifest["slots"]["1"] == "samples/001_kick.wav"
    assert manifest["projects"]["2"] == "projects/project_2.tar"
    assert (out / "samples" / "001_kick.wav").exists()
    assert (out / "projects" / "project_2.tar").read_bytes() == b"TAR-bytes-project-2"
    assert manifest["names"]["1"] == "kick"

    # upload_all reads the manifest and puts everything back
    client2 = FakeClient()
    summary = upload_all(client2, out)
    assert sorted(summary["uploaded_slots"]) == [1, 2, 50]
    assert summary["uploaded_projects"] == [1, 2, 3]
    assert summary["skipped"] == []
    assert (str(out / "samples" / "001_kick.wav"), 1, "kick") in client2.puts
    assert (2, str(out / "projects" / "project_2.tar")) in client2.project_puts


def test_upload_all_scans_dir_without_manifest(tmp_path):
    (tmp_path / "samples").mkdir(parents=True)
    (tmp_path / "samples" / "007_kick.wav").write_bytes(b"RIFF")
    (tmp_path / "projects").mkdir()
    (tmp_path / "projects" / "project_4.tar").write_bytes(b"tar4")
    client = FakeClient()
    summary = upload_all(client, tmp_path)
    assert summary["uploaded_slots"] == [7]
    assert summary["uploaded_projects"] == [4]
    # name falls back to None when no manifest
    assert client.puts[0][2] is None


def test_upload_all_reports_missing_files(tmp_path):
    manifest = {"slots": {"1": "samples/001_kick.wav"}, "projects": {"2": "projects/project_2.tar"}}
    (tmp_path / MANIFEST_NAME).write_text(json.dumps(manifest))
    client = FakeClient()
    summary = upload_all(client, tmp_path)
    assert summary["uploaded_slots"] == [] and summary["uploaded_projects"] == []
    assert summary["skipped"] == ["samples/001_kick.wav", "projects/project_2.tar"]


def test_upload_all_missing_dir(tmp_path):
    with pytest.raises(EP133Error):
        upload_all(FakeClient(), tmp_path / "nope")


# ---------------------------------------------------------------------------
# client project methods (stubbed transport-level methods)
# ---------------------------------------------------------------------------

def _stub_client():
    client = EP133Client(transport=object())
    client.list_directory = lambda node_id=1000: []  # noqa: E731
    return client


def test_client_set_active_project_sets_and_verifies():
    client = _stub_client()
    calls = []

    def fake_update(node_id, patch):
        calls.append((node_id, dict(patch)))
        return dict(patch)

    client.update_node_metadata = fake_update  # noqa: E731
    client.get_active_project = lambda: 5  # noqa: E731
    assert client.set_active_project(5) == 5
    assert calls == [(PROJECTS_NODE, {"active": project_node(5)})]

    client.get_active_project = lambda: 1  # noqa: E731
    with pytest.raises(EP133Error):
        client.set_active_project(5)


def test_client_set_active_project_validates():
    client = _stub_client()
    with pytest.raises(EP133Error):
        client.set_active_project(0)
    with pytest.raises(EP133Error):
        client.set_active_project(10)


def test_client_reload_project_switches_away_and_back():
    from core.pads import project_from_node

    client = _stub_client()
    client.list_projects = lambda: [1, 2, 3]  # noqa: E731
    meta = {PROJECTS_NODE: {"active": project_node(2)}}
    seq = []

    def fake_update(node_id, patch):
        seq.append((node_id, patch.get("active")))
        meta.setdefault(node_id, {}).update(patch)
        return dict(meta[node_id])

    client.update_node_metadata = fake_update  # noqa: E731
    client.get_node_metadata = lambda node_id: meta.get(node_id)  # noqa: E731
    client.get_active_project = lambda: project_from_node(meta[PROJECTS_NODE]["active"])  # noqa: E731
    assert client.reload_project(2) == 2
    # away to another project, then back to the target
    assert seq == [(PROJECTS_NODE, project_node(1)), (PROJECTS_NODE, project_node(2))]


def test_client_reload_project_when_not_active_just_activates():
    from core.pads import project_from_node

    client = _stub_client()
    client.list_projects = lambda: [1, 2, 3]  # noqa: E731
    meta = {PROJECTS_NODE: {"active": project_node(1)}}
    seq = []

    def fake_update(node_id, patch):
        seq.append((node_id, patch.get("active")))
        meta.setdefault(node_id, {}).update(patch)
        return dict(meta[node_id])

    client.update_node_metadata = fake_update  # noqa: E731
    client.get_node_metadata = lambda node_id: meta.get(node_id)  # noqa: E731
    client.get_active_project = lambda: project_from_node(meta[PROJECTS_NODE]["active"])  # noqa: E731
    assert client.reload_project(3) == 3
    assert seq == [(PROJECTS_NODE, project_node(3))]


def test_client_download_project_uses_project_node(tmp_path, monkeypatch):
    client = _stub_client()
    seen = {}

    def fake_download_data(file_id, cancel_check=None, progress=None):
        seen["file_id"] = file_id
        if progress:
            progress(10, 10, "page 0")
        return b"TARDATA"

    monkeypatch.setattr(client, "_download_data", fake_download_data)
    monkeypatch.setattr(client, "_initialize", lambda: None)
    out = client.download_project(4, tmp_path / "p4.tar")
    assert seen["file_id"] == project_node(4)
    assert out.read_bytes() == b"TARDATA"


def test_client_download_project_default_name(tmp_path, monkeypatch):
    client = _stub_client()
    monkeypatch.setattr(client, "_download_data", lambda file_id, cancel_check=None, progress=None: b"x")
    monkeypatch.setattr(client, "_initialize", lambda: None)
    monkeypatch.chdir(tmp_path)
    out = client.download_project(7)
    assert out == Path("project_7.tar")


def test_client_put_project_runs_transaction_and_reloads(tmp_path, monkeypatch):
    client = _stub_client()
    tar = tmp_path / "p.tar"
    tar.write_bytes(b"tar-bytes")
    ran = {}

    class FakeTx:
        def __init__(self, c, path, project, progress_callback=None):
            ran["args"] = (str(path), project)

        def execute(self):
            ran["executed"] = True

    import core.operations
    monkeypatch.setattr(core.operations, "ProjectUploadTransaction", FakeTx)
    reloaded = []
    monkeypatch.setattr(client, "reload_project", lambda p: reloaded.append(p))
    client.put_project(3, tar)
    assert ran == {"args": (str(tar), 3), "executed": True}
    assert reloaded == [3]

    with pytest.raises(EP133Error):
        client.put_project(3, tmp_path / "missing.tar")


def test_project_upload_transaction_wire_format(tmp_path, monkeypatch):
    """ProjectUploadTransaction: FILE_INIT, PUT open (flags 0x06, parent 2000),
    data chunks, empty EOF page, re-init — no VERIFY."""
    from core.operations import ProjectUploadTransaction, PROJECT_TAR_FILE_TYPE
    from core.models import UploadInitRequest, UploadChunkRequest, UploadEndRequest

    client = _stub_client()
    sent = []
    monkeypatch.setattr(client, "_initialize", lambda: sent.append("init"))

    def fake_send_and_wait(msg, timeout=2.0, expect_resp_cmd=None, seq=None):
        sent.append(msg)
        return (0, b"")

    monkeypatch.setattr(client, "_send_and_wait_msg", fake_send_and_wait)
    monkeypatch.setattr(client, "_send_msg", lambda msg, seq=None: sent.append(msg))
    monkeypatch.setattr(client, "_drain_pending", lambda: None)

    tar = tmp_path / "p.tar"
    tar.write_bytes(bytes(range(256)) * 4)  # 1024 bytes -> 3 chunks of 433
    tx = ProjectUploadTransaction(client, tar, 2)
    tx.execute()

    assert sent[0] == "init"
    init = sent[1]
    assert isinstance(init, UploadInitRequest)
    assert init.slot == project_node(2)
    assert init.file_type == PROJECT_TAR_FILE_TYPE == 0x06
    assert init.parent_node == PROJECTS_NODE
    assert init.file_size == 1024
    chunks = [m for m in sent if isinstance(m, UploadChunkRequest)]
    assert len(chunks) == 3
    assert b"".join(bytes(c.data) for c in chunks) == tar.read_bytes()
    ends = [m for m in sent if isinstance(m, UploadEndRequest)]
    assert len(ends) == 1 and ends[0].chunk_index == 3
    assert sent[-1] == "init"
    # no VERIFY for project TARs
    from core.models import UploadVerifyRequest
    assert not any(isinstance(m, UploadVerifyRequest) for m in sent)


# ---------------------------------------------------------------------------
# CLI wiring
# ---------------------------------------------------------------------------

def _args(**kwargs):
    return SimpleNamespace(device=None, yes=True, **kwargs)


def make_view() -> Mock:
    return Mock(spec=View)


def test_cmd_projects_list(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(cli.cmd_projects, "EP133Client", lambda *_: client)
    view = make_view()
    rc = cli.cmd_projects.cmd_projects(_args(projects_action=None), view)
    assert rc == 0
    text = "\n".join(str(c.args[0]) for c in view.info.call_args_list)
    assert "second" in text and "*" in text and "Proj" in text


def test_cmd_projects_use(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(cli.cmd_projects, "EP133Client", lambda *_: client)
    view = make_view()
    rc = cli.cmd_projects.cmd_projects(_args(projects_action="use", project=3), view)
    assert rc == 0
    assert client.active == 3
    assert ("update_meta", PROJECTS_NODE, {"active": project_node(3)}) in client.calls
    assert view.success.called


def test_cmd_projects_use_failure(monkeypatch):
    client = FakeClient()

    def boom(project):
        raise EP133Error("nope")

    client.set_active_project = boom
    monkeypatch.setattr(cli.cmd_projects, "EP133Client", lambda *_: client)
    view = make_view()
    rc = cli.cmd_projects.cmd_projects(_args(projects_action="use", project=3), view)
    assert rc == 1
    assert view.error.called


def test_cmd_projects_rename(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(cli.cmd_projects, "EP133Client", lambda *_: client)
    view = make_view()
    rc = cli.cmd_projects.cmd_projects(_args(projects_action="rename", project=2, name="beats"), view)
    assert rc == 0
    assert client.meta[project_node(2)]["name"] == "beats"


def test_cmd_get_project(monkeypatch, tmp_path):
    client = FakeClient()
    monkeypatch.setattr(cli.cmd_projects, "EP133Client", lambda *_: client)
    view = make_view()
    out = tmp_path / "p1.tar"
    rc = cli.cmd_projects.cmd_get_project(_args(project=1, output=str(out)), view)
    assert rc == 0
    assert out.read_bytes() == b"TAR-bytes-project-1"
    assert view.success.called


def test_cmd_get_project_default_output(monkeypatch, tmp_path):
    client = FakeClient()
    monkeypatch.setattr(cli.cmd_projects, "EP133Client", lambda *_: client)
    monkeypatch.chdir(tmp_path)
    view = make_view()
    rc = cli.cmd_projects.cmd_get_project(_args(project=2, output=None), view)
    assert rc == 0
    assert (tmp_path / "project_2.tar").exists()


def test_cmd_put_project(monkeypatch, tmp_path):
    client = FakeClient()
    monkeypatch.setattr(cli.cmd_projects, "EP133Client", lambda *_: client)
    tar = tmp_path / "new.tar"
    tar.write_bytes(b"new-tar")
    view = make_view()
    rc = cli.cmd_projects.cmd_put_project(_args(project=2, file=str(tar)), view)
    assert rc == 0
    assert client.project_puts == [(2, str(tar))]


def test_cmd_put_project_missing_file(monkeypatch, tmp_path):
    client = FakeClient()
    monkeypatch.setattr(cli.cmd_projects, "EP133Client", lambda *_: client)
    view = make_view()
    rc = cli.cmd_projects.cmd_put_project(_args(project=2, file=str(tmp_path / "nope.tar")), view)
    assert rc == 1
    assert view.error.called


def test_cmd_get_all_and_put_all(monkeypatch, tmp_path):
    client = FakeClient()
    monkeypatch.setattr(cli.cmd_projects, "EP133Client", lambda *_: client)
    view = make_view()
    out = tmp_path / "bk"
    rc = cli.cmd_projects.cmd_get_all(_args(output=str(out)), view)
    assert rc == 0
    assert (out / MANIFEST_NAME).exists()
    assert len(list((out / "samples").glob("*.wav"))) == 3
    assert len(list((out / "projects").glob("*.tar"))) == 3

    client2 = FakeClient()
    monkeypatch.setattr(cli.cmd_projects, "EP133Client", lambda *_: client2)
    view2 = make_view()
    rc = cli.cmd_projects.cmd_put_all(_args(directory=str(out)), view2)
    assert rc == 0
    assert len(client2.puts) == 3
    assert len(client2.project_puts) == 3
    assert view2.success.called


def test_cmd_put_all_missing_dir(monkeypatch, tmp_path):
    client = FakeClient()
    monkeypatch.setattr(cli.cmd_projects, "EP133Client", lambda *_: client)
    view = make_view()
    rc = cli.cmd_projects.cmd_put_all(_args(directory=str(tmp_path / "nope")), view)
    assert rc == 1
