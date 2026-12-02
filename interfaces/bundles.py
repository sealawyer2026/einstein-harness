"""interfaces.bundles — Bundle 插件体系：Bundle→Profile→Patch→Overlay 四级叠加（DSH 思想开源化）。

设计要点（吸收思想，零框架代码）：
- **四级叠加，顺序确定**：Bundle（能力分发单元：工具/技能/AgentSpec 打包）→
  Profile（权限/参数预设：read_only / workspace_write / danger）→
  Patch（环境补丁：对已解析配置做显式字段覆盖）→
  Overlay（最后覆盖：本地开发者 override，最高优先级）。
- **插件 = apply(ctx) 注册工具/技能/AgentSpec**：ctx 是 BundleContext
  （toolbox + skills + agents 三个注册面），注册去重可配置。
- **确定性合并**：同层内按 ``priority`` 然后按名称排序（无字典序抖动）；
  跨层按 Bundle→Profile→Patch→Overlay 固定序；every merge 产出合并审计单
  （merged_from 记录每层贡献者），配置可审计可重放。

Bundle 文件形态：目录含 bundle.yaml + 可选 py 模块（tools.py 自带 handler）。
"""

from __future__ import annotations

import importlib.util
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

from core.agent import AgentSpec
from core.tools import Tool, Toolbox


class BundleError(RuntimeError):
    """Bundle 结构/加载/合并错误（显式报错，不静默跳过）。"""


# ---------------------------------------------------------------- 数据模型

LAYER_ORDER = ("bundle", "profile", "patch", "overlay")   # 低 → 高（后者覆盖前者）


@dataclass
class LayerSpec:
    """单层配置：来自 bundle.yaml / profile.yaml / patch.yaml / overlay.yaml。"""

    layer: str
    name: str
    priority: int = 0
    #: profile 层：权限档位；patch/overlay 层：显式覆盖键值
    settings: dict[str, Any] = field(default_factory=dict)
    #: bundle 层：能力清单
    provides_tools: list[str] = field(default_factory=list)      # 工具名（tools.py 内注册）
    provides_skills: list[str] = field(default_factory=list)
    provides_agents: list[AgentSpec] = field(default_factory=list)
    #: patch/overlay 层允许的显式覆盖（如 instructions、gate_policy、max_steps、工具增删）
    overrides: dict[str, Any] = field(default_factory=dict)
    source: str = ""                                             # 文件路径（审计用）

    def sort_key(self) -> tuple[int, str]:
        return (self.priority, self.name)


@dataclass
class Bundle:
    """一个能力分发单元（bundle.yaml + 可选 tools.py）。"""

    name: str
    version: str = "0.0.1"
    description: str = ""
    priority: int = 0
    dir: Optional[Path] = None
    bundle_layer: Optional[LayerSpec] = None
    profile_layer: Optional[LayerSpec] = None
    patch_layer: Optional[LayerSpec] = None
    overlay_layer: Optional[LayerSpec] = None
    extra_layers: list[LayerSpec] = field(default_factory=list)  # 目录里的 patch/overlay 文件
    tools_module: Optional[Any] = None                           # tools.py 模块对象

    def all_layers(self) -> list[LayerSpec]:
        """按 Bundle→Profile→Patch→Overlay 确定序展开（含 overlay 内嵌文件层）。"""
        out: list[LayerSpec] = []
        for layer_name in LAYER_ORDER:
            spec = getattr(self, f"{layer_name}_layer")
            if spec is not None:
                out.append(spec)
        for spec in self.extra_layers:
            out.append(spec)
        # 同层内：priority 降序（大者先注册），再按名称字典序稳定排序
        bundle_layers = [s for s in out if s.layer == "bundle"]
        other = [s for s in out if s.layer != "bundle"]
        bundle_layers.sort(key=lambda s: s.sort_key())
        out = bundle_layers + other
        return out


# ---------------------------------------------------------------- 注册上下文

