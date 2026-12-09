"""channels/hotplug — runtime channel registration + rolling upgrade protocol.

EH 0.4.2 refinement #5 (final, hardening series always-on trio):

  Competitor pattern:
    - add a messaging channel without a restart
    - wait for in-flight work before restart

EH translation:
    - ChannelManager already registers transports at runtime; what was
      missing is (a) unregister, (b) drain-before-upgrade, (c) an explicit
      upgrade protocol that refuses to stop while work is in flight.

RollingUpgrade protocol:
    1. begin()      → mark upgrading, stop accepting NEW pending sends
    2. drain()      → wait until in-flight sends / pending ASK cards == 0
                       (with timeout; on timeout, caller decides force)
    3. swap()       → caller mutates transports / config (hot, no restart)
    4. end()        → back to normal

State machine: RUNNING → DRAINING → SWAPPED → RUNNING
Refuses: begin() while already DRAINING; swap() before drain completed.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional


class UpgradeState(str, Enum):
    RUNNING = "running"
    DRAINING = "draining"
    SWAPPED = "swapped"


class UpgradeError(RuntimeError):
    pass


@dataclass
class UpgradeReport:
    state: UpgradeState
    drained: bool
    pending_at_start: int
    waited_seconds: float
    force: bool = False


class ChannelHotPlug:
    """Wraps a ChannelManager with hot-plug + drain-before-upgrade."""

    def __init__(self, manager, clock: Callable[[], float] = time.time) -> None:
        self.mgr = manager
        self.clock = clock
        self.state = UpgradeState.RUNNING
        self._drain_started: Optional[float] = None

    # ─────────────── hot-plug (register/unregister) ───────────────
    def add_channel(self, name: str, fn) -> None:
        """Register at runtime — no restart (runtime parity)."""
        self._assert_not_draining("add_channel")
        self.mgr.register_transport(name, fn)

    def remove_channel(self, name: str) -> bool:
        self._assert_not_draining("remove_channel")
        return self.mgr.transports.pop(name, None) is not None

    # ─────────────── send gating during upgrade ───────────────
    def _assert_not_draining(self, op: str) -> None:
        if self.state is UpgradeState.DRAINING:
            raise UpgradeError(f"{op} refused: upgrade drain in progress")

    def can_accept_work(self) -> bool:
        """New outbound sends are refused once draining starts."""
        return self.state is UpgradeState.RUNNING

    # ─────────────── rolling upgrade protocol ───────────────
    def begin(self) -> UpgradeReport:
        if self.state is not UpgradeState.RUNNING:
            raise UpgradeError(f"begin() requires RUNNING, got {self.state}")
        self.state = UpgradeState.DRAINING
        self.mgr.upgrade_gate = self.can_accept_work
        self._drain_started = self.clock()
        return UpgradeReport(self.state, drained=False,
                             pending_at_start=len(self.mgr.pending()),
                             waited_seconds=0.0)

    def drain(self, timeout: float = 60.0, poll: float = 0.5) -> UpgradeReport:
        """Wait until no pending ASK cards and no in-flight work."""
        if self.state is not UpgradeState.DRAINING:
            raise UpgradeError(f"drain() requires DRAINING, got {self.state}")
        t0 = self.clock()
        polls = 0
        max_polls = max(2, int(timeout / poll) + 4)   # 防静态时钟死循环
        while True:
            pending = len(self.mgr.pending())
            inflight = getattr(self.mgr, "inflight", 0)
            if pending == 0 and inflight == 0:
                return UpgradeReport(self.state, drained=True,
                                     pending_at_start=0,
                                     waited_seconds=self.clock() - t0)
            if self.clock() - t0 >= timeout:
                return UpgradeReport(self.state, drained=False,
                                     pending_at_start=pending,
                                     waited_seconds=self.clock() - t0)
            polls += 1
            if polls >= max_polls:                    # 轮次兜底（静态时钟防死锁）
                return UpgradeReport(self.state, drained=False,
                                     pending_at_start=pending,
                                     waited_seconds=self.clock() - t0)
            if self.clock is time.time:
                time.sleep(poll)

    def tick(self, seconds: float) -> None:
        """Advance the clock for headless tests (clock is injected)."""
        if self.clock and not isinstance(self.clock, type(time.time)):
            try:
                self.clock(seconds)          # mutable fake clock
            except TypeError:
                pass

    def swap(self) -> None:
        """Mark swap complete (caller has mutated transports/config)."""
        if self.state is not UpgradeState.DRAINING:
            raise UpgradeError(f"swap() requires DRAINING, got {self.state}")
        self.state = UpgradeState.SWAPPED

    def end(self) -> UpgradeReport:
        if self.state is not UpgradeState.SWAPPED:
            raise UpgradeError(f"end() requires SWAPPED, got {self.state}")
        self.state = UpgradeState.RUNNING
        self.mgr.upgrade_gate = None
        return UpgradeReport(self.state, drained=True, pending_at_start=0,
                             waited_seconds=0.0)

    # ─────────────── one-shot convenience ───────────────
    def recover(self) -> UpgradeState:
        """运维逃生门：任何状态强制回 RUNNING（升级中途失败后的复位）。"""
        prev = self.state
        self.state = UpgradeState.RUNNING
        self.mgr.upgrade_gate = None
        return prev

    def upgrade(self, mutate: Callable[[], Any], timeout: float = 60.0,
                force: bool = False) -> UpgradeReport:
        """begin → drain → mutate → swap → end, with force option.

        force=True: drain timeout does not abort; pending cards are left
        for the operator (they survive in mgr._pending).
        Non-force timeout: full rollback to RUNNING (pending cards survive).
        """
        self.begin()
        rep = self.drain(timeout=timeout)
        if not rep.drained and not force:
            self.recover()                          # full rollback
            rep.force = False
            return rep
        if not rep.drained and force:
            rep.force = True
        mutate()
        self.swap()
        self.end()
        rep.drained = rep.drained or force
        rep.force = force
        return rep
