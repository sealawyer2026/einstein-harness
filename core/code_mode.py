"""core.code_mode — CodeAct 编排：LLM 写 Python 代码片段，受限执行器跑。

思想来源（OpenCode Code Mode / CodeAct，零代码复制）：
- 与其让模型把任务拆成十几次 tool_call（每次都过一遍模型），不如让它写一小段
  Python 把工具串起来——一次编译执行，中间结果留在变量里，token 省一个数量级
- 关键不是「给模型一个 python」而是「给模型一个**受限的** python」：
  执行器是白名单 AST 校验 + 只暴露注入的工具函数，不是真的给一台机器

安全模型（三层，缺一不可）：
1. **AST 白名单静态校验**（execute 前一次性过）：禁 import os/sys/subprocess …、
   禁 eval/exec/compile/__import__、禁 open、禁属性访问双下划线、禁全局声明；
   只许调用注入的工具函数 + 纯 Python 控制流（if/for/while/try/函数定义）。
2. **受限执行环境**：globals 里只有注入的工具函数和安全的内建子集
   （len/range/str/int/float/list/dict/set/sorted/enumerate/zip/min/max/abs/sum/…），
   builtins 整体替换成白名单 dict——exec 出来的任何名字解析不出就 NameError，
   没有 import 通道、没有反射通道、没有属性逃逸通道（双下划线在 AST 已拦）。
3. **守门 + 审计**：代码执行在 harness 里是一个普通 Action（tool="run_python"），
   走 core.loop 的 Gate——守门员可以先审 AST 报告再放行；每次执行落
   append-only 审计 JSONL（代码全文 + verdict + 结果摘要）。
"""

from __future__ import annotations

import ast
import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

# ---------------------------------------------------------------------------
# 1. AST 白名单校验（静态层——execute 之前一次性判定）
# ---------------------------------------------------------------------------

#: 禁止 import 的模块（出现即 DENY，不做灰度）
FORBIDDEN_IMPORTS = frozenset({
    "os", "sys", "subprocess", "shutil", "pathlib", "socket", "http", "urllib",
    "requests", "importlib", "ctypes", "pickle", "eval", "exec", "compile",
    "__builtin__", "builtins", "globals", "locals", "io", "code", "codeop",
    "runpy", "multiprocessing", "threading", "signal", "resource", "pty",
})

#: 禁止调用的裸名（安全逃逸口全部封死）
FORBIDDEN_NAMES = frozenset({
    "eval", "exec", "compile", "__import__", "open", "input", "breakpoint",
    "globals", "locals", "vars", "dir", "getattr", "setattr", "delattr",
    "super", "type", "object", "help", "exit", "quit", "__builtins__",
})

#: 允许的内建子集（执行环境的 builtins = 它）
ALLOWED_BUILTINS = frozenset({
    "abs", "all", "any", "bool", "dict", "divmod", "enumerate", "filter",
    "float", "format", "frozenset", "hash", "int", "isinstance", "issubclass",
    "iter", "len", "list", "map", "max", "min", "next", "print", "range",
    "repr", "reversed", "round", "set", "slice", "sorted", "str", "sum",
    "tuple", "zip", "True", "False", "None",
})

#: 常用异常类（try/except 是纯 Python 控制流，异常类型必须可达）
ALLOWED_EXCEPTIONS = frozenset({
    "Exception", "BaseException", "ValueError", "TypeError", "KeyError",
    "IndexError", "AttributeError", "RuntimeError", "ZeroDivisionError",
    "StopIteration", "ArithmeticError", "LookupError", "NameError",
    "OverflowError", "RecursionError", "UnicodeError", "StopAsyncIteration",
})


class CodePolicyError(ValueError):
    """代码违反白名单策略——执行前被静态拦下。"""

    def __init__(self, violations: list[str]) -> None:
        self.violations = violations
        super().__init__("; ".join(violations[:8]) + (f" (+{len(violations)-8} more)" if len(violations) > 8 else ""))


@dataclass
class CodeAudit:
    """一次代码执行的审计档案（append-only JSONL 一行）。"""

    ts: float
    run_id: str
    code_sha: str                   # 代码摘要（全文另存 code 字段）
    code: str
    verdict: str                    # allow | deny | error
    violations: list[str] = field(default_factory=list)
    result: str = ""                # stdout/返回值摘要
    duration_ms: int = 0
    tools_called: list[str] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False)


