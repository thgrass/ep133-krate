#!/usr/bin/env python3
"""
EP-133 KO-II Device Client

Provides a thin transport layer for sending and receiving protocol messages.
"""

from __future__ import annotations

import logging
import time
import json
from pathlib import Path

from typing import Any, Mapping, Optional, Callable

_log = logging.getLogger(__name__)

from .transport import MIDITransport, MIDIDevice
from .models import (
    Sample, SampleInfo,
    EP133Error, DeviceNotFoundError, SlotEmptyError, DownloadCancelledError,
    SysExCmd, GetType, MAX_SAMPLE_RATE, BIT_DEPTH, CHANNELS, MAX_SLOTS,
    SYSEX_START, SYSEX_END, TE_MFG_ID, DEVICE_FAMILY, CMD_FILE,
    slot_from_sound_entry, decode_node_id,
    SysExMessage, SysExResponse,
    DownloadInitRequest, DownloadChunkRequest,
    MetadataGetLegacyRequest, MetadataGetRequest, MetadataSetRequest,
    FileListRequest, InfoRequest, DeleteRequest, AuditionRequest
)
from .types import Packed7, U14LE
from .operations import UploadTransaction
from .pads import (
    PROJECTS_NODE,
    MAX_PROJECTS,
    GROUP_LABELS,
    PADS_PER_GROUP,
    PadMap,
    PadGroup,
    PadAssignment,
    project_node,
    project_from_node,
    group_node,
    pad_node,
)


def find_device() -> Optional[str]:
    """Find EP-133 device in available MIDI output ports."""
    from .desktop_transport import DesktopMIDITransport
    device = DesktopMIDITransport.find_ep133()
    return device.name if device else None


from .audio import detect_channels


def _parse_json_tolerant(data: bytes) -> dict | None:
    """Parse a potentially truncated JSON response.

    The device returns at most 320 bytes of JSON per page. When the metadata JSON
    exceeds 320 bytes, the device repeats the first page for all subsequent page
    requests. This function handles the resulting truncation by progressively
    relaxing the parse:
      1. Direct parse (works for complete JSON).
      2. Append missing closing brace (works when only "}" is missing).
      3. Truncate at the last complete comma-separated entry (works when the last
         key-value pair is partially cut off mid-write).
    """
    if not data:
        return None
    text = data.rstrip(b"\x00").decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    try:
        return json.loads(text + "}")
    except json.JSONDecodeError:
        pass
    last_comma = text.rfind(",")
    if last_comma > 0:
        try:
            return json.loads(text[:last_comma] + "}")
        except json.JSONDecodeError:
            pass
    return None


def _extract_download_file_size(payload: bytes) -> int | None:
    """Extract PCM byte size from unpacked DOWNLOAD INIT payload."""
    if not payload:
        return None

    # Primary structure from captures: 03 00 05 <size:4> ...
    if len(payload) >= 7 and payload[:3] == b"\x03\x00\x05":
        size = int.from_bytes(payload[3:7], "big")
        if 0 < size < (512 * 1024 * 1024):
            return size

    # Fallbacks for capture variants.
    for off in (3, 2, 4, 1):
        if len(payload) >= off + 4:
            size = int.from_bytes(payload[off : off + 4], "big")
            if 0 < size < (512 * 1024 * 1024):
                return size

    # Last-resort heuristic for malformed payloads that still include filename.
    dot_pcm = payload.find(b".pcm")
    if dot_pcm >= 4:
        size = int.from_bytes(payload[dot_pcm - 4 : dot_pcm], "big")
        if 0 < size < (512 * 1024 * 1024):
            return size
    return None


