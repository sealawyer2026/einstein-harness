"""tests/test_cockpit.py — L5 指挥层单元测试（pytest，第二轮起补充的正式测试面）。

覆盖：
- TaskBoard append-only 档案簿：upsert/latest/active/finished 状态机
- 看板渲染：四分区齐全、降级模式（无 registry/无 bus 不崩）、待审批高亮
- RemoteControl 四动词：steer/approve/deny/cancel 全链路 + 错误防御
- 干预审计 JSONL：每个动词一条记录
- BriefingGenerator：增量游标、三要素聚合、战报渲染
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

import pytest

HARNESS_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HARNESS_ROOT))

from cockpit.dashboard import CockpitDashboard, TaskBoard, TaskRecord  # noqa: E402
from cockpit.remote import RemoteControl, RemoteControlError  # noqa: E402
from cockpit.briefing import BriefingGenerator, BriefingState  # noqa: E402


# ---------------------------------------------------------------- fixtures
@pytest.fixture()
def tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="test_cockpit_"))


@pytest.fixture()
def board(tmp: Path) -> TaskBoard:
    return TaskBoard(tmp / "runs.jsonl")


@pytest.fixture()
def loop_pair(tmp: Path):
    """一个真 loop，跑到 write_file ASK 暂停（read_only 档）+ 绑定档案。"""
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.loop import AgentLoop
    from core.tools import default_toolbox
    from core.events import EventLog
    from guard.permissions import PermissionPolicy
    from guard.gatekeeper import PolicyGatekeeper

    work = tmp / "ws"
    work.mkdir()
    gate = PolicyGatekeeper(PermissionPolicy.read_only(), audit_path=tmp / "audit.jsonl")
    backend = EchoBackend([{"tool_calls": [{"name": "write_file", "arguments": {
        "path": str(work / "final.md"), "content": "终稿"}}]}])
    agent = Agent(spec=AgentSpec(name="wenxin", instructions="write", include_tools=("write_file",)),
                  backend=backend, toolbox=default_toolbox(), workspace=str(work))
    loop = AgentLoop(agent, EventLog(tmp / "t.jsonl"), gate=gate)
    res = loop.run("交终稿")
    assert res.stopped_reason == "paused_ask"
    return loop, res.pending_action_id, work


# ---------------------------------------------------------------- TaskBoard
def test_taskboard_state_machine(board: TaskBoard) -> None:
    board.upsert(TaskRecord(task_id="t-1", title="A", status="running"))
    board.upsert(TaskRecord(task_id="t-2", title="B", status="running"))
    board.upsert(TaskRecord(task_id="t-1", title="A", status="paused_ask",
                            pending_action_id="act-9", pending_reason="write 需审批"))
    latest = board.latest_by_task()
    assert latest["t-1"].status == "paused_ask" and latest["t-2"].status == "running"
    active = board.active()
    assert [r.task_id for r in active] == ["t-1", "t-2"]  # paused_ask 优先排序
    board.upsert(TaskRecord(task_id="t-1", title="A", status="done", detail="交付"))
    assert all(r.task_id != "t-1" for r in board.active())
    assert board.finished()[0].task_id == "t-1"


# ---------------------------------------------------------------- dashboard
def test_dashboard_full_render_with_registry(tmp: Path, board: TaskBoard) -> None:
    from org.registry import EntityRegistry
    reg = EntityRegistry.load()  # 示例注册表（仓库自带 examples/registry/）
    board.upsert(TaskRecord(task_id="t-1", title="发布会文案", entity="wenxin", status="running"))
    board.upsert(TaskRecord(task_id="t-2", title="敏感写入", status="paused_ask",
                            pending_action_id="act-1", pending_reason="write_file 需审批"))
    bus = _mk_bus(tmp)
    dash = CockpitDashboard(board, registry=reg, guard_audit_path=tmp / "audit.jsonl", bus=bus)
    md = dash.render_board()
    for section in ("## 实体状态", "## 运行中任务", "## 守门审批队列", "## 组织脉搏"):
        assert section in md, md
    assert "B-sector" in md and "A-resident" in md
    assert "t-2" in md and "批准" in md          # 审批卡引导语
    assert "workload.crew.node" in md            # 总线事件进了脉搏
    out = tmp / "board.md"
    dash.write_board(out)
    assert out.exists() and "Einstein-Harness" in out.read_text(encoding="utf-8")


def test_dashboard_degrades_without_dependencies(tmp: Path, board: TaskBoard) -> None:
    dash = CockpitDashboard(board)  # registry/bus/audit 全缺
    md = dash.render_board()       # 不许崩
    assert "暂无数据" in md and "未接入" in md


def _mk_bus(tmp: Path):
    from bus.events_bus import EventBus
    b = EventBus(tmp / "events.jsonl")
    b.publish("workload.crew.node", {"member": "wenxin"}, sender="einstein")
    return b


# ---------------------------------------------------------------- remote
def test_remote_approve_drives_real_loop(tmp: Path, board: TaskBoard, loop_pair) -> None:
    loop, action_id, work = loop_pair
    board.upsert(TaskRecord(task_id="t-1", title="交终稿", status="paused_ask",
                            pending_action_id=action_id, pending_reason="write_file"))
    remote = RemoteControl(board, audit_path=tmp / "remote_audit.jsonl", loops={"t-1": loop})
    rec = remote.approve("t-1")
    assert rec.status == "running"
    # v0.4.1: approve = decision only; resume is the caller's explicit step
    # (approve+resume 叠加曾导致同一动作被执行两次)
    assert not (work / "final.md").exists()          # 尚未 resume，不得落盘
    loop.resume()
    assert (work / "final.md").read_text(encoding="utf-8") == "终稿"   # 真的放行了
    audit = remote.audit_tail()
    assert audit and audit[-1]["verb"] == "approve" and audit[-1]["action_id"] == action_id


def test_remote_deny_and_cancel(tmp: Path, board: TaskBoard, loop_pair) -> None:
    loop, action_id, work = loop_pair
    board.upsert(TaskRecord(task_id="t-1", title="交终稿", status="paused_ask",
                            pending_action_id=action_id, pending_reason="write_file"))
    remote = RemoteControl(board, audit_path=tmp / "remote_audit.jsonl", loops={"t-1": loop})
    remote.deny("t-1", reason="口径不对")
    assert not (work / "final.md").exists()          # 拒绝 = 不落盘
    assert board.latest_by_task()["t-1"].status == "denied"
    board.upsert(TaskRecord(task_id="t-2", title="周报", status="running"))
    remote.cancel("t-2", reason="明天再写")
    assert board.latest_by_task()["t-2"].status == "cancelled"
    verbs = [a["verb"] for a in remote.audit_tail(10)]
    assert verbs[-2:] == ["deny", "cancel"]


def test_remote_steer_records_pivot(tmp: Path, board: TaskBoard) -> None:
    notified: list[tuple[str, str]] = []
    board.upsert(TaskRecord(task_id="t-9", title="竞品调研", status="running"))
    remote = RemoteControl(board, audit_path=tmp / "remote_audit.jsonl",
                           notify=lambda verb, text: notified.append((verb, text)))
    rec = remote.steer("t-9", "把竞品换成扣子")
    assert rec.status == "running" and "扣子" in rec.detail
    assert notified and notified[0][0] == "steer"
    with pytest.raises(RemoteControlError):
        remote.steer("ghost-task", "x")               # 未注册任务拒绝
    with pytest.raises(RemoteControlError):
        remote.approve("t-9")                          # 非 paused_ask 拒绝
    with pytest.raises(RemoteControlError):
        remote.dispatch("explode", "t-9")              # 非法动词拒绝


# ---------------------------------------------------------------- briefing
def test_briefing_incremental_and_render(tmp: Path, board: TaskBoard) -> None:
    bus = _mk_bus(tmp)
    board.upsert(TaskRecord(task_id="t-1", title="终稿交付", status="done", detail="已 ship"))
    board.upsert(TaskRecord(task_id="t-2", title="敏感操作", status="paused_ask",
                            pending_action_id="a-1", pending_reason="等老板"))
    gen = BriefingGenerator(board, state_path=tmp / "state.json", bus=bus,
                            guard_audit_path=tmp / "audit.jsonl")
    b1 = gen.generate("日报#1")
    assert b1.tasks_done and "终稿交付" in b1.tasks_done[0]
    assert any("敏感操作" in t for t in b1.tasks_pending_approval)
    assert b1.key_numbers["总线新事件"] == 1
    # 第二期：无新总线事件 → 增量为 0（游标生效，不重复上报）
    b2 = gen.generate("日报#2")
    assert b2.key_numbers["总线新事件"] == 0
    state = BriefingState.load(tmp / "state.json")
    assert state.brief_count == 2 and state.last_seq == 0
    md = b1.render()
    for sec in ("一、完成的动作", "二、关键数字", "三、踩过的坑", "四、待办与请示", "五、亮点"):
        assert sec in md
    out = gen.generate_and_write(tmp / "brief.md", period_label="日报#3")
    assert "战报" in out.read_text(encoding="utf-8")
