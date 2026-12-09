"""Host/Worker projection parity for velites image metadata (#1603)."""

from __future__ import annotations

import io
import json

import pytest

from server.app.services.job_log_renderer import _parse_pi_events
from shared.pi_events import compress_pi_events
from worker.event_filter import pump_filtered_events

pytestmark = pytest.mark.no_db

_PAYLOAD = "U0VDUkVULUJBU0U2NC1QQVlMT0FE"


def _tool_result_event() -> dict:
    return {
        "type": "message_end",
        "message": {
            "role": "toolResult",
            "toolCallId": "call-image",
            "toolName": "read_media",
            "isError": False,
            "content": [
                {"type": "text", "text": "contact sheet decoded"},
                {
                    "type": "image",
                    "mediaType": "image/png",
                    "byteSize": 1234,
                    "sha256": "ab" * 32,
                    "path": "evidence/contact.png",
                    # Defensive adversarial keys: even a malformed upstream
                    # event must not project payload fields into Host logs.
                    "data": _PAYLOAD,
                    "base64": _PAYLOAD,
                },
            ],
        },
    }


def test_host_log_projects_only_bounded_image_metadata(tmp_path) -> None:
    events = tmp_path / "events.jsonl"
    events.write_text(json.dumps(_tool_result_event()) + "\n", encoding="utf-8")

    entries = _parse_pi_events(events)
    assert len(entries) == 1
    detail = entries[0]["detail"]
    assert "contact sheet decoded" in detail
    assert "mediaType=image/png" in detail
    assert "byteSize=1234" in detail
    assert "sha256=" + "ab" * 32 in detail
    assert "path=evidence/contact.png" in detail
    assert _PAYLOAD not in detail
    assert "base64" not in detail
    assert '"data"' not in detail


def test_worker_live_filter_and_upload_compression_keep_metadata_not_payload(
    tmp_path,
) -> None:
    image_block = _tool_result_event()["message"]["content"][1]
    image_block.pop("data")
    image_block.pop("base64")
    event = {
        "type": "tool_execution_end",
        "toolCallId": "call-image",
        "toolName": "read_media",
        "result": {"content": [image_block]},
        "isError": False,
        "output_bytes": 1234,
    }
    source = io.BytesIO(
        (json.dumps(event) + "\n" + '{"type":"message_update","delta":"drop"}\n').encode()
    )
    destination = io.BytesIO()
    pump_filtered_events(source, destination)
    lines = destination.getvalue().decode().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["type"] == "tool_execution_end"

    events = tmp_path / "events.jsonl"
    events.write_text(destination.getvalue().decode(), encoding="utf-8")
    compress_pi_events(events)
    archived = events.read_text(encoding="utf-8")
    assert "tool_execution_end" in archived
    assert "mediaType" in archived
    # Genuine velites events have already crossed the Rust serde boundary:
    # only metadata survives live filtering and the upload/archive rewrite.
    assert _PAYLOAD not in archived
    assert "base64" not in archived
