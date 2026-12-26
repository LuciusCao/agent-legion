"""Bounded Docker exec adapter for one local all-in-one SeaweedFS container."""

from __future__ import annotations

import math
import re
import subprocess
from pathlib import PurePosixPath

from scripts.remote.seaweedfs_vacuum_endpoints import Runner, validate_published_endpoint
from server.app.storage.seaweedfs_vacuum import ShellResult
from server.app.storage.seaweedfs_volume import VacuumError, VolumeFileState

_CONTAINER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_TEMPORARY_SUFFIXES = frozenset({".cpd", ".cpx", ".cpc", ".cpldb"})
_STATE_SCRIPT = """set -eu
base=$1
data_dir=$2
for suffix in .cpd .cpx .cpc .cpldb; do
  if [ -e "${base}${suffix}" ]; then
    printf 'temporary %s\\n' "$suffix"
  fi
done
dat_bytes=$(stat -c %s "${base}.dat")
idx_bytes=$(stat -c %s "${base}.idx")
available_blocks=$(stat -f -c %a "$data_dir")
fragment_bytes=$(stat -f -c %S "$data_dir")
printf 'dat %s\\nidx %s\\navailable_blocks %s\\nfragment_bytes %s\\n' \
  "$dat_bytes" "$idx_bytes" "$available_blocks" "$fragment_bytes"
"""


def run_subprocess(command: list[str], input_text: str | None, timeout: float) -> ShellResult:
    try:
        result = subprocess.run(
            command,
            input=input_text,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise VacuumError("maintenance subprocess failed") from None
    return ShellResult(result.returncode, result.stdout, result.stderr)


class DockerSeaweedFS:
    def __init__(
        self,
        *,
        container: str,
        data_dir: str = "/data",
        timeout_seconds: float = 3600.0,
        runner: Runner = run_subprocess,
    ) -> None:
        if not _CONTAINER_NAME.fullmatch(container):
            raise VacuumError("invalid SeaweedFS container identity")
        path = PurePosixPath(data_dir)
        if not path.is_absolute() or ".." in path.parts or "\n" in data_dir or "\r" in data_dir:
            raise VacuumError("invalid SeaweedFS container data directory")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise VacuumError("maintenance command timeout must be finite and positive")
        self._container = container
        self._data_dir = str(path)
        self._timeout = timeout_seconds
        self._runner = runner

    def assert_published_endpoint(self, container_port: int, endpoint_url: str) -> None:
        validate_published_endpoint(
            self._runner, self._container, container_port, endpoint_url, self._timeout
        )

    def read_state(self, collection: str, volume_id: int) -> VolumeFileState:
        base = str(PurePosixPath(self._data_dir) / f"{collection}_{volume_id}")
        result = self._runner(
            [
                "docker",
                "exec",
                self._container,
                "sh",
                "-c",
                _STATE_SCRIPT,
                "sh",
                base,
                self._data_dir,
            ],
            None,
            self._timeout,
        )
        if result.returncode != 0:
            raise VacuumError("volume file-state read failed")
        values: dict[str, int] = {}
        temporary: list[str] = []
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) != 2:
                raise VacuumError("invalid volume file-state response")
            name, raw = fields
            if name == "temporary" and raw in _TEMPORARY_SUFFIXES:
                temporary.append(raw)
                continue
            if name not in {"dat", "idx", "available_blocks", "fragment_bytes"} or name in values:
                raise VacuumError("invalid volume file-state response")
            if not raw.isdecimal():
                raise VacuumError("invalid volume file-state metric")
            values[name] = int(raw)
        if set(values) != {"dat", "idx", "available_blocks", "fragment_bytes"}:
            raise VacuumError("incomplete volume file-state response")
        return VolumeFileState(
            actual_dat_bytes=values["dat"],
            actual_idx_bytes=values["idx"],
            vm_available_bytes=values["available_blocks"] * values["fragment_bytes"],
            temporary_files=tuple(sorted(temporary)),
        )

    def vacuum(self, collection: str, volume_id: int) -> ShellResult:
        commands = (
            "lock\n"
            f"volume.vacuum -collection={collection} -volumeId={volume_id} -garbageThreshold=0\n"
            "unlock\n"
        )
        return self._runner(
            [
                "docker",
                "exec",
                "-i",
                self._container,
                "weed",
                "shell",
                "-master=localhost:9333",
            ],
            commands,
            self._timeout,
        )
