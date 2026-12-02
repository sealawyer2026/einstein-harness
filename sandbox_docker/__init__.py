"""sandbox_docker/ — Docker 沙箱 provider（L1 执行层信任边界）.

Public surface:
    SandboxProvider        — 信任边界契约: start/exec/stop(+cleanup_orphans)
    DockerSandboxProvider  — 真隔离: docker run 资源限制+网络关闭+任务结束销毁
    ProcessSandboxProvider — 降级: 本地子进程, degraded=True 明确标注
    create_sandbox         — 工厂: auto → docker 可用即用, 否则诚实降级
    docker_available       — (usable, reason) 探测
    ExecResult / SandboxHandle
"""

from .provider import (
    DockerSandboxProvider,
    ExecResult,
    ProcessSandboxProvider,
    SandboxHandle,
    SandboxProvider,
    SandboxStartError,
    SandboxUnavailable,
    create_sandbox,
    docker_available,
)

__all__ = [
    "DockerSandboxProvider",
    "ExecResult",
    "ProcessSandboxProvider",
    "SandboxHandle",
    "SandboxProvider",
    "SandboxStartError",
    "SandboxUnavailable",
    "create_sandbox",
    "docker_available",
]
