"""
E2E tests for project management and project/all-files transfers.

Run against the emulator with: pytest -m e2e --emulator tests/e2e/test_projects.py
"""
import io
import json
import tarfile
from pathlib import Path

import pytest

from core.pads import project_node, project_from_node
from core.projects import (
    MANIFEST_NAME,
    download_all,
    download_project,
    list_project_infos,
    upload_all,
)

pytestmark = pytest.mark.e2e


def _read_project_json(tar_bytes: bytes) -> dict:
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tf:
        member = tf.extractfile("project.json")
        assert member is not None
        return json.loads(member.read().decode("utf-8"))


def _build_tar(doc: dict) -> bytes:
    blob = json.dumps(doc, indent=1).encode("utf-8")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        info = tarfile.TarInfo("project.json")
        info.size = len(blob)
        tf.addfile(info, io.BytesIO(blob))
    return buf.getvalue()


class TestProjectManagement:
    def test_list_project_infos(self, ep133_client):
        infos = list_project_infos(ep133_client)
        assert [i.project for i in infos] == list(range(1, 10))
        assert sum(i.active for i in infos) == 1
        assert infos[0].active is True
        assert all(i.name for i in infos)

    def test_set_active_project_and_readback(self, ep133_client):
        assert ep133_client.get_active_project() == 1
        try:
            assert ep133_client.set_active_project(3) == 3
            assert ep133_client.get_active_project() == 3
            meta = ep133_client.get_node_metadata(2000)
            assert meta["active"] == project_node(3)
        finally:
            ep133_client.set_active_project(1)
        assert ep133_client.get_active_project() == 1

    def test_set_active_project_rejects_bad_number(self, ep133_client):
        with pytest.raises(Exception):
            ep133_client.set_active_project(0)
        with pytest.raises(Exception):
            ep133_client.set_active_project(10)

    def test_rename_project(self, ep133_client):
        pnode = project_node(2)
        old = (ep133_client.get_node_metadata(pnode) or {}).get("name")
        try:
            ep133_client.rename_project(2, "beats 2026")
            meta = ep133_client.get_node_metadata(pnode)
            assert meta["name"] == "beats 2026"
        finally:
            if old:
                ep133_client.rename_project(2, old)


class TestProjectTarTransfer:
    def test_download_project_tar(self, ep133_client, emulator_device, tmp_path):
        out = download_project(ep133_client, 1, tmp_path / "p1.tar")
        data = out.read_bytes()
        assert data == emulator_device._project_tars[project_node(1)]
        doc = _read_project_json(data)
        assert doc["project"] == 1
        assert set(doc["groups"]) == {"A", "B", "C", "D"}
        assert len(doc["groups"]["A"]["pads"]) == 12
        # emulator default: project 1 group A pad 1 -> slot 1
        assert doc["groups"]["A"]["pads"]["1"]["sym"] == 1

    def test_download_project_default_name(self, ep133_client, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        out = ep133_client.download_project(2)
        assert out == Path("project_2.tar")
        assert out.exists()

    def test_put_project_replaces_and_activates(self, ep133_client, emulator_device, tmp_path):
        pnode = project_node(2)
        original = emulator_device._project_tars[pnode]
        try:
            # modify the project manifest: rename it, reassign pad A1 to slot 77
            doc = _read_project_json(original)
            doc["name"] = "uploaded project"
            doc["groups"]["A"]["pads"]["1"] = {"name": "pad 1", "sym": 77, "sample.start": 0, "sample.end": 100}
            tar_path = tmp_path / "p2.tar"
            tar_path.write_bytes(_build_tar(doc))

            ep133_client.put_project(2, tar_path)

            # TAR replaced byte-for-byte and project reloaded/activated
            assert emulator_device._project_tars[pnode] == tar_path.read_bytes()
            assert ep133_client.get_active_project() == 2
            # pad map reflects the uploaded manifest
            pm = ep133_client.read_pad_map(2)
            assert pm.name == "uploaded project"
            assert pm.pad("A", 1).slot == 77
            # readback matches the uploaded bytes
            out = download_project(ep133_client, 2, tmp_path / "p2-back.tar")
            assert out.read_bytes() == tar_path.read_bytes()
        finally:
            # restore emulator state for other e2e tests
            restore = tmp_path / "p2-restore.tar"
            restore.write_bytes(original)
            ep133_client.put_project(2, restore)
            ep133_client.set_active_project(1)
        assert ep133_client.get_active_project() == 1
        assert emulator_device._project_tars[pnode] == original

    def test_put_project_missing_file(self, ep133_client, tmp_path):
        with pytest.raises(Exception):
            ep133_client.put_project(2, tmp_path / "nope.tar")


class TestAllFilesTransfer:
    def test_download_all_layout(self, ep133_client, tmp_path):
        out = download_all(ep133_client, tmp_path / "bk")
        manifest = json.loads((out / MANIFEST_NAME).read_text(encoding="utf-8"))
        sounds = ep133_client.list_sounds()
        assert set(manifest["slots"]) == {str(s) for s in sounds}
        assert set(manifest["projects"]) == {str(p) for p in range(1, 10)}
        for rel in manifest["slots"].values():
            assert (out / rel).exists()
        for rel in manifest["projects"].values():
            assert (out / rel).exists()
        # project TARs are real TARs with a manifest member
        doc = _read_project_json((out / manifest["projects"]["1"]).read_bytes())
        assert doc["project"] == 1

    def test_upload_all_from_manifest(self, ep133_client, emulator_device, tmp_path):
        # small synthetic backup: two samples + one project
        src = tmp_path / "restore"
        (src / "samples").mkdir(parents=True)
        (src / "projects").mkdir(parents=True)
        wav = tmp_path / "s.wav"
        # minimal WAV header + PCM frames (mono 16-bit 46875 Hz)
        import wave
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(46875)
            w.writeframes(b"\x01\x00" * 512)
        (src / "samples" / "007_test.wav").write_bytes(wav.read_bytes())
        tar = _build_tar({"project": 5, "node_id": project_node(5), "name": "five", "groups": {}})
        (src / "projects" / "project_5.tar").write_bytes(tar)
        (src / MANIFEST_NAME).write_text(json.dumps({
            "slots": {"7": "samples/007_test.wav"},
            "projects": {"5": "projects/project_5.tar"},
            "names": {"7": "test"},
        }))

        original_tar5 = emulator_device._project_tars[project_node(5)]
        try:
            summary = upload_all(ep133_client, src)
            assert summary["uploaded_slots"] == [7]
            assert summary["uploaded_projects"] == [5]
            assert summary["skipped"] == []
            # sample landed in slot 7, project TAR replaced
            assert 7 in ep133_client.list_sounds()
            assert emulator_device._project_tars[project_node(5)] == tar
        finally:
            ep133_client.delete(7)
            restore = tmp_path / "p5-restore.tar"
            restore.write_bytes(original_tar5)
            ep133_client.put_project(5, restore)
            ep133_client.set_active_project(1)
