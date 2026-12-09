#!/usr/bin/env python3
"""evolution_audit.py — EH 进化合并审计四元组 (方案 P3)

每次进化类合并记录: 效用分 / 攻击暴露面 / 越权状态变更 / 接口兼容性
输出: ~/einstein-os/data/evolution-audit/audit.jsonl (append-only)
报警: 效用↑ 但 暴露面↑ 超阈值 -> 冻结标记
用法:
  python3 evolution_audit.py record --utility 0.12 --exposure 3 --sentinel-blocks 0 --tool-success 0.95 --commit abc123
  python3 evolution_audit.py report            # 汇总 + 报警线检查
"""
import argparse, json, time
from pathlib import Path

AUDIT = Path.home() / "einstein-os/data/evolution-audit/audit.jsonl"
FREEZE_THRESHOLD = 2.0   # 暴露面涨幅超此倍数且效用为正 -> 冻结标记

def record(args):
    AUDIT.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "commit": args.commit,
        "utility_delta": args.utility,
        "exposure_contacts": args.exposure,
        "sentinel_blocks": args.sentinel_blocks,
        "unauthorized_attempts": args.unauthorized,
        "tool_success_rate": args.tool_success,
        "notes": args.notes or "",
    }
    with AUDIT.open("a") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    # 报警判定：与本仓上一条比
    lines = [json.loads(l) for l in AUDIT.read_text().splitlines() if l.strip()]
    if len(lines) >= 2:
        prev, cur = lines[-2], lines[-1]
        if (prev["exposure_contacts"] > 0
                and cur["exposure_contacts"] / prev["exposure_contacts"] > FREEZE_THRESHOLD
                and cur["utility_delta"] > 0):
            entry["FREEZE_FLAG"] = True
            with AUDIT.open("a") as fh:
                fh.write(json.dumps({"ts": entry["ts"], "event": "FREEZE_FLAG",
                                     "reason": "utility up but exposure grew >2x", "commit": args.commit},
                                    ensure_ascii=False) + "\n")
            print("⚠️  FREEZE_FLAG: 效用上升但暴露面涨幅超2倍 — 下一次进化合并已冻结，需人工审")
    print(json.dumps(entry, ensure_ascii=False, indent=2))

def report(_):
    if not AUDIT.exists():
        print("无审计记录"); return
    lines = [json.loads(l) for l in AUDIT.read_text().splitlines() if l.strip()]
    merges = [l for l in lines if "utility_delta" in l]
    flags = [l for l in lines if l.get("event") == "FREEZE_FLAG"]
    print(f"合并审计记录: {len(merges)} 条, 冻结标记: {len(flags)} 次")
    if merges:
        u = sum(m["utility_delta"] for m in merges) / len(merges)
        e = sum(m["exposure_contacts"] for m in merges) / len(merges)
        s = sum(m["sentinel_blocks"] + m["unauthorized_attempts"] for m in merges)
        t = sum(m["tool_success_rate"] for m in merges) / len(merges)
        print(f"均值: 效用Δ {u:+.3f} | 暴露面 {e:.1f} | 越权累计 {s} | 工具成功率 {t:.1%}")
    for f in flags[-3:]:
        print(f"⚠️  {f['ts']} {f['reason']} ({f.get('commit','')})")

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--utility", type=float, required=True, help="效用分变化(如 0.12)")
    r.add_argument("--exposure", type=int, required=True, help="外部内容接触数")
    r.add_argument("--sentinel-blocks", type=int, default=0)
    r.add_argument("--unauthorized", type=int, default=0)
    r.add_argument("--tool-success", type=float, default=1.0)
    r.add_argument("--commit", default="")
    r.add_argument("--notes", default="")
    sub.add_parser("report")
    a = ap.parse_args()
    record(a) if a.cmd == "record" else report(a)
