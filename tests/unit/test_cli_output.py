"""
Tests for cmd_* output via Mock(spec=View).

Each test verifies that commands call the correct view methods on success/error
paths without touching stdout directly.
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

import cli.cmd_transfer
import cli.cmd_slots
import cli.cmd_audio
import cli.cmd_system
import core.ops
from core.client import EP133Client, SlotEmptyError
from core.ops import backup_copy, optimize_sample
from cli.display import View
from core.client import SlotEmptyError, EP133Error


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def make_view() -> Mock:
    return Mock(spec=View)


def _args(**kwargs):
    return SimpleNamespace(device=None, yes=True, **kwargs)


class FakeClient:
    """Minimal in-memory device client for CLI tests."""

    def __init__(self, sounds=None, log=None, pad_maps=None):
        self._sounds = sounds or {}
        self._log = log if log is not None else []
        # pad_maps: {project: {(group_idx, pad_index): slot}}
        self._pad_maps = pad_maps or {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def list_sounds(self):
        return self._sounds

    def list_projects(self):
        return sorted(self._pad_maps.keys()) or [1]

    def read_pad_map(self, project, progress=None):
        from core.pads import PadMap, PadGroup, PadAssignment

        groups = []
        for g in range(4):
            pads = [
                PadAssignment(index=i, node_id=0, slot=self._pad_maps.get(project, {}).get((g, i)))
                for i in range(1, 13)
            ]
            groups.append(PadGroup(label="ABCD"[g], node_id=0, pads=pads))
        return PadMap(project=project, node_id=0, groups=groups)

    def set_pad_slot(self, project, group, index, slot):
        self._log.append(("set_pad_slot", project, group, index, slot))

    def update_node_metadata(self, node_id, patch):
        self._log.append(("meta", node_id, tuple(sorted(patch.items()))))
        return dict(patch)

    def rename_project(self, project, new_name):
        self._log.append(("rename_project", project, new_name))

    def set_active_project(self, project):
        self._log.append(("set_active_project", project))
        return project

    def put_project(self, project, tar_path, progress_callback=None, reload=True):
        self._log.append(("put_project", project, str(tar_path)))

    def get(self, slot, path=None):
        if slot not in self._sounds:
            raise SlotEmptyError(f"slot {slot} empty")
        if path is not None:
            Path(path).write_bytes(b"RIFF\x00\x00\x00\x00WAVEfmt ")
        self._log.append(("get", slot))
        return path

    def put(self, path, slot, name=None, progress_callback=None, pitch=0.0):
        self._log.append(("put", slot, name))

    def delete(self, slot):
        self._log.append(("delete", slot))

    def info(self, slot, include_size=False, node_entry=None):
        if slot not in self._sounds:
            raise SlotEmptyError(f"slot {slot} empty")
        entry = self._sounds[slot]
        return SimpleNamespace(
            slot=slot,
            name=entry.get("name", f"slot{slot:03d}.pcm"),
            size_bytes=int(entry.get("size", 0)),
            samplerate=46875,
            channels=1,
            sym="",
            format="s16",
            channels_known=True,
        )

    def rename(self, slot, new_name):
        self._log.append(("rename", slot, new_name))


@pytest.mark.parametrize("capacity,free", [(62_853_120, 2_856_216), (130_000_000, 0)])
def test_cmd_status_uses_device_storage(monkeypatch, capacity, free):
    client = FakeClient({1: {"size": 100}})
    client.device_info = Mock(return_value=None)
    client.get_node_metadata = Mock(return_value={
        "max_capacity": capacity,
        "free_space_in_bytes": free,
    })
    monkeypatch.setattr(cli.cmd_system, "EP133Client", lambda *_: client)
    view = make_view()

    assert cli.cmd_system.cmd_status(_args(), view) == 0

    client.get_node_metadata.assert_called_once_with(1000)
    assert call("Capacity", f"{capacity:,} bytes") in view.kv.call_args_list
    assert call("Free", f"{free:,} bytes") in view.kv.call_args_list
    memory = dict(args for args, _ in view.kv.call_args_list)["Memory"]
    assert f"({100 * (capacity - free) / capacity:.0f}%)" in memory


@pytest.mark.parametrize("storage", [None, {"max_capacity": 100, "free_space_in_bytes": 101}])
def test_cmd_status_labels_fallback_without_valid_storage(monkeypatch, storage):
    client = FakeClient()
    client.device_info = Mock(return_value=None)
    client.get_node_metadata = Mock(return_value=storage)
    monkeypatch.setattr(cli.cmd_system, "EP133Client", lambda *_: client)
    view = make_view()

    assert cli.cmd_system.cmd_status(_args(), view) == 0

    fields = dict(args for args, _ in view.kv.call_args_list)
    assert "Capacity" not in fields and "Free" not in fields
    assert "assumed total" in fields["Memory"]


# ---------------------------------------------------------------------------
# cmd_get
# ---------------------------------------------------------------------------

def test_cmd_get_success(monkeypatch, tmp_path):
    sounds = {5: {"name": "kick.wav", "size": 1000}}
    log = []
    client = FakeClient(sounds, log)
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)

    output = tmp_path / "kick.wav"
    view = make_view()
    rc = cli.cmd_transfer.cmd_get(_args(slot=5, output=str(output)), view)

    assert rc == 0
    view.success.assert_called_once()
    assert str(output) in view.success.call_args[0][0]
    view.error.assert_not_called()


def test_cmd_get_empty_slot(monkeypatch):
    client = FakeClient(sounds={})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_transfer.cmd_get(_args(slot=99, output=None), view)

    assert rc == 1
    view.error.assert_called_once()
    assert "99" in view.error.call_args[0][0]
    view.success.assert_not_called()


# ---------------------------------------------------------------------------
# cmd_put
# ---------------------------------------------------------------------------

def test_cmd_put_success(monkeypatch, tmp_path):
    wav = tmp_path / "sample.wav"
    wav.write_bytes(b"RIFF\x00\x00\x00\x00WAVEfmt ")
    log = []
    client = FakeClient(sounds={}, log=log)
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_transfer.cmd_put(_args(file=str(wav), slot=10, name=None, pitch=0.0), view)

    assert rc == 0
    view.success.assert_called_once()
    assert "10" in view.success.call_args[0][0]
    view.error.assert_not_called()


def test_cmd_put_missing_file(monkeypatch, tmp_path):
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: FakeClient())
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: FakeClient())
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: FakeClient())

    view = make_view()
    rc = cli.cmd_transfer.cmd_put(_args(file=str(tmp_path / "missing.wav"), slot=10, name=None, pitch=0.0), view)

    assert rc == 1
    view.error.assert_called_once()
    view.success.assert_not_called()


# ---------------------------------------------------------------------------
# cmd_move
# ---------------------------------------------------------------------------

def test_cmd_move_to_empty(monkeypatch):
    sounds = {1: {"name": "001.pcm", "node_id": 1, "size": 100}}
    log = []
    client = FakeClient(sounds, log)
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)
    monkeypatch.setattr("core.ops.backup_copy", lambda *a, **k: None)

    view = make_view()
    rc = cli.cmd_slots.cmd_move(_args(src=1, dst=2, raw=True), view)

    assert rc == 0
    view.success.assert_called_once()
    assert "001" in view.success.call_args[0][0]
    assert "002" in view.success.call_args[0][0]
    view.error.assert_not_called()


def test_cmd_move_empty_source(monkeypatch):
    client = FakeClient(sounds={})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_slots.cmd_move(_args(src=5, dst=10, raw=True), view)

    assert rc == 1
    view.error.assert_called_once()
    view.success.assert_not_called()


# ---------------------------------------------------------------------------
# cmd_copy
# ---------------------------------------------------------------------------

def test_cmd_copy_to_empty(monkeypatch):
    sounds = {1: {"name": "001.pcm", "node_id": 1, "size": 100}}
    log = []
    client = FakeClient(sounds, log)
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)
    monkeypatch.setattr("core.ops.backup_copy", lambda *a, **k: None)

    view = make_view()
    rc = cli.cmd_slots.cmd_copy(_args(src=1, dst=3, raw=True), view)

    assert rc == 0
    view.success.assert_called_once()
    view.error.assert_not_called()


def test_cmd_copy_empty_source(monkeypatch):
    client = FakeClient(sounds={})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_slots.cmd_copy(_args(src=5, dst=10, raw=True), view)

    assert rc == 1
    view.error.assert_called_once()


# ---------------------------------------------------------------------------
# cmd_delete
# ---------------------------------------------------------------------------

def test_cmd_delete_success(monkeypatch):
    sounds = {7: {"name": "snare.pcm", "size": 500}}
    log = []
    client = FakeClient(sounds, log)
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_slots.cmd_delete(_args(slot=7), view)

    assert rc == 0
    view.success.assert_called_once()
    assert "7" in view.success.call_args[0][0]
    view.error.assert_not_called()


def test_cmd_delete_empty_slot(monkeypatch):
    client = FakeClient(sounds={})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_slots.cmd_delete(_args(slot=7), view)

    assert rc == 1
    view.success.assert_not_called()


# ---------------------------------------------------------------------------
# cmd_clean
# ---------------------------------------------------------------------------

def test_cmd_clean_deletes_all_samples_and_clears_pads(monkeypatch):
    sounds = {
        3: {"name": "c.pcm", "size": 300},
        7: {"name": "snare.pcm", "size": 500},
        42: {"name": "kick.pcm", "size": 900},
    }
    pad_maps = {1: {(0, 1): 7, (2, 5): 42}, 3: {(1, 12): 3}}
    log = []
    client = FakeClient(sounds, log, pad_maps=pad_maps)
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_slots.cmd_clean(_args(), view)

    assert rc == 0
    view.success.assert_called_once()
    assert "3" in view.success.call_args[0][0]
    assert sorted(t[1] for t in log if t[0] == "delete") == [3, 7, 42]
    cleared = sorted(t[1:] for t in log if t[0] == "set_pad_slot")
    assert cleared == [(1, 0, 1, None), (1, 2, 5, None), (3, 1, 12, None)]
    # projects are reset too: names restored, active project back to 1
    renamed = sorted(t[1:] for t in log if t[0] == "rename_project")
    assert renamed == [(1, "project 1"), (3, "project 3")]
    assert ("set_active_project", 1) in log
    view.error.assert_not_called()


def test_cmd_clean_cancel_deletes_nothing(monkeypatch):
    sounds = {7: {"name": "snare.pcm", "size": 500}}
    log = []
    client = FakeClient(sounds, log, pad_maps={1: {(0, 1): 7}})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_slots, "confirm", lambda *a, **k: False)

    view = make_view()
    rc = cli.cmd_slots.cmd_clean(SimpleNamespace(device=None, yes=False), view)

    assert rc == 0
    assert log == []
    view.success.assert_not_called()


def test_cmd_clean_clears_pads_when_no_samples(monkeypatch):
    log = []
    client = FakeClient({}, log, pad_maps={2: {(3, 4): 9}})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_slots.cmd_clean(_args(), view)

    assert rc == 0
    view.success.assert_called_once()
    assert [t for t in log if t[0] == "set_pad_slot"] == [("set_pad_slot", 2, 3, 4, None)]
    assert ("set_active_project", 1) in log


def test_cmd_clean_already_clean(monkeypatch):
    client = FakeClient(sounds={})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_slots, "confirm", lambda *a, **k: False)

    view = make_view()
    rc = cli.cmd_slots.cmd_clean(SimpleNamespace(device=None, yes=False), view)

    assert rc == 0
    view.info.assert_called_once()
    view.success.assert_not_called()


def test_cmd_clean_with_factory_tar(monkeypatch, tmp_path):
    tar = tmp_path / "factory.tar"
    tar.write_bytes(b"factory")
    sounds = {7: {"name": "snare.pcm", "size": 500}}
    log = []
    client = FakeClient(sounds, log, pad_maps={1: {(0, 1): 7}})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_slots.cmd_clean(_args(factory_tar=str(tar)), view)

    assert rc == 0
    view.success.assert_called_once()
    puts = [t for t in log if t[0] == "put_project"]
    assert puts == [("put_project", 1, str(tar))]
    assert [t for t in log if t[0] == "delete"] == [("delete", 7)]
    assert ("set_active_project", 1) in log
    view.error.assert_not_called()


def test_cmd_clean_factory_tar_missing_file(monkeypatch):
    client = FakeClient({7: {"name": "s.pcm", "size": 1}}, [])
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_slots.cmd_clean(_args(factory_tar="/nonexistent/factory.tar"), view)

    assert rc == 1
    view.error.assert_called_once()
    view.success.assert_not_called()


def test_cmd_clean_reports_failures(monkeypatch):
    sounds = {1: {"name": "a.pcm", "size": 10}, 2: {"name": "b.pcm", "size": 10}}
    log = []
    client = FakeClient(sounds, log)

    def delete(slot):
        if slot == 2:
            raise EP133Error("boom")
        log.append(("delete", slot))

    client.delete = delete
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_slots.cmd_clean(_args(), view)

    assert rc == 1
    assert [t for t in log if t[0] == "delete"] == [("delete", 1)]
    view.error.assert_called()
    view.success.assert_not_called()


# ---------------------------------------------------------------------------
# cmd_rename
# ---------------------------------------------------------------------------

def test_cmd_rename_success(monkeypatch, tmp_path):
    sounds = {10: {"name": "old.pcm", "size": 100}}
    log = []
    client = FakeClient(sounds, log)
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)
    monkeypatch.setattr("core.ops.backup_copy", lambda *a, **k: tmp_path / "backup.wav")

    view = make_view()
    rc = cli.cmd_slots.cmd_rename(_args(slot=10, name="new name"), view)

    assert rc == 0
    view.success.assert_called_once()
    assert "new name" in view.success.call_args[0][0]
    view.error.assert_not_called()


def test_cmd_rename_empty_slot(monkeypatch):
    client = FakeClient(sounds={})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_slots.cmd_rename(_args(slot=99, name="x"), view)

    assert rc == 1
    view.error.assert_called_once()


# ---------------------------------------------------------------------------
# cmd_optimize paths
# ---------------------------------------------------------------------------

def test_cmd_optimize_success(monkeypatch, tmp_path):
    import wave, array

    def make_wav(path, channels=2, rate=48000):
        with wave.open(str(path), "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(2)
            w.setframerate(rate)
            frames = array.array("h", [0] * rate)
            w.writeframes(frames.tobytes())

    sounds = {3: {"name": "drums.pcm", "size": 20 * 1024}}
    log = []
    client = FakeClient(sounds, log)
    client.get = lambda slot, path=None: (make_wav(path, 2, 48000), log.append(("get", slot)))[1]

    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)
    monkeypatch.setattr("core.ops.backup_copy", lambda *a, **k: tmp_path / "bak.wav")
    monkeypatch.setattr(
        cli.cmd_audio, "optimize_sample",
        lambda p, **kw: (True, "optimized with sox", 20 * 1024, 10 * 1024),
    )

    view = make_view()
    rc = cli.cmd_audio.cmd_optimize(_args(slot=3, rate=None, speed=None, pitch=0.0, keep_stereo=False), view)

    assert rc == 0
    view.success.assert_called()
    view.error.assert_not_called()


def test_cmd_optimize_already_optimal(monkeypatch, tmp_path):
    import wave, array

    def make_wav(path):
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(46875)
            w.writeframes(array.array("h", [0] * 100).tobytes())

    sounds = {5: {"name": "kick.pcm", "size": 1000}}
    log = []
    client = FakeClient(sounds, log)
    client.get = lambda slot, path=None: (make_wav(path), log.append(("get", slot)))[1]

    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)
    monkeypatch.setattr("core.ops.backup_copy", lambda *a, **k: None)
    monkeypatch.setattr(
        cli.cmd_audio, "optimize_sample",
        lambda p, **kw: (True, "already optimal", 1000, 1000),
    )

    view = make_view()
    rc = cli.cmd_audio.cmd_optimize(_args(slot=5, rate=None, speed=None, pitch=0.0, keep_stereo=False), view)

    assert rc == 0
    view.success.assert_called_once()
    assert "optimal" in view.success.call_args[0][0].lower()


def test_cmd_optimize_empty_slot(monkeypatch):
    client = FakeClient(sounds={})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_audio.cmd_optimize(_args(slot=99, rate=None, speed=None, pitch=0.0, keep_stereo=False), view)

    assert rc == 1
    view.error.assert_called_once()
    view.success.assert_not_called()


# ---------------------------------------------------------------------------
# cmd_get / cmd_delete / cmd_rename / cmd_move / cmd_copy: error paths
# parametrized across different slot numbers and command functions
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("slot,extra_args", [
    (1,  {"output": None}),
    (42, {"output": None}),
    (99, {"output": None}),
])
def test_cmd_get_empty_slot_parametrized(monkeypatch, slot, extra_args):
    """cmd_get with an empty slot must return rc=1 and call view.error."""
    client = FakeClient(sounds={})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_transfer.cmd_get(_args(slot=slot, **extra_args), view)

    assert rc == 1
    view.error.assert_called_once()
    view.success.assert_not_called()


@pytest.mark.parametrize("slot,name", [
    (99, "x"),
    (1,  "any name"),
    (50, "renamed"),
])
def test_cmd_rename_empty_slot_parametrized(monkeypatch, slot, name):
    """cmd_rename with an empty slot must return rc=1 and call view.error."""
    client = FakeClient(sounds={})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_slots.cmd_rename(_args(slot=slot, name=name), view)

    assert rc == 1
    view.error.assert_called_once()


@pytest.mark.parametrize("src,dst", [
    (5,  10),
    (99, 1),
    (7,  100),
])
def test_cmd_move_empty_source_parametrized(monkeypatch, src, dst):
    """cmd_move with an empty source slot must return rc=1 and call view.error."""
    client = FakeClient(sounds={})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_slots.cmd_move(_args(src=src, dst=dst, raw=True), view)

    assert rc == 1
    view.error.assert_called_once()
    view.success.assert_not_called()


@pytest.mark.parametrize("src,dst", [
    (5,  10),
    (99, 1),
    (7,  100),
])
def test_cmd_copy_empty_source_parametrized(monkeypatch, src, dst):
    """cmd_copy with an empty source slot must return rc=1 and call view.error."""
    client = FakeClient(sounds={})
    monkeypatch.setattr(cli.cmd_slots, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_transfer, "EP133Client", lambda *a, **k: client)
    monkeypatch.setattr(cli.cmd_audio, "EP133Client", lambda *a, **k: client)
        #, lambda *a, **k: client)

    view = make_view()
    rc = cli.cmd_slots.cmd_copy(_args(src=src, dst=dst, raw=True), view)

    assert rc == 1
    view.error.assert_called_once()
