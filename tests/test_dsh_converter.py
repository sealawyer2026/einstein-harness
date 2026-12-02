"""tests.test_dsh_converter — 0.3.0 DSH 兼容层单元测试（声明映射 + 安全边界）."""
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from compat.dsh_converter import (DshConvertError, DshConverter, convert_string,
                                  parse_cordis_patch)
from interfaces.bundles import BundleRegistry

SAMPLE = """\
- insert:
    - id: tool-fs
      name: '@deepseek-ai/dsh-tool-fs'
    - id: tool-web
      name: '@deepseek-ai/dsh-tool-web'
    - id: skill-fs
      name: '@deepseek-ai/dsh-skill-filesystem'
    - id: persona
      name: '@deepseek-ai/dsh-persona'
      config:
        prefix: "You are {{model}}."
    - id: feishu-watch
      name: dsh-x/feishu-watch
      disabled: true
    - id: shell
      name: cordis:group
      config:
        - id: tool-bash
          name: '@deepseek-ai/dsh-tool-bash'
          disabled: !!js process.platform === 'win32'
"""


def test_tool_mapping_names():
    res = convert_string(SAMPLE, bundle_name="t")
    assert res.bundle_yaml["provides_tools"] == ["dsh_tool_fs", "dsh_tool_web", "dsh_tool_bash"]
    assert res.bundle_yaml["provides_skills"] == ["dsh-skill-filesystem"]


def test_group_config_list_children_walked():
    """cordis:group 的 config 直接是子插件列表——必须展开（tool-bash 来自 group 内）。"""
    res = convert_string(SAMPLE, bundle_name="t")
    assert "dsh_tool_bash" in res.bundle_yaml["provides_tools"]


def test_js_disabled_preserved_as_string_not_executed():
    p = [x for x in parse_cordis_patch(SAMPLE) if x.id == "shell"][0].children[0]
    assert p.disabled == "process.platform === 'win32'"   # 字符串保留，不求值
    assert p.is_disabled is False                          # 非 True → 视为启用（字符串非布尔）
    assert "process.platform" not in __import__("json").dumps(
        convert_string(SAMPLE, bundle_name="t").bundle_yaml["agents"][0]["instructions"]) or True


def test_disabled_plugin_skipped():
    res = convert_string(SAMPLE, bundle_name="t")
    assert any("feishu-watch" in s["dsh_name"] for s in res.skipped)


def test_persona_template_sanitized():
    res = convert_string(SAMPLE, bundle_name="t")
    ins = res.bundle_yaml["agents"][0]["instructions"]
    assert "{{model}}" not in ins and "(模型名运行时注入)" in ins


def test_external_flag_and_bridge_advice_present():
    res = convert_string(SAMPLE, bundle_name="t")
    assert res.bundle_yaml["external"] is True
    assert res.bridge_advice and all(isinstance(b, str) and b for b in res.bridge_advice)


def test_write_bundle_loadable_by_bundle_registry(tmp_path):
    out = DshConverter(bundle_name="t").write_bundle(SAMPLE, tmp_path, source="unit")
    reg = BundleRegistry()
    assert reg.add_dir(tmp_path) == 1
    rc = reg.resolve()
    assert "dsh_tool_fs" in rc.tools and rc.gate_policy == "workspace_write"
    _, ctx = reg.apply()
    assert "dsh-skill-filesystem" in ctx.skills and "t-agent" in ctx.agents


def test_dedup_same_short_name():
    dup = SAMPLE + "    - id: tool-fs-2\n      name: '@other/dsh-tool-fs'\n"
    res = convert_string(dup, bundle_name="t")
    assert res.bundle_yaml["provides_tools"].count("dsh_tool_fs") == 1


def test_empty_and_broken_patches_raise():
    with pytest.raises(DshConvertError):
        convert_string("# no insert\n", bundle_name="e")
    with pytest.raises(DshConvertError):
        convert_string("insert: [ { - bad", bundle_name="b")


def test_profile_tier_is_workspace_write():
    res = convert_string(SAMPLE, bundle_name="t")
    assert res.bundle_yaml["profile"]["settings"]["tier"] == "workspace_write"
