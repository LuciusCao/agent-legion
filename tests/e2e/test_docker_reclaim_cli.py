from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_db

_REPO_ROOT = Path(__file__).resolve().parents[2]
_EVENTS_ENV = "AGENT_LEGION_TEST_RECLAIM_EVENTS"

_FAKE_ADAPTER_SITECUSTOMIZE = r"""
import json
import os
from pathlib import Path

from scripts.e2e import docker_reclaim_operations as adapter


def forbidden_docker(*args, **kwargs):
    raise AssertionError(f"real Docker maintenance is forbidden in this test: {args!r}")


adapter.subprocess.run = forbidden_docker


class FakeDockerReclaimOperations:
    def __init__(self, **kwargs):
        self.events = []
        self.evidence = adapter.IsolationEvidence(
            context="isolated-desktop",
            socket=adapter.FileIdentity(10, 101),
            protected_socket=adapter.FileIdentity(10, 102),
            raw=adapter.FileIdentity(20, 201),
            protected_raw=adapter.FileIdentity(20, 202),
            reclaim_digest=adapter.RECLAIM_DIGEST,
            reclaim_platforms=(("linux", "amd64"),),
        )
        self.samples = [
            (1000, 9000, 1000),
            (1000, 9000, 1000),
            (1200, 9000, 1000),
            (1100, 9000, 1000),
            (1100, 9000, 1000),
            (800, 8900, 1100),
        ]

    def preflight(self):
        self.events.append("preflight")
        return self.evidence

    def revalidate(self, expected):
        self.events.append("revalidate")
        return self.evidence

    def sample_space(self):
        self.events.append("sample_space")
        allocated, used, available = self.samples.pop(0)
        return adapter.SpaceSample(self.evidence.raw, allocated, used, available)

    def setup(self):
        self.events.append("setup")

    def write_garbage(self, byte_count):
        self.events.append("write_garbage")
        return adapter.GarbageEvidence(("garbage/000000", "garbage/000001"), byte_count)

    def delete_garbage(self, garbage):
        self.events.append("delete_garbage")
        return garbage.keys

    def vacuum(self):
        self.events.append("vacuum")
        return {
            "ok": True,
            "mode": "apply",
            "immediately_before": {"target": {"compact_revision": 2}},
            "after": {"target": {"compact_revision": 3}},
            "host_apfs_reclaimed": "not_evaluated",
        }

    def prepare_reclaim(self):
        self.events.append("prepare_reclaim")

    def reclaim(self):
        self.events.append("reclaim")

    def post_reclaim_canary(self):
        self.events.append("post_reclaim_canary")
        return adapter.CanaryEvidence("post-reclaim", ("put", "get", "delete"))

    def close(self):
        self.events.append("close")
        Path(os.environ["AGENT_LEGION_TEST_RECLAIM_EVENTS"]).write_text(
            json.dumps(self.events), encoding="utf-8"
        )


adapter.DockerReclaimOperations = FakeDockerReclaimOperations
"""


def _cli_args(tmp_path: Path) -> list[str]:
    return [
        sys.executable,
        str(_REPO_ROOT / "scripts/e2e/docker_desktop_reclaim.py"),
        "--context",
        "isolated-desktop",
        "--docker-disk-image",
        str(tmp_path / "Docker.raw"),
        "--protected-socket",
        str(tmp_path / "protected.sock"),
        "--protected-docker-disk-image",
        str(tmp_path / "protected/Docker.raw"),
        "--work-root",
        str(tmp_path),
        "--garbage-bytes",
        "100",
        "--min-raw-growth-bytes",
        "50",
        "--min-raw-reclaimed-bytes",
        "100",
        "--min-host-used-decrease-bytes",
        "20",
        "--min-host-available-increase-bytes",
        "10",
        "--setup-allowance-bytes",
        "50",
        "--inflight-growth-bytes",
        "20",
        "--safety-reserve-bytes",
        "30",
        "--command-timeout-seconds",
        "10",
    ]


@pytest.mark.parametrize("apply", [False, True], ids=["preflight", "apply"])
def test_documented_cli_accepts_valid_adapter_evidence_without_real_docker(
    tmp_path: Path, apply: bool
) -> None:
    (tmp_path / "sitecustomize.py").write_text(
        textwrap.dedent(_FAKE_ADAPTER_SITECUSTOMIZE), encoding="utf-8"
    )
    events_path = tmp_path / "events.json"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(tmp_path), str(_REPO_ROOT), environment.get("PYTHONPATH", "")]
    )
    environment[_EVENTS_ENV] = str(events_path)
    environment.pop("AGENT_LEGION_DOCKER_RECLAIM_CONFIRM_DEDICATED_HOST", None)
    environment.update(
        {
            "AGENT_LEGION_DOCKER_RECLAIM_CONFIRM_CONTEXT": "isolated-desktop",
            "AGENT_LEGION_DOCKER_RECLAIM_CONFIRM_RAW_IDENTITY": "20:201",
            "AGENT_LEGION_DOCKER_RECLAIM_CONFIRM_PROTECTED_RAW_IDENTITY": "20:202",
            "AGENT_LEGION_DOCKER_RECLAIM_CONFIRM_SOCKET_IDENTITY": "10:101",
        }
    )
    command = _cli_args(tmp_path)
    if apply:
        command.append("--apply")

    result = subprocess.run(
        command,
        cwd=_REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    report = json.loads(result.stdout)
    assert report["ok"] is True
    assert report["mode"] == ("apply" if apply else "preflight")
    events = json.loads(events_path.read_text(encoding="utf-8"))
    if not apply:
        assert report["writes"] is False
        assert events == ["preflight", "sample_space", "close"]
        return
    assert report["stages_attempted"] == [
        "T0",
        "growth",
        "delete",
        "vacuum",
        "T2",
        "reclaim",
        "T3",
        "post-reclaim-canary",
    ]
    assert events == [
        "preflight",
        "sample_space",
        "revalidate",
        "setup",
        "sample_space",
        "revalidate",
        "write_garbage",
        "sample_space",
        "delete_garbage",
        "revalidate",
        "vacuum",
        "revalidate",
        "sample_space",
        "prepare_reclaim",
        "revalidate",
        "sample_space",
        "reclaim",
        "sample_space",
        "post_reclaim_canary",
        "close",
    ]
