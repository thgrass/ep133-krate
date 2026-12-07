"""E2E: device faceplate panel + library against the emulator (pytest -m e2e --emulator)."""
import asyncio

import pytest

from tui.app import TUIApp
from tui.pads_screen import PadGridWidget


pytestmark = pytest.mark.e2e


async def _wait_until(predicate, *, timeout_s: float = 15.0, step_s: float = 0.05) -> None:
    deadline = asyncio.get_running_loop().time() + timeout_s
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(step_s)
    raise AssertionError("Timed out waiting for condition")


def test_tui_faceplate_with_emulator(device_name, emulator_device):
    """Single-screen layout: device faceplate left, sample library right."""
    async def _run():
        app = TUIApp(device_name=device_name, debug=False)
        async with app.run_test() as pilot:
            await _wait_until(lambda: app.state.slots[1].exists, timeout_s=10.0)
            await _wait_until(lambda: not app.state.busy, timeout_s=20.0)

            # pad map is requested on mount; both panels are visible at once
            await _wait_until(lambda: app.pad_view.pad_map is not None, timeout_s=20.0)
            assert app.pad_view.project == 1
            pad_a1 = app.pad_view.pad_map["groups"][0]["pads"][0]
            assert pad_a1["slot"] == 1
            pad_d12 = app.pad_view.pad_map["groups"][3]["pads"][11]
            assert pad_d12["slot"] == 48

            # faceplate shows only the active group (A), with keypad legends
            grid_a = str(app.query_one("#pads", PadGridWidget).render())
            assert "[7] 001" in grid_a
            assert "[⏎] 012" in grid_a
            assert "013" not in grid_a  # group B not shown

            # tab moves focus to the faceplate; g switches to group B
            await pilot.press("tab")
            await pilot.pause()
            assert app.focus_pane == "device"
            await pilot.press("g")
            await _wait_until(lambda: app.pad_view.group_idx == 1, timeout_s=5.0)
            grid_b = str(app.query_one("#pads", PadGridWidget).render())
            assert "[7] 013" in grid_b

            # arrow down clamps inside the group (no cross-group wrap)
            app.pad_view.cursor = 9
            await pilot.press("down")
            await pilot.pause()
            assert app.pad_view.group_idx == 1
            assert app.pad_view.cursor == 11

            # digit switches project (device focus): project 2 group A pad 1 -> slot 49
            await pilot.press("2")
            await _wait_until(
                lambda: app.pad_view.pad_map is not None and app.pad_view.pad_map.get("project") == 2,
                timeout_s=20.0,
            )
            pad_a1 = app.pad_view.pad_map["groups"][0]["pads"][0]
            assert pad_a1["slot"] == 49

            # escape returns focus to the library
            await pilot.press("escape")
            await pilot.pause()
            assert app.focus_pane == "library"

            app.action_quit()

    asyncio.run(_run())


def test_tui_library_tabs_with_emulator(device_name, emulator_device):
    """The library is paged into KICK..SFX tabs of ~100 slots; right arrow switches."""
    from textual.widgets import DataTable

    async def _run():
        app = TUIApp(device_name=device_name, debug=False)
        async with app.run_test() as pilot:
            await _wait_until(lambda: app.state.slots[1].exists, timeout_s=10.0)
            await _wait_until(lambda: not app.state.busy, timeout_s=20.0)

            table = app.query_one("#slots", DataTable)
            assert app.tab_idx == 0  # KICK 1-99
            assert table.row_count == 99

            await pilot.press("right")
            await pilot.pause()
            assert app.tab_idx == 1  # SNARE 100-199
            assert table.row_count == 100

            await pilot.press("left")
            await pilot.pause()
            assert app.tab_idx == 0
            assert table.row_count == 99

            app.action_quit()

    asyncio.run(_run())


