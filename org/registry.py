"""org.registry — L4 组织层：实体注册表（collab-v2 T0 注册法则的 harness 侧对接）。

设计文档 v1.4 L4：多形态实体注册表 · 法定代理 · 外部注册表协议对接。

职责（只读对接，不写回 registry 目录（默认仓库内 examples/registry/，可用环境变量 EH_REGISTRY_DIR 覆盖） 既有文件）：
- 加载 A/B（agents.yaml）、C（acp-endpoints.yaml）、D（services.yaml）三种注册表
- 归一化为统一实体模型 Entity：id / name / form（A-resident|B-sector|C-acp|D-launchd）
- 提供查询：按形态 / 按部门 / 法定代理解析（sector → 主 Agent）
- 校验器：注册法则 T0——未注册实体不允许写共享资源（get / require_registered）

零框架代码复制：解析逻辑为本仓库自有实现；YAML 文件仍是 collab 的单一事实源。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

# collab-v2 四形态（协议原文：A 常驻 / B sector / C ACP HTTP / D launchd）
FORM_A = "A-resident"
FORM_B = "B-sector"
FORM_C = "C-acp"
FORM_D = "D-launchd"
KNOWN_FORMS = {FORM_A, FORM_B, FORM_C, FORM_D}

#: B 形态 sector Agent 的法定代理人（collab-v2：主 Agent 代行锁管理/错误处理/对外协作）
DEFAULT_PROXY = "einstein"

_DEFAULT_REGISTRY_DIR = os.path.join(os.path.dirname(__file__), "..", "examples", "registry")


@dataclass(frozen=True)
class Entity:
    """注册表里的一个智能体实体（四形态统一视图）。"""

    id: str
    name: str
    form: str                       # A-resident | B-sector | C-acp | D-launchd
    dept: str = ""
    runtime: str = ""
    delegated_by: str = ""          # B 形态的调度方（=法定代理人）
    capabilities: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def proxy(self) -> str:
        """法定代理人：sector Agent → delegated_by（默认主 Agent）；其余形态是自己。"""
        if self.form == FORM_B:
            return self.delegated_by or DEFAULT_PROXY
        return self.id

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "form": self.form, "dept": self.dept,
            "runtime": self.runtime, "delegated_by": self.delegated_by,
            "proxy": self.proxy, "capabilities": self.capabilities[:120],
        }


class RegistryError(RuntimeError):
    pass


class EntityRegistry:
    """registry 目录（默认仓库内 examples/registry/，可用环境变量 EH_REGISTRY_DIR 覆盖） 的只读归一化视图。

    现实数据：同一实体可能同时以多形态注册（如 demo_emotion 既有 B-sector 条目
    又有 C-acp 端点条目），因此 ``id → [Entity]`` 按 form 去重共存；
    查询默认取主条目（A/B 形态优先于 C/D——部门归属/代理关系都在 A/B 条目上）。

    用法::

        reg = EntityRegistry.load()             # 真实注册表
        reg = EntityRegistry.load(path=tmpdir)  # 冒烟用夹具目录
        ent = reg.require_registered("demo_writer")   # T0 校验
    """

    def __init__(self, entities: list[Entity], source_dir: str | Path) -> None:
        self._by_id: dict[str, list[Entity]] = {}
        self.source_dir = Path(source_dir)
        for e in entities:
            forms = [x.form for x in self._by_id.setdefault(e.id, [])]
            if e.form in forms:
                raise RegistryError(f"duplicate entity id+form: {e.id} [{e.form}]")
            self._by_id[e.id].append(e)

    # ------------------------------------------------------------- loading
    @classmethod
    def load(cls, path: str | Path = _DEFAULT_REGISTRY_DIR) -> "EntityRegistry":
        """加载注册表：``path`` 可以是 registry 目录（含三份 YAML）或直接一份 YAML 文件
        （workload 等子域用单文件注册表，如 crew_registry.yaml）。缺失的文件按空表处理。"""
        path = Path(path)
        entities: list[Entity] = []
        if path.is_file():
            entities.extend(cls._load_agents_yaml(path))
            reg = cls(entities, path.parent)
            # 子域单文件注册表：delegated_by 指向的主注册表实体（如 einstein）自动并入，
            # 否则法代解析会对主 Agent 误报 T0 未注册。
            try:
                main = EntityRegistry.load()
                for eid in {e.delegated_by for e in entities if e.delegated_by}:
                    m = main.get(eid)
                    if m and reg.get(eid) is None:
                        reg._by_id[eid] = [m]
            except RegistryError:
                pass
            return reg
        if (path / "agents.yaml").exists():
            entities.extend(cls._load_agents_yaml(path / "agents.yaml"))
        if (path / "acp-endpoints.yaml").exists():
            entities.extend(cls._load_endpoints_yaml(path / "acp-endpoints.yaml"))
        if (path / "services.yaml").exists():
            entities.extend(cls._load_services_yaml(path / "services.yaml"))
        return cls(entities, path)

    @staticmethod
    def _strip_comment_header(raw: dict[str, Any]) -> dict[str, Any]:
        """collab 的 YAML 用 '# 注释' 首行（解析为 null 键），剥掉。"""
        return {k: v for k, v in raw.items() if k is not None}

    @classmethod
    def _load_agents_yaml(cls, p: Path) -> list[Entity]:
        data = cls._strip_comment_header(yaml.safe_load(p.read_text(encoding="utf-8")) or {})
        out: list[Entity] = []
        for row in data.get("agents") or []:
            form_raw = str(row.get("form", "")).strip()
            form = form_raw if form_raw in (FORM_A, FORM_B) else cls._guess_agent_form(row)
            out.append(Entity(
                id=str(row.get("id", "")).strip(),
                name=str(row.get("name", "")).strip(),
                form=form,
                dept=str(row.get("dept", "")).strip(),
                runtime=str(row.get("runtime", "")).strip(),
                delegated_by=str(row.get("delegated_by", "")).strip(),
                capabilities=str(row.get("capabilities", "")).strip(),
                extra={k: v for k, v in row.items() if k not in
                       {"id", "name", "form", "dept", "runtime", "delegated_by", "capabilities"}},
            ))
        return out

    @staticmethod
    def _guess_agent_form(row: dict[str, Any]) -> str:
        """agents.yaml 里 form 字段缺失/变体时的兜底归类。"""
        f = str(row.get("form", "")).lower()
        if "resident" in f or row.get("runtime"):
            return FORM_A
        if "sector" in f:
            return FORM_B
        # 有 dept 的默认按 sector（collab-v2：B 形态 181 个具名 Agent）
        return FORM_B if row.get("dept") else FORM_A

    @classmethod
    def _load_endpoints_yaml(cls, p: Path) -> list[Entity]:
        data = cls._strip_comment_header(yaml.safe_load(p.read_text(encoding="utf-8")) or {})
        out: list[Entity] = []
        for row in data.get("endpoints") or []:
            out.append(Entity(
                id=str(row.get("id", "")).strip(),
                name=str(row.get("name", "")).strip(),
                form=FORM_C,
                dept=str(row.get("dept", "")).strip(),
                capabilities=str(row.get("capabilities", row.get("role", ""))).strip(),
                extra={k: v for k, v in row.items() if k not in
                       {"id", "name", "dept", "capabilities", "role"}},
            ))
        return out

    @classmethod
    def _load_services_yaml(cls, p: Path) -> list[Entity]:
        data = cls._strip_comment_header(yaml.safe_load(p.read_text(encoding="utf-8")) or {})
        out: list[Entity] = []
        for row in data.get("services") or []:
            label = str(row.get("label", "")).strip()
            # launchd label → 实体 id：ai.einsteinos.elsa-api → elsa-api
            eid = label.split(".", 2)[-1] if "." in label else label
            out.append(Entity(
                id=eid, name=label, form=FORM_D,
                runtime="launchd",
                extra={k: v for k, v in row.items() if k != "label"},
            ))
        return out

    _FORM_PRIORITY = {FORM_A: 0, FORM_B: 1, FORM_C: 2, FORM_D: 3}

    # ------------------------------------------------------------- queries
    def __contains__(self, eid: str) -> bool:
        return eid in self._by_id

    def __len__(self) -> int:
        """实体数（按 id 去重；多形态注册算一个实体）。"""
        return len(self._by_id)

    def total_entries(self) -> int:
        """注册条目总数（collab-v2 口径：约 257 = 各形态条目累加）。"""
        return sum(len(v) for v in self._by_id.values())

    def get(self, eid: str) -> Optional[Entity]:
        """主条目：同 id 多形态时取 A/B 优先（含部门与代理关系）。"""
        entries = self._by_id.get(eid)
        if not entries:
            return None
        return sorted(entries, key=lambda e: self._FORM_PRIORITY.get(e.form, 9))[0]

    def get_in_form(self, eid: str, form: str) -> Optional[Entity]:
        for e in self._by_id.get(eid, []):
            if e.form == form:
                return e
        return None

    def require_registered(self, eid: str) -> Entity:
        """T0 注册法则：未注册 = 不允许写共享资源 → 抛错。"""
        ent = self.get(eid)
        if ent is None:
            raise RegistryError(
                f"entity '{eid}' not registered in {self.source_dir} — T0: 未注册实体不允许写共享资源"
            )
        return ent

    def by_form(self, form: str) -> list[Entity]:
        return [e for entries in self._by_id.values() for e in entries if e.form == form]

    def by_dept(self, dept: str) -> list[Entity]:
        return [e for entries in self._by_id.values()
                for e in entries if dept in e.dept]

    def resolve_proxy(self, eid: str) -> Entity:
        """法定代理解析：B 形态 → delegated_by 指向的实体（默认 einstein）。

        collab-v2 B 形态纪律：主 Agent 是 sector Agent 的法定代理人，
        对外协作、错误处理、锁管理全部代行。
        """
        ent = self.require_registered(eid)
        if ent.form != FORM_B:
            return ent
        pid = ent.delegated_by or DEFAULT_PROXY
        if pid == ent.id:
            raise RegistryError(f"entity '{eid}' cannot be its own proxy")
        return self.require_registered(pid)

    def forms_summary(self) -> dict[str, int]:
        """各形态条目数（条目口径，同 id 多形态分别计数）。"""
        out = {f: 0 for f in KNOWN_FORMS}
        for entries in self._by_id.values():
            for e in entries:
                out[e.form] = out.get(e.form, 0) + 1
        return out
