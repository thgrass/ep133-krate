"""
EP-133 Protocol Transactions

Encapsulates multi-step stateful operations (like file transfers) to keep the client thin.
"""

from pathlib import Path
from typing import Optional, Callable
from .models import (
    UPLOAD_CHUNK_SIZE,
    UploadInitRequest, UploadChunkRequest, UploadEndRequest,
    UploadVerifyRequest, MetadataSetRequest,
    EP133Error,
)
from .pads import PROJECTS_NODE, project_node


class Transaction:
    """Base class for multi-step protocol operations."""
    def __init__(self, client):
        self.client = client


class UploadTransaction(Transaction):
    """Manages the full lifecycle of a file upload."""

    def __init__(
        self,
        client,
        input_path: Path,
        slot: int,
        name: Optional[str] = None,
        metadata: Optional[dict] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ):
        super().__init__(client)
        self.input_path = input_path
        self.slot = slot
        self.name = name or input_path.stem
        self.metadata = metadata or {}
        self.progress_callback = progress_callback

    def execute(self) -> None:
        """Run the multi-step upload process."""
        import wave
        import json

        # 1. Read and validate WAV
        with wave.open(str(self.input_path), "rb") as wav:
            frames = wav.getnframes()
            _samplerate = wav.getframerate()
            _channels = wav.getnchannels()
            raw_data = wav.readframes(frames)

        audio_data = raw_data
        data_size = len(audio_data)

        # 2. Upload Init
        meta_str = json.dumps(self.metadata, separators=(",", ":"), ensure_ascii=False)
        init_req = UploadInitRequest(
            slot=self.slot,
            file_size=data_size,
            name=self.name,
            metadata_json=meta_str
        )
        
        resp = self.client._send_and_wait_msg(init_req, timeout=5.0)
        if not resp:
            raise EP133Error("Upload init failed: No response")

        # 3. Data Chunks — pipelined (matches official TE app behavior).
        # The device ACKs each chunk with ~6ms lag, which equals the MIDI transmission
        # time for a 510-byte SysEx frame. Waiting for each ACK before sending the next
        # (stop-and-wait) plus an extra 20ms sleep made upload ~5-6x slower than download.
        # Instead: fire all chunks without waiting for individual ACKs, then drain them all.
        chunk_index = 0
        offset = 0
        while offset < data_size:
            chunk_data = bytes(audio_data[offset : offset + UPLOAD_CHUNK_SIZE])
            chunk_req = UploadChunkRequest(chunk_index=chunk_index, data=chunk_data)
            self.client._send_msg(chunk_req)
            offset += UPLOAD_CHUNK_SIZE
            chunk_index += 1

            if self.progress_callback:
                self.progress_callback(min(offset, data_size), data_size)

        # Drain all pending chunk ACKs before proceeding to the end sentinel.
        self.client._drain_pending()

        # 4. End Marker (empty PUT_DATA sentinel — triggers device ACK)
        end_req = UploadEndRequest(chunk_index=chunk_index)
        self.client._send_and_wait_msg(end_req, timeout=5.0)

        # 5. Verify → Metadata Set → Verify
        # Official sequence from tests/fixtures/sniffer-upload21.jsonl:
        # empty sentinel → ACK → VERIFY → METADATA SET → ACK → VERIFY
        verify_req = UploadVerifyRequest(slot=self.slot)
        self.client._send_and_wait_msg(verify_req, timeout=2.0)

        if self.metadata:
            meta_json = json.dumps(self.metadata, separators=(",", ":"), ensure_ascii=False)
            meta_req = MetadataSetRequest(node_id=self.slot, metadata_json=meta_json)
            self.client._send_and_wait_msg(meta_req, timeout=2.0)

        self.client._send_and_wait_msg(UploadVerifyRequest(slot=self.slot), timeout=2.0)


#: Create flag for project TAR files: READ|DIR (0x06), per the upstream
#: "Writing a project TAR" flow — sample files use 0x05 (READ|FILE).
PROJECT_TAR_FILE_TYPE = 0x06


class ProjectUploadTransaction(Transaction):
    """Whole-project TAR upload (replaces the entire project archive).

    Wire flow (upstream file-protocol.md, "Writing a project TAR", live-verified
    on 2.5.1): FILE_INIT write, PUT open with flags 0x06 and parent /projects
    (node 2000), PUT data pages, an empty EOF page, then a session re-init.
    Project archives carry no VERIFY/metadata step; the project is reloaded
    separately via metadata SET on /projects (see client.reload_project).
    """

    def __init__(
        self,
        client,
        tar_path: Path,
        project: int,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ):
        super().__init__(client)
        self.tar_path = Path(tar_path)
        self.project = int(project)
        self.file_id = project_node(self.project)
        self.progress_callback = progress_callback

    def execute(self) -> None:
        data = self.tar_path.read_bytes()
        if not data:
            raise EP133Error(f"Project TAR is empty: {self.tar_path}")
        data_size = len(data)

        # FILE_INIT write (maxlen 0x00400000) — part of the init sequence.
        self.client._initialize()

        init_req = UploadInitRequest(
            slot=self.file_id,
            file_type=PROJECT_TAR_FILE_TYPE,
            parent_node=PROJECTS_NODE,
            file_size=data_size,
            name=f"{self.project:02d}",
            metadata_json="",
        )
        resp = self.client._send_and_wait_msg(init_req, timeout=5.0)
        if not resp:
            raise EP133Error("Project upload init failed: no response")

        # Pipelined data chunks (same pattern as UploadTransaction).
        chunk_index = 0
        offset = 0
        while offset < data_size:
            chunk = data[offset : offset + UPLOAD_CHUNK_SIZE]
            self.client._send_msg(UploadChunkRequest(chunk_index=chunk_index, data=chunk))
            offset += UPLOAD_CHUNK_SIZE
            chunk_index += 1
            if self.progress_callback:
                self.progress_callback(min(offset, data_size), data_size)
        self.client._drain_pending()

        # Empty final page signals EOF.
        self.client._send_and_wait_msg(UploadEndRequest(chunk_index=chunk_index), timeout=5.0)

        # Session re-init after the write.
        self.client._initialize()