class EP133Client:
    """Client for EP-133 KO-II device transport."""

    def __init__(
        self,
        device_name: Optional[str] = None,
        trace_hook: Optional[Callable[[str, bytes], None]] = None,
        transport: Optional[MIDITransport] = None,
    ):
        if transport is not None:
            self._transport = transport
            self.device_name = device_name  # informational only; may be None
        else:
            # Legacy path: auto-create desktop transport.
            self.device_name = device_name or find_device()
            if not self.device_name:
                raise DeviceNotFoundError("EP-133 not found. Connect via USB.")
            from .desktop_transport import DesktopMIDITransport
            self._transport = DesktopMIDITransport()
            self._auto_device = MIDIDevice(
                name=self.device_name,
                source_id=self.device_name,
                destination_id=self.device_name,
                has_input=True,
                has_output=True,
            )

        self._seq = 0
        self._trace_hook = trace_hook

    def connect(self):
        """Open MIDI connection to device."""
        auto_device = getattr(self, "_auto_device", None)
        if auto_device is not None:
            self._transport.connect(auto_device)
        self._initialize()

    def close(self):
        """Close MIDI connection."""
        self._transport.close()

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *args):
        self.close()

    def _next_seq(self) -> int:
        seq = self._seq
        self._seq = (self._seq + 1) & 0x7F
        return seq

    def _initialize(self):
        """Send device initialization sequence.

        Response-driven: each step waits for its specific response rather than
        sleeping a fixed duration.  Returns as soon as the device answers
        (typically <15 ms total), with a generous upper-bound timeout.
        """
        self._device_info = None

        self._drain_pending()

        # 1. Identity Request → wait for Identity Response (Universal MIDI, F0 7E … F7)
        msg1 = bytes([SYSEX_START, 0x7E, 0x7F, 0x06, 0x01, SYSEX_END])
        self._send_sysex(msg1)
        self._recv_next_sysex(timeout=2.0)  # consume identity response

        # 2. INIT 1 → wait for TE response with cmd 0x21
        msg2 = bytes([SYSEX_START, *TE_MFG_ID, *DEVICE_FAMILY, SysExCmd.INIT, 0x17, 0x01, SYSEX_END])
        self._send_sysex(msg2)
        resp = self._recv_matching(timeout=2.0, expect_cmd=0x21)
        if resp and len(resp) > 8 and resp[6] == 0x21:
            self._device_info = self._parse_init_response(resp)

        # 3. INIT 2 → wait for TE response with cmd 0x21
        msg3 = bytes([SYSEX_START, *TE_MFG_ID, *DEVICE_FAMILY, SysExCmd.INIT, 0x18, 0x05, 0x00, 0x01, 0x01, 0x00, 0x40, 0x00, 0x00, SYSEX_END])
        self._send_sysex(msg3)
        self._recv_matching(timeout=2.0, expect_cmd=0x21)

    @staticmethod
    def _parse_init_response(resp: bytes) -> dict | None:
        """Extract product info from INIT 1 response."""
        chars = []
        for byte in resp[9:-1]:
            if 32 <= byte <= 126:
                chars.append(chr(byte))
        text = "".join(chars)
        info = {}
        for pair in text.split(";"):
            if ":" in pair:
                k, v = pair.split(":", 1)
                info[k.strip()] = v.strip()
        if info and "product" in info:
            return {
                "device_name": info.get("product"),
                "device_version": info.get("sw_version") or info.get("os_version"),
                "device_sku": info.get("sku"),
                "serial": info.get("serial"),
                "raw_info": info,
            }
        return None

    def _emit_trace(self, direction: str, data: bytes) -> None:
        trace_hook = getattr(self, "_trace_hook", None)
        if trace_hook is None:
            return
        try:
            trace_hook(direction, data)  # pylint: disable=not-callable
        except Exception:
            # Tracing should never interrupt protocol operations.
            pass

    def _send_sysex(self, data: bytes) -> None:
        """Send raw SysEx bytes (including F0/F7 framing) via the transport."""
        self._emit_trace("TX", data)
        self._transport.send_sysex(data)

    def _send_msg(self, msg: SysExMessage, seq: Optional[int] = None) -> int:
        s = seq if seq is not None else self._next_seq()
        self._send_sysex(msg.build(seq=s))
        return s

    def _drain_pending(self) -> None:
        """Discard any stale messages from the transport receive buffer."""
        while self._transport.receive_sysex(timeout=0.01) is not None:
            pass

    def _recv_next_sysex(self, timeout: float) -> bytes | None:
        """Receive the next SysEx frame within timeout, returning raw bytes including F0/F7."""
        raw = self._transport.receive_sysex(timeout=timeout)
        if raw is not None:
            self._emit_trace("RX", raw)
        return raw

    def _send_and_wait(self, data: bytes, timeout: float = 2.0, expect_cmd: int | None = None) -> bytes | None:
        self._drain_pending()
        self._send_sysex(data)
        return self._recv_matching(timeout=timeout, expect_cmd=expect_cmd)

    def _send_and_wait_msg(
        self,
        msg: SysExMessage,
        timeout: float = 2.0,
        expect_resp_cmd: Optional[int] = None,
        seq: Optional[int] = None,
    ) -> Optional[SysExResponse]:
        # Drain stale responses first, then send once and read the single response.
        # Historically this sent twice (send in _send_msg + drain + resend in _send_and_wait),
        # which reset the device's page cursor for stateful paginated commands (METADATA GET).
        self._drain_pending()
        seq = self._send_msg(msg, seq=seq)
        expected = expect_resp_cmd or (msg.opcode - 0x40)
        raw = self._recv_matching(timeout=timeout, expect_cmd=expected)
        return SysExResponse.from_sysex(raw) if raw else None

    def _recv_matching(self, timeout: float = 2.0, expect_cmd: int | None = None) -> bytes | None:
        """Read the next TE SysEx response matching expect_cmd, without sending anything."""
        deadline = time.monotonic() + timeout
        expected = (expect_cmd & 0x7F) if expect_cmd is not None else None
        while time.monotonic() < deadline:
            raw = self._recv_next_sysex(deadline - time.monotonic())
            if raw is None:
                return None
            if len(raw) < 8 or raw[1:4] != TE_MFG_ID or raw[4:6] != DEVICE_FAMILY:
                continue
            cmd = raw[6]
            # Accept both 0x2x and 0x3x device response classes.
            if (cmd & 0xE0) != 0x20:
                continue
            if expected is not None and cmd != expected:
                continue
            return raw
        return None

    def _recv_sysex(self, timeout: float = 0.5, filter_fn: Optional[Callable] = None) -> list[bytes]:
        responses, deadline = [], time.monotonic() + timeout
        while time.monotonic() < deadline:
            data = self._recv_next_sysex(deadline - time.monotonic())
            if data is None:
                break
            if filter_fn is None or filter_fn(data):
                responses.append(data)
            if responses and filter_fn is None:
                break
        return responses

    def _send_file_request(
        self,
        msg: SysExMessage,
        timeout: float = 2.0,
        expect_resp_cmd: Optional[int] = None,
        seq: Optional[int] = None,
    ) -> tuple[int, bytes] | None:
        """Send a file-group request and return (status, unpacked_payload)."""
        self._drain_pending()
        self._send_msg(msg, seq=seq)
        expected = expect_resp_cmd or (msg.opcode - 0x40)
        raw = self._recv_matching(timeout=timeout, expect_cmd=expected)
        if not raw:
            return None

        # Response body: [mfg(3),family(2),cmd,seq,file_cmd,status,packed_payload...]
        body = raw[1:-1]
        if len(body) < 9 or body[7] != CMD_FILE:
            return None
        status = int(body[8])
        unpacked = Packed7.unpack(body[9:])
        return status, unpacked

    def device_info(self) -> dict | None:
        """Get product information captured during initialization."""
        return getattr(self, "_device_info", None)

    def _get_file_size(self, slot: int) -> int | None:
        resp = self._send_file_request(
            DownloadInitRequest(slot=slot),
            timeout=2.0,
            expect_resp_cmd=(SysExCmd.DOWNLOAD - 0x40),
            seq=0x2E,
        )
        if not resp:
            return None
        _status, payload = resp
        return _extract_download_file_size(payload)

    def get_meta_legacy(self, slot: int) -> dict | None:
        self._send_msg(MetadataGetLegacyRequest(slot=slot), seq=slot & 0x7F)
        responses = self._recv_sysex(timeout=0.6)
        for resp in responses:
            if len(resp) > 8 and resp[6] == 0x35:
                payload = Packed7.unpack(resp[8:-1])
                try:
                    return json.loads(payload[4:].rstrip(b"\x00").decode("utf-8"))
                except Exception:  # pylint: disable=broad-exception-caught
                    pass
        return None

    def info(self, slot: int, include_size: bool = True, node_entry: dict | None = None) -> Sample:
        if node_entry is not None:
            entry = node_entry
        else:
            sounds = self.list_sounds()
            entry = sounds.get(slot)

        info = Sample.empty(slot)
        if entry:
            info.is_empty = False
            info.name = entry.get("name", info.name)
            info.size_bytes = entry.get("size", 0)

            node_id = entry.get("node_id")
            if node_id:
                meta = self.get_node_metadata(node_id)
                if meta:
                    info.name = meta.get("name", info.name)
                    channels_from_meta = meta.get("channels")
                    if channels_from_meta is not None:
                        info.channels = channels_from_meta
                        info.channels_known = True
                    info.samplerate = meta.get("samplerate", info.samplerate)

        if include_size and info.size_bytes == 0 and not info.is_empty:
            info.size_bytes = self._get_file_size(slot) or 0

        if info.is_empty:
            raise SlotEmptyError(f"Slot {slot} is empty")

        return info

    def list_sounds(self) -> dict[int, dict]:
        entries = self.list_directory(1000)
        by_slot: dict[int, dict] = {}
        for e in entries:
            if e.get("is_dir"): continue
            slot = slot_from_sound_entry(e)
            if slot: by_slot[slot] = e
        return by_slot

    def list_directory(self, node_id: int = 1000) -> list[dict]:
        all_entries, page = [], 0
        while True:
            resp = self._send_file_request(
                FileListRequest(node_id=node_id, page=page),
                expect_resp_cmd=(SysExCmd.LIST_FILES - 0x40),
            )
            if not resp:
                break
            _status, payload = resp
            from core.models import parse_file_list_response
            entries = parse_file_list_response(payload)
            if not entries:
                break
            all_entries.extend(entries)
            page += 1
        return all_entries

    def get_node_metadata(self, node_id: int) -> dict | None:
        all_bytes, page = bytearray(), 0
        while page < 100:
            resp = self._send_file_request(
                MetadataGetRequest(node_id=node_id, page=page),
                expect_resp_cmd=(SysExCmd.LIST_FILES - 0x40),
            )
            if not resp:
                break
            _status, payload = resp
            if len(payload) <= 2:
                break
            # First 2 bytes are the page echo; the rest is JSON content
            content = payload[2:].rstrip(b"\x00")
            if not content:
                break
            all_bytes.extend(content)
            if b"}" in all_bytes:
                try: return json.loads(all_bytes.decode("utf-8"))
                except Exception:  # pylint: disable=broad-exception-caught
                    pass
            page += 1
        return _parse_json_tolerant(bytes(all_bytes))

    def list_projects(self) -> list[int]:
        """List project numbers (1-9) present under /projects (node 2000)."""
        projects = []
        for e in self.list_directory(PROJECTS_NODE):
            if not e.get("is_dir"):
                continue
            p = project_from_node(int(e.get("node_id") or 0))
            if p is not None:
                projects.append(p)
        return sorted(projects)

    def get_active_project(self) -> int | None:
        """Active project number from the `active` field on /projects (node 2000)."""
        meta = self.get_node_metadata(PROJECTS_NODE)
        if isinstance(meta, dict) and meta.get("active") is not None:
            try:
                return project_from_node(int(meta["active"]))
            except (TypeError, ValueError):
                return None
        return None

    def read_pad_map(
        self,
        project: int,
        progress: Optional[Callable[[int, int, str], None]] = None,
    ) -> PadMap:
        """Read the pad -> sample assignment for one project.

        Each pad node carries `sym` (sample slot) and `sample.start` /
        `sample.end` trim points.
        """
        if not 1 <= project <= MAX_PROJECTS:
            raise EP133Error(f"Project must be 1-{MAX_PROJECTS}, got {project}")

        pnode = project_node(project)
        total = len(GROUP_LABELS) * PADS_PER_GROUP + len(GROUP_LABELS) + 1
        done = 0

        def _tick(message: str) -> None:
            nonlocal done
            done += 1
            if progress:
                progress(done, total, message)

        pmeta = self.get_node_metadata(pnode) or {}
        _tick(f"project {project}")
        pad_map = PadMap(
            project=project,
            node_id=pnode,
            name=str(pmeta.get("name") or f"project {project}") if isinstance(pmeta, dict) else f"project {project}",
        )

        for g, label in enumerate(GROUP_LABELS):
            gnode = group_node(pnode, g)
            _tick(f"group {label}")
            group = PadGroup(label=label, node_id=gnode)
            for i in range(1, PADS_PER_GROUP + 1):
                node = pad_node(gnode, i)
                meta = self.get_node_metadata(node)
                _tick(f"pad {label}{i}")
                pad = PadAssignment(index=i, node_id=node)
                if isinstance(meta, dict):
                    sym = meta.get("sym")
                    if sym is not None:
                        try:
                            slot = int(sym)
                            pad.slot = slot if slot > 0 else None
                        except (TypeError, ValueError):
                            pad.slot = None
                    if meta.get("sample.start") is not None:
                        try:
                            pad.start = int(meta["sample.start"])
                        except (TypeError, ValueError):
                            pass
                    if meta.get("sample.end") is not None:
                        try:
                            pad.end = int(meta["sample.end"])
                        except (TypeError, ValueError):
                            pass
                group.pads.append(pad)
            pad_map.groups.append(group)

        return pad_map

    def set_pad_slot(self, project: int, group: int, index: int, slot: int | None) -> None:
        """Assign a sample slot to a pad: sets `sym` on the pad node.

        *slot* None (or 0) clears the pad. *group* is 0-3 (A-D), *index* 1-12.
        """
        if not 1 <= project <= MAX_PROJECTS:
            raise EP133Error(f"Project must be 1-{MAX_PROJECTS}, got {project}")
        if not 0 <= group < len(GROUP_LABELS):
            raise EP133Error(f"Group must be 0-{len(GROUP_LABELS) - 1}, got {group}")
        if not 1 <= index <= PADS_PER_GROUP:
            raise EP133Error(f"Pad index must be 1-{PADS_PER_GROUP}, got {index}")
        node = pad_node(group_node(project_node(project), group), index)
        # Send only the changed key: the device treats METADATA SET as a partial
        # JSON merge, and the official tool only ever writes minimal patches
        # (e.g. {"sym":53}) to pad nodes.
        self.set_node_metadata(node, {"sym": int(slot) if slot else 0})

    # --- project management ---

    def _validate_project(self, project: int) -> int:
        try:
            project = int(project)
        except (TypeError, ValueError):
            raise EP133Error(f"Project must be 1-{MAX_PROJECTS}, got {project!r}")
        if not 1 <= project <= MAX_PROJECTS:
            raise EP133Error(f"Project must be 1-{MAX_PROJECTS}, got {project}")
        return project

    def project_exists(self, project: int) -> bool:
        return self._validate_project(project) in self.list_projects()

    def set_active_project(self, project: int) -> int:
        """Switch the active project on the device (metadata SET on /projects).

        Sets `active` on node 2000 to the target project node (e.g. project 8
        is 10000) and verifies the readback.
        """
        project = self._validate_project(project)
        self.update_node_metadata(PROJECTS_NODE, {"active": project_node(project)})
        active = self.get_active_project()
        if active != project:
            raise EP133Error(
                f"Activation failed: active project reads back as {active}, expected {project}"
            )
        return active

    def reload_project(self, project: int) -> int:
        """Reload/activate a project after a TAR write.

        A freshly written archive is not live until the device switches the
        active project away and back (upstream project reload sequence).
        """
        project = self._validate_project(project)
        if self.get_active_project() == project:
            others = [p for p in self.list_projects() if p != project]
            if others:
                self.update_node_metadata(PROJECTS_NODE, {"active": project_node(others[0])})
                self.get_node_metadata(PROJECTS_NODE)  # readback
        return self.set_active_project(project)

    def rename_project(self, project: int, new_name: str) -> None:
        project = self._validate_project(project)
        self.update_node_metadata(project_node(project), {"name": str(new_name)})

    def download_file(
        self,
        file_id: int,
        output_path,
        cancel_check: Optional[Callable[[], bool]] = None,
        progress: Optional[Callable[[int, int, str], None]] = None,
    ) -> Path:
        """Download raw bytes of any filesystem file (sample slot or project TAR)."""
        data = self._download_data(int(file_id), cancel_check=cancel_check, progress=progress)
        output_path = Path(output_path)
        if output_path.is_dir():
            output_path = output_path / f"file_{int(file_id)}.bin"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(data)
        # Reinitialize on exit while interrupted-transfer recovery is unverified.
        self._initialize()
        return output_path

    def download_project(
        self,
        project: int,
        output_path=None,
        progress: Optional[Callable[[int, int, str], None]] = None,
    ) -> Path:
        """Download an entire project as its raw TAR archive (GET on the project node)."""
        project = self._validate_project(project)
        node = project_node(project)
        if output_path is None:
            output_path = Path(f"project_{project}.tar")
        output_path = Path(output_path)
        if output_path.is_dir():
            output_path = output_path / f"project_{project}.tar"
        return self.download_file(node, output_path, progress=progress)

    def put_project(
        self,
        project: int,
        tar_path,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        reload: bool = True,
    ) -> None:
        """Upload a project TAR, replacing the whole project, then reload it."""
        from .operations import ProjectUploadTransaction

        project = self._validate_project(project)
        tar_path = Path(tar_path)
        if not tar_path.exists():
            raise EP133Error(f"File not found: {tar_path}")
        tx = ProjectUploadTransaction(self, tar_path, project, progress_callback)
        tx.execute()
        if reload:
            self.reload_project(project)

    @staticmethod
    def build_upload_metadata(channels: int, samplerate: int, frames: int, pitch: float = 0) -> dict:
        meta = {
            "sound.playmode": "oneshot",
            "sound.rootnote": 60,
            "sound.pitch": pitch,
            "sound.pan": 0,
            "sound.amplitude": 100,
            "envelope.attack": 0,
            "envelope.release": 255,
            "time.mode": "off",
            "channels": channels,
            "samplerate": samplerate,
        }
        loop_end = max(0, frames - 1)
        if loop_end <= 0x1FFFF:
            meta.update({"sound.loopstart": 0, "sound.loopend": loop_end})
        return meta

    def put(self, input_path: Path, slot: int, name: Optional[str] = None,
            progress_callback: Optional[Callable[[int, int], None]] = None, pitch: float = 0) -> None:
        import wave
        import tempfile
        from .ops import prepare_for_upload

        with tempfile.TemporaryDirectory() as td:
            upload_path = prepare_for_upload(input_path, tmp_dir=Path(td))
            with wave.open(str(upload_path), "rb") as wav:
                frames, rate, channels = wav.getnframes(), wav.getframerate(), wav.getnchannels()
            def _cb(curr, total):
                if progress_callback:
                    progress_callback(curr, total)
            meta = self.build_upload_metadata(channels, rate, frames, pitch)
            from .naming import sanitize_sample_name
            sample_name = sanitize_sample_name(name or input_path.stem)
            tx = UploadTransaction(self, upload_path, slot, sample_name, meta, _cb)
            tx.execute()
        self._initialize()

    @staticmethod
    def _status_error(op: str, status: int, payload: bytes) -> EP133Error:
        """Build an error for a non-zero FILE status, including the device's
        ASCII reason string when present (the packed7 body of a rejected
        response decodes to e.g. "invalid id")."""
        reason = payload.decode("utf-8", errors="replace").strip("\x00").strip()
        if reason and all(32 <= ord(c) < 127 for c in reason):
            return EP133Error(f"{op} failed: status=0x{status:02X} ({reason})")
        return EP133Error(f"{op} failed: status=0x{status:02X}")

    def delete(self, slot: int) -> None:
        resp = self._send_file_request(
            DeleteRequest(slot=slot),
            timeout=2.0,
        )
        if not resp:
            raise EP133Error("Delete failed: no response")
        status, payload = resp
        if status != 0:
            raise self._status_error("Delete", status, payload)

    def audition(self, slot: int) -> None:
        """Trigger on-device playback preview of the sample at slot."""
        resp = self._send_file_request(
            AuditionRequest(slot=slot),
            timeout=2.0,
        )
        if not resp:
            raise EP133Error("Audition failed: no response")
        status, payload = resp
        if status != 0:
            raise self._status_error("Audition", status, payload)

    def set_node_metadata(self, node_id: int, metadata: Mapping[str, Any]) -> None:
        msg = MetadataSetRequest(
            node_id=int(node_id),
            metadata_json=json.dumps(dict(metadata), separators=(",", ":"), ensure_ascii=False),
        )
        resp = self._send_file_request(
            msg,
            timeout=2.0,
            expect_resp_cmd=(SysExCmd.LIST_FILES - 0x40),
        )
        if not resp:
            raise EP133Error("Metadata set failed: no response")
        status, payload = resp
        if status != 0:
            raise self._status_error("Metadata set", status, payload)

    def update_node_metadata(self, node_id: int, patch: Mapping[str, Any]) -> dict[str, Any]:
        """Merge a metadata patch into any filesystem node and write back."""
        current = self.get_node_metadata(int(node_id)) or {}
        if not isinstance(current, dict):
            current = {}
        merged = dict(current)
        merged.update(dict(patch))
        self.set_node_metadata(int(node_id), merged)
        return merged

    def update_slot_metadata(self, slot: int, patch: Mapping[str, Any]) -> dict[str, Any]:
        """Merge metadata patch into the slot node and write back."""
        sounds = self.list_sounds()
        entry = sounds.get(int(slot))
        if not entry:
            raise SlotEmptyError(f"Slot {int(slot)} is empty")
        node_id = int(entry.get("node_id") or int(slot))
        return self.update_node_metadata(node_id, patch)

    def rename(self, slot: int, new_name: str) -> None:
        sounds = self.list_sounds()
        entry = sounds.get(slot)
        if not entry: raise SlotEmptyError(f"Slot {slot} empty")
        node_id = int(entry.get("node_id") or slot)
        self.set_node_metadata(node_id, {"name": new_name})

    def get(
        self,
        slot: int,
        output_path: Optional[Path] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        node_entry: Optional[dict] = None,
    ) -> Path:
        from core.models import MAX_SAMPLE_RATE
        info = self.info(slot, node_entry=node_entry)
        if info.is_empty or info.size_bytes == 0:
            raise SlotEmptyError(f"Slot {slot} is empty or has no size")

        if output_path is None:
            name = info.sym or f"sample_{slot:03d}"
            output_path = Path(f"{name}_{slot:03d}.wav")

        try:
            data = self._download_data(slot, cancel_check=cancel_check)

            # Metadata channels is unreliable for samples not uploaded by this tool
            # (e.g. official TE app, on-device recordings have no JSON metadata).
            # When metadata says mono, verify against the raw PCM before writing.
            channels = max(1, int(info.channels or 1))
            if channels == 1:
                channels = detect_channels(data)

            self._save_wav(
                data,
                output_path,
                channels=channels,
                samplerate=int(info.samplerate or MAX_SAMPLE_RATE),
            )
        finally:
            # Reinitialize on exit while interrupted-transfer recovery is unverified.
            # See docs/protocol-evidence.md for successful post-GET commands on 2.0.5.
            self._initialize()

        return output_path

    def _download_data(
        self,
        slot: int,
        cancel_check: Optional[Callable[[], bool]] = None,
        progress: Optional[Callable[[int, int, str], None]] = None,
    ) -> bytes:
        seq = 0x2E
        init_resp = self._send_file_request(
            DownloadInitRequest(slot=slot),
            timeout=2.0,
            expect_resp_cmd=(SysExCmd.DOWNLOAD - 0x40),
            seq=seq,
        )

        file_info = None
        if init_resp:
            _status, payload = init_resp
            size = _extract_download_file_size(payload)
            if size is not None:
                file_info = {"size": size}

        if not file_info:
            raise EP133Error("Failed to get file info")

        all_data = bytearray()
        page = 0
        received = 0

        while received < file_info["size"]:
            if cancel_check is not None and cancel_check():
                raise DownloadCancelledError(f"Download of slot {slot} cancelled")
            seq = (seq + 1) & 0x7F
            self._send_msg(DownloadChunkRequest(page=page), seq=seq)
            chunk = self._recv_download_chunk(page=page, timeout=2.5)
            if chunk is None:
                break
            all_data.extend(chunk)
            received += len(chunk)
            if progress:
                progress(received, file_info["size"], f"page {page}")
            page = (page + 1) & 0x3FFF

        return bytes(all_data)[: file_info["size"]]

    def _recv_download_chunk(self, page: int, timeout: float = 2.5) -> bytes | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            raw = self._recv_next_sysex(deadline - time.monotonic())
            if raw is None:
                return None
            body = raw[1:-1]
            if (
                len(body) <= 12
                or body[5] not in (SysExCmd.RESPONSE, SysExCmd.RESPONSE_ALT)
                or body[7] != CMD_FILE
            ):
                continue
            decoded = Packed7.unpack(body[9:])
            if len(decoded) <= 2:
                continue
            echo_page, _ = U14LE.decode(decoded[:2])
            if int(echo_page) != page:
                _log.warning("Page mismatch: expected %d, got %d", page, int(echo_page))
                continue
            return bytes(decoded[2:])
        return None

    def probe_channels(self, slot: int) -> tuple[int, int]:
        """Probe channel count and size via a single-chunk partial download.

        Sends DownloadInitRequest (to get file size) then one DownloadChunkRequest
        (page 0). Runs detect_channels on the decoded first chunk.

        Returns (channels, size_bytes).  channels is 1 or 2.  size_bytes is the
        raw PCM byte count from the init response, or 0 on failure.
        Only requests the first page of the transfer.
        """
        seq = 0x2E
        init_resp = self._send_file_request(
            DownloadInitRequest(slot=slot),
            timeout=2.0,
            expect_resp_cmd=(SysExCmd.DOWNLOAD - 0x40),
            seq=seq,
        )

        file_info = None
        if init_resp:
            _status, payload = init_resp
            size = _extract_download_file_size(payload)
            if size is not None:
                file_info = {"size": size}

        if not file_info:
            return 1, 0

        # Request just page 0
        self._drain_pending()
        seq = (seq + 1) & 0x7F
        self._send_msg(DownloadChunkRequest(page=0), seq=seq)
        chunk_data = self._recv_download_chunk(page=0, timeout=2.5)

        if not chunk_data:
            return 1, file_info["size"]

        return detect_channels(chunk_data), file_info["size"]

    def _save_wav(self, data: bytes, output_path: Path, channels: int, samplerate: int) -> None:
        if len(data) >= 4 and data[:4] == b"RIFF":
            output_path.write_bytes(data)
            return
        import wave
        # pylint: disable=no-member  # wave.open("wb") returns Wave_write; pylint infers Wave_read
        with wave.open(str(output_path), "wb") as wav:
            wav.setnchannels(channels)
            from core.models import BIT_DEPTH
            wav.setsampwidth(BIT_DEPTH // 8)
            wav.setframerate(samplerate)
            if data: wav.writeframes(data)
        # pylint: enable=no-member