def test_tui_u_opens_picker_modal_and_escape_cancels(device_name, emulator_device, monkeypatch):
    """Pressing u on the faceplate opens the built-in file picker dialogue; Esc cancels."""
    from tui.file_picker import DirectoryTreePickerModal

    monkeypatch.setattr("tui.file_picker._is_yazi_available", lambda: False)

    async def _run():
        app = TUIApp(device_name=device_name, debug=False)
        async with app.run_test() as pilot:
            await _wait_until(lambda: not app.state.busy, timeout_s=20.0)
            await _wait_until(lambda: app.pad_view.pad_map is not None, timeout_s=20.0)

            await pilot.press("tab")  # focus the faceplate
            await pilot.pause()
            assert app.focus_pane == "device"

            await pilot.press("u")
            await _wait_until(lambda: isinstance(app.screen, DirectoryTreePickerModal), timeout_s=5.0)

            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, DirectoryTreePickerModal)
            # cancelled: no upload request was queued
            pending = []
            while not app._worker._request_queue.empty():
                pending.append(app._worker._request_queue.get_nowait().op)
            assert not any(op in ("upload", "batch_upload") for op in pending)

            app.action_quit()

    asyncio.run(_run())


def test_tui_picker_upload_assigns_pad(device_name, emulator_device, monkeypatch, tmp_path):
    """Pick a WAV on the faceplate -> uploaded to the first free slot and assigned
    to the pad under the cursor (official tool: drop files on a pad)."""
    from tui.file_picker import DirectoryTreePickerModal
    from tests.helpers import create_test_wav

    monkeypatch.setattr("tui.file_picker._is_yazi_available", lambda: False)
    monkeypatch.setenv("HOME", str(tmp_path))  # modal starts at Path.home()
    wav = tmp_path / "pick1.wav"
    create_test_wav(wav, duration_sec=0.1)

    async def _run():
        app = TUIApp(device_name=device_name, debug=False)
        async with app.run_test() as pilot:
            await _wait_until(lambda: not app.state.busy, timeout_s=20.0)
            await _wait_until(lambda: app.pad_view.pad_map is not None, timeout_s=20.0)

            await pilot.press("tab")
            await pilot.pause()

            # pad A1 is slot 1 (occupied) -> first free slot from there is 121
            free = next(s for s in range(1, 1000) if not app.state.slots.get(s) or not app.state.slots[s].exists)

            await pilot.press("u")
            await _wait_until(lambda: isinstance(app.screen, DirectoryTreePickerModal), timeout_s=5.0)
            modal = app.screen
            modal._selected.update([wav])
            modal.action_confirm()

            await _wait_until(lambda: not app.state.busy, timeout_s=30.0)
            await _wait_until(
                lambda: app.pad_view.pad_map
                and app.pad_view.pad_map["groups"][0]["pads"][0].get("slot") == free,
                timeout_s=20.0,
            )

            assert app.state.slots[free].exists
            pads = app.pad_view.pad_map["groups"][0]["pads"]
            assert pads[0]["slot"] == free

            grid = str(app.query_one("#pads", PadGridWidget).render())
            assert f"[7] {free:03d}" in grid

            app.action_quit()

    asyncio.run(_run())


def test_tui_assign_and_clear_pad_keys(device_name, emulator_device):
    """a assigns the library's current slot to the pad under the cursor;
    x clears it (verified via pad map refresh)."""
    async def _run():
        app = TUIApp(device_name=device_name, debug=False)
        async with app.run_test() as pilot:
            await _wait_until(lambda: not app.state.busy, timeout_s=20.0)
            await _wait_until(lambda: app.pad_view.pad_map is not None, timeout_s=20.0)

            await pilot.press("tab")
            await pilot.pause()
            assert app.focus_pane == "device"

            # current library slot is 1; assign it to pad A1 (overwrites with 1 -> still 1,
            # so use slot 905 via selection to make the change observable)
            app.state.selected_slots = {905}
            await pilot.press("a")
            await _wait_until(
                lambda: app.pad_view.pad_map["groups"][0]["pads"][0].get("slot") == 905,
                timeout_s=20.0,
            )

            await pilot.press("x")
            await _wait_until(
                lambda: app.pad_view.pad_map["groups"][0]["pads"][0].get("slot") is None,
                timeout_s=20.0,
            )

            app.action_quit()

    asyncio.run(_run())
