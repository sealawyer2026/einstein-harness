# PyPI 发布步骤（老板 3 分钟操作 · 0.3.0 发布就绪包）

## 包文件（已构建 + twine check PASSED + 干净 venv 真装验证）

- `dist/einstein_harness-0.3.0.tar.gz`（sdist）
- `dist/einstein_harness-0.3.0-py3-none-any.whl`（wheel）
- 元数据：description/urls（GitHub 四链）/19 keywords/17 classifiers/MIT license 对齐
  （与仓库 LICENSE 一致，PyPI 审核不再报 license 光杆警告）；channels+compat 已进包。

## 发布步骤

1. 注册/登录 https://pypi.org （用 sealawyer2026 或任意邮箱）
2. 账号设置 → API tokens → Add token：scope 选「Entire account」，复制 token（pypi- 开头）
3. 终端执行：
   ```
   python3 -m pip install --upgrade twine
   python3 -m twine upload dist/* -u __token__ -p <粘贴token>
   ```
4. 完成。全球用户即可 `pip install einstein-harness`，`eh --version` → `eh 0.3.0`

## 可选：Trusted Publishing（免 token，更安全）

PyPI 项目设置 → Publishing → GitHub Actions（owner=sealawyer2026, repo=einstein-harness,
workflow=release.yml）；之后打 tag `v0.3.0` 推 GitHub 即自动发布。需要时说一声我来配 workflow。

（或把 token 发我，我来执行。token 只传一次，用后可吊销。）
