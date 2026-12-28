"""Disposable Host-code sandbox support and its non-production evidence."""

from __future__ import annotations

from typing import Any

_READ_LOG = (
    "import functools,os,stat,sys; "
    "fd=os.open(sys.argv[2],os.O_RDONLY|os.O_DIRECTORY); parts=sys.argv[1].split('/'); "
    "assert parts[:3]==['logs','jobs','by-job'] and len(parts)==6; "
    "fd=functools.reduce(lambda current,part: (os.open(part,os.O_RDONLY|os.O_NOFOLLOW|os.O_DIRECTORY,dir_fd=current), "
    "os.close(current))[0], parts[:-1], fd); "
    "leaf=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd); os.close(fd); "
    "assert stat.S_ISREG(os.fstat(leaf).st_mode); "
    "sys.stdout.buffer.write(os.read(leaf,65536)); os.close(leaf)"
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
        chmod u-s /usr/bin/bwrap && \
        test "$(id -ru)" -eq 0 && test "$(id -u)" -eq 0 && \
        test -x /usr/bin/bwrap && test ! -u /usr/bin/bwrap && \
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
        "test -x /usr/bin/bwrap && test ! -u /usr/bin/bwrap && "
        "id -u && /usr/bin/bwrap --version && "
        "dpkg-query -W -f='${Package} ${Version}\\n' bubblewrap && "
        "stat -c '%a %A %U %G' /usr/bin/bwrap",
        capture=True,
    )
    return {
        "version_and_mode": probe,
        "path": "/usr/bin/bwrap",
        "setuid": False,
        "security_opt": ["seccomp:unconfined", "apparmor:unconfined"],
        "cap_add": ["SYS_ADMIN", "NET_ADMIN"],
        "support": "root direct namespaces; no setuid or unprivileged userns",
        "skill_safe_directory": "/tmp/.agents/skills/e2e-main-flow/stub-agent",
        "production_recommendation": False,
    }
