"""#1603 vertical protocol E2E: real velites binary + Python OpenAI SSE stub.

The final mapping is scripted. This proves image bytes, tool/history ordering,
public metadata and Host archive behavior; it is NOT a real-model semantic
vision acceptance test.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import shutil
import struct
import subprocess
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from shared.pi_events import compress_pi_events

pytestmark = [pytest.mark.full_gate, pytest.mark.no_db]

REPO_ROOT = Path(__file__).resolve().parents[2]
VELITES_BINARY = REPO_ROOT / "velites" / "target" / "debug" / "velites"


def _velites_binary() -> Path:
    if VELITES_BINARY.is_file():
        return VELITES_BINARY
    cargo = shutil.which("cargo")
    if cargo is None:
        pytest.skip("no prebuilt velites binary and cargo is not available")
    proc = subprocess.run(
        [cargo, "build", "--manifest-path", str(REPO_ROOT / "velites" / "Cargo.toml")],
        capture_output=True,
        text=True,
        timeout=900,
    )
    if proc.returncode != 0 or not VELITES_BINARY.is_file():
        pytest.skip(f"velites build failed: {proc.stderr[-400:]}")
    return VELITES_BINARY


def _chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data)) + kind + data + struct.pack(">I", binascii.crc32(kind + data))
    )


def _contact_sheet_png() -> bytes:
    """Fixed four-panel RGB contact sheet, built without a Pillow dependency."""
    width, height = 8, 4
    colors = [(220, 40, 40), (30, 180, 60), (40, 80, 220), (230, 190, 30)]
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            row.extend(colors[(y // 2) * 2 + (x // 4)])
        rows.append(bytes(row))
    return b"".join(
        [
            b"\x89PNG\r\n\x1a\n",
            _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)),
            _chunk(b"IDAT", zlib.compress(b"".join(rows))),
            _chunk(b"IEND", b""),
        ]
    )


def _sse(chunks: list[dict[str, Any]]) -> bytes:
    lines = [f"data: {json.dumps(chunk)}\n" for chunk in chunks]
    lines.append("data: [DONE]\n")
    return ("\n".join(lines) + "\n").encode()


def _image_blocks(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [block for item in value for block in _image_blocks(item)]
    if isinstance(value, dict):
        blocks = [value] if value.get("type") == "image" else []
        for child in value.values():
            blocks.extend(_image_blocks(child))
        return blocks
    return []


class _ImageGateway:
    def __init__(self, read_path: str = "contact_sheet.png") -> None:
        self.bodies: list[dict[str, Any]] = []
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 (http.server API)
                length = int(self.headers.get("Content-Length") or 0)
                gateway.bodies.append(json.loads(self.rfile.read(length) or b"{}"))
                if len(gateway.bodies) == 1:
                    payload = _sse(
                        [
                            {
                                "choices": [
                                    {
                                        "delta": {
                                            "tool_calls": [
                                                {
                                                    "index": 0,
                                                    "id": "call_speaker_sheet",
                                                    "function": {
                                                        "name": "read_media",
                                                        "arguments": json.dumps(
                                                            {"path": read_path}
                                                        ),
                                                    },
                                                }
                                            ]
                                        }
                                    }
                                ]
                            },
                            {
                                "choices": [{"delta": {}, "finish_reason": "tool_calls"}],
                                "usage": {"prompt_tokens": 20, "completion_tokens": 5},
                            },
                        ]
                    )
                else:
                    answer = {
                        "mapping": [
                            {
                                "speaker": "SPEAKER_00",
                                "character_id": "character_aria",
                                "evidence": ["contact_sheet.png#panel-1"],
                                "confidence": "low",
                            }
                        ],
                        "uncertainty": (
                            "The visual link is suggestive only; name/voice evidence is "
                            "insufficient, so the other speakers must remain unmapped."
                        ),
                    }
                    payload = _sse(
                        [
                            {"choices": [{"delta": {"content": json.dumps(answer)}}]},
                            {
                                "choices": [{"delta": {}, "finish_reason": "stop"}],
                                "usage": {"prompt_tokens": 40, "completion_tokens": 20},
                            },
                        ]
                    )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def close(self) -> None:
        self._server.shutdown()
        self._thread.join(timeout=5)
        self._server.server_close()


@pytest.mark.parametrize("external_material", [False, True], ids=["cwd", "exact-file-material"])
def test_fixed_contact_sheet_reaches_second_provider_request_as_real_image(
    tmp_path: Path,
    external_material: bool,
) -> None:
    binary = _velites_binary()
    image = _contact_sheet_png()
    job = tmp_path
    read_path = "contact_sheet.png"
    material_args: list[str] = []
    if external_material:
        job = tmp_path / "job"
        job.mkdir()
        cache = tmp_path / "materials_cache" / "ab"
        cache.mkdir(parents=True)
        material = cache / "contact_sheet.png"
        material.write_bytes(image)
        read_path = str(material)
        material_args = [
            "--material",
            str(material),
            "--material-id",
            "mat-1603",
            "--material-sha256",
            hashlib.sha256(image).hexdigest(),
            "--material-size-bytes",
            str(len(image)),
        ]
    else:
        (job / "contact_sheet.png").write_bytes(image)
    gateway = _ImageGateway(read_path)
    try:
        instruction = (
            "Speaker segments: SPEAKER_00 00:00-00:12; SPEAKER_01 00:12-00:25. "
            "Inspect contact_sheet.png. Return speaker→character_id mapping, evidence "
            "frame references and uncertainty; do not hard-guess when evidence is insufficient."
        )
        (job / "instruction.md").write_text(instruction, encoding="utf-8")
        models = tmp_path / "models.json"
        models.write_text(
            json.dumps(
                {
                    "providers": {
                        "vision-stub": {
                            "api": "openai-completions",
                            "baseUrl": gateway.base_url,
                            "apiKey": "stub-key",
                            "models": [{"id": "vision-model", "capabilities": ["image-input"]}],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        models.chmod(0o600)
        session = tmp_path / "session"
        argv = [
            str(binary),
            "--mode",
            "json",
            "--provider",
            "vision-stub",
            "--model",
            "vision-model",
            "--tools",
            "read,read_media",
            "--session-dir",
            str(session),
        ]
        if external_material:
            argv.extend(material_args)
        else:
            argv.append("--no-sandbox")
        argv.append("@instruction.md")
        proc = subprocess.run(
            argv,
            cwd=job,
            env={**os.environ, "VELITES_MODELS_PATH": str(models)},
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 0, proc.stderr[-1000:]
        assert len(gateway.bodies) == 2

        second = gateway.bodies[1]
        messages = second["messages"]
        assert [message["role"] for message in messages] == [
            "user",
            "assistant",
            "tool",
            "user",
        ]
        assert messages[1]["tool_calls"][0]["id"] == "call_speaker_sheet"
        assert messages[2]["tool_call_id"] == "call_speaker_sheet"
        assert "Read contact_sheet.png as image/png" in messages[2]["content"]
        assert "base64" not in messages[2]["content"]
        synthetic = messages[3]["content"]
        assert "call_speaker_sheet" in synthetic[0]["text"]
        assert synthetic[1]["type"] == "image_url"
        assert synthetic[1]["image_url"]["url"] == (
            "data:image/png;base64," + base64.b64encode(image).decode("ascii")
        )

        events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        tool_end = next(event for event in events if event["type"] == "tool_execution_end")
        assert tool_end["isError"] is False
        image_block = tool_end["result"]["content"][1]
        assert image_block == {
            "type": "image",
            "mediaType": "image/png",
            "byteSize": len(image),
            "sha256": hashlib.sha256(image).hexdigest(),
            "path": "contact_sheet.png",
        }
        final = next(
            event["message"]
            for event in reversed(events)
            if event["type"] == "message_end" and event["message"]["stopReason"] == "stop"
        )
        answer = json.loads(final["content"][0]["text"])
        assert answer["mapping"][0]["speaker"] == "SPEAKER_00"
        assert answer["mapping"][0]["character_id"] == "character_aria"
        assert answer["mapping"][0]["evidence"] == ["contact_sheet.png#panel-1"]
        assert "insufficient" in answer["uncertainty"]

        session_payload = (session / "session.jsonl").read_text(encoding="utf-8")
        public_payloads = proc.stdout + session_payload
        assert "data:image" not in public_payloads
        assert "base64" not in public_payloads
        assert base64.b64encode(image).decode("ascii") not in public_payloads

        events_path = tmp_path / "events.jsonl"
        events_path.write_text(proc.stdout, encoding="utf-8")
        compress_pi_events(events_path)
        archived = events_path.read_text(encoding="utf-8")
        assert '"type":"image"' in archived.replace(" ", "")
        assert "base64" not in archived
        assert "data:image" not in archived

        if external_material:
            archived_events = [json.loads(line) for line in archived.splitlines() if line.strip()]
            session_messages = [json.loads(line) for line in session_payload.splitlines()]
            for payload in (events, session_messages, archived_events):
                assert _image_blocks(payload) == [image_block]
            result_payloads = [
                [event["result"] for event in events if event["type"] == "tool_execution_end"],
                [
                    message["content"]
                    for message in session_messages
                    if message["role"] == "toolResult"
                ],
                [
                    event["result"]
                    for event in archived_events
                    if event["type"] == "tool_execution_end"
                ],
            ]
            assert all(len(results) == 1 for results in result_payloads)
            for results in result_payloads:
                serialized = json.dumps(results)
                assert str(material) not in serialized
                assert str(cache) not in serialized
    finally:
        gateway.close()
