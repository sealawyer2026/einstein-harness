# PyPI 发布步骤（老板 3 分钟操作）

1. 注册/登录 https://pypi.org （用 sealawyer2026 或任意邮箱）
2. 账号设置 → API tokens → Add token：scope 选「Entire account」，复制 token（pypi- 开头）
3. 终端执行：
   ```
   pip install twine
   twine upload dist/* -u __token__ -p <粘贴token>
   ```
4. 完成。全球用户即可 `pip install einstein-harness`

（或把 token 发我，我来执行。token 只传一次，用后可吊销。）
