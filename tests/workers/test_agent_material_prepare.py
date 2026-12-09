"""Worker claim/prepare materialization for the velites Agent material input."""

from __future__ import annotations

import hashlib
import io
import threading
from pathlib import Path

import pytest

from server.app.agent_broker.agent_bundle import build_agent_bundle
from shared.material_cache import MaterializeError
from worker.execution.prepare import prepare_execution

pytestmark = pytest.mark.no_db

PAYLOAD = b"worker-agent-material" * 30
HASH = hashlib.sha256(PAYLOAD).hexdigest()
MATERIAL_ID = "mat-worker-agent"
URL = "https://s3.test/download/ws/hash/notes.txt?signature=secret"


def _declaration() -> dict:
    return {
        "version": 1,
        "material_id": MATERIAL_ID,
        "filename": "notes.txt",
        "content_type": "text/plain",
        "size_bytes": len(PAYLOAD),
        "content_hash": HASH,
        "upload_generation": 0,
        "sha256": HASH,
    }


def _descriptor() -> dict:
    return {
        key: value for key, value in _declaration().items() if key not in {"version", "sha256"}
    } | {"object_etag": "etag-1", "download_url": URL}


def _manifest() -> dict:
    return {
        "material_input": _declaration(),
        "command_spec": {
            "command": [
                "velites",
                "--material",
                "{material_path}",
                "--material-id",
                MATERIAL_ID,
                "--material-sha256",
                HASH,
                "--material-size-bytes",
                str(len(PAYLOAD)),
            ],
            "prompt": "material={material_path}\nsha256=" + HASH,
        },
        "input_artifacts": {},
        "expected_outputs": [],
        "execution": {"timeout_seconds": 60},
    }


class _Client:
    def __init__(self, bundle: Path) -> None:
        self.bundle = bundle

    def download(self, _url: str, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(self.bundle.read_bytes())


def _bundle(tmp_path: Path, manifest: dict | None = None) -> Path:
    skill = tmp_path / "skill-source"
    skill.mkdir(exist_ok=True)
    (skill / "SKILL.md").write_text("# skill", encoding="utf-8")
    bundle = tmp_path / "agent-bundle.tar.gz"
    build_agent_bundle(bundle, skill_dir=skill, manifest=manifest or _manifest())
    return bundle


def _claim(manifest: dict | None, execution_id: str) -> dict:
    return {
        "execution_id": execution_id,
        "lease_id": "lease-1",
        "node_key": "review",
        "bundle_url": "/bundle",
        "manifest": {} if manifest is None else manifest,
    }


def _fake_download(monkeypatch: pytest.MonkeyPatch, payload: bytes = PAYLOAD) -> list[dict]:
    calls: list[dict] = []

    def open(url: str, *, if_match: str = "") -> io.BytesIO:
        calls.append({"url": url, "if_match": if_match})
        return io.BytesIO(payload)

    monkeypatch.setattr("worker.material_fetch._open_download", open)
    return calls


def test_prepare_materializes_exact_identity_and_reuses_worker_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_download(monkeypatch)
    bundle = _bundle(tmp_path)
    first = prepare_execution(
        _Client(bundle),
        _claim({"material_download": _descriptor()}, "exec-1"),
        tmp_path / "work" / "exec-1",
        threading.Semaphore(1),
    )
    path = Path(first.command[first.command.index("--material") + 1])
    assert path.read_bytes() == PAYLOAD
    assert path.name == HASH
    assert calls == [{"url": URL, "if_match": "etag-1"}]
    prompt = (
        tmp_path / "work" / "exec-1" / "job" / "runs" / "review" / "worker" / "prompt.md"
    ).read_text()
    assert str(path) in prompt
    assert URL not in prompt and URL not in " ".join(first.command)

    second = prepare_execution(
        _Client(bundle),
        _claim({"material_download": _descriptor()}, "exec-2"),
        tmp_path / "work" / "exec-2",
        threading.Semaphore(1),
    )
    assert second.command[second.command.index("--material") + 1] == str(path)
    assert len(calls) == 1, "a second execution must not redownload a verified cache hit"


def test_prepare_rejects_missing_or_mismatched_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_download(monkeypatch)
    bundle = _bundle(tmp_path)
    with pytest.raises(MaterializeError, match="incomplete"):
        prepare_execution(
            _Client(bundle),
            _claim(None, "exec-missing"),
            tmp_path / "exec-missing",
            threading.Semaphore(1),
        )

    mismatch = _descriptor()
    mismatch["size_bytes"] += 1
    with pytest.raises(MaterializeError, match="identity changed.*size_bytes"):
        prepare_execution(
            _Client(bundle),
            _claim({"material_download": mismatch}, "exec-mismatch"),
            tmp_path / "exec-mismatch",
            threading.Semaphore(1),
        )


def test_prepare_rejects_poisoned_download_and_unexpected_live_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_download(monkeypatch, payload=b"x" * len(PAYLOAD))
    with pytest.raises(MaterializeError, match="sha256"):
        prepare_execution(
            _Client(_bundle(tmp_path)),
            _claim({"material_download": _descriptor()}, "exec-poison"),
            tmp_path / "exec-poison",
            threading.Semaphore(1),
        )

    legacy = _manifest()
    del legacy["material_input"]
    with pytest.raises(MaterializeError, match="no matching declaration"):
        prepare_execution(
            _Client(_bundle(tmp_path, legacy)),
            _claim({"material_download": _descriptor()}, "exec-unexpected"),
            tmp_path / "exec-unexpected",
            threading.Semaphore(1),
        )


def test_prepare_rejects_null_declaration_instead_of_degrading_to_legacy(tmp_path: Path) -> None:
    malformed = _manifest()
    malformed["material_input"] = None
    with pytest.raises(MaterializeError, match="incomplete"):
        prepare_execution(
            _Client(_bundle(tmp_path, malformed)),
            _claim({"material_download": _descriptor()}, "exec-null"),
            tmp_path / "exec-null",
            threading.Semaphore(1),
        )


def test_prepare_without_declaration_keeps_legacy_command(tmp_path: Path) -> None:
    legacy = _manifest()
    del legacy["material_input"]
    legacy["command_spec"] = {"command": ["pi", "@{prompt_file}"], "prompt": "legacy"}
    prepared = prepare_execution(
        _Client(_bundle(tmp_path, legacy)),
        _claim({}, "exec-legacy"),
        tmp_path / "exec-legacy",
        threading.Semaphore(1),
    )
    assert prepared.command == ["pi", f"@{tmp_path}/exec-legacy/job/runs/review/worker/prompt.md"]
