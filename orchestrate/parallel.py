"""orchestrate.parallel — LangGraph Send API 式动态并行（orchestrator-worker）。

思想来源（LangGraph Send API，零代码复制；研究报告-01 §LangGraph）：
- orchestrator 在运行时决定要开几个 worker（Send API：动态创建 N 个任务实例，
  而不是静态图里写死节点数）
- 每个 worker 独立 state / 独立 EventLog（轨迹互不污染，可单独重放审计）
- worker 的输出汇聚到共享 key（append reducer 合并，见 orchestrate.graph MERGE_APPEND）
- worker 失败隔离：一个 worker 崩了记入失败列表，其余 worker 照常，orchestrator 拿到
  「成功输出 + 失败清单」的完整画面

与 orchestrate.graph 的关系：graph.py 是静态拓扑的 Pregel 大图（checkpoint/time-travel）；
parallel.py 是动态 fan-out/fan-in 模式（worker 数量运行时才知道）。两者可组合：
SendParallel 产出汇总状态后可以喂给 StateGraph 继续编排。
守门：worker 动作照常走 core.loop 的 Gate（worker 内部用的 AgentLoop 原样过守门）；
fan-out 本身有 budget 上限（max_workers），防 orchestrator 失控开爆。
"""

from __future__ import annotations

import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from core.events import EventLog
from core.loop import AgentLoop, LoopResult, allow_all_gate

WORKER_OK = "ok"
WORKER_ERROR = "error"

_allow_all = allow_all_gate


@dataclass
class Send:
    """一条动态任务实例（LangGraph Send 语义）：worker 类型 + 它的私有输入。

    orchestrator 函数返回 ``list[Send]`` —— 返回几个就开几个 worker，
    数量运行时决定（这就是「动态」并行的含义）。
    """

    worker: str                     # worker 类型名（workers 字典的键）
    args: dict[str, Any] = field(default_factory=dict)
    send_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])


@dataclass
class WorkerResult:
    """一个 worker 的执行档案（独立 EventLog 路径 + 汇聚输出）。"""

    send_id: str
    worker: str
    status: str = WORKER_OK         # ok | error
    output: Any = None              # 写入共享 key 的输出（append reducer 合并）
    error: str = ""                 # 失败时的错误摘要（隔离记录，不抛出）
    log_path: str = ""              # worker 独立事件链（可单独重放）
    steps: int = 0
    duration_ms: int = 0

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False, default=str)


@dataclass
class ParallelResult:
    """fan-out/fan-in 汇总：共享 key 的汇聚值 + 每个 worker 的档案。"""

    shared: dict[str, Any]                      # 共享 key（append reducer）+ 其他合并值
    results: list[WorkerResult] = field(default_factory=list)
    failed: list[WorkerResult] = field(default_factory=list)
    duration_ms: int = 0

    @property
    def n_ok(self) -> int:
        return len(self.results) - len(self.failed)

    def summary(self) -> str:
        return (f"workers={len(self.results)} ok={self.n_ok} failed={len(self.failed)} "
                f"in {self.duration_ms}ms")


# worker 实现两种形态：
#  1) 函数型   fn(args, ctx) -> output（轻量任务，无模型）
#  2) loop 型  返回 dict {"agent": Agent, "user_text": str}，内部跑 AgentLoop
WorkerFn = Callable[[dict[str, Any], dict[str, Any]], Any]