@dataclass
class BundleContext:
    """apply(ctx) 的三个注册面：工具 / 技能 / AgentSpec（DSH 插件契约的落点）。"""

    toolbox: Toolbox
    skills: dict[str, str]                       # name → 描述/说明文本
    agents: dict[str, AgentSpec]
    on_duplicate: str = "raise"                  # raise | skip | replace
    registered: list[str] = field(default_factory=list)   # 审计：谁注册了什么

    def register_tool(self, tool: Tool) -> None:
        if self.toolbox.has(tool.name):
            if self.on_duplicate == "raise":
                raise BundleError(f"duplicate tool registration: {tool.name}")
            if self.on_duplicate == "skip":
                return
        if not self.toolbox.has(tool.name) or self.on_duplicate == "replace":
            if self.toolbox.has(tool.name):
                # replace：先移除旧条目（Toolbox.register 拒绝重名）
                self.toolbox._tools.pop(tool.name, None)  # noqa: SLF001 — replace 契约
            self.toolbox.register(tool)
        self.registered.append(f"tool:{tool.name}")

    def register_skill(self, name: str, description: str) -> None:
        if name in self.skills:
            if self.on_duplicate == "raise":
                raise BundleError(f"duplicate skill registration: {name}")
            if self.on_duplicate == "skip":
                return
        self.skills[name] = description
        self.registered.append(f"skill:{name}")

    def register_agent(self, spec: AgentSpec) -> None:
        if spec.name in self.agents:
            if self.on_duplicate == "raise":
                raise BundleError(f"duplicate agent registration: {spec.name}")
            if self.on_duplicate == "skip":
                return
        self.agents[spec.name] = spec
        self.registered.append(f"agent:{spec.name}")


#: 插件形态：任何带 apply(ctx) 的可调用/模块函数
PluginApply = Callable[[BundleContext], None]


# ---------------------------------------------------------------- 加载器

def _parse_layer(doc: dict[str, Any], layer: str, source: str) -> LayerSpec:
    """yaml dict → LayerSpec（字段宽松但类型严格）。"""
    if not isinstance(doc, dict):
        raise BundleError(f"{source}: {layer} layer must be a mapping")
    settings = doc.get("settings") or {}
    overrides = doc.get("overrides") or {}
    agents: list[AgentSpec] = []
    for a in doc.get("agents") or []:
        agents.append(AgentSpec(
            name=str(a.get("name", "")),
            instructions=str(a.get("instructions", "")),
            include_tools=tuple(a.get("include_tools") or ()),
            exclude_tools=tuple(a.get("exclude_tools") or ()),
            gate_policy=str(a.get("gate_policy", "allow_all")),
            max_steps=int(a.get("max_steps", 12)),
        ))
    return LayerSpec(
        layer=layer,
        name=str(doc.get("name") or Path(source).stem),
        priority=int(doc.get("priority", 0)),
        settings=dict(settings),
        provides_tools=[str(t) for t in doc.get("provides_tools") or []],
        provides_skills=[str(s) for s in doc.get("provides_skills") or []],
        provides_agents=agents,
        overrides=dict(overrides),
        source=source,
    )


