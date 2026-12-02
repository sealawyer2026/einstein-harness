# compat/ — 格式兼容层（0.3.0）
#
# 把外部生态的声明格式翻译成 Einstein-Harness 原生形态。纪律：
#
# - 只翻译声明，不翻译逻辑：外部框架的代码/逻辑永不复制——转换器只产出
#   EH 声明层骨架（bundle.yaml），逻辑层一律 external=true 标注 + 桥接建议，待人工接入。
# - 容错不执行：外部补丁里的 JS 表达式（!!js tag）一律降级为字符串保留，绝不求值。
#
# dsh_converter — DSH cordis.patch.yml -> EH bundle
#
#     from compat.dsh_converter import convert_file
#     bundle_dir = convert_file("path/to/cordis.patch.yml", bundle_name="my-dsh", out_dir="./bundles")
#     # -> ./bundles/my-dsh/bundle.yaml          声明层：BundleRegistry.add_dir 直接可装
#     # -> ./bundles/my-dsh/external_logic.md    逻辑层：待人工 + MCP 桥接建议

from .dsh_converter import DshConvertError, DshConverter, convert_file, convert_string, parse_cordis_patch

__all__ = ["DshConvertError", "DshConverter", "convert_file", "convert_string", "parse_cordis_patch"]
