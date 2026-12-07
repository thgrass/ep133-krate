"""Tests for TUIApp keybinding behavior (single-screen "EP sample tool" layout).

Covers:
- `?` key: opens HelpModal; Escape dismisses it
- `enter` (library focus): opens the rename TextInputModal (not fetch_details)
- `space` / `p`: audition ("Listen") — queues an audition request
- `m` toggles the multi-select mark; `M` starts move mode (moving_src set)
- `O` key (uppercase): dispatches optimize-all action via ConfirmModal
- `d` key: opens download TextInputModal (d=download per BINDINGS)
- `x` / `backspace` / `delete`: opens delete ConfirmModal
- `b`: toggles the backup & restore view (backup ops live inside that view)
- `C`: clean-device ConfirmModal
- Modal dismiss / safety: Escape closes modals; ConfirmModal opens with
  Cancel focused so a bare Enter cancels; app keys don't fire under a modal
- Busy gating, folds, cursor wrap within the active library tab, logs toggle
"""
from __future__ import annotations

import asyncio

import pytest

from tui.app import TUIApp
from tui.ui import ConfirmModal, HELP_KEYBINDINGS, HelpModal, OptimizeModal, TextInputModal
from tui.worker import WorkerEvent


class StubWorker:
    def __init__(self, device_name, request_queue, event_queue, client_factory=None, debug_logger=None, waveform_cache_checker=None):
        self.device_name = device_name
        self.request_queue = request_queue
        self.event_queue = event_queue
        self.submitted = []

    def start(self):
        return None

    def submit(self, request):
        self.submitted.append(request)

    def join(self, timeout=0):
        return None


def _request_ops(app: TUIApp) -> list[str]:
    worker = app._worker
    assert worker is not None
    return [r.op for r in worker.submitted]


def _make_ready(app: TUIApp, sounds=None) -> None:
    app._handle_event(WorkerEvent(kind="idle", payload={"op": "refresh_inventory"}))
    if sounds is None:
        sounds = {1: {"name": "001.pcm", "size": 1200, "node_id": 1}}
    app._handle_event(
        WorkerEvent(
            kind="inventory",
            payload={"sounds": sounds},
        )
    )


# ---------------------------------------------------------------------------
# ? key → HelpModal
# ---------------------------------------------------------------------------

def test_question_mark_opens_help_modal(monkeypatch):
    """Pressing ? must push HelpModal onto the screen stack."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("question_mark")
            await pilot.pause()
            assert isinstance(app.screen, HelpModal)

    asyncio.run(_run())


def test_escape_dismisses_help_modal(monkeypatch):
    """Pressing Escape while HelpModal is open must dismiss it."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("question_mark")
            await pilot.pause()
            assert isinstance(app.screen, HelpModal)

            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, HelpModal)

    asyncio.run(_run())


def test_help_modal_does_not_submit_worker_request(monkeypatch):
    """Opening and closing HelpModal must not enqueue any worker request."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.pause()  # let the initial RowHighlighted settle (waveform op)
            before = list(_request_ops(app))

            await pilot.press("question_mark")
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()

            after = _request_ops(app)
            assert after == before

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# O key (uppercase) → optimize-all via ConfirmModal
# ---------------------------------------------------------------------------

def test_optimize_all_key_opens_confirm_modal(monkeypatch):
    """Pressing O (uppercase) must open a ConfirmModal for optimize-all."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("O")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)

    asyncio.run(_run())


def test_optimize_all_confirm_submits_request(monkeypatch):
    """Confirming the optimize-all dialog must submit an optimize_all worker request."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("O")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)
            app.screen.dismiss(True)
            await pilot.pause()

            ops = _request_ops(app)
            assert "optimize_all" in ops

    asyncio.run(_run())


def test_optimize_all_cancel_skips_request(monkeypatch):
    """Cancelling the optimize-all dialog must NOT submit any worker request."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.pause()  # settle initial waveform request
            before = list(_request_ops(app))

            await pilot.press("O")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)
            app.screen.dismiss(False)
            await pilot.pause()

            after = _request_ops(app)
            assert "optimize_all" not in after
            assert after == before

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# d key → download (opens TextInputModal)
# Note: `d` is bound to `action_download`, NOT delete.
# Delete is bound to `backspace` / `delete`.
# ---------------------------------------------------------------------------

