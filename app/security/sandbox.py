"""Execution sandbox for generated code.

Rules (enforced here, not by convention):
- commands are argument lists built by DevForge code, never shell strings and never text
  produced by a model (no shell=True anywhere)
- code runs in a throw-away COPY of the project workspace, never in the workspace itself
- the environment is scrubbed: no platform secrets or API keys are passed through
- hard wall-clock timeout; the whole process group is killed on expiry
- output is truncated to a fixed size

Modes
- docker:  `docker run --rm --network none --cpus 1 --memory … --pids-limit 256` with
           the copy mounted at /work (strongest isolation)
- host:    used when Docker is unavailable. Network is disabled with an unprivileged
           network namespace (`unshare -rn`) when the kernel allows it, plus CPU / memory /
           file-size / process rlimits. Files outside the copy are still readable by the
           process, so host mode requires explicit per-project approval unless the
           operator sets SANDBOX_AUTO_APPROVE_HOST=true.
- disabled: nothing is executed; agents report that execution was skipped.
"""
from __future__ import annotations

import functools
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.config.settings import get_settings
from app.utils.exceptions import DevForgeError

logger = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"
# Windows needs SYSTEMROOT/TEMP/etc. for Python itself to start (sockets, random, temp files).
SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "TZ", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "PATHEXT", "COMSPEC")
SKIP_DIRS = {".devforge", "__pycache__", ".pytest_cache", "node_modules", ".venv", "venv"}


class SandboxUnavailable(DevForgeError):
    status_code = 503
    code = "sandbox_unavailable"


class SandboxApprovalRequired(DevForgeError):
    status_code = 409
    code = "sandbox_approval_required"


@dataclass
class ExecResult:
    command: list[str]
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool
    mode: str
    network_isolated: bool
    files: dict[str, str] = field(default_factory=dict)  # requested output files read back from the copy

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


@functools.lru_cache(maxsize=1)
def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True,
                              timeout=10).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


@functools.lru_cache(maxsize=1)
def netns_available() -> bool:
    if IS_WINDOWS or not shutil.which("unshare"):
        return False
    try:
        return subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=10).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def resolve_mode() -> str:
    mode = get_settings().sandbox_mode
    if mode == "auto":
        return "docker" if docker_available() else "host"
    if mode == "docker" and not docker_available():
        raise SandboxUnavailable("SANDBOX_MODE=docker but the Docker daemon is not reachable")
    return mode


def describe() -> dict:
    mode = resolve_mode()
    return {"mode": mode, "docker_available": docker_available(), "network_isolation":
            mode == "docker" or (mode == "host" and netns_available()),
            "resource_limits": mode == "docker" or (mode == "host" and not IS_WINDOWS),
            "requires_approval": mode == "host" and not get_settings().sandbox_auto_approve_host}


def prepare_copy(workspace: Path, overrides: dict[str, str] | None = None) -> Path:
    """Copy the workspace (minus internal/cache folders) into a fresh temp dir and apply overrides."""
    dest = Path(tempfile.mkdtemp(prefix="devforge_run_"))
    src = Path(workspace).resolve()
    for item in src.rglob("*"):
        rel = item.relative_to(src)
        if any(part in SKIP_DIRS for part in rel.parts) or item.is_symlink():
            continue
        target = dest / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
    for rel, content in (overrides or {}).items():
        from app.security.path_validator import resolve_in_workspace

        target = resolve_in_workspace(dest, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return dest


def _limits(memory_mb: int, cpu_seconds: int):  # pragma: no cover - runs in the child
    import resource

    def apply():
        os.setsid()
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        mem = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        resource.setrlimit(resource.RLIMIT_FSIZE, (50 * 1024 * 1024, 50 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return apply


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the process and everything it started."""
    try:
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=15)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError, subprocess.TimeoutExpired):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit // 2] + "\n…[output truncated]…\n" + text[-limit // 2:]


def build_command(mode: str, argv: list[str], workdir: Path, *, network: bool) -> tuple[list[str], bool]:
    s = get_settings()
    if mode == "docker":
        cmd = ["docker", "run", "--rm", "--network", "bridge" if network else "none", "--cpus", "1",
               "--memory", f"{s.sandbox_memory_mb}m", "--pids-limit", "256", "--security-opt", "no-new-privileges",
               "--cap-drop", "ALL", "-v", f"{workdir}:/work", "-w", "/work",
               "-e", "PYTHONPATH=/work/backend", "-e", "PYTHONDONTWRITEBYTECODE=1",
               s.sandbox_docker_image] + ["python" if a == "{python}" else a for a in argv]
        return cmd, not network
    python = sys.executable
    argv = [python if a == "{python}" else a for a in argv]
    if not network and netns_available():
        return ["unshare", "-rn", "--"] + argv, True
    return argv, False


def run(argv: list[str], workdir: Path, *, timeout: int | None = None, network: bool = False,
        read_back: tuple[str, ...] = (), mode: str | None = None) -> ExecResult:
    """Run a fixed argv (use "{python}" for the interpreter) inside `workdir` (a prepared copy)."""
    if any(not isinstance(a, str) for a in argv):
        raise ValueError("argv must be a list of strings")
    s = get_settings()
    mode = mode or resolve_mode()
    if mode == "disabled":
        raise SandboxUnavailable("Code execution is disabled (SANDBOX_MODE=disabled)")
    timeout = timeout or s.execution_timeout_seconds
    cmd, isolated = build_command(mode, argv, workdir, network=network)
    env = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
    env.update({"HOME": str(workdir), "USERPROFILE": str(workdir), "PYTHONPATH": str(workdir / "backend"),
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
                "DATABASE_URL": "sqlite:///./sandbox.db", "SECRET_KEY": "sandbox-only-secret", "NO_COLOR": "1"})
    t0 = time.perf_counter()
    popen_kw: dict = {}
    if IS_WINDOWS:
        # No rlimits/process groups via preexec on Windows: own process group so the tree can be killed.
        popen_kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    elif mode == "host":
        popen_kw["preexec_fn"] = _limits(s.sandbox_memory_mb, s.sandbox_cpu_seconds)
    else:
        popen_kw["start_new_session"] = True
    proc = subprocess.Popen(cmd, cwd=workdir, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", **popen_kw)
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        out, err = proc.communicate()
    files = {}
    for rel in read_back:
        f = workdir / rel
        if f.is_file():
            files[rel] = f.read_text(encoding="utf-8", errors="replace")
    result = ExecResult(command=cmd, exit_code=proc.returncode if not timed_out else -9,
                        stdout=_truncate(out or "", s.sandbox_max_output_bytes),
                        stderr=_truncate(err or "", s.sandbox_max_output_bytes),
                        duration_ms=int((time.perf_counter() - t0) * 1000), timed_out=timed_out, mode=mode,
                        network_isolated=isolated, files=files)
    logger.info("sandbox run mode=%s exit=%s timeout=%s %dms: %s", mode, result.exit_code, timed_out,
                result.duration_ms, " ".join(argv[:6]))
    return result