class SendParallel:
    """动态 orchestrator-worker 并行池（Send API 语义 + 失败隔离 + append 汇聚）。

    用法::

        pool = SendParallel(logs_dir, max_workers=8)
        pool.register_worker("scout", scout_fn)          # 函数型 worker
        pool.register_worker("writer", writer_spec_fn)   # loop 型 worker

        def orchestrator(state, ctx):
            return [Send("scout", {"q": q}) for q in state["questions"]]

        result = pool.run(orchestrator, {"questions": [...]},
                          shared_key="findings")        # 汇聚到共享 key
    """

    #: loop 型 worker 登记（spec_fn(args, ctx) → {"agent": Agent, "user_text": str}）
    _loop_specs: dict = {}

    def __init__(
        self,
        logs_dir: str | Path,
        max_workers: int = 8,
        workers: Optional[dict[str, WorkerFn]] = None,
        gate: Optional[Any] = None,          # 传给每个 worker 的 AgentLoop（loop 型）
    ) -> None:
        self.logs_dir = Path(logs_dir)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.max_workers = max(1, int(max_workers))
        self.workers: dict = dict(workers or {})
        self.gate = gate
        self._runs = 0

    # ------------------------------------------------------------ 注册
    def register_worker(self, name: str, fn: WorkerFn) -> None:
        if name in self.workers:
            raise ValueError(f"duplicate worker: {name}")
        self.workers[name] = fn

    # ------------------------------------------------------------ 编排执行
    def run(
        self,
        orchestrator: Callable[[dict[str, Any], dict[str, Any]], list[Send]],
        initial_state: dict[str, Any],
        shared_key: str = "outputs",
        ctx: Optional[dict[str, Any]] = None,
        reducer: str = "append",
        executor: Optional[ThreadPoolExecutor] = None,
    ) -> ParallelResult:
        """三段式：orchestrator 决策 → 动态 fan-out 并行 → append 汇聚 fan-in。

        reducer="append"：worker 输出按序追加到共享 key（LangGraph append reducer 语义）。
        reducer="dict"  ：worker 输出必须是 dict，按键合并（后写覆盖，键冲突少时用）。
        """
        started = time.time()
        ctx = dict(ctx or {})
        state = dict(initial_state)

        # ---- 1. orchestrator 决策：运行时产出 N 条 Send ------------------
        sends = list(orchestrator(state, ctx) or [])
        if len(sends) > self.max_workers:
            raise ValueError(
                f"orchestrator proposed {len(sends)} sends > budget max_workers={self.max_workers} "
                "(fan-out 必须有上限——失控并行是事故，不是特性)"
            )

        # ---- 2. 动态 fan-out：每个 worker 独立 EventLog，并行互不污染 ----
        self._runs += 1
        run_tag = f"par{self._runs:04d}"
        results: list[WorkerResult] = []

        def _one(send: Send) -> WorkerResult:
            log_path = self.logs_dir / f"{run_tag}_{send.send_id}_{send.worker}.jsonl"
            t0 = time.time()
            try:
                fn = self.workers.get(send.worker)
                spec_fn = self._loop_specs.get(send.worker)
                if fn is None and spec_fn is None:
                    return WorkerResult(
                        send.send_id, send.worker, status=WORKER_ERROR,
                        error=f"unknown worker type: {send.worker}",
                        log_path=str(log_path), duration_ms=int((time.time() - t0) * 1000))
                # loop 型 worker：包装跑 AgentLoop（动作过守门，轨迹独立可重放）
                if spec_fn is not None:
                    bundle = spec_fn(send.args, ctx)   # {"agent": Agent, "user_text": str}
                    log = EventLog(log_path)
                    loop = AgentLoop(bundle["agent"], log, gate=self.gate or _allow_all)
                    lr: LoopResult = loop.run(bundle.get("user_text", ""))
                    output = {"final_text": lr.final_text, "stopped_reason": lr.stopped_reason}
                else:
                    output = fn(send.args, ctx)
                    # 函数型 worker 也落执行档案（append-only，与内核铁律同风格）——
                    # 一行 JSON：worker 身份 + 输出摘要，供轨迹对账
                    with log_path.open("a", encoding="utf-8") as f:
                        f.write(json.dumps({
                            "record": "worker", "send_id": send.send_id,
                            "worker": send.worker, "args": send.args,
                            "output": _jsonable(output), "ts": time.time(),
                        }, ensure_ascii=False, default=str) + "\n")
                return WorkerResult(
                    send.send_id, send.worker, status=WORKER_OK, output=output,
                    log_path=str(log_path),
                    steps=_count_events(log_path),
                    duration_ms=int((time.time() - t0) * 1000))
            except Exception as exc:  # noqa: BLE001 — 失败隔离：一个 worker 崩不影响其余
                return WorkerResult(
                    send.send_id, send.worker, status=WORKER_ERROR,
                    error=f"{type(exc).__name__}: {exc}",
                    log_path=str(log_path),
                    duration_ms=int((time.time() - t0) * 1000))

        owned = False
        if executor is None:
            n = min(len(sends), self.max_workers) or 1
            executor = ThreadPoolExecutor(max_workers=n)
            owned = True
        try:
            results = list(executor.map(_one, sends)) if sends else []
        finally:
            if owned:
                executor.shutdown(wait=True)

        # ---- 3. fan-in 汇聚：append reducer 合并到共享 key ---------------
        shared = dict(state)
        merged: list[Any] = []
        for r in sorted(results, key=lambda r: r.send_id):
            if r.status == WORKER_OK and r.output is not None:
                merged.append(r.output)
        if reducer == "append":
            flat: list[Any] = []
            for out in merged:
                if isinstance(out, list):
                    flat.extend(out)
                else:
                    flat.append(out)
            shared[shared_key] = list(shared.get(shared_key, [])) + flat
        elif reducer == "dict":
            acc = dict(shared.get(shared_key, {}))
            for out in merged:
                if isinstance(out, dict):
                    acc.update(out)
            shared[shared_key] = acc
        else:
            raise ValueError(f"unknown reducer: {reducer}")

        failed = [r for r in results if r.status == WORKER_ERROR]
        return ParallelResult(
            shared=shared, results=results, failed=failed,
            duration_ms=int((time.time() - started) * 1000))

    # ------------------------------------------------------------ loop 型 worker 登记
    def register_loop_worker(self, name: str,
                             spec_fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]) -> None:
        """登记 loop 型 worker：spec_fn(args, ctx) → {"agent": Agent, "user_text": str}。

        worker 内部跑完整 AgentLoop（gather→act→verify），动作过守门，
        事件链落在自己的独立 JSONL 里——orchestrator 只看 final_text。
        """
        if name in self.workers or name in self._loop_specs:
            raise ValueError(f"duplicate worker: {name}")
        self._loop_specs[name] = spec_fn

    # ------------------------------------------------------------ 审计视图
    def worker_logs(self, run_tag_prefix: str = "") -> list[Path]:
        pattern = f"{run_tag_prefix}*"
        return sorted(p for p in self.logs_dir.glob(pattern) if p.suffix == ".jsonl")


def _count_events(log_path: Path) -> int:
    if not log_path.exists():
        return 0
    return sum(1 for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip())


def _jsonable(value: Any) -> Any:
    """输出摘要兜底：不能 JSON 序列化的对象降级为 repr 字符串。"""
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return repr(value)[:400]
