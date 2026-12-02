"""schedule — 时间层与主动性：heartbeat 巡检 + cron 精确调度 + 事件触发器。

思想来源（零代码复制）：OpenClaw heartbeat+cron 双时间层、扣子「触发器定时+事件双轨」、
Manus Scheduled Tasks 2.0（定时任务带上下文）。每层动作一律过守门（提议≠放行），
持久化走 append-only JSONL（重启重放恢复，与框架铁律 2 同构）。
"""
