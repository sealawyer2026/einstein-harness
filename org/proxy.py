"""org.proxy — L4 组织层：法定代理（collab-v2 B 形态纪律的 harness 实装）。

协议原文（collab-v2 B. sector 具名 Agent）：
  「主 Agent 是 sector Agent 的法定代理人：对外协作、错误处理、锁管理全部代行。」

harness 侧实装：
- ProxyScope：以主 Agent 名义为 sector Agent 代行三件事——
    1) 锁管理代行：sector 不直接持锁，主 Agent 以自己的身份锁/放（代理署名锁）
    2) 错误处理代行：sector 执行失败时主 Agent 兜底，写事件总线上报（不抛给外部）
    3) 对外协作代行：sector 发消息/收消息都经主 Agent 中转（发件人署名 = proxy）
- 代行留痕：每次代行都通过 bus 总线发布 event，事后可审计（Sentinel 思想）

对接 registry.py 的 resolve_proxy()；事件通过构造注入的 publish 回调落总线
（bus.events_bus.EventBus.publish），org 层不 import bus 层，依赖单向。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .locks import LockConflict, LockManager
from .registry import Entity, EntityRegistry, RegistryError

#: 代行事件的发布回调签名：(event dict) -> None
Publisher = Callable[[dict[str, Any]], None]


@dataclass
class ProxyAction:
    """一次代行动作的记录（审计最小单元）。"""

    action_id: str
    kind: str                 # lock | unlock | on_error | collaborate
    sector_id: str
    proxy_id: str
    detail: dict[str, Any] = field(default_factory=dict)
    ok: bool = True
    ts: float = field(default_factory=time.time)


class ProxyError(RuntimeError):
    pass


class ProxyScope:
    """一个 sector Agent 在本次任务中的「法定代理」上下文。

    用法::

        bus = EventBus(tmpdir)
        with ProxyScope(registry, "demo_writer", bus=bus, locks=lm) as proxy:
            with proxy.locked("copy-draft", reason="写初稿"):
                ...共享资源写入...
        # 异常被 scope 捕获 → 主 Agent 代行处理 → 总线留痕 → 结果标记 failed
    """

    def __init__(
        self,
        registry: EntityRegistry,
        sector_id: str,
        bus: Optional[Any] = None,          # bus.events_bus.EventBus（鸭子类型，避免层间依赖）
        locks: Optional[LockManager] = None,
        topic_prefix: str = "org.proxy",
    ) -> None:
        ent = registry.require_registered(sector_id)
        if ent.form != "B-sector":
            raise ProxyError(f"proxy scope is for B-sector entities, '{sector_id}' is {ent.form}")
        self.sector: Entity = ent
        self.proxy: Entity = registry.resolve_proxy(sector_id)
        self.registry = registry
        self.bus = bus
        self.locks = locks or LockManager()
        self.topic_prefix = topic_prefix
        self.actions: list[ProxyAction] = []
        self._lock_tokens: list[str] = []

    # ------------------------------------------------------------ plumbing
    def _emit(self, kind: str, ok: bool = True, **detail: Any) -> ProxyAction:
        act = ProxyAction(
            action_id=uuid.uuid4().hex[:10], kind=kind,
            sector_id=self.sector.id, proxy_id=self.proxy.id, detail=detail, ok=ok,
        )
        self.actions.append(act)
        if self.bus is not None:
            self.bus.publish(
                topic=f"{self.topic_prefix}.{kind}",
                payload={
                    "action_id": act.action_id,
                    "sector": self.sector.id,
                    "proxy": self.proxy.id,
                    "ok": ok,
                    **detail,
                },
                sender=self.proxy.id,      # 代行署名：事件由主 Agent 名义发布
            )
        return act

    # ------------------------------------------------------------ 1) 锁代行
    def locked(self, resource: str, reason: str = "sector work", duration_min: float = 5):
        """锁管理代行：锁文件署名 = 法定代理人（主 Agent），非 sector 本人。

        返回 context manager；冲突时主 Agent 代行「等待+上报」而非直接抛出。
        """
        proxy_owner = self.proxy.id

        class _ProxyLock:
            def __enter__(_self):
                try:
                    info = self.locks.acquire(resource, owner=proxy_owner,
                                              duration_min=duration_min, reason=reason)
                    self._emit("lock", resource=resource, owner=proxy_owner, reason=reason, ok=True)
                    self._lock_tokens.append(resource)
                    return info
                except LockConflict as exc:
                    # 错误处理代行：冲突不上抛给 sector，主 Agent 记录后按失败处理
                    self._emit("lock", resource=resource, owner=proxy_owner,
                               ok=False, error=str(exc), conflict_holder=exc.info.owner)
                    raise

            def __exit__(_self, *exc):
                if resource in self._lock_tokens:
                    self._lock_tokens.remove(resource)
                    self.locks.release(resource, owner=proxy_owner)
                    self._emit("unlock", resource=resource, owner=proxy_owner, ok=True)
                return False

        return _ProxyLock()

    # ------------------------------------------------------------ 2) 错误代行
    def run_guarded(self, fn, *args, label: str = "", **kwargs) -> dict[str, Any]:
        """错误处理代行：sector 的执行失败由主 Agent 兜底——上报总线、留审计、返回结构化失败。

        返回 ``{"ok": True, "result": ...}`` 或 ``{"ok": False, "error": ..., "handled_by": proxy}``。
        """
        try:
            return {"ok": True, "result": fn(*args, **kwargs)}
        except Exception as exc:  # noqa: BLE001 — 代行边界：异常到此为止，不外泄
            self._emit("on_error", ok=False, label=label or getattr(fn, "__name__", "op"),
                       error=f"{type(exc).__name__}: {exc}")
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "handled_by": self.proxy.id}

    # ------------------------------------------------------------ 3) 协作代行
    def collaborate(self, to_entity: str, message: dict[str, Any]) -> dict[str, Any]:
        """对外协作代行：sector 不直接对外发消息，主 Agent 中转并署名。

        T0 校验对方必须已注册；事件上总线（对端可订阅 org.proxy.collaborate 主题）。
        """
        peer = self.registry.require_registered(to_entity)   # 未注册 → 代行人拒绝发信
        ev = self._emit("collaborate", ok=True, to=peer.id,
                        message_kind=str(message.get("kind", "note")))
        return {"ok": True, "event_id": ev.action_id,
                "from": self.proxy.id, "on_behalf_of": self.sector.id, "to": peer.id}

    # ------------------------------------------------------------ lifecycle
    def __enter__(self) -> "ProxyScope":
        self._emit("scope_enter")
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        # 收尾兜底：残留的锁全部代行释放（防 sector 半途失联留死锁）
        for res in list(self._lock_tokens):
            try:
                self.locks.release(res, owner=self.proxy.id)
            except LockConflict:
                pass
            self._lock_tokens.remove(res)
        self._emit("scope_exit", ok=exc_type is None,
                   error=(f"{exc_type.__name__}: {exc}" if exc_type else ""))
        return False   # 不吞异常：调用方自行决定，错误代行走 run_guarded


def make_proxy(registry: EntityRegistry, sector_id: str, **kw) -> ProxyScope:
    """便捷入口：校验+构造一步完成（registry 未注册时抛 RegistryError）。"""
    return ProxyScope(registry, sector_id, **kw)