def test_d_key_opens_download_modal(monkeypatch):
    """Pressing d (download) must push a TextInputModal for the output path."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("d")
            await pilot.pause()
            assert isinstance(app.screen, TextInputModal)

    asyncio.run(_run())


def test_d_key_download_modal_dismiss_submits_request(monkeypatch):
    """Confirming a path in the download modal must submit a download worker request."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("d")
            await pilot.pause()
            assert isinstance(app.screen, TextInputModal)
            app.screen.dismiss("/tmp/test-dl.wav")
            await pilot.pause()

            ops = _request_ops(app)
            assert "download" in ops

    asyncio.run(_run())


def test_d_key_download_modal_cancel_skips_request(monkeypatch):
    """Cancelling the download modal (dismiss with None) must not submit a request."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.pause()  # settle initial waveform request
            before = list(_request_ops(app))

            await pilot.press("d")
            await pilot.pause()
            assert isinstance(app.screen, TextInputModal)
            app.screen.dismiss(None)
            await pilot.pause()

            after = _request_ops(app)
            assert "download" not in after
            assert after == before

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# backspace key → delete ConfirmModal
# ---------------------------------------------------------------------------

def test_backspace_key_opens_delete_confirm(monkeypatch):
    """Pressing backspace on an occupied slot must push a ConfirmModal."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("backspace")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)

    asyncio.run(_run())


def test_backspace_confirm_submits_delete(monkeypatch):
    """Confirming the delete dialog must submit a delete worker request."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("backspace")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)
            app.screen.dismiss(True)
            await pilot.pause()

            ops = _request_ops(app)
            assert "delete" in ops

    asyncio.run(_run())


def test_backspace_cancel_skips_delete(monkeypatch):
    """Cancelling the delete dialog must not submit any delete request."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            before = list(_request_ops(app))

            await pilot.press("backspace")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)
            app.screen.dismiss(False)
            await pilot.pause()

            after = _request_ops(app)
            assert "delete" not in after

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Escape in move mode cancels move (not a modal, but same dismiss mechanic)
# ---------------------------------------------------------------------------

def test_escape_in_move_mode_cancels_move(monkeypatch):
    """Pressing Escape while in move mode (started with M) must cancel the
    move (moving_src → None)."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            # Enter move mode with M (uppercase)
            await pilot.press("M")
            await pilot.pause()
            assert app.moving_src is not None

            # Escape must cancel it
            await pilot.press("escape")
            await pilot.pause()
            assert app.moving_src is None

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# s key → squash ConfirmModal
# ---------------------------------------------------------------------------

def test_s_key_opens_squash_confirm(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.press("s")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)

    asyncio.run(_run())


def test_s_key_squash_confirm_submits_request(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.press("s")
            await pilot.pause()
            app.screen.dismiss(True)
            await pilot.pause()
            assert "squash" in _request_ops(app)

    asyncio.run(_run())


def test_s_key_squash_cancel_skips_request(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.pause()  # settle initial waveform request
            before = list(_request_ops(app))
            await pilot.press("s")
            await pilot.pause()
            app.screen.dismiss(False)
            await pilot.pause()
            assert _request_ops(app) == before

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# c key → copy mode (occupied slot, cursor jumps to empty)
# ---------------------------------------------------------------------------

def test_c_key_enters_copy_mode(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.press("c")
            await pilot.pause()
            assert app.copying_src == 1

    asyncio.run(_run())


def test_c_key_copy_confirm_submits_request(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.press("c")
            await pilot.pause()
            # Navigate to an empty slot so selected_slot != copying_src
            await pilot.press("down")
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert "copy" in _request_ops(app)
            assert app.copying_src is None

    asyncio.run(_run())


def test_c_key_copy_cancel_skips_request(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            before = list(_request_ops(app))
            await pilot.press("c")
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            # No copy request should be submitted; waveform requests are fine
            assert "copy" not in _request_ops(app)
            assert app.copying_src is None

    asyncio.run(_run())


def test_copy_mode_cursor_skips_occupied_slots(monkeypatch):
    """In copy mode, up/down should skip occupied slots."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            # Set up slots 1-3 occupied, 4 empty
            app._handle_event(WorkerEvent(kind="idle", payload={"op": "refresh_inventory"}))
            app._handle_event(WorkerEvent(kind="inventory", payload={"sounds": {
                1: {"name": "001.pcm", "size": 1000, "node_id": 1},
                2: {"name": "002.pcm", "size": 1000, "node_id": 2},
                3: {"name": "003.pcm", "size": 1000, "node_id": 3},
            }}))
            await pilot.pause()

            await pilot.press("c")
            await pilot.pause()
            assert app.copying_src == 1

            # First down from wherever the cursor landed should reach an empty slot
            await pilot.press("down")
            await pilot.pause()
            landed = app.state.selected_slot
            assert not app.state.slots[landed].exists, f"Slot {landed} should be empty"

    asyncio.run(_run())


