#!/usr/bin/env python3
"""writing_crew.py — 首个真实业务负载：写作天团七智能体上 Einstein-Harness（L4+L3 联合验证）。

天团成员（7 个 AgentSpec，真实 LLM 驱动）：
  文心   wenxin    主创写手    —— 起稿 / 定点回环修复
  拾遗   shiyi     素材拾遗    —— 事实核查 + 素材补充批注
  青砚   qingyan   润色砚台    —— 文字修辞润色（整合拾遗批注）
  镜湖   jinghu    质量查验    —— 镜子照问题；BLOCKING → 定点回环文心修复
  雪衣   xueyi     受众共情    —— 情感与受众视角批注
  叠玉   dieyu     亮点打磨    —— 视觉化/记忆点批注
  守拙   shouzhuo  终检守门    —— 终检否决权：VETO → 退回修复或否决出局

编排（orchestrate.graph StateGraph，串行主链 + 定点回环）::

    wenxin_draft → shiyi_enrich → qingyan_polish → jinghu_check ─┬─ pass → xueyi_emotion
                                └── blocking ──(预算内)→ wenxin_repair
    wenxin_repair → jinghu_check            （定点回环：修复稿直接回查验位）
    xueyi_emotion → dieyu_polish → shouzhuo_final ─┬─ pass  → ship（法定代理锁下落盘）
                                                   └─ veto ─(预算内)→ wenxin_repair
                                                   └─ veto ─(预算尽)→ vetoed_out

组织纪律（org 层）：
- T0：七人全部注册在 workload/crew_registry.yaml（B-sector，delegated_by=einstein），
      未注册成员构建即拒绝；跨实体协作消息对方必须已注册。
- T1：终稿落盘前经写锁（锁署名 = 法定代理人 einstein）。
- 代理：所有 crew 成员的对外事件经 ProxyScope 由主 Agent 代行署名（org.proxy.*）。
- T2：任务事件全程走 bus.events_bus.EventBus，JSONL append-only 持久化。

真实 LLM 端到端跑法：``python3 workload/run_crew_demo.py``（providers_demo 同款约定，
离线冒烟在 smoke.py 用 EchoBackend 保持确定性）。
"""

from __future__ import annotations

import json
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # einstein-harness root

from core.agent import Agent, AgentSpec, ModelBackend
from core.events import EventLog
from core.loop import AgentLoop, GateDecision
from orchestrate.graph import END, CheckpointStore, StateGraph

from bus.events_bus import EventBus
from org.locks import LockManager
from org.proxy import ProxyScope
from org.registry import EntityRegistry, RegistryError

CREW_DIR = Path(__file__).resolve().parent
CREW_REGISTRY = CREW_DIR / "crew_registry.yaml"

#: 成员定义：(id, 名号, 职责)——职责写进 AgentSpec.instructions
CREW_MEMBERS: tuple[tuple[str, str, str], ...] = (
    ("wenxin", "文心", "主创写手：起草与修复产品文案"),
    ("shiyi", "拾遗", "素材拾遗：事实核查与素材补充批注"),
    ("qingyan", "青砚", "润色砚台：文字修辞润色"),
    ("jinghu", "镜湖", "质量查验：照出事实与表达问题"),
    ("xueyi", "雪衣", "受众共情：情感温度与受众视角"),
    ("dieyu", "叠玉", "亮点打磨：视觉化与记忆点"),
    ("shouzhuo", "守拙", "终检守门：大巧若拙，握终检否决权"),
)

MAX_REPAIRS_DEFAULT = 2     # 定点回环预算（查验 blocking + 守拙 veto 共用）
VERDICT_PASS = "VERDICT: PASS"
VERDICT_BLOCK = "VERDICT: BLOCKING"
VERDICT_VETO = "VERDICT: VETO"


class CrewError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# 构建：AgentSpec × 7（T0 注册校验在构建时完成）
# ---------------------------------------------------------------------------

