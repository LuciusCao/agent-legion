"""Disposable Host-code sandbox support and its non-production evidence."""

from __future__ import annotations

from typing import Any

HOST_CONFINEMENT_PROBE = (
    'set -eu; python3 -c \'import pathlib; lines=pathlib.Path("/proc/self/status").read_text().splitlines(); '
    'caps={k:int(v,16) for line in lines for k,v in [line.split(":",1)] if k in {"CapPrm","CapEff"}}; '
    'assert caps == {"CapPrm":0,"CapEff":0}, caps\'; '
    "if mount -o remount,rw,bind /etc 2>/dev/null; then touch /etc/sandbox-escape; exit 1; fi"
)

HOST_CODE_SANDBOX_OVERRIDE = """services:
  host:
    # bubblewrap 0.12 rejects non-root setuid transitions. Match the Worker path:
    # real/effective root creates namespaces directly with these capabilities.
    user: "0:0"
    security_opt: [seccomp:unconfined, apparmor:unconfined]
    cap_add: [SYS_ADMIN, NET_ADMIN]
    # Root Git accepts only this exact measurement repository, never a wildcard.
    environment: {GIT_CONFIG_COUNT: "1", GIT_CONFIG_KEY_0: "safe.directory", GIT_CONFIG_VALUE_0: "/tmp/.agents/skills/e2e-main-flow/stub-agent"}
    command:
      - |
        apt-get update && apt-get install -y --no-install-recommends git bubblewrap && \
        chmod 0755 /usr/bin/bwrap && \
        printf '%s\\n' '#!/bin/sh' 'exec /usr/bin/bwrap --cap-drop ALL "$@"' > /usr/local/sbin/bwrap && \
        chmod 0755 /usr/local/sbin/bwrap && \
        test "$(id -ru)" -eq 0 && test "$(id -u)" -eq 0 && \
        test -x /usr/bin/bwrap && test ! -u /usr/bin/bwrap && \
        test "$(command -v bwrap)" = /usr/local/sbin/bwrap && \
        /usr/local/bin/velites-sandbox sandbox wrap --cwd /tmp -- /bin/true && \
        exec env HOME=/tmp uvicorn server.app.main:create_prod_app --factory --host 0.0.0.0 --port 8000 --timeout-graceful-shutdown 20 --log-config deploy/uvicorn-log-config.json
"""


def host_code_sandbox_metadata(run: Any) -> dict[str, Any]:
    probe = run.compose(
        "exec",
        "-T",
        "host",
        "sh",
        "-c",
        'test "$(id -ru)" -eq 0 && test "$(id -u)" -eq 0 && '
        "test -x /usr/local/sbin/bwrap && test ! -u /usr/bin/bwrap && "
        'test "$(command -v bwrap)" = /usr/local/sbin/bwrap && '
        "id -u && printf '%s\\n' \"$GIT_CONFIG_VALUE_0\" && bwrap --version && "
        "dpkg-query -W -f='${Package} ${Version}\\n' bubblewrap && "
        "stat -c '%a %A %U %G' /usr/bin/bwrap /usr/local/sbin/bwrap",
        capture=True,
    )
    return {
        "version_and_mode": probe,
        "path": "/usr/local/sbin/bwrap",
        "backend_path": "/usr/bin/bwrap",
        "setuid": False,
        "security_opt": ["seccomp:unconfined", "apparmor:unconfined"],
        "cap_add": ["SYS_ADMIN", "NET_ADMIN"],
        "support": "root direct namespaces; launcher adds --cap-drop ALL",
        "production_recommendation": False,
    }
