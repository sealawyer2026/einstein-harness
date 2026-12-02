#!/usr/bin/env python3
"""run_crew_demo.py — 写作天团真实 LLM 端到端验证（round 3 deliverable #3）。

与 providers_demo.py 同约定：离线冒烟在 smoke.py（EchoBackend 确定性），
本脚本用真实 GLM（OpenClaw 本地 Provider Router）驱动七个 AgentSpec
跑一个迷你任务：写一段约100字的产品文案，端到端验证七人协作。

跑法: python3 workload/run_crew_demo.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from workload.writing_crew import WritingCrew


def main() -> int:
    from providers.zai_backend import make_zai_backend

    brief = ("产品：Einstein-Harness——全球首个「组织化」AI 智能体运行框架。"
             "把 26 个事业部、257 个智能体实体编成一支协作军队：写锁互斥、事件流转、法定代理，"
             "让 AI 组织像人类组织一样分工、质检、守门。")
    crew = WritingCrew(backend=make_zai_backend())
    print(f"[crew] run_dir = {crew.run_dir}")
    run = crew.run(brief)
    print(f"[crew] status={run.status}  supersteps={run.supersteps}  repairs={len(run.repair_log)}")
    for rec in run.repair_log:
        print(f"[crew] repair R{rec['round']} trigger={rec['trigger']}")
    print("\n===== 终稿 =====")
    print(run.final_copy or "（无终稿）")
    print("\n===== 轨迹 =====")
    for ev in run.events:
        print(f"  {ev['member']:<9} {ev['note']}")
    # 事件总线对账
    bus_events = crew.bus.replay()
    print(f"\n[bus] {len(bus_events)} events, topics: {crew.bus.topics()}")
    verdicts = [(e.sender, e.payload.get("verdict")) for e in bus_events if e.topic == "workload.crew.verdict"]
    print(f"[bus] verdicts: {verdicts}")
    print(f"[artifacts] {sorted(p.name for p in crew.run_dir.iterdir() if p.suffix == '.md')}")
    return 0 if run.status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
