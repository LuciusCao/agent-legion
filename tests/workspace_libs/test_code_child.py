"""Contract tests for workspace_libs/code_child.py (sandboxed child entry).

The child speaks the same protocol as the legacy
``server.app.executors._code_child``: a parent-produced pickle payload on
stdin (code/job/job_dir/runtime — resolved secrets never touch the sandboxed
filesystem), a strictly-JSON result file, and SIGTERM → cooperative cancel.
These tests spawn the real module entrypoint without the velites wrapper;
the sandboxed integration path is covered by tests/executors/.
"""

from __future__ import annotations

import ast
import json
import os
import pickle
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from shared.code_sandbox import child_env
from shared.python_dependencies import validate_python_dependency_files

REPO_ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.no_db

_EXECUTION_PLANE_MODULES = (
    "workspace_libs/cancellation.py",
    "workspace_libs/code_loader.py",
    "workspace_libs/code_child.py",
)


def _spawn_child(
    result_path: Path,
    payload: dict,
    *,
    dependency_roots=(),
    safe_path: bool = True,
) -> subprocess.Popen[bytes]:
    if dependency_roots:
        env = child_env(REPO_ROOT, python_dependency_roots=list(dependency_roots))
        if not safe_path:
            env.pop("PYTHONSAFEPATH", None)
    else:
        env = dict(os.environ)
        python_path = env.get("PYTHONPATH")
        env["PYTHONPATH"] = (
            f"{REPO_ROOT}{os.pathsep}{python_path}" if python_path else str(REPO_ROOT)
        )
    return subprocess.Popen(
        [sys.executable, "-m", "workspace_libs.code_child", str(result_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=result_path.parent,
        env=env,
    )


def _run_child(
    result_path: Path, payload: dict, *, dependency_roots=(), safe_path: bool = True
) -> subprocess.CompletedProcess[bytes]:
    proc = _spawn_child(
        result_path, payload, dependency_roots=dependency_roots, safe_path=safe_path
    )
    stdout, _ = proc.communicate(pickle.dumps(payload), timeout=30)
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout)


def _payload(code: str, job_dir: Path, *, shared_resources=None) -> dict:
    runtime = {"node_key": "node_a", "capability": "cap_a"}
    if shared_resources is not None:
        runtime["shared_resources"] = shared_resources
    return {
        "code": textwrap.dedent(code),
        "job": {"id": "job-1"},
        "job_dir": str(job_dir),
        "runtime": runtime,
    }


def _read_result(result_path: Path) -> dict:
    return json.loads(result_path.read_text(encoding="utf-8"))


def test_child_ok_writes_json_result(tmp_path: Path) -> None:
    result_path = tmp_path / "result.json"
    payload = _payload(
        """
        def run(job, job_dir, runtime):
            token = runtime["cancellation"]
            (job_dir / "out.json").write_text(
                '{"token": %s}' % ("true" if token.is_cancelled() is False else "false")
            )
        """,
        tmp_path,
    )
    completed = _run_child(result_path, payload)
    assert completed.returncode == 0, completed.stdout
    assert _read_result(result_path) == {"status": "ok", "message": None}
    assert json.loads((tmp_path / "out.json").read_text(encoding="utf-8")) == {"token": True}


def test_child_error_is_reported_as_json_not_pickle(tmp_path: Path) -> None:
    result_path = tmp_path / "result.json"
    payload = _payload(
        """
        def run(job, job_dir, runtime):
            raise RuntimeError("boom")
        """,
        tmp_path,
    )
    completed = _run_child(result_path, payload)
    assert completed.returncode == 1
    assert _read_result(result_path) == {"status": "error", "message": "RuntimeError: boom"}


def test_child_missing_run_reports_error(tmp_path: Path) -> None:
    result_path = tmp_path / "result.json"
    completed = _run_child(result_path, _payload("x = 1\n", tmp_path))
    assert completed.returncode == 1
    result = _read_result(result_path)
    assert result["status"] == "error"
    assert "does not expose a callable 'run'" in result["message"]


def test_child_sigterm_cancels_token_and_reports(tmp_path: Path) -> None:
    """SIGTERM cancels the runtime token first, then unwinds via SystemExit.

    The started marker is written inside the try on purpose: the marker file
    exists as soon as write_text opens it, and the parent signals right after
    observing it — a SIGTERM landing in that window must still unwind through
    the except arm (writing the marker before the try let SystemExit(130)
    bypass the token-cancelled marker: a race independent of the Python
    version, #483).
    """
    result_path = tmp_path / "result.json"
    payload = _payload(
        """
        import time

        def run(job, job_dir, runtime):
            try:
                (job_dir / "started").write_text("1")
                while True:
                    time.sleep(0.01)
            except BaseException:
                if runtime["cancellation"].is_cancelled():
                    (job_dir / "token-cancelled").write_text("1")
                raise
        """,
        tmp_path,
    )
    proc = _spawn_child(result_path, payload)
    try:
        # 写完必须 close（子进程 stdin 读等 EOF 才开始跑节点）；但已 close
        # 的 stdin 不能再交给 communicate——3.11 的 _communicate 会对其
        # flush 抛 "flush of closed file"（develop 上既有写法缺陷，本机
        # Python patchlevel 下稳定复现）。改读 stdout + wait 等收尾。
        proc.stdin.write(pickle.dumps(payload))
        proc.stdin.close()
        deadline = time.monotonic() + 10
        while not (tmp_path / "started").exists():
            assert time.monotonic() < deadline, "child did not start running the node"
            assert proc.poll() is None, f"child exited early: {proc.stdout.read()!r}"
            time.sleep(0.02)
        proc.send_signal(signal.SIGTERM)
        proc.stdout.read()  # SIGTERM → 子进程 SystemExit(130) 退出，read 到 EOF
        proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.returncode == 1
    result = _read_result(result_path)
    assert result["status"] == "error"
    assert result["message"] == "SystemExit: 130"
    # The SIGTERM handler cancelled the token before SystemExit unwound the run.
    assert (tmp_path / "token-cancelled").exists()


def _workspace_libs_closure(path: Path) -> set[str]:
    """Import roots in the workspace_libs-local closure of a module file."""
    roots: set[str] = set()
    visited: set[Path] = set()
    stack = [path]
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        tree = ast.parse(current.read_text(encoding="utf-8"), filename=str(current))
        for node in ast.walk(tree):
            module = None
            if isinstance(node, ast.Import):
                for alias in node.names:
                    roots.add(alias.name.split(".")[0])
                continue
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                module = node.module
                roots.add(module.split(".")[0])
            if module and module.startswith("workspace_libs."):
                candidate = REPO_ROOT.joinpath(*module.split(".")).with_suffix(".py")
                if candidate.is_file():
                    stack.append(candidate)
    return roots


@pytest.mark.parametrize("module_path", _EXECUTION_PLANE_MODULES)
def test_execution_plane_modules_never_import_server(module_path: str) -> None:
    """The sandbox child runs without a repo checkout: workspace_libs +
    stdlib only, zero server.app imports in the whole local closure."""
    roots = _workspace_libs_closure(REPO_ROOT / module_path)
    assert "server" not in roots, f"{module_path} pulls server.* into its closure"


def _dependency_view(*names: str) -> dict:
    return {
        "rules": {
            "python_dependency": {
                "root": "python",
                "imports": list(names),
            }
        }
    }


def test_safe_path_job_root_collision_and_mutation(tmp_path: Path) -> None:
    pinned = tmp_path / "pinned"
    (pinned / "tiny_lib").mkdir(parents=True)
    (pinned / "tiny_lib" / "__init__.py").write_text("VALUE = 42\n", encoding="utf-8")
    (pinned / "tiny_dep.py").write_text("VALUE = 43\n", encoding="utf-8")
    job_dir = tmp_path / "job"
    (job_dir / "tiny_dep").mkdir(parents=True)
    (job_dir / "tiny_lib.py").write_text("VALUE = 0\n", encoding="utf-8")
    (job_dir / "tiny_dep" / "__init__.py").write_text("VALUE = 0\n", encoding="utf-8")
    result_path = job_dir / "result.json"
    payload = _payload(
        """
        import tiny_lib
        import tiny_dep

        def run(job, job_dir, runtime):
            (job_dir / "out.txt").write_text(
                f"{tiny_lib.VALUE}|{tiny_dep.VALUE}|{tiny_lib.__file__}|{tiny_dep.__file__}"
            )
        """,
        job_dir,
        shared_resources=_dependency_view("tiny_lib", "tiny_dep"),
    )

    completed = _run_child(result_path, payload, dependency_roots=[pinned])
    assert completed.returncode == 0, completed.stdout
    assert _read_result(result_path) == {"status": "ok", "message": None}
    assert (job_dir / "out.txt").read_text(encoding="utf-8").split("|") == [
        "42",
        "43",
        str(pinned / "tiny_lib" / "__init__.py"),
        str(pinned / "tiny_dep.py"),
    ]

    result_path.unlink()
    (job_dir / "out.txt").unlink()
    mutated = _run_child(
        result_path,
        payload,
        dependency_roots=[pinned],
        safe_path=False,
    )
    assert mutated.returncode == 0, mutated.stdout
    assert (job_dir / "out.txt").read_text(encoding="utf-8").split("|") == [
        "0",
        "0",
        str(job_dir / "tiny_lib.py"),
        str(job_dir / "tiny_dep" / "__init__.py"),
    ]


@pytest.mark.parametrize("module_name", ["__main__", "_code_node_custom"])
def test_preloaded_dependency_is_rejected_before_node_execution(
    module_name: str, tmp_path: Path
) -> None:
    result_path = tmp_path / "result.json"
    payload = _payload(
        """
        def run(job, job_dir, runtime):
            (job_dir / "executed").write_text("not pinned")
        """,
        tmp_path,
        shared_resources=_dependency_view(module_name),
    )
    completed = _run_child(result_path, payload)
    assert completed.returncode == 1
    result = _read_result(result_path)
    assert result["status"] == "error"
    assert (
        "already loaded" in result["message"]
        or "collides with the code node loader" in result["message"]
    )
    assert not (tmp_path / "executed").exists()


def test_two_dependency_roots_keep_transitive_version_exact(tmp_path: Path) -> None:
    root_a = tmp_path / "resource-a"
    root_b = tmp_path / "resource-b"
    root_b.mkdir(parents=True)
    (root_a / "tiny_lib").mkdir(parents=True)
    (root_a / "tiny_lib" / "__init__.py").write_text(
        "from tiny_dep import VALUE\n", encoding="utf-8"
    )
    (root_b / "tiny_dep.py").write_text("VALUE = 43\n", encoding="utf-8")
    dependency_a = {"root": ".", "imports": ["tiny_lib"]}
    dependency_b = {"root": ".", "imports": ["tiny_dep"]}
    validate_python_dependency_files(dependency_a, [{"path": "tiny_lib/__init__.py"}], "resource-a")
    validate_python_dependency_files(dependency_b, [{"path": "tiny_dep.py"}], "resource-b")
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    result_path = job_dir / "result.json"
    resources = {
        "resource-a": {"python_dependency": dependency_a},
        "resource-b": {"python_dependency": dependency_b},
    }
    payload = _payload(
        """
        import tiny_lib
        import tiny_dep

        def run(job, job_dir, runtime):
            (job_dir / "out.txt").write_text(
                f"{tiny_dep.VALUE}|{tiny_lib.__file__}|{tiny_dep.__file__}"
            )
        """,
        job_dir,
        shared_resources=resources,
    )

    completed = _run_child(result_path, payload, dependency_roots=[root_a, root_b])
    assert completed.returncode == 0, completed.stdout
    assert (job_dir / "out.txt").read_text(encoding="utf-8").split("|") == [
        "43",
        str(root_a / "tiny_lib" / "__init__.py"),
        str(root_b / "tiny_dep.py"),
    ]


@pytest.mark.parametrize("module_name", ["shared-mod", "shared-pkg"])
def test_nonidentifier_entries_fail_before_code_child_and_mutation(
    module_name: str, tmp_path: Path
) -> None:
    root_a = tmp_path / "resource-a"
    root_b = tmp_path / "resource-b"
    relative = f"{module_name}.py" if module_name == "shared-mod" else f"{module_name}/__init__.py"
    for root, value in ((root_a, 0), (root_b, 43)):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"VALUE = {value}\n", encoding="utf-8")
    dependency = {"root": ".", "imports": ["tiny_lib"]}
    for resource in ("resource-a", "resource-b"):
        with pytest.raises(ValueError, match="exposes undeclared top-level modules"):
            validate_python_dependency_files(
                dependency,
                [{"path": "tiny_lib/__init__.py"}, {"path": relative}],
                resource,
            )

    result_path = tmp_path / "result.json"
    assert not result_path.exists()
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    result_path = job_dir / "result.json"
    payload = _payload(
        f"""
        import importlib

        def run(job, job_dir, runtime):
            module = importlib.import_module({module_name!r})
            (job_dir / "out.txt").write_text(f"{{module.VALUE}}|{{module.__file__}}")
        """,
        job_dir,
        shared_resources=_dependency_view("tiny_lib"),
    )
    completed = _run_child(result_path, payload, dependency_roots=[root_a, root_b])
    assert completed.returncode == 0, completed.stdout
    assert (job_dir / "out.txt").read_text(encoding="utf-8").split("|") == [
        "0",
        str(root_a / relative),
    ]
