"""sandbox_docker.provider — Docker-isolated SandboxProvider + Process fallback.

Design doc v1.4 → L1 工具与执行层:「Sandbox 三 provider 信任边界」
(OpenHands 思想吸收,零代码复制)。

Contract (SandboxProvider):
    start()    → allocate an isolated execution environment
    exec(cmd)  → run a shell command inside, return ExecResult
    stop()     → destroy the environment (任务结束销毁, no leftovers)

DockerSandboxProvider:
    docker run --rm + cpus/mem limits + optional --network none + short-lived
    (default 3600s), non-root, no-host-mount containers. Label
    einstein-harness=sandbox marks every container we own; cleanup also sweeps
    orphans by label (belt-and-suspenders against crashed runs).

ProcessSandboxProvider (honest fallback):
    When docker is unavailable (daemon down / CLI missing), commands run as
    plain local subprocesses with reduced guarantees. The instance carries
    ``degraded=True`` and a ``degrade_reason`` — smoke tests assert on it so
    降级永远不会被虚报成「沙箱执行」.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

@dataclass
class ExecResult:
    """One command execution inside a sandbox."""

    ok: bool
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    provider: str                  # "docker" | "process"
    degraded: bool = False         # True → Process fallback, not real isolation


@dataclass
class SandboxHandle:
    """Reference to a live sandbox instance."""

    sandbox_id: str
    provider: str                  # "docker" | "process"
    image: str = ""
    container: Optional[str] = None          # docker container name when docker
    limits: dict[str, Any] = field(default_factory=dict)
    network_disabled: bool = False
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


# ---------------------------------------------------------------------------
# Availability probe
# ---------------------------------------------------------------------------

def docker_available(timeout_s: float = 10.0) -> tuple[bool, str]:
    """(usable, reason). Checks CLI presence AND daemon responsiveness."""
    if shutil.which("docker") is None:
        return False, "docker CLI not found on PATH"
    try:
        proc = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True, text=True, timeout=timeout_s,
        )
        if proc.returncode != 0:
            return False, f"docker daemon not responding: {proc.stderr.strip()[:120]}"
        return True, f"docker daemon up (server {proc.stdout.strip()})"
    except subprocess.TimeoutExpired:
        return False, "docker info timed out"
    except Exception as exc:  # noqa: BLE001
        return False, f"docker probe failed: {exc}"


# ---------------------------------------------------------------------------
# Provider protocol (structural — no ABC ceremony, harness style)
# ---------------------------------------------------------------------------

class SandboxProvider:
    """Minimal contract; concrete providers below. (信任边界 = provider 边界)"""

    name = "abstract"

    def start(self, image: str = "alpine:latest", **opts: Any) -> SandboxHandle:
        raise NotImplementedError

    def exec(self, handle: SandboxHandle, command: str, timeout_s: int = 60) -> ExecResult:
        raise NotImplementedError

    def stop(self, handle: SandboxHandle) -> bool:
        raise NotImplementedError

    def cleanup_orphans(self) -> int:
        """Sweep leftover environments owned by this provider. Returns count."""
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Docker provider
# ---------------------------------------------------------------------------

class DockerSandboxProvider(SandboxProvider):
    """Ephemeral isolated containers: run → exec → destroy. 任务结束销毁."""

    name = "docker"
    LABEL = "einstein-harness=sandbox"

    def __init__(
        self,
        default_image: str = "alpine:latest",
        default_cpus: float = 1.0,
        default_memory_mb: int = 256,
        disable_network: bool = True,
        container_timeout_s: int = 3600,
        run_as_non_root: bool = True,
    ) -> None:
        ok, reason = docker_available()
        if not ok:
            raise SandboxUnavailable(f"docker unavailable: {reason}")
        self.default_image = default_image
        self.default_cpus = default_cpus
        self.default_memory_mb = default_memory_mb
        self.disable_network = disable_network
        self.container_timeout_s = container_timeout_s
        self.run_as_non_root = run_as_non_root
        self._docker_args_probe()

    def _docker_args_probe(self) -> None:
        """Record engine capability notes (helps honest reporting)."""
        proc = subprocess.run(
            ["docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"],
            capture_output=True, text=True, timeout=10,
        )
        self.platform = proc.stdout.strip() if proc.returncode == 0 else "unknown"

    # -- lifecycle ------------------------------------------------------------
    def start(
        self,
        image: str = "",
        cpus: Optional[float] = None,
        memory_mb: Optional[int] = None,
        network: Optional[str] = None,          # None → provider default
        env: Optional[dict[str, str]] = None,
        workdir: Optional[str] = None,
    ) -> SandboxHandle:
        image = image or self.default_image
        cpus = self.default_cpus if cpus is None else cpus
        memory_mb = self.default_memory_mb if memory_mb is None else memory_mb
        net_mode = network if network is not None else ("none" if self.disable_network else "bridge")
        name = f"eh-sbx-{uuid.uuid4().hex[:10]}"

        args: list[str] = ["docker", "run", "-d", "--rm",
                           "--name", name,
                           "--label", self.LABEL,
                           "--cpus", str(cpus),
                           "--memory", f"{memory_mb}m",
                           "--pids-limit", "128",
                           "--network", net_mode]
        if self.run_as_non_root:
            args += ["--user", "65534:65534"]          # nobody:nogroup
        if self.container_timeout_s > 0:
            args += ["--stop-timeout", "5"]
        for k, v in (env or {}).items():
            args += ["--env", f"{k}={v}"]
        if workdir:
            args += ["--workdir", workdir]
        # keep the container alive; exec goes through docker exec
        args += [image, "sleep", str(max(60, self.container_timeout_s))]
        proc = subprocess.run(args, capture_output=True, text=True, timeout=120)
        if proc.returncode != 0:
            raise SandboxStartError(f"docker run failed: {proc.stderr.strip()[:200]}")
        return SandboxHandle(
            sandbox_id=name,
            provider=self.name,
            image=image,
            container=name,
            limits={"cpus": cpus, "memory_mb": memory_mb, "pids": 128, "user": "65534" if self.run_as_non_root else "root"},
            network_disabled=(net_mode == "none"),
        )

    # -- execution ------------------------------------------------------------
    def exec(self, handle: SandboxHandle, command: str, timeout_s: int = 60) -> ExecResult:
        import time as _t

        if handle.container is None:
            raise SandboxStartError("handle has no container; start() first")
        t0 = _t.monotonic()
        proc = subprocess.run(
            ["docker", "exec", handle.container, "sh", "-c", command],
            capture_output=True, text=True, timeout=timeout_s,
        )
        dur = int((_t.monotonic() - t0) * 1000)
        return ExecResult(
            ok=(proc.returncode == 0),
            exit_code=proc.returncode,
            stdout=proc.stdout[-20_000:],
            stderr=proc.stderr[-8_000:],
            duration_ms=dur,
            provider=self.name,
        )

    # -- teardown ----------------------------------------------------------------
    def stop(self, handle: SandboxHandle) -> bool:
        if handle.container is None:
            return False
        proc = subprocess.run(["docker", "rm", "-f", handle.container],
                              capture_output=True, text=True, timeout=60)
        return proc.returncode == 0

    def cleanup_orphans(self) -> int:
        """Destroy any eh-sbx-* containers still labelled as ours."""
        proc = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"label={self.LABEL}"],
            capture_output=True, text=True, timeout=30,
        )
        ids = [x for x in proc.stdout.split() if x]
        killed = 0
        for cid in ids:
            if subprocess.run(["docker", "rm", "-f", cid], capture_output=True,
                              timeout=60).returncode == 0:
                killed += 1
        return killed


# ---------------------------------------------------------------------------
# Process fallback (honest degradation)
# ---------------------------------------------------------------------------

class ProcessSandboxProvider(SandboxProvider):
    """No-isolation fallback: local subprocess. degraded=True is explicit."""

    name = "process"

    def __init__(self, degrade_reason: str = "docker unavailable") -> None:
        self.degrade_reason = degrade_reason

    def start(self, image: str = "", **opts: Any) -> SandboxHandle:
        return SandboxHandle(
            sandbox_id=f"eh-proc-{uuid.uuid4().hex[:10]}",
            provider=self.name,
            image="",
            limits={"isolation": "none (process fallback)"},
            network_disabled=False,
        )

    def exec(self, handle: SandboxHandle, command: str, timeout_s: int = 60) -> ExecResult:
        import time as _t

        t0 = _t.monotonic()
        try:
            proc = subprocess.run(["/bin/sh", "-c", command],
                                  capture_output=True, text=True, timeout=timeout_s)
            code, out, err = proc.returncode, proc.stdout[-20_000:], proc.stderr[-8_000:]
        except subprocess.TimeoutExpired as exc:
            code, out, err = 124, (exc.stdout or b"").decode()[-20_000:] if isinstance(exc.stdout, bytes) else str(exc.stdout or ""), f"timeout after {timeout_s}s"
        dur = int((_t.monotonic() - t0) * 1000)
        return ExecResult(ok=(code == 0), exit_code=code, stdout=out, stderr=err,
                          duration_ms=dur, provider=self.name, degraded=True)

    def stop(self, handle: SandboxHandle) -> bool:
        return True   # nothing to destroy; ephemeral subprocesses only

    def cleanup_orphans(self) -> int:
        return 0


# ---------------------------------------------------------------------------
# Factory with honest degradation
# ---------------------------------------------------------------------------

class SandboxUnavailable(RuntimeError):
    pass


class SandboxStartError(RuntimeError):
    pass


def create_sandbox(
    prefer: str = "auto",
    default_image: str = "alpine:latest",
    **kwargs: Any,
) -> tuple[SandboxProvider, bool, str]:
    """Return (provider, is_real_isolation, reason).

    prefer="docker" → raise SandboxUnavailable when docker is down (caller may
    catch and retry with prefer="process"). prefer="process" → always fallback.
    prefer="auto" → docker if usable, else Process fallback with explicit flag.
    """
    if prefer == "process":
        return ProcessSandboxProvider("process mode requested"), False, "process mode requested (no isolation)"
    ok, reason = docker_available()
    if ok:
        return DockerSandboxProvider(default_image=default_image, **kwargs), True, reason
    if prefer == "docker":
        raise SandboxUnavailable(reason)
    return ProcessSandboxProvider(reason), False, f"degraded to process provider: {reason}"