def _member_instructions(mid: str, role: str, brief_hint: str) -> str:
    common = "你以纯文本工作，不使用任何工具。输出精炼中文，不要输出与职责无关的客套。"
    spec = {
        "wenxin": (
            "你是写作天团主创「文心」。根据产品简介直接写出成品文案："
            "准确、有画面感、不堆形容词。只输出文案正文，不要解释。"
        ),
        "shiyi": (
            "你是写作天团「拾遗」，负责事实核查与素材补充。审读文案，"
            "逐条列出：事实存疑点、可补的关键素材/数字/证据。每条一行，"
            "以 `- ` 开头；若无可补充，输出一行「拾遗：无补充」。"
        ),
        "qingyan": (
            "你是写作天团「青砚」，负责润色。整合拾遗批注对文案润色："
            "修语病、调节奏、去陈词。直接输出润色后的完整文案，不要解释。"
        ),
        "jinghu": (
            "你是写作天团「镜湖」，质量查验位（镜子照问题）。审读文案与批注，"
            "检查：事实错误、夸大承诺、逻辑断裂、语病。最后一行必须是：\n"
            f"{VERDICT_PASS}（可放行）或 {VERDICT_BLOCK}（有必须修复的问题）。"
            "有 BLOCKING 时，在之前逐条列出问题（以 `- ` 开头）。"
        ),
        "xueyi": (
            "你是写作天团「雪衣」，受众共情位。从目标受众视角审读文案："
            "情感温度、代入感、行动驱动力。输出 2-3 条批注，每条以 `- ` 开头。"
        ),
        "dieyu": (
            "你是写作天团「叠玉」，亮点打磨位。为文案提出视觉化与记忆点建议："
            "金句提炼、排版节奏、可配的画面意象。输出 2-3 条批注，每条以 `- ` 开头。"
        ),
        "shouzhuo": (
            "你是写作天团「守拙」，终检守门（大巧若拙）。以最终交付标准审读文案："
            "事实、承诺、表达、受众四个维度。最后一行必须是：\n"
            f"{VERDICT_PASS}（放行交付）或 {VERDICT_VETO}（否决，退回重写）。"
            "VETO 时在之前说明否决理由（以 `- ` 开头）。你有一票否决权，请慎用。"
        ),
    }
    return f"{spec[mid]}\n{common}"


@dataclass
class CrewRun:
    """一次天团运行的产物聚合（模块清单→单次交付）。"""

    run_id: str
    run_dir: Path
    status: str = ""                # done | vetoed | blocked | error
    final_copy: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)
    repair_log: list[dict[str, Any]] = field(default_factory=list)
    supersteps: int = 0
    checkpoint_id: str = ""
    stopped_reason: str = ""