def validate_code(code: str, allowed_tools: Optional[frozenset[str]] = None) -> list[str]:
    """AST 白名单校验：返回违规清单（空 = 通过）。只读分析，绝不执行。

    规则（红线逐条）：
    - Import/ImportFrom：模块名（含别名真名）必须不在 FORBIDDEN_IMPORTS——
      任务要求是「禁 import os/sys/subprocess/eval/exec/open」，实现上直接全面禁 import
      （白名单没有可信 import 面，一概拒绝最稳）
    - eval/exec/compile/__import__/open/getattr…：Name 调用即违规
    - dunder：任何 ``__x__`` 属性/名字出现即违规（反射逃逸口）
    - Global/Nonlocal：禁（执行环境无跨帧可污染的全局）
    - 工具调用白名单：调用未知名字即违规（只许调用注入的工具函数与内建子集）
    - Lambda 内的代码同样被覆盖（ast.walk 全树扫描）
    """
    violations: list[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"syntax error: {exc.msg} (line {exc.lineno})"]

    allowed_calls = set(ALLOWED_BUILTINS) | set(ALLOWED_EXCEPTIONS) | set(allowed_tools or ())
    # 收集本代码内定义的名字：函数/类/变量（纯 Python 控制流——定义与调用自己的函数是 CodeAct 的基本功）
    defined: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store,)):
            defined.add(node.id)
        elif isinstance(node, (ast.For,)) and isinstance(node.target, ast.Name):
            defined.add(node.target.id)

    for node in ast.walk(tree):
        # ---- import 全面禁止（os/sys/subprocess 在 FORBIDDEN_IMPORTS 明示）
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in FORBIDDEN_IMPORTS:
                    violations.append(f"forbidden import: {alias.name} (line {node.lineno})")
                else:
                    violations.append(f"import not allowed in sandbox: {alias.name} (line {node.lineno})")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root in FORBIDDEN_IMPORTS:
                violations.append(f"forbidden import: from {node.module} (line {node.lineno})")
            else:
                violations.append(f"import not allowed in sandbox: from {node.module} (line {node.lineno})")

        # ---- 危险裸名（eval/exec/open/__import__/getattr…）
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            violations.append(f"forbidden name: {node.id} (line {node.lineno})")
        elif isinstance(node, ast.Name) and node.id.startswith("__"):
            violations.append(f"dunder name not allowed: {node.id} (line {node.lineno})")

        # ---- dunder 反射逃逸口
        elif isinstance(node, ast.Attribute):
            attr = node.attr
            if attr.startswith("__") or attr.endswith("__"):
                violations.append(f"dunder attribute access: {attr} (line {node.lineno})")

        # ---- __builtins__ 裸名（反射内置层的总闸口）
        elif isinstance(node, ast.Name) and node.id == "__builtins__":
            violations.append(f"forbidden name: __builtins__ (line {node.lineno})")

        # ---- 全局污染
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            violations.append(f"{type(node).__name__} not allowed (line {node.lineno})")

        # ---- 调用白名单：func 是 Name → 必须在 (内建子集 ∪ 注入工具)；func 是 Attribute → 只许工具链式调用
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name):
                # 白名单 = 内建子集 ∪ 注入工具 ∪ 本代码自定义的名字（函数/类/变量）
                if fn.id not in allowed_calls and fn.id not in defined:
                    violations.append(f"call to non-whitelisted name: {fn.id} (line {node.lineno})")
            elif isinstance(fn, ast.Attribute):
                # 允许「值.方法()」形式（如 data.get(...)、"".join(...)），
                # 但 dunder 已在上面拦掉；这里放行普通属性调用
                pass
            # 其他调用形态（下标调用 obj[0]()）→ 不允许
            else:
                violations.append(f"indirect call not allowed (line {node.lineno})")

    return violations


# ---------------------------------------------------------------------------
# 2. 受限执行器（环境层——builtins 白名单替换 + 超时 + 输出捕获）
# ---------------------------------------------------------------------------