class BundleLoader:
    """从目录加载 Bundle：bundle.yaml 必需，profile/patch/overlay.yaml 可选，tools.py 可选。"""

    def load(self, path: str | Path) -> Bundle:
        d = Path(path)
        if not d.is_dir():
            raise BundleError(f"bundle dir not found: {d}")
        yml = d / "bundle.yaml"
        if not yml.exists():
            yml = d / "bundle.yml"
        if not yml.exists():
            raise BundleError(f"bundle.yaml missing in {d}")
        try:
            doc = yaml.safe_load(yml.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise BundleError(f"bundle.yaml parse error in {d}: {exc}") from exc
        if not isinstance(doc, dict):
            raise BundleError(f"bundle.yaml must be a mapping: {yml}")
        bundle = Bundle(
            name=str(doc.get("name") or d.name),
            version=str(doc.get("version", "0.0.1")),
            description=str(doc.get("description", "")),
            priority=int(doc.get("priority", 0)),
            dir=d,
        )
        # 内嵌层字段（bundle.yaml 里的 profile/patch/overlay 键）
        for layer in LAYER_ORDER:
            if layer == "bundle":
                bundle.bundle_layer = _parse_layer(dict(doc, name=bundle.name, priority=bundle.priority),
                                                   "bundle", str(yml))
            elif doc.get(layer) is not None:
                setattr(bundle, f"{layer}_layer",
                        _parse_layer(dict(doc[layer], name=str(doc[layer].get("name", bundle.name))),
                                     layer, str(yml)))
        # 独立层文件（patch.yaml / overlay.yaml — patch/overlay 常单独放）
        for fname, layer in (("patch.yaml", "patch"), ("overlay.yaml", "overlay"),
                             ("patch.yml", "patch"), ("overlay.yml", "overlay")):
            fp = d / fname
            if fp.exists():
                try:
                    ldoc = yaml.safe_load(fp.read_text(encoding="utf-8")) or {}
                except yaml.YAMLError as exc:
                    raise BundleError(f"{fname} parse error: {exc}") from exc
                spec = _parse_layer(ldoc, layer, str(fp))
                if layer == "patch" and bundle.patch_layer is None:
                    bundle.patch_layer = spec
                elif layer == "overlay" and bundle.overlay_layer is None:
                    bundle.overlay_layer = spec
                else:
                    bundle.extra_layers.append(spec)
        # tools.py 插件模块（可选）
        tools_py = d / "tools.py"
        if tools_py.exists():
            bundle.tools_module = self._load_module(tools_py)
        return bundle

    @staticmethod
    def _load_module(py: Path) -> Any:
        spec = importlib.util.spec_from_file_location(f"eh_bundle_{py.parent.name}", py)
        if spec is None or spec.loader is None:
            raise BundleError(f"cannot import bundle module: {py}")
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
        except Exception as exc:  # noqa: BLE001
            raise BundleError(f"bundle tools.py failed: {py}: {exc}") from exc
        if not hasattr(mod, "apply"):
            raise BundleError(f"bundle tools.py must define apply(ctx): {py}")
        return mod


# ---------------------------------------------------------------- 注册表与合并

@dataclass
class ResolvedConfig:
    """四级叠加后的确定结果：配置 + 合并审计单（每层贡献者可追溯）。"""

    settings: dict[str, Any] = field(default_factory=dict)
    instructions: str = ""
    gate_policy: str = "allow_all"
    max_steps: int = 12
    tools: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    agents: dict[str, AgentSpec] = field(default_factory=dict)
    merged_from: list[str] = field(default_factory=list)     # 审计单：layer:name 按合并序
    tool_add: list[str] = field(default_factory=list)
    tool_remove: list[str] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps({
            "settings": self.settings, "instructions": self.instructions,
            "gate_policy": self.gate_policy, "max_steps": self.max_steps,
            "tools": self.tools, "skills": self.skills,
            "agents": sorted(self.agents), "merged_from": self.merged_from,
            "tool_add": self.tool_add, "tool_remove": self.tool_remove,
        }, ensure_ascii=False, indent=2)


class BundleRegistry:
    """Bundle 注册表：确定性合并（同层 priority+name，跨层固定序）。"""

    def __init__(self, loader: Optional[BundleLoader] = None,
                 on_duplicate: str = "raise") -> None:
        self.loader = loader or BundleLoader()
        self.bundles: dict[str, Bundle] = {}
        self.on_duplicate = on_duplicate

    # ------------------------------------------------------------ 注册
    def add_bundle(self, bundle: Bundle) -> None:
        if bundle.name in self.bundles:
            if self.on_duplicate == "raise":
                raise BundleError(f"duplicate bundle: {bundle.name}")
            if self.on_duplicate == "skip":
                return
        self.bundles[bundle.name] = bundle

    def add_dir(self, path: str | Path) -> int:
        """把一个目录下的全部 bundle 子目录收编（每个含 bundle.yaml 的子目录算一个）。"""
        d = Path(path)
        if not d.is_dir():
            raise BundleError(f"bundle dir not found: {d}")
        n = 0
        for child in sorted(d.iterdir()):
            if child.is_dir() and ((child / "bundle.yaml").exists() or (child / "bundle.yml").exists()):
                self.add_bundle(self.loader.load(child))
                n += 1
        return n

    # ------------------------------------------------------------ 合并
    def resolve(self) -> ResolvedConfig:
        """确定性四级叠加：Bundle→Profile→Patch→Overlay，产出配置+审计单。"""
        if not self.bundles:
            raise BundleError("registry is empty — nothing to resolve")
        rc = ResolvedConfig()
        # 全局展开顺序：bundle 层按 priority+name；每 bundle 内部层按固定序
        ordered = sorted(self.bundles.values(), key=lambda b: (-b.priority, b.name))
        # 第一遍：bundle 层（能力注册顺序）
        bundle_ctx_seeds: list[tuple[Bundle, LayerSpec]] = []
        for b in ordered:
            if b.bundle_layer is not None:
                bundle_ctx_seeds.append((b, b.bundle_layer))
                rc.merged_from.append(f"bundle:{b.name}#{b.bundle_layer.name}")
        # settings 合并（profile → patch → overlay 覆盖 bundle.settings）
        for b in ordered:
            for spec in b.all_layers():
                if spec.layer == "bundle":
                    rc.settings.update(spec.settings)
                elif spec.layer == "profile":
                    rc.settings.update(spec.settings)
                    tier = spec.settings.get("tier") or spec.settings.get("permission")
                    if tier:
                        rc.gate_policy = str(tier)
                    rc.merged_from.append(f"profile:{b.name}#{spec.name}")
                elif spec.layer == "patch":
                    rc.settings.update(spec.settings)
                    rc._apply_overrides(spec.overrides, f"patch:{b.name}#{spec.name}")  # type: ignore[attr-defined]
                elif spec.layer == "overlay":
                    rc.settings.update(spec.settings)
                    rc._apply_overrides(spec.overrides, f"overlay:{b.name}#{spec.name}")  # type: ignore[attr-defined]
            # patch/overlay 的工具增删清单
            for spec in b.all_layers():
                if spec.layer in ("patch", "overlay"):
                    rc.tool_add.extend([str(t) for t in spec.overrides.get("tool_add") or []])
                    rc.tool_remove.extend([str(t) for t in spec.overrides.get("tool_remove") or []])
        # bundle 层能力清单聚合
        for b, spec in bundle_ctx_seeds:
            rc.tools.extend(spec.provides_tools)
            rc.skills.extend(spec.provides_skills)
            for a in spec.provides_agents:
                rc.agents[a.name] = a
        # 去重保持序
        rc.tools = list(dict.fromkeys(rc.tools))
        rc.skills = list(dict.fromkeys(rc.skills))
        rc.tool_add = list(dict.fromkeys(rc.tool_add))
        rc.tool_remove = list(dict.fromkeys(rc.tool_remove))
        return rc

    # ------------------------------------------------------------ 应用
    def apply(self, toolbox: Optional[Toolbox] = None, on_duplicate: Optional[str] = None,
              plugin_dir: Optional[str | Path] = None) -> tuple[ResolvedConfig, BundleContext]:
        """resolve + 把 bundle 能力真正注册进 ctx（tools.py 的 apply 插件全执行）。"""
        rc = self.resolve()
        ctx = BundleContext(
            toolbox=toolbox or Toolbox(),
            skills={},
            agents=dict(rc.agents),
            on_duplicate=on_duplicate or self.on_duplicate,
        )
        for b in sorted(self.bundles.values(), key=lambda x: (-x.priority, x.name)):
            if b.tools_module is not None:
                apply_fn: PluginApply = b.tools_module.apply
                apply_fn(ctx)
                rc.merged_from.append(f"plugin:{b.name}")
            # bundle 层 provides_skills：插件 apply 已注册的（同名）不重报，只补声明未注册的
            for skill_name in (b.bundle_layer.provides_skills if b.bundle_layer else []):
                if skill_name in ctx.skills:
                    continue
                desc = ""
                if b.tools_module is not None and hasattr(b.tools_module, "SKILL_DESCRIPTIONS"):
                    desc = str(b.tools_module.SKILL_DESCRIPTIONS.get(skill_name, ""))
                ctx.register_skill(skill_name, desc or f"skill from bundle {b.name}")
        # patch/overlay 的 tool_add 落到 tools 清单
        for t in rc.tool_add:
            if t not in rc.tools:
                rc.tools.append(t)
        rc.tools = [t for t in rc.tools if t not in rc.tool_remove]
        rc.skills = list(ctx.skills)
        return rc, ctx


def _apply_overrides(self: ResolvedConfig, overrides: dict[str, Any], source: str) -> None:
    """patch/overlay 显式覆盖（白名单字段，未知键进 settings 不进核心字段）。"""
    allowed = {"instructions", "gate_policy", "max_steps"}
    hit = False
    for k, v in overrides.items():
        if k in allowed:
            setattr(self, k, int(v) if k == "max_steps" else str(v))
            hit = True
        else:
            self.settings[k] = v
    if hit:
        self.merged_from.append(source)


# 给 ResolvedConfig 挂方法（dataclass 内聚性 vs 可读性：方法定义放文件尾保持模型干净）
ResolvedConfig._apply_overrides = _apply_overrides  # type: ignore[attr-defined]
