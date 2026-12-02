"""eh — Einstein-Harness CLI（entry_points console_scripts）。

四个子命令（老板任务书定名）：
    eh serve          启 Web UI（默认 8901）
    eh run            跑一个 AgentSpec 任务（EchoBackend 离线演示 / providers 真模型）
    eh dashboard      渲染 markdown 看板到 stdout（cockpit.dashboard）
    eh install-bundle 从目录安装 Bundle（确定性四级叠加 + 合并审计单输出）

零依赖原则：CLI 本体只用标准库；真模型/Bundle YAML 按需 import 并降级。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__


def _cmd_serve(args: argparse.Namespace) -> int:
    from interfaces.web_server import serve
    serve(port=args.port, host=args.host, open_browser=args.open, tasks_path=args.tasks)
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    from core.agent import Agent, AgentSpec
    from core.loop import AgentLoop
    from core.events import EventLog
    from core.tools import default_toolbox

    tmp_root = Path(args.workspace)
    tmp_root.mkdir(parents=True, exist_ok=True)
    spec = AgentSpec(name=args.name, instructions=args.instructions or "按指令完成任务后停止。",
                     include_tools=tuple(t for t in args.tools.split(",") if t))
    if args.echo:
        # 离线确定性演示（无 LLM key 时的降级路径）
        from core.agent import EchoBackend
        backend = EchoBackend([{"text": f"[echo] 已收到任务: {args.goal}"}])
    else:
        from providers.openai_compat import OpenAICompatBackend, resolve_config, BackendError
        try:
            cfg = resolve_config(args.provider, args.model)
        except BackendError as exc:
            print(f"⚠️ 真模型不可用（{exc}），降级 EchoBackend。", file=sys.stderr)
            from core.agent import EchoBackend
            backend = EchoBackend([{"text": f"[echo-degraded] {args.goal}"}])
        else:
            backend = OpenAICompatBackend(cfg)
    agent = Agent(spec=spec, backend=backend, toolbox=default_toolbox(), workspace=str(tmp_root))
    log = EventLog(tmp_root / "eh_run.jsonl")
    result = AgentLoop(agent, log).run(args.goal)
    print(json.dumps({"final_text": result.final_text, "steps": result.steps,
                      "stopped_reason": result.stopped_reason}, ensure_ascii=False, indent=2))
    return 0


def _cmd_dashboard(args: argparse.Namespace) -> int:
    from cockpit.dashboard import CockpitDashboard, TaskBoard
    tasks = TaskBoard(args.tasks)
    dash = CockpitDashboard(tasks, title=f"🧭 Einstein-Harness 看板 (eh {__version__})")
    board = dash.render_board()
    if args.out:
        Path(args.out).write_text(board, encoding="utf-8")
        print(f"board → {args.out}")
    else:
        print(board)
    return 0


def _cmd_install_bundle(args: argparse.Namespace) -> int:
    from interfaces.bundles import BundleError, BundleRegistry
    reg = BundleRegistry(on_duplicate=args.on_duplicate)
    try:
        n = reg.add_dir(args.path)
        rc, ctx = reg.apply(on_duplicate=args.on_duplicate)
    except BundleError as exc:
        print(f"❌ bundle 安装失败: {exc}", file=sys.stderr)
        return 1
    print(f"✅ 已安装 {n} 个 bundle → tools={rc.tools} skills={rc.skills} agents={sorted(rc.agents)}")
    print(rc.to_json())
    if args.write_ctx:
        Path(args.write_ctx).write_text(json.dumps({
            "tools": ctx.toolbox.names(), "skills": ctx.skills,
            "agents": sorted(ctx.agents), "merged_from": rc.merged_from,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"ctx → {args.write_ctx}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="eh", description=f"Einstein-Harness CLI v{__version__}")
    ap.add_argument("--version", action="version", version=f"eh {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("serve", help="启动 Web UI（看板/任务/审批 三页 + JSON API，默认端口 8901）")
    p.add_argument("--port", type=int, default=8901, help="监听端口（默认 8901）")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--open", action="store_true", help="启动后打开浏览器")
    p.add_argument("--tasks", default="runs/tasks.jsonl")
    p.set_defaults(fn=_cmd_serve)

    p = sub.add_parser("run", help="跑一个 agent 任务（--echo 离线演示）")
    p.add_argument("goal")
    p.add_argument("--name", default="eh-agent")
    p.add_argument("--instructions", default="")
    p.add_argument("--tools", default="read_file,list_dir,write_file")
    p.add_argument("--workspace", default=".")
    p.add_argument("--echo", action="store_true", help="离线 EchoBackend（确定性）")
    p.add_argument("--provider", default="zai")
    p.add_argument("--model", default="glm-4.6")
    p.set_defaults(fn=_cmd_run)

    p = sub.add_parser("dashboard", help="渲染 markdown 看板（stdout 或 --out 文件）")
    p.add_argument("--tasks", default="runs/tasks.jsonl")
    p.add_argument("--out", default="")
    p.set_defaults(fn=_cmd_dashboard)

    p = sub.add_parser("install-bundle", help="从目录安装 Bundle（四级叠加确定性合并）")
    p.add_argument("path")
    p.add_argument("--on-duplicate", choices=("raise", "skip", "replace"), default="raise")
    p.add_argument("--write-ctx", default="", help="把注册结果写到 JSON 文件")
    p.set_defaults(fn=_cmd_install_bundle)
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    return int(args.fn(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