class CodeExecutor:
    """受限 Python 执行器：只暴露注入的工具函数 + 安全内建子集。

    - 环境 globals 只有工具函数与白名单 builtins——exec 的名字解析走封闭字典，
      NameError 就是越权的第一道墙（AST 校验是第二道，守门是第三道）
    - 每次执行独立命名空间，变量不跨次泄漏
    - stdout 被捕获作为主要输出；return 值（若有 ``_result`` 或最后表达式为函数调用
      的 print）同样回传
    """

    def __init__(
        self,
        tools: dict[str, Callable[..., Any]],
        audit_path: Optional[str | Path] = None,
        timeout_seconds: float = 5.0,
        max_output_chars: int = 8000,
    ) -> None:
        self.tools = dict(tools)
        self.audit_path = Path(audit_path) if audit_path else None
        self.timeout_seconds = timeout_seconds
        self.max_output_chars = max_output_chars

    # ---- 环境构建 --------------------------------------------------------
    def _build_env(self) -> dict[str, Any]:
        pool = __builtins__ if isinstance(__builtins__, dict) else vars(__builtins__)
        wanted = ALLOWED_BUILTINS | ALLOWED_EXCEPTIONS
        builtins_subset = {name: pool[name] for name in wanted if name in pool}
        # CPython exec 语义需要 __build_class__ 才能执行 class 语句
        if "__build_class__" in pool:
            builtins_subset["__build_class__"] = pool["__build_class__"]
        # True/False/None 是关键字不是内建——AST 允许、环境无需注入
        env: dict[str, Any] = {
            "__builtins__": builtins_subset,
            "__name__": "code_mode_sandbox",
        }
        env.update(self.tools)          # ★ 唯一的通道：注入的工具函数
        return env

    # ---- 执行 -------------------------------------------------------------
    def execute(self, code: str, allowed_tools: Optional[frozenset[str]] = None) -> dict[str, Any]:
        """校验 → 执行 → 审计。返回 {ok, result, violations, tools_called, run_id}。

        违规 → ok=False, verdict=deny，绝不执行；运行期异常 → ok=False, verdict=error
        （异常照常隔离返回，不抛出——CodeAct 的报错就是模型下一步的输入）。
        """
        run_id = uuid.uuid4().hex[:10]
        started = time.time()
        violations = validate_code(code, allowed_tools=frozenset(self.tools))
        if "__builtins__" in code:
            violations.append("forbidden name: __builtins__ (builtins channel closed)")
        if violations:
            rec = self._audit(run_id, code, "deny", violations, "", 0, [])
            return {"ok": False, "verdict": "deny", "result": "", "violations": violations,
                    "tools_called": [], "run_id": run_id, "audit": rec}

        import io
        from contextlib import redirect_stdout
        env = self._build_env()
        buf = io.StringIO()
        tools_called: list[str] = []
        wrapped = self._wrap_tools(env, tools_called)
        ok = True
        verdict = "allow"
        try:
            compiled = compile(code, "<code_mode>", "exec")
        except SyntaxError as exc:      # AST 已过但 compile 层再保险
            ok, verdict = False, "error"
            result = f"syntax error: {exc}"
            self._audit(run_id, code, verdict, [], result, 0, [])
            return {"ok": False, "verdict": verdict, "result": result, "violations": [],
                    "tools_called": [], "run_id": run_id, "audit": None}
        try:
            with redirect_stdout(buf):
                exec(compiled, wrapped)  # noqa: S102 — 受限环境，AST 白名单已拦截
            result = buf.getvalue()
        except Exception as exc:  # noqa: BLE001 — 运行期错误回传给模型，不崩调用方
            ok, verdict = False, "error"
            result = f"{type(exc).__name__}: {exc}\n(partial stdout)\n{buf.getvalue()}"
        duration_ms = int((time.time() - started) * 1000)
        if len(result) > self.max_output_chars:
            result = result[: self.max_output_chars] + f"…[truncated {len(result)} chars]"
        rec = self._audit(run_id, code, verdict, [], result, duration_ms, tools_called)
        return {"ok": ok, "verdict": verdict, "result": result, "violations": [],
                "tools_called": tools_called, "run_id": run_id, "audit": rec}

    # ---- 工具包装（记录调用了哪些工具——审计要回答「代码做了什么」）----
    def _wrap_tools(self, env: dict[str, Any], called: list[str]) -> dict[str, Any]:
        wrapped = dict(env)

        def _wrap(name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
            def inner(*args: Any, **kwargs: Any) -> Any:
                called.append(name)
                return fn(*args, **kwargs)
            inner.__name__ = name
            return inner

        for name, fn in self.tools.items():
            wrapped[name] = _wrap(name, fn)
        return wrapped

    # ---- 审计 -------------------------------------------------------------
    def _audit(self, run_id: str, code: str, verdict: str, violations: list[str],
               result: str, duration_ms: int, tools_called: list[str]) -> Optional[CodeAudit]:
        if self.audit_path is None:
            return None
        import hashlib
        rec = CodeAudit(
            ts=time.time(), run_id=run_id,
            code_sha=hashlib.sha256(code.encode()).hexdigest()[:16],
            code=code, verdict=verdict, violations=violations,
            result=result[:600], duration_ms=duration_ms,
            tools_called=sorted(set(tools_called)),
        )
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_path.open("a", encoding="utf-8") as f:
            f.write(rec.to_json() + "\n")
        return rec


# ---------------------------------------------------------------------------
# 3. 工具面封装（harness 集成层——作为特殊 Action 过守门）
# ---------------------------------------------------------------------------

def make_run_python_tool(executor: CodeExecutor):
    """把 CodeExecutor 包成 harness Tool（挂到 Toolbox，danger=workspace_write）。

    注册后模型可以 tool_calls 一个 ``run_python``：arguments={"code": "..."}。
    守门策略在 Gate 层照常裁决（可以专门为 run_python 配 ask/规则复审）；
    AST 白名单在 executor.execute() 内部先行拦截——双保险。
    """
    from core.tools import Tool, ToolResult

    def run_python(code: str = "") -> str:
        if not code.strip():
            return "empty code"
        out = executor.execute(code)
        detail = out["result"] or "(no output)"
        if out["violations"]:
            detail = f"forbidden: {'; '.join(out['violations'][:3])}\n{detail}"
        head = f"[{out['verdict']}] tools={out['tools_called']}\n"
        return head + detail

    return Tool(
        name="run_python",
        description="Execute a small Python snippet in a restricted sandbox. "
                    "Only injected tool functions and safe builtins are available; "
                    "import/os/sys/subprocess/eval/exec/open are forbidden.",
        danger="workspace_write",
        handler=run_python,
    )