def test_copy_mode_shows_preview_at_destination(monkeypatch):
    """Visual row at destination should show the source sample name."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.press("c")
            await pilot.pause()
            # Navigate to empty slot
            await pilot.press("down")
            await pilot.pause()
            dst = app.state.selected_slot
            assert dst != 1
            # Visual row at destination should show source sample
            visual = app._get_visual_row(dst)
            assert visual.exists
            assert visual.name == "001.pcm"

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# enter / r key → rename TextInputModal (enter = rename in library focus)
# ---------------------------------------------------------------------------

def test_r_key_opens_rename_modal(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.press("r")
            await pilot.pause()
            assert isinstance(app.screen, TextInputModal)

    asyncio.run(_run())


def test_r_key_rename_confirm_submits_request(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.press("r")
            await pilot.pause()
            app.screen.dismiss("new-name")
            await pilot.pause()
            assert "rename" in _request_ops(app)

    asyncio.run(_run())


def test_r_key_rename_cancel_skips_request(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.pause()  # settle initial waveform request
            before = list(_request_ops(app))
            await pilot.press("r")
            await pilot.pause()
            app.screen.dismiss(None)
            await pilot.pause()
            assert _request_ops(app) == before

    asyncio.run(_run())


def test_enter_opens_rename_modal_in_library_focus(monkeypatch):
    """Enter in library focus must open the rename TextInputModal — it must
    NOT queue a fetch_details request (that was the old enter behavior)."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.pause()
            assert app.focus_pane == "library"

            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, TextInputModal)
            app.screen.dismiss("kick-808")
            await pilot.pause()

            ops = _request_ops(app)
            assert "rename" in ops
            assert "fetch_details" not in ops

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# o key → optimize OptimizeModal
# ---------------------------------------------------------------------------

