# interfaces/packaging — pip 打包（name=einstein-harness, CLI=eh）

pyproject.toml 在本目录；**从仓库根构建**（sdist 需要包目录平铺）：

```bash
cd <仓库根>/interfaces/packaging
python3 -m build --outdir dist .            # 若 build 模块缺失: pip3 install build
# 或开发装验证:
python3 -m venv /tmp/eh-venv && /tmp/eh-venv/bin/pip install -e . 
/tmp/eh-venv/bin/eh --version && /tmp/eh-venv/bin/eh dashboard --tasks /tmp/none.jsonl
```

打包决策记录（ADR 式）：
- name=`einstein-harness`，version 跟 VERSION/__init__ 单一事实源同步 bump。
- entry_points 只挂一个 `eh = interfaces.cli:main`（serve/run/dashboard/install-bundle 四子命令）。
- dependencies 仅 pyyaml；providers 的真模型走标准库 urllib，web/acp 全标准库 → pip 包零重依赖。
- packages 显式列出仓库全部子包（含 interfaces 五大件），不用 auto-discovery（避免 bench/tests 误收）。
- 红线遵守：不复制任何框架代码；包内只含自研代码。