class WritingCrew:
    """写作天团：7 AgentSpec + graph 编排 + org 纪律 + bus 事件流转。"""

    def __init__(
        self,
        backend: ModelBackend,
        registry_path: str | Path = CREW_REGISTRY,
        run_dir: str | Path = "",
        max_repairs: int = MAX_REPAIRS_DEFAULT,
        gate=None,
        llm_timeout: int = 120,
        llm_retries: int = 3,
    ) -> None:
        self.registry = EntityRegistry.load(registry_path)   # T0：加载即校验
        crew_ids = {mid for mid, _, _ in CREW_MEMBERS}
        sector_ids = {e.id for e in self.registry.by_form("B-sector")}
        missing = sorted(crew_ids - sector_ids)
        if missing:
            raise CrewError(f"T0: 成员未注册（B-sector）或注册表为空，拒绝构建天团: {missing}")
        if self.registry.resolve_proxy("wenxin").id != "einstein":
            raise CrewError("天团成员的法定代理人必须是主 Agent einstein")
        self.backend = backend
        self.max_repairs = max_repairs
        self.gate = gate
        run_id = f"crew-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        self.run_dir = Path(run_dir) if run_dir else CREW_DIR / "runs" / run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.bus = EventBus(self.run_dir / "crew-events.jsonl")   # T2 事件总线
        self.locks = LockManager(path=self.run_dir / "locks")     # T1 写锁（harness 沙箱内）
        self.agents: dict[str, Agent] = {}
        for mid, name, role in CREW_MEMBERS:
            self.agents[mid] = Agent(
                spec=AgentSpec(name=f"{name}·{role}", instructions=_member_instructions(mid, name, role),
                               max_steps=2),
                backend=_tune_backend(backend, timeout=llm_timeout, retries=llm_retries),
                toolbox=Toolbox_empty(),   # 纯文本职责，零工具
                workspace=str(self.run_dir),
            )
        self._calls: dict[str, int] = {mid: 0 for mid, _, _ in CREW_MEMBERS}

    # ------------------------------------------------------------ 成员调用
    def _call(self, mid: str, stage: str, prompt: str, seq_hint: str) -> str:
        """以 kernel（AgentLoop+EventLog）驱动一名成员：轨迹落 JSONL，事件上总线。"""
        agent = self.agents[mid]
        self._calls[mid] += 1
        log = EventLog(self.run_dir / f"{seq_hint}-{mid}-{stage}.jsonl")
        loop = AgentLoop(agent, log, gate=self.gate or (lambda a, g, c: GateDecision(verdict="allow")))
        res = loop.run(prompt)
        if res.stopped_reason == "paused_ask":
            raise CrewError(f"{mid} 在 {stage} 阶段被守门挂起（ASK）——天团不支持半途审批")
        self.bus.publish(
            "workload.crew.node",
            {"member": mid, "stage": stage, "steps": res.steps, "usage": res.usage},
            sender=mid,
        )
        return res.final_text.strip()

    def _emit_trace(self, state_delta: dict[str, Any], member: str, stage: str, note: str) -> list[dict]:
        rec = {"member": member, "stage": stage, "note": note, "ts": time.time()}
        return [rec]   # 本节点新增记录；已有链由 graph 的 append reducer 累积，不在此拼接

    # ------------------------------------------------------------ 图节点
    def _n_draft(self, state, ctx):
        copy = self._call("wenxin", "draft",
                          f"产品简介：{state['brief']}\n\n请写一段约100字的产品文案。",
                          "01")
        (self.run_dir / "01-初稿.md").write_text(copy, encoding="utf-8")
        return {"copy": copy, "stage": "初稿(文心)",
                "events": self._emit_trace({}, "wenxin", "draft", "初稿完成")}

    def _n_enrich(self, state, ctx):
        notes = self._call("shiyi", "enrich",
                           f"产品简介：{state['brief']}\n\n待审文案：\n{state['copy']}", "02")
        (self.run_dir / "02-拾遗批注.md").write_text(notes, encoding="utf-8")
        return {"notes_facts": notes, "stage": "拾遗批注",
                "events": self._emit_trace({}, "shiyi", "enrich", "事实核查+素材批注")}

    def _n_polish(self, state, ctx):
        copy = self._call("qingyan", "polish",
                          f"产品简介：{state['brief']}\n\n当前文案：\n{state['copy']}\n\n"
                          f"拾遗批注：\n{state['notes_facts']}", "03")
        (self.run_dir / "03-润色稿.md").write_text(copy, encoding="utf-8")
        # 润色步把「拾遗：无补充」这类哨兵行也过滤掉，防止污染下游拷贝
        cleaned = "\n".join(ln for ln in copy.splitlines()
                            if not ln.strip().startswith(("拾遗：", "（无）"))).strip()
        return {"copy": cleaned or copy, "stage": "润色稿(青砚)",
                "events": self._emit_trace({}, "qingyan", "polish", "润色完成")}

    def _n_check(self, state, ctx):
        if not state.get("copy", "").strip():
            raise CrewError("graph 状态异常：文案为空（上游节点未正确写入 copy）")
        report = self._call("jinghu", "check",
                            f"产品简介：{state['brief']}\n\n待检文案：\n{state['copy']}\n\n"
                            f"拾遗批注：\n{state.get('notes_facts', '（无）')}", "04")
        blocking = VERDICT_BLOCK in report
        tag = f"查验{'BLOCKING' if blocking else 'PASS'}"
        (self.run_dir / f"04-查验报告{'-blocking' if blocking else ''}.md").write_text(report, encoding="utf-8")
        self.bus.publish("workload.crew.verdict",
                         {"gate": "jinghu", "verdict": "blocking" if blocking else "pass"},
                         sender="jinghu")
        return {"check_report": report, "check_blocking": blocking, "stage": f"查验({tag})",
                "events": self._emit_trace({}, "jinghu", "check", tag)}

    def _n_repair(self, state, ctx):
        issues = state.get("check_report") or state.get("final_report") or ""
        copy = self._call("wenxin", "repair",
                          f"产品简介：{state['brief']}\n\n你的文案被查验/终检打回，问题清单：\n{issues}\n\n"
                          f"原文案：\n{state['copy']}\n\n请针对问题逐条修复，输出修复后的完整文案。",
                          f"R{state.get('repairs', 0) + 1}")
        (self.run_dir / f"R{state.get('repairs', 0) + 1}-修复稿.md").write_text(copy, encoding="utf-8")
        rec = {"round": state.get("repairs", 0) + 1,
               "trigger": "veto" if state.get("final_report") else "blocking"}
        # repair_log 走 append reducer：delta 只返回本节点新增记录（全量回带会被二次追加）
        return {"copy": copy, "repairs": state.get("repairs", 0) + 1,
                "final_report": "", "check_report": "", "stage": f"修复稿R{rec['round']}(文心)",
                "repair_log": [rec],
                "events": self._emit_trace({}, "wenxin", "repair", f"定点回环修复 R{rec['round']}")}

    def _n_emotion(self, state, ctx):
        notes = self._call("xueyi", "emotion",
                           f"产品简介：{state['brief']}\n\n待审文案：\n{state['copy']}", "05")
        (self.run_dir / "05-情感批注.md").write_text(notes, encoding="utf-8")
        return {"notes_emotion": notes, "stage": "情感批注(雪衣)",
                "events": self._emit_trace({}, "xueyi", "emotion", "受众共情批注")}

    def _n_visual(self, state, ctx):
        notes = self._call("dieyu", "visual",
                           f"产品简介：{state['brief']}\n\n待审文案：\n{state['copy']}", "06")
        (self.run_dir / "06-视觉批注.md").write_text(notes, encoding="utf-8")
        return {"notes_visual": notes, "stage": "视觉批注(叠玉)",
                "events": self._emit_trace({}, "dieyu", "visual", "亮点/视觉批注")}

    def _n_final(self, state, ctx):
        if not state.get("copy", "").strip():
            raise CrewError("graph 状态异常：终检时文案为空（上游节点未正确写入 copy）")
        report = self._call("shouzhuo", "final",
                            f"产品简介：{state['brief']}\n\n终检文案：\n{state['copy']}", "07")
        veto = VERDICT_VETO in report
        tag = "VETO" if veto else "PASS"
        (self.run_dir / f"07-终检报告{'-veto' if veto else ''}.md").write_text(report, encoding="utf-8")
        self.bus.publish("workload.crew.verdict",
                         {"gate": "shouzhuo", "verdict": "veto" if veto else "pass"},
                         sender="shouzhuo")
        return {"final_report": report, "final_veto": veto, "stage": f"终检({tag})",
                "events": self._emit_trace({}, "shouzhuo", "final", tag)}

    def _n_ship(self, state, ctx):
        """交付：法定代理纪律——sector 不持锁，主 Agent 代行锁后落盘终稿。"""
        with ProxyScope(self.registry, "shouzhuo", bus=self.bus, locks=self.locks) as ps:
            with ps.locked("crew-final-copy", reason="天团终稿落盘", duration_min=2):
                final = self.run_dir / "final-copy.md"
                header = (f"# 终稿（写作天团 · Einstein-Harness）\n\n"
                          f"- 任务：{state['brief']}\n- 修复轮次：{state.get('repairs', 0)}\n\n"
                          f"---\n\n{state['copy']}\n")
                final.write_text(header, encoding="utf-8")
        return {"status": "done", "final_copy": state["copy"], "stage": "交付(final-copy.md)",
                "events": self._emit_trace({}, "shouzhuo", "ship", "终稿已锁下盘")}

    def _n_giveup(self, state, ctx):
        self.bus.publish("workload.crew.giveup", {"gate": "jinghu",
                       "repairs": state.get("repairs", 0)}, sender="jinghu")
        return {"status": "blocked", "stage": "查验反复BLOCKING，修复预算耗尽",
                "events": self._emit_trace({}, "jinghu", "giveup", "预算尽，任务受阻")}

    def _n_vetoed(self, state, ctx):
        self.bus.publish("workload.crew.vetoed", {"gate": "shouzhuo",
                       "repairs": state.get("repairs", 0)}, sender="shouzhuo")
        return {"status": "vetoed", "stage": "终检否决出局（守拙一票否决，预算尽）",
                "events": self._emit_trace({}, "shouzhuo", "vetoed", "否决出局")}

    # ------------------------------------------------------------ 路由
    def _r_after_check(self, state) -> str:
        if not state.get("check_blocking"):
            return "xueyi_emotion"
        return "wenxin_repair" if state.get("repairs", 0) < self.max_repairs else "giveup_check"

    def _r_after_final(self, state) -> str:
        if not state.get("final_veto"):
            return "ship"
        return "wenxin_repair" if state.get("repairs", 0) < self.max_repairs else "vetoed_out"

    # ------------------------------------------------------------ 组装+运行
    def build_graph(self) -> StateGraph:
        g = StateGraph(reducers={"events": "append", "repair_log": "append"})
        g.add_node("wenxin_draft", self._n_draft)
        g.add_node("shiyi_enrich", self._n_enrich)
        g.add_node("qingyan_polish", self._n_polish)
        g.add_node("jinghu_check", self._n_check)
        g.add_node("wenxin_repair", self._n_repair)
        g.add_node("xueyi_emotion", self._n_emotion)
        g.add_node("dieyu_polish", self._n_visual)
        g.add_node("shouzhuo_final", self._n_final)
        g.add_node("ship", self._n_ship)
        g.add_node("giveup_check", self._n_giveup)
        g.add_node("vetoed_out", self._n_vetoed)
        g.set_entry("wenxin_draft")
        g.add_edge("wenxin_draft", "shiyi_enrich")
        g.add_edge("shiyi_enrich", "qingyan_polish")
        g.add_edge("qingyan_polish", "jinghu_check")
        g.add_edge("wenxin_repair", "jinghu_check")            # 定点回环
        g.add_edge("xueyi_emotion", "dieyu_polish")
        g.add_edge("dieyu_polish", "shouzhuo_final")
        g.add_conditional_edge("jinghu_check", self._r_after_check)
        g.add_conditional_edge("shouzhuo_final", self._r_after_final)
        return g

    def run(self, brief: str) -> CrewRun:
        g = self.build_graph()
        store = CheckpointStore(self.run_dir / "checkpoints.jsonl")
        result = g.run(
            {"brief": brief, "copy": "", "repairs": 0, "status": "", "final_copy": "",
             "notes_facts": "", "notes_emotion": "", "notes_visual": "",
             "check_report": "", "final_report": "", "check_blocking": False, "final_veto": False,
             "events": [], "repair_log": [], "stage": ""},
            store, ctx={"crew_run_id": self.run_dir.name}, max_supersteps=8 + self.max_repairs * 5 + 4,
        )
        st = result.final_state
        self.bus.publish("workload.crew.done",
                         {"status": st.get("status") or result.stopped_reason,
                          "repairs": st.get("repairs", 0), "supersteps": result.supersteps},
                         sender="einstein")
        return CrewRun(
            run_id=self.run_dir.name, run_dir=self.run_dir,
            status=st.get("status") or ("error" if result.stopped_reason == "error" else "incomplete"),
            final_copy=st.get("final_copy", ""),
            events=st.get("events", []), repair_log=st.get("repair_log", []),
            supersteps=result.supersteps, checkpoint_id=result.checkpoint_id or "",
            stopped_reason=result.stopped_reason,
        )