def test_o_key_opens_optimize_modal(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.press("o")
            await pilot.pause()
            assert isinstance(app.screen, OptimizeModal)

    asyncio.run(_run())


def test_o_key_optimize_confirm_submits_request(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.press("o")
            await pilot.pause()
            app.screen.dismiss((True, None, None, 0.0))
            await pilot.pause()
            assert "optimize" in _request_ops(app)

    asyncio.run(_run())


def test_o_key_optimize_cancel_skips_request(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.pause()  # settle initial waveform request
            before = list(_request_ops(app))
            await pilot.press("o")
            await pilot.pause()
            app.screen.dismiss(None)
            await pilot.pause()
            assert _request_ops(app) == before

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# l key → toggle log pane (hidden by default on the single screen)
# ---------------------------------------------------------------------------

def test_l_key_shows_log_pane_starting_hidden(monkeypatch):
    """The log pane is hidden by default; the first l shows it."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            assert app._logs_visible is False
            assert app.query_one("#logs").has_class("hidden")
            await pilot.press("l")
            await pilot.pause()
            assert app._logs_visible is True
            assert not app.query_one("#logs").has_class("hidden")

    asyncio.run(_run())


def test_l_key_toggles_log_pane_back_off(monkeypatch):
    """A second l hides the log pane again (and keeps the accumulated lines)."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            lines_before = list(app._log_lines)
            await pilot.press("l")
            await pilot.pause()
            assert app._logs_visible
            await pilot.press("l")
            await pilot.pause()
            assert app._logs_visible is False
            assert app.query_one("#logs").has_class("hidden")
            # log lines are preserved while hidden
            assert app._log_lines[: len(lines_before)] == lines_before

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# space / p key → audition "Listen" (occupied slot submits request)
# ---------------------------------------------------------------------------

def test_p_key_queues_audition_request(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.press("p")
            await pilot.pause()
            assert "audition" in _request_ops(app)

    asyncio.run(_run())


def test_space_key_queues_audition_request(monkeypatch):
    """space is "Listen" in the official-style mapping: it queues an audition
    request for the current slot (it no longer toggles selection — that's m)."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.pause()
            before = list(_request_ops(app))
            await pilot.press("space")
            await pilot.pause()
            ops = _request_ops(app)
            assert "audition" in ops
            assert len(ops) > len(before)
            # space must NOT toggle the selection mark anymore
            assert 1 not in app.state.selected_slots

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# ctrl+r → refresh inventory
# ---------------------------------------------------------------------------

def test_ctrl_r_queues_refresh(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            before_count = len(_request_ops(app))
            await pilot.press("ctrl+r")
            await pilot.pause()
            ops = _request_ops(app)
            assert len(ops) > before_count
            assert ops[-1] == "refresh_inventory"

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# m key → toggle multi-select mark on the current row
# ---------------------------------------------------------------------------

def test_m_key_marks_slot(monkeypatch):
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            assert 1 not in app.state.selected_slots
            await pilot.press("m")
            await pilot.pause()
            assert 1 in app.state.selected_slots

    asyncio.run(_run())


def test_m_key_unmarks_slot(monkeypatch):
    """m on an already-marked slot removes it from the selection."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            # Pre-mark slot 1 and keep cursor there
            app.state.selected_slots.add(1)
            app.state.selected_slot = 1
            await pilot.press("m")
            await pilot.pause()
            assert 1 not in app.state.selected_slots

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Modal key isolation — app keys must not fire while a modal is open
# ---------------------------------------------------------------------------

def test_keys_dont_fire_app_actions_while_modal_open(monkeypatch):
    """Pressing app keys (d, s, space, etc.) while a modal is open must NOT
    trigger the app's action — they should be swallowed by the modal."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            # Open rename modal (TextInputModal)
            await pilot.press("r")
            await pilot.pause()
            assert isinstance(app.screen, TextInputModal)
            before = list(_request_ops(app))

            # Press keys that would normally trigger app actions
            for key in ["d", "s", "o", "c", "M", "m", "space", "backspace", "p", "x", "u", "a", "v", "f", "F"]:
                await pilot.press(key)
                await pilot.pause()

            # No new worker requests should have been submitted
            assert _request_ops(app) == before
            # Still on the same modal
            assert isinstance(app.screen, TextInputModal)

    asyncio.run(_run())


def test_enter_submits_rename_modal(monkeypatch):
    """Pressing Enter in the rename TextInputModal must submit the value,
    not trigger the app's view_details action."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("r")
            await pilot.pause()
            assert isinstance(app.screen, TextInputModal)

            # Type a name and press Enter
            inp = app.screen.query_one("#value")
            inp.value = "kick-808"
            await pilot.press("enter")
            await pilot.pause()

            # Modal should be dismissed
            assert not isinstance(app.screen, TextInputModal)
            # Rename request should be submitted
            assert "rename" in _request_ops(app)

    asyncio.run(_run())


@pytest.mark.parametrize(
    "focus_keys,expect_confirm",
    [((), False), (("right",), True), (("right", "left"), False)],
    ids=["enter-on-cancel-cancels", "right-then-enter-confirms", "left-then-enter-cancels"],
)
def test_enter_activates_focused_button_in_confirm_modal(monkeypatch, focus_keys, expect_confirm):
    """Enter in a ConfirmModal must activate the focused button: Cancel is
    focused on open, so a bare Enter answers "no" and must NOT run the
    destructive action or leak to the app's own enter binding (rename).
    Confirming requires explicitly focusing Yes (right arrow) first."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("s")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)
            assert app.focused.id == "cancel"

            if focus_keys:
                await pilot.press(*focus_keys)

            await pilot.press("enter")
            await pilot.pause()

            assert not isinstance(app.screen, ConfirmModal)
            if expect_confirm:
                assert _request_ops(app).count("squash") == 1
            else:
                assert "squash" not in _request_ops(app)
            # enter must not leak to the app's enter=rename / old fetch_details
            assert "fetch_details" not in _request_ops(app)
            assert "rename" not in _request_ops(app)

    asyncio.run(_run())


def test_escape_cancels_confirm_modal(monkeypatch):
    """Pressing Escape in a ConfirmModal must cancel (dismiss False)."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("s")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)

            await pilot.press("escape")
            await pilot.pause()

            assert not isinstance(app.screen, ConfirmModal)
            assert "squash" not in _request_ops(app)
            assert "fetch_details" not in _request_ops(app)

    asyncio.run(_run())


def test_help_navigation_matches_app_bindings():
    help_entries = dict(HELP_KEYBINDINGS)
    bindings = {binding.key: binding.action for binding in TUIApp.BINDINGS}
    assert help_entries["↑ / ↓  (j / k)"] == "MOVE UP & DOWN WITH KEYBOARD ARROWS"
    assert help_entries["← / →  (PgUp / PgDn)"] == "Switch library tab (KICK..SFX)"
    assert help_entries["Space"] == "SPACE TO LISTEN (preview current sample on device)"
    assert help_entries["Enter"] == "Rename current sample"
    assert bindings["j"] == "cursor_down"
    assert bindings["k"] == "cursor_up"
    assert bindings["left"] == "tab_prev"
    assert bindings["right"] == "tab_next"
    assert bindings["space"] == "audition"
    assert bindings["enter"] == "rename"
    assert bindings["m"] == "toggle_select"
    assert bindings["M"] == "start_move"
    assert bindings["b"] == "backup_view"


def test_space_toggles_checkbox_in_optimize_modal(monkeypatch):
    """Pressing Space in OptimizeModal must toggle a checkbox,
    not trigger the app's toggle_select action."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            selection_before = set(app.state.selected_slots)

            await pilot.press("o")
            await pilot.pause()
            assert isinstance(app.screen, OptimizeModal)

            # Focus the mono checkbox (should be focused by default)
            from textual.widgets import Checkbox
            cb = app.screen.query_one("#opt_mono", Checkbox)
            cb.focus()
            initial_value = cb.value

            await pilot.press("space")
            await pilot.pause()

            # Checkbox should have toggled
            assert cb.value != initial_value
            # App selection must not have changed
            assert app.state.selected_slots == selection_before

    asyncio.run(_run())


def test_up_down_navigate_within_confirm_modal(monkeypatch):
    """Up/Down in a ConfirmModal must move focus between buttons,
    not move the app's DataTable cursor."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("s")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)

            # Note which slot was selected before
            slot_before = app.state.selected_slot

            # Press up/down — should not change app cursor
            await pilot.press("down")
            await pilot.pause()
            await pilot.press("up")
            await pilot.pause()

            # App slot selection unchanged
            assert app.state.selected_slot == slot_before
            # Still on modal
            assert isinstance(app.screen, ConfirmModal)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# audition_started event → playback state initialization
# ---------------------------------------------------------------------------

def test_audition_started_event_initializes_playback_state(monkeypatch):
    """_handle_event('audition_started') calls _start_playback_animation."""
    import time

    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="test", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            before = time.monotonic()
            app._handle_event(WorkerEvent(kind="audition_started", payload={"slot": 1, "duration_s": 1.5}))
            after = time.monotonic()
            await pilot.pause()

            assert app._play_slot == 1
            assert app._play_duration == pytest.approx(1.5)
            assert before <= app._play_start <= after

            # Clean up timer
            if app._play_timer is not None:
                app._play_timer.stop()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Busy state blocks device actions
# ---------------------------------------------------------------------------

def test_device_actions_blocked_while_busy(monkeypatch):
    """Device-touching actions must be blocked when state.busy is True."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.pause()  # settle initial waveform request
            app.state.set_busy(True, "Working...")

            before = list(_request_ops(app))
            # Try all device actions — none should go through
            for key in ("d", "u", "c", "M", "r", "s", "o", "O", "x", "backspace", "delete", "p", "space", "a"):
                await pilot.press(key)
                await pilot.pause()
            assert _request_ops(app) == before, "No new requests should be queued while busy"
            # the status bar tells the user why
            from textual.widgets import Static
            assert "Busy" in str(app.query_one("#status_left", Static).render())

    asyncio.run(_run())


def test_navigation_works_while_busy(monkeypatch):
    """Navigation keys should still work while busy."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            app.state.set_busy(True, "Working...")
            slot_before = app.state.selected_slot

            await pilot.press("down")
            await pilot.pause()
            assert app.state.selected_slot != slot_before, "Navigation should work while busy"

    asyncio.run(_run())


def test_cursor_down_at_last_tab_row_wraps_to_first(monkeypatch):
    """Rows are tab-filtered (default tab KICK = slots 1-99); down at the last
    row wraps to row 0 = slot 1."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.pause()
            table = app.query_one("#slots")
            await pilot.press("end")
            await pilot.pause()
            assert table.cursor_row == table.row_count - 1
            await pilot.press("down")
            await pilot.pause()
            assert table.cursor_row == 0
            assert app.state.selected_slot == 1

    asyncio.run(_run())


def test_cursor_up_at_first_row_wraps_to_last_tab_row(monkeypatch):
    """Up at row 0 wraps to the last row of the active tab; the selected slot
    must stay inside the tab range (KICK 1-99 by default)."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.pause()
            await pilot.press("home")
            await pilot.pause()
            assert app.state.selected_slot == 1
            await pilot.press("up")
            await pilot.pause()
            table = app.query_one("#slots")
            assert table.cursor_row == table.row_count - 1
            lo, hi = app._tab_range()
            assert lo <= app.state.selected_slot <= hi
            assert app.state.selected_slot == hi  # slot 99 on the KICK tab

    asyncio.run(_run())


def test_escape_clears_selection(monkeypatch):
    """Escape with marked slots should clear the selection."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            # Mark slot 1 with m
            await pilot.press("m")
            await pilot.pause()
            assert len(app.state.selected_slots) == 1

            # Escape clears
            await pilot.press("escape")
            await pilot.pause()
            assert len(app.state.selected_slots) == 0

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Fold / unfold selection anchoring
# ---------------------------------------------------------------------------

def _sparse_sounds():
    """Slots 1, 10, 20 occupied — gaps at 2-9, 11-19 for folding."""
    return {
        1: {"name": "kick.pcm", "size": 1200, "node_id": 1},
        10: {"name": "snare.pcm", "size": 1400, "node_id": 10},
        20: {"name": "hat.pcm", "size": 800, "node_id": 20},
    }


def test_fold_all_then_unfold_keeps_selection(monkeypatch):
    """Fold all with F, navigate to a folded region, unfold with f —
    selection must land on the region's start_slot, not jump to slot 1."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app, _sparse_sounds())

            # Fold all empty regions
            await pilot.press("F")
            await pilot.pause()
            assert len(app._folded_regions) > 0, "Should have folded regions"

            # Navigate down to a folded region (row 0=slot1, row 1=fold 2-9)
            await pilot.press("down")
            await pilot.pause()
            table = app.query_one("#slots")
            row_idx = table.cursor_row
            from tui.state import FoldedRegion
            item = app._visible_rows[row_idx]
            assert isinstance(item, FoldedRegion), f"Expected FoldedRegion, got {type(item)}"
            region_start = item.start_slot

            # Unfold this region
            await pilot.press("f")
            await pilot.pause()

            # Selection should be at region's start_slot, not slot 1
            assert app.state.selected_slot == region_start, (
                f"Expected selected_slot={region_start}, got {app.state.selected_slot}"
            )

    asyncio.run(_run())


def test_fold_empty_slot_anchors_selection(monkeypatch):
    """Pressing f on an empty slot folds its run — selection stays at run start."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app, _sparse_sounds())

            # Navigate to slot 5 (empty, in the 2-9 run)
            # With no folds, row index = slot - 1
            table = app.query_one("#slots")
            table.move_cursor(row=4, animate=False)  # slot 5
            await pilot.pause()
            assert app.state.selected_slot == 5

            # Fold this region
            await pilot.press("f")
            await pilot.pause()

            # Should have created a fold for the 2-9 run
            assert len(app._folded_regions) == 1
            region = next(iter(app._folded_regions))
            assert region == (2, 9)
            # Selection anchored to start of folded run
            assert app.state.selected_slot == 2

    asyncio.run(_run())


def test_unfold_all_via_shift_f(monkeypatch):
    """F when everything is folded should unfold all."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app, _sparse_sounds())

            # Fold all
            await pilot.press("F")
            await pilot.pause()
            n_folded = len(app._folded_regions)
            assert n_folded > 0

            # F again unfolds all
            await pilot.press("F")
            await pilot.pause()
            assert len(app._folded_regions) == 0

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# q quits from every mode (help modal open, move/copy mode)
# ---------------------------------------------------------------------------

def test_quit_works_with_help_modal_open(monkeypatch):
    """q must quit even while a modal (e.g. ? help) is open."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("question_mark")
            await pilot.pause()
            assert isinstance(app.screen, HelpModal)

            await pilot.press("q")
            await pilot.pause()
            assert app.is_running is False

    asyncio.run(_run())


def test_quit_works_in_move_mode(monkeypatch):
    """q must quit in move mode (get_bindings keeps the quit binding)."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("M")
            await pilot.pause()
            assert app.moving_src == 1

            await pilot.press("q")
            await pilot.pause()
            assert app.is_running is False

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# reporting: busy block + OK result stay visible in the status bar
# ---------------------------------------------------------------------------

def test_download_blocked_while_busy_reports_in_status(monkeypatch):
    """Pressing d while busy must not queue a download and must say so in the status bar."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            app.state.set_busy(True, "Running download...")

            await pilot.press("d")
            await pilot.pause()

            assert "download" not in _request_ops(app)
            from textual.widgets import Static
            status_text = str(app.query_one("#status_left", Static).render())
            assert "Busy" in status_text
            assert any("Busy" in line for line in app._log_lines)

    asyncio.run(_run())


def test_success_result_stays_in_status_after_idle(monkeypatch):
    """After a download succeeds, the status bar keeps showing the OK result, not a bare IDLE."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            app._handle_event(WorkerEvent(kind="busy", payload={"op": "download"}))
            app._handle_event(WorkerEvent(kind="progress", payload={"op": "download", "current": 1, "total": 2, "message": "Downloading slot 001"}))
            app._handle_event(WorkerEvent(kind="success", payload={"message": "Downloaded slot 001 to slot001.wav"}))
            app._handle_event(WorkerEvent(kind="idle", payload={"op": "download"}))
            await pilot.pause()

            assert app.state.busy is False
            from textual.widgets import Static
            status_text = str(app.query_one("#status_left", Static).render())
            assert "OK: Downloaded slot 001" in status_text
            assert any("OK: Downloaded slot 001" in line for line in app._log_lines)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# b: backup & restore view (right panel). The whole-device backup/restore ops
# live INSIDE that view now: b opens the view, then b = backup local and
# R = restore local (TextInputModal -> ConfirmModal -> restore_all).
# ---------------------------------------------------------------------------

def test_b_key_toggles_backup_view_without_device_op(monkeypatch):
    """b swaps the right panel to the backup & restore screen: no modal opens
    and no backup/restore worker op is queued; the keybar switches to the
    backup key set. Escape leaves the view again."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.pause()
            before = list(_request_ops(app))

            await pilot.press("b")
            await pilot.pause()
            assert app.backup_view is True
            assert not isinstance(app.screen, (TextInputModal, ConfirmModal))
            after = _request_ops(app)
            assert "backup_all" not in after
            assert "restore_all" not in after
            # at most the pad_map refresh may have been queued
            assert set(after) - set(before) <= {"pad_map"}
            from tui.keybar import KeyBar
            assert app.query_one("#keybar", KeyBar)._mode == "backup"

            await pilot.press("escape")
            await pilot.pause()
            assert app.backup_view is False
            assert app.query_one("#keybar", KeyBar)._mode == "library"

    asyncio.run(_run())


def test_backup_view_b_queues_backup_all(monkeypatch):
    """Backup local (the backup view's `b` action) opens a directory prompt;
    confirming queues a backup_all request."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.press("b")  # open the backup & restore view
            await pilot.pause()
            assert app.backup_view is True

            app.action_backup_local()  # backup view: b = backup local
            await pilot.pause()
            assert isinstance(app.screen, TextInputModal)
            app.screen.dismiss("/tmp/ep133-bak")
            await pilot.pause()

            ops = _request_ops(app)
            assert "backup_all" in ops
            req = next(r for r in app._worker.submitted if r.op == "backup_all")
            assert req.payload["output_dir"] == "/tmp/ep133-bak"

    asyncio.run(_run())


def test_backup_view_R_queues_restore_all_after_confirm(monkeypatch):
    """Restore local (the backup view's `R` action) opens a directory prompt,
    then a confirm; only confirming queues restore_all."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.press("b")  # open the backup & restore view
            await pilot.pause()
            assert app.backup_view is True

            app.action_backup_restore_local()  # backup view: R = restore local
            await pilot.pause()
            assert isinstance(app.screen, TextInputModal)
            app.screen.dismiss("/tmp/ep133-bak")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)

            # Cancel first: nothing queued.
            app.screen.dismiss(False)
            await pilot.pause()
            assert "restore_all" not in _request_ops(app)

            app.action_backup_restore_local()
            await pilot.pause()
            app.screen.dismiss("/tmp/ep133-bak")
            await pilot.pause()
            app.screen.dismiss(True)
            await pilot.pause()

            ops = _request_ops(app)
            assert "restore_all" in ops
            req = next(r for r in app._worker.submitted if r.op == "restore_all")
            assert req.payload["src_dir"] == "/tmp/ep133-bak"

    asyncio.run(_run())


def test_backup_view_arrow_keys_move_project_cursor(monkeypatch):
    """Inside the backup view, up/down move the highlighted project row."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            app._handle_event(
                WorkerEvent(
                    kind="pad_map",
                    payload={
                        "project": 1,
                        "projects": [1, 2, 3],
                        "slot_names": {},
                        "pad_map": {"project": 1, "groups": []},
                    },
                )
            )
            await pilot.press("b")
            await pilot.pause()
            assert app.backup_view is True
            assert app._backup_cursor == 0
            await pilot.press("down")
            await pilot.pause()
            assert app._backup_cursor == 1
            await pilot.press("up")
            await pilot.pause()
            assert app._backup_cursor == 0
            await pilot.press("up")  # clamped at 0
            await pilot.pause()
            assert app._backup_cursor == 0

    asyncio.run(_run())


def test_B_key_not_bound_in_library_focus(monkeypatch):
    """B is no longer a global binding — pressing it in library focus must do
    nothing (no modal, no worker request, backup view stays closed)."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)
            await pilot.pause()
            before = list(_request_ops(app))

            await pilot.press("B")
            await pilot.pause()
            assert app.backup_view is False
            assert not isinstance(app.screen, (TextInputModal, ConfirmModal))
            assert _request_ops(app) == before

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# C key → clean entire device ConfirmModal
# ---------------------------------------------------------------------------

def test_C_key_opens_clean_device_confirm(monkeypatch):
    """Pressing C on a device with samples must push a ConfirmModal."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app, sounds={1: {"name": "001.pcm", "size": 1200}, 5: {"name": "005.pcm", "size": 800}})

            await pilot.press("C")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)

    asyncio.run(_run())


def test_C_key_confirm_queues_bulk_delete_of_all_occupied(monkeypatch):
    """Confirming the clean dialog must queue one bulk_delete with every occupied slot."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app, sounds={1: {"name": "001.pcm", "size": 1200}, 5: {"name": "005.pcm", "size": 800}})
            app.state.selected_slots = {1}

            await pilot.press("C")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)
            app.screen.dismiss(True)
            await pilot.pause()

            ops = _request_ops(app)
            assert "bulk_delete" in ops
            assert "reset_projects" in ops
            assert "delete" not in ops
            req = next(r for r in app._worker.submitted if r.op == "bulk_delete")
            assert req.payload["slots"] == [1, 5]
            assert app.state.selected_slots == set()

    asyncio.run(_run())


def test_C_key_cancel_queues_nothing(monkeypatch):
    """Cancelling the clean dialog must not submit any delete request."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("C")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)
            app.screen.dismiss(False)
            await pilot.pause()

            after = _request_ops(app)
            assert "bulk_delete" not in after
            assert "delete" not in after
            assert "reset_projects" not in after

    asyncio.run(_run())


def test_C_key_with_no_samples_still_cleans_pads(monkeypatch):
    """With no samples, C still opens the dialog; confirming queues reset_projects only."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False)
        async with app.run_test() as pilot:
            _make_ready(app, sounds={})

            await pilot.press("C")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)
            app.screen.dismiss(True)
            await pilot.pause()

            ops = _request_ops(app)
            assert "reset_projects" in ops
            assert "bulk_delete" not in ops

    asyncio.run(_run())


def test_C_key_with_factory_tar_also_queues_apply_factory_tar(monkeypatch):
    """With --factory-tar, confirming clean queues reset_projects + apply_factory_tar + bulk_delete."""
    monkeypatch.setattr("tui.app.DeviceWorker", StubWorker)

    async def _run():
        app = TUIApp(device_name="EP-133", debug=False, factory_tar="/tmp/factory.tar")
        async with app.run_test() as pilot:
            _make_ready(app)

            await pilot.press("C")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)
            app.screen.dismiss(True)
            await pilot.pause()

            ops = _request_ops(app)
            assert "reset_projects" in ops
            assert "apply_factory_tar" in ops
            assert "bulk_delete" in ops
            req = next(r for r in app._worker.submitted if r.op == "apply_factory_tar")
            assert req.payload["tar_path"] == "/tmp/factory.tar"

    asyncio.run(_run())
