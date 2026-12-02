"""bench — 硬压测：四项压力测试（并发会话 / 事件链吞吐 / 大图 / 无损压缩）。

跑法::

    python3 -m bench.bench            # 标准档，出数据报告
    python3 -m bench.bench --quick    # 快速档（冒烟 <15s）
    python3 -m bench.bench --out bench/报告.md
"""

from .bench import (
    bench_compaction_1000,
    bench_concurrent_sessions,
    bench_eventlog_100k,
    bench_graph_50,
    render_markdown,
    run_all,
)

__all__ = [
    "bench_concurrent_sessions", "bench_eventlog_100k",
    "bench_graph_50", "bench_compaction_1000",
    "run_all", "render_markdown",
]