def _tune_backend(backend: ModelBackend, timeout: int, retries: int) -> ModelBackend:
    """真实后端注入更长超时/重试（GLM 深度思考模式偶发 >60s）；Echo 等离线后端原样返回。"""
    cfg = getattr(backend, "config", None)
    if cfg is not None:
        cfg.timeout = timeout
        cfg.retries = retries
        # 审稿/查验位输出极长（GLM 实测单步 108-400s），硬顶回复长度换确定性
        cfg.max_tokens = 1500
    return backend


def Toolbox_empty():
    """纯文本成员零工具箱（include_tools=() 语义是「全量」，所以这里用空 Toolbox）。"""
    from core.tools import Toolbox
    return Toolbox()


def main() -> int:
    """真实 LLM 迷你任务：写一段100字产品文案（跑法与 providers_demo 同约定）。"""
    from providers.zai_backend import make_zai_backend

    crew = WritingCrew(backend=make_zai_backend())
    brief = ("产品：Einstein-Harness——全球首个「组织化」AI 智能体运行框架，"
             "把 26 个事业部、257 个智能体实体编成一支协作军队，写锁互斥、事件流转、法定代理。")
    run = crew.run(brief)
    print(f"run: {run.run_id}\nstatus: {run.status}  supersteps: {run.supersteps}  repairs: {len(run.repair_log)}")
    print("--- 终稿 ---")
    print(run.final_copy or "（无终稿：任务被否决/受阻）")
    print(f"\n轨迹目录: {run.run_dir}")
    return 0 if run.status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
