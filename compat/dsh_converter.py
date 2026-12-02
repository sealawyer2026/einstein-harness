"""compat.dsh_converter — DSH cordis.patch.yml → Einstein-Harness bundle 骨架转换器.

DSH（扣子 Superagent）的插件挂载形态是 cordis.patch.yml：一层 ``insert`` 列表，
每个条目 {id, name, config, disabled}；插件可在 config.plugins 里嵌套子插件，
name 形如 ``@scope/pkg`` 或 ``dsh-x/child``；部分值是 JS 表达式（``!!js ...`` tag）。

转换原则（红线：零框架代码复制，只做声明层映射）：
- **声明层 → 可装 bundle**：DSH 插件声明映射为 EH bundle.yaml（Bundle→Profile 两级），
  用 :meth:`interfaces.bundles.BundleRegistry.add_dir` 直接可装、可 resolve、可 apply。
- **逻辑层 → external 标注**：DSH 的 TS 逻辑不翻译不复制——bundle.yaml 里以
  ``external: true`` 标注，tools.py 只生成「MCP 桥接建议」注释桩（不执行），
  待人工按 ``BRIDGE.md`` 的建议逐个接 MCP server 或 EH 原生工具。
- **JS 值容错**：``!!js`` tag 一律降级为字符串原样保留（不执行任何 JS）。

分类映射（按 DSH 插件名启发式，产出 EH 能力清单）：
- ``tool-*`` / ``@…/dsh-tool-*``      → provides_tools（external，附 MCP 桥接建议）
- ``skill-*`` / ``@…/dsh-skill-*``    → provides_skills
- ``persona`` / ``agent-instructions`` → agents（instructions 聚合）
- 其余（github-watch / feishu-watch …） → 外部集成插件 → MCP 桥接建议单列

产出物（write_bundle）：
    <out>/<bundle_name>/bundle.yaml      # 声明层：可装（BundleLoader 直接加载）
    <out>/<bundle_name>/external_logic.md  # 逻辑层标注：待人工 + MCP 桥接建议
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml


class DshConvertError(RuntimeError):
    """cordis.patch.yml 解析/转换错误（显式报错，不静默）。"""


# ---------------------------------------------------------------- 容错 YAML

__all__ = ["DshConverter", "DshConvertError", "convert_file", "convert_string", "parse_cordis_patch"]


class _TolerantLoader(yaml.SafeLoader):
    """容忍 DSH 补丁里的 JS tag（!!js / 自定义 tag）——一律降级为字符串，绝不执行。"""


def _unknown_tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_mapping(node)


_TolerantLoader.add_multi_constructor("tag:yaml.org,2002:js", _unknown_tag)
_TolerantLoader.add_multi_constructor("!", _unknown_tag)


# ---------------------------------------------------------------- 数据模型

@dataclass
class DshPlugin:
    """cordis.patch.yml 里的一个插件条目（含嵌套子插件）。"""

    id: str
    name: str
    disabled: Any = None              # True / False / "process.platform === …"(JS 串)
    config: dict[str, Any] = field(default_factory=dict)
    children: list["DshPlugin"] = field(default_factory=list)
    depth: int = 0

    @property
    def is_disabled(self) -> bool:
        return self.disabled is True or str(self.disabled).strip() == "true"

    @property
    def kind(self) -> str:
        """启发式分类：tool / skill / persona / integration / group。"""
        n = f"{self.id} {self.name}".lower()
        if "cordis:group" in self.name:
            return "group"
        if "tool" in n:
            return "tool"
        if "skill" in n:
            return "skill"
        if "persona" in n or "agent-instructions" in n or "time-context" in n:
            return "persona"
        return "integration"

    def short_name(self) -> str:
        """@scope/pkg → pkg；dsh-x/child → child（EH 名字用短名）。"""
        n = self.name.split("/")[-1]
        if n.startswith("@"):
            n = n[1:]
        return n

    def eh_name(self) -> str:
        """EH 侧规范名：短名剥 dsh- 前缀 + 非法字符转下划线（tool-fs → fs → tool_fs）。"""
        short = self.short_name()
        stem = re.sub(r"^dsh-", "", short.lower())          # dsh-tool-fs → tool-fs
        return re.sub(r"[^a-z0-9_]", "_", stem)


@dataclass
class DshConvertResult:
    """转换结果：声明层（bundle.yaml 文档）+ 逻辑层（external 标注与桥接建议）。"""

    source: str
    bundle_name: str
    bundle_yaml: dict[str, Any]
    external: list[dict[str, Any]]          # 逻辑层标注单
    bridge_advice: list[dict[str, Any]]     # MCP 桥接建议单
    skipped: list[dict[str, str]]           # disabled/无法映射的条目及原因

    def external_markdown(self) -> str:
        """external_logic.md 全文（逻辑层待人工 + MCP 桥接建议）。"""
        lines = [
            f"# {self.bundle_name} — DSH 逻辑层标注（待人工，零代码复制）",
            "",
            f"> 来源：`{self.source}` · 转换器只映射声明层；TS 逻辑一律 `external: true`，",
            "> 不翻译不复制。以下为逐插件桥接建议，人工按建议接入 MCP server 或 EH 原生工具。",
            "",
            "## external 插件清单",
            "",
        ]
        for e in self.external:
            lines.append(f"- **{e['dsh_name']}** ({e['kind']}) → 建议 EH 落点: `{e['eh_target']}`"
                         + ("（disabled，仅登记）" if e.get("disabled") else ""))
        lines += ["", "## MCP 桥接建议", ""]
        for b in self.bridge_advice:
            lines.append(f"- {b}")
        if self.skipped:
            lines += ["", "## 跳过条目", ""]
            for s in self.skipped:
                lines.append(f"- {s['dsh_name']}: {s['reason']}")
        lines.append("")
        return "\n".join(lines)


# ---------------------------------------------------------------- 解析

def _walk(entries: Any, depth: int = 0) -> list[DshPlugin]:
    out: list[DshPlugin] = []
    if not isinstance(entries, list):
        return out
    for e in entries:
        if not isinstance(e, dict):
            continue
        cfg = e.get("config")
        cfg = cfg if isinstance(cfg, dict) else {}
        kids = cfg.get("plugins") if isinstance(cfg.get("plugins"), list) else []
        if not kids and isinstance(e.get("config"), list):
            kids = e["config"]   # cordis:group 形态：config 直接是子插件列表
        p = DshPlugin(
            id=str(e.get("id", "")),
            name=str(e.get("name", e.get("id", ""))),
            disabled=e.get("disabled"),
            config=cfg,
            children=_walk(kids, depth + 1),
            depth=depth,
        )
        out.append(p)
    return out


def parse_cordis_patch(text: str, source: str = "<string>") -> list[DshPlugin]:
    """cordis.patch.yml 文本 → 顶层插件树（容忍 !!js tag，永不执行）。"""
    try:
        doc = yaml.load(text, Loader=_TolerantLoader)
    except yaml.YAMLError as exc:
        raise DshConvertError(f"{source}: cordis patch YAML parse error: {exc}") from exc
    if isinstance(doc, dict):
        entries = doc.get("insert") or []
    elif isinstance(doc, list):
        # 容错：有的补丁直接是 insert 列表本身
        entries = doc[0].get("insert") if doc and isinstance(doc[0], dict) else doc
    else:
        raise DshConvertError(f"{source}: cordis patch must be a mapping with 'insert' or a list")
    return _walk(entries)


# ---------------------------------------------------------------- 转换

def _flatten(plugins: list[DshPlugin]) -> list[DshPlugin]:
    out: list[DshPlugin] = []
    for p in plugins:
        out.append(p)
        out.extend(_flatten(p.children))
    return out


_MCP_BRIDGE_HINTS = {
    "fs": "EH 原生：core.tools read_file/write_file 已覆盖；跨进程需求接 MCP server-filesystem（mcptools/server_registry.yaml）",
    "web": "接 MCP fetch server（uvx mcp-server-fetch）或 EH browser 子代理（只读抓页）",
    "todo": "EH 原生：任务档案 TaskBoard（cockpit.dashboard）+ schedule 调度器",
    "jobs": "EH 原生：orchestrate.parallel Send 并行池 + schedule cron",
    "subagent": "EH 原生：orchestrate.modes agents-as-tools 子任务委托",
    "compaction": "EH 原生：session.compaction 无损压缩协议（零删除📎锚点，勿桥接有损实现）",
    "sandbox": "EH 原生：sandbox_docker Docker 沙箱 provider（不可用诚实降级 Process）",
    "github": "接 MCP github server（npx @modelcontextprotocol/server-github）+ 守门三档",
    "feishu": "EH channels.feishu_channel（0.3.0 已内建 webhook 通道，勿重复桥接）",
    "shell": "EH 原生：core.tools run_cmd + guard SAFE_COMMAND_HEADS（勿绕过守门）",
}


def _bridge_advice(p: DshPlugin) -> str:
    n = f"{p.id} {p.name}".lower()
    for key, advice in _MCP_BRIDGE_HINTS.items():
        if key in n:
            return advice
    return "人工评估：声明已登记；逻辑接 MCP server（在 mcptools/server_registry.yaml 声明，加载≠放行）或 EH 原生等价物"


def _agent_instructions(plugins: list[DshPlugin]) -> str:
    parts: list[str] = []
    for p in plugins:
        if p.kind == "persona" and not p.is_disabled:
            cfg = p.config or {}
            prefix = str(cfg.get("prefix") or "").strip()
            if prefix and "{{model}}" in prefix:
                prefix = prefix.replace("{{model}}", "(模型名运行时注入)")
            if prefix:
                parts.append(prefix)
    return "\n".join(parts)


class DshConverter:
    """cordis.patch.yml → EH bundle 骨架（声明层可装，逻辑层 external 待人工）。"""

    def __init__(self, bundle_name: str = "dsh-imported") -> None:
        self.bundle_name = bundle_name

    # ------------------------------------------------------------ 主入口
    def convert(self, text: str, source: str = "<string>") -> DshConvertResult:
        plugins = _flatten(parse_cordis_patch(text, source))
        if not plugins:
            raise DshConvertError(f"{source}: no 'insert' entries found — nothing to convert")

        tools: list[str] = []
        skills: list[str] = []
        skipped: list[dict[str, str]] = []
        external: list[dict[str, Any]] = []
        bridge: list[str] = []
        seen: set[str] = set()

        for p in plugins:
            if p.kind == "group":
                continue   # 纯分组容器，无独立逻辑
            short = p.short_name()
            if short in seen:
                continue
            seen.add(short)
            if p.is_disabled:
                skipped.append({"dsh_name": p.name, "reason": "disabled in source patch"})
                continue
            if p.kind == "tool":
                eh_tool = f"dsh_{p.eh_name()}"
                tools.append(eh_tool)
                external.append({"dsh_name": p.name, "kind": "tool",
                                 "eh_target": f"tools.{eh_tool}",
                                 "disabled": False})
                bridge.append(f"{p.name} → EH 工具名 `{eh_tool}`（external）· {_bridge_advice(p)}")
            elif p.kind == "skill":
                skills.append(short)
                external.append({"dsh_name": p.name, "kind": "skill", "eh_target": f"skills.{short}",
                                 "disabled": False})
                bridge.append(f"{p.name} → 技能层映射：EH provides_skills 声明（本文档即实现说明，逻辑待人工沉淀）")
            else:
                external.append({"dsh_name": p.name, "kind": p.kind,
                                 "eh_target": "external (integration)", "disabled": False})
                bridge.append(f"{p.name} → {_bridge_advice(p)}")

        instructions = _agent_instructions(plugins)
        bundle_yaml: dict[str, Any] = {
            "name": self.bundle_name,
            "version": "0.1.0",
            "description": f"Converted from DSH cordis patch ({source}); declaration layer only, TS logic external.",
            "source_format": "dsh-cordis-patch",
            "provides_tools": tools,
            "provides_skills": skills,
            "external": True,   # 整体标注：逻辑层待人工（声明层本身可装可 resolve）
        }
        if instructions:
            bundle_yaml["agents"] = [{
                "name": f"{self.bundle_name}-agent",
                "instructions": instructions,
                "gate_policy": "workspace_write",
            }]
        bundle_yaml["profile"] = {
            "name": f"{self.bundle_name}-profile",
            "settings": {"tier": "workspace_write"},
        }
        return DshConvertResult(source=source, bundle_name=self.bundle_name,
                                bundle_yaml=bundle_yaml, external=external,
                                bridge_advice=bridge, skipped=skipped)

    # ------------------------------------------------------------ 落盘
    def write_bundle(self, text: str, out_dir: str | Path,
                     source: str = "<string>") -> Path:
        """转换并把「可装 bundle 骨架」写入 <out_dir>/<bundle_name>/。

        返回 bundle 目录；目录内 bundle.yaml 可被 interfaces.bundles.BundleRegistry 直接加载。
        """
        res = self.convert(text, source)
        d = Path(out_dir) / self.bundle_name
        d.mkdir(parents=True, exist_ok=True)
        (d / "bundle.yaml").write_text(
            yaml.safe_dump(res.bundle_yaml, allow_unicode=True, sort_keys=False), encoding="utf-8")
        (d / "external_logic.md").write_text(res.external_markdown(), encoding="utf-8")
        return d


def convert_file(path: str | Path, bundle_name: str = "dsh-imported",
                 out_dir: Optional[str | Path] = None) -> DshConvertResult | Path:
    """便捷入口：转换一个 cordis.patch.yml 文件；out_dir 给定时同时落盘。"""
    p = Path(path)
    if not p.exists():
        raise DshConvertError(f"cordis patch not found: {p}")
    text = p.read_text(encoding="utf-8")
    conv = DshConverter(bundle_name=bundle_name)
    res = conv.convert(text, source=str(p))
    if out_dir is not None:
        return conv.write_bundle(text, out_dir, source=str(p))
    return res


def convert_string(text: str, bundle_name: str = "dsh-imported") -> DshConvertResult:
    """便捷入口：转换 cordis.patch.yml 字符串。"""
    return DshConverter(bundle_name=bundle_name).convert(text)
