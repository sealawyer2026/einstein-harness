"""Parallel + CodeMode unit tests: Send fan-out / failure isolation / whitelist."""
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrate.parallel import SendParallel, Send, WorkerResult, ParallelResult
from core.code_mode import (
    CodeExecutor, CodePolicyError, validate_code,
    make_run_python_tool, FORBIDDEN_IMPORTS,
)


# ---------------------------------------------------------------- Send fan-out
def test_dynamic_send_count_and_merge():
    tmp = Path(tempfile.mkdtemp())
    pool = SendParallel(tmp / "logs", max_workers=8)

    def scout(args, ctx):
        return {"q": args["q"], "answer": args["q"] * 2}

    pool.register_worker("scout", scout)

    def orchestrator(state, ctx):
        # 运行时决定 worker 数量（N=5）——Send API 动态并行的核心
        return [Send("scout", {"q": i}) for i in range(state["n"])]

    result = pool.run(orchestrator, {"n": 5}, shared_key="findings")
    assert result.n_ok == 5 and len(result.failed) == 0
    assert len(result.shared["findings"]) == 5          # append reducer 汇聚
    assert sorted(o["q"] for o in result.shared["findings"]) == [0, 1, 2, 3, 4]
    # 每个 worker 独立 EventLog
    logs = list((tmp / "logs").glob("*.jsonl"))
    assert len(logs) == 5


def test_budget_cap_rejects_runaway_fanout():
    pool = SendParallel(Path(tempfile.mkdtemp()) / "logs", max_workers=4)
    pool.register_worker("w", lambda a, c: 1)

    def orchestrator(state, ctx):
        return [Send("w", {"i": i}) for i in range(10)]     # 超预算

    with pytest.raises(ValueError, match="budget"):
        pool.run(orchestrator, {}, shared_key="out")


def test_worker_failure_isolation():
    tmp = Path(tempfile.mkdtemp())
    pool = SendParallel(tmp / "logs", max_workers=8)

    def good(args, ctx):
        return "ok"

    def bad(args, ctx):
        raise RuntimeError("worker 炸了")

    def missing(args, ctx):
        return "never called"

    pool.register_worker("good", good)
    pool.register_worker("bad", bad)

    def orchestrator(state, ctx):
        return [Send("bad", {}), Send("good", {}), Send("ghost", {})]

    result = pool.run(orchestrator, {}, shared_key="out")
    assert result.n_ok == 1                              # 好的照常完成
    assert len(result.failed) == 2
    failed_workers = {r.worker for r in result.failed}
    assert failed_workers == {"bad", "ghost"}            # 未知类型也算失败隔离
    assert "worker 炸了" in [r.error for r in result.failed if r.worker == "bad"][0]
    assert result.shared["out"] == ["ok"]                # 汇聚只收成功输出


def test_loop_worker_with_gate_and_private_log():
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.tools import default_toolbox
    from guard.permissions import PermissionPolicy
    from guard.gatekeeper import PolicyGatekeeper

    tmp = Path(tempfile.mkdtemp())
    work = tmp / "ws"; work.mkdir()
    gate = PolicyGatekeeper(PermissionPolicy.workspace_write(str(work)),
                            audit_path=tmp / "audit.jsonl")
    pool = SendParallel(tmp / "logs", max_workers=4, gate=gate)

    def writer_spec(args, ctx):
        backend = EchoBackend([
            {"tool_calls": [{"name": "write_file",
                             "arguments": {"path": str(work / args["fname"]), "content": args["content"]}}]},
            {"text": f"wrote {args['fname']}"},
        ])
        agent = Agent(spec=AgentSpec(name=f"w-{args['fname']}", instructions="write",
                                     include_tools=("write_file",)),
                      backend=backend, toolbox=default_toolbox(), workspace=str(work))
        return {"agent": agent, "user_text": "写文件"}

    pool.register_loop_worker("writer", writer_spec)

    def orchestrator(state, ctx):
        return [Send("writer", {"fname": f"p{i}.txt", "content": f"内容{i}"}) for i in range(3)]

    result = pool.run(orchestrator, {}, shared_key="outputs")
    assert result.n_ok == 3
    for i in range(3):
        assert (work / f"p{i}.txt").read_text() == f"内容{i}"
    # worker 独立事件链：每个 log 都有 Action+Observation（轨迹可单独重放）
    from core.events import EventLog
    logs = sorted((tmp / "logs").glob("*.jsonl"))
    assert len(logs) == 3
    kinds = {type(e).__name__.lower() for e in EventLog(logs[0]).events()}
    assert {"action", "observation"} <= kinds


def test_dict_reducer_merge():
    pool = SendParallel(Path(tempfile.mkdtemp()) / "logs", max_workers=4)
    pool.register_worker("kv", lambda a, c: {a["k"]: a["v"]})
    result = pool.run(lambda s, c: [Send("kv", {"k": f"k{i}", "v": i}) for i in range(3)],
                      {}, shared_key="table", reducer="dict")
    assert result.shared["table"] == {"k0": 0, "k1": 1, "k2": 2}


# ---------------------------------------------------------------- CodeMode 白名单
class TestCodeWhitelist:
    DENY_CASES = {
        "import os": "import os",
        "import sys": "import sys",
        "import subprocess": "import subprocess",
        "from os import path": "from os import path",
        "from subprocess import run": "from subprocess import run",
        "eval": "eval('1+1')",
        "exec": "exec('x=1')",
        "compile": "compile('1', '<s>', 'eval')",
        "__import__": "__import__('os')",
        "open": "open('/etc/passwd')",
        "getattr": "getattr({}, 'keys')",
        "setattr": "setattr({}, 'k', 1)",
        "globals": "globals()",
        "locals": "locals()",
        "vars": "vars()",
        "type": "type(1)",
        "object": "object()",
        "super": "class A(dict):\n    def f(self):\n        return super()",
        "dunder attr": "x = 'a'.__class__",
        "dunder mro": "x = (1,).__class__.__mro__",
        "dunder globals": "x = {}.__globals__" if False else "f = lambda: 0\nx = f.__globals__",
        "__builtins__": "__builtins__",
        "import via alias": "import os as o",
        "nested import": "if True:\n    import subprocess",
        "import json": "import json",
        "import functools": "import functools",
        "indirect call": "fs = [print]\nfs[0]('x')",
        "global stmt": "def f():\n    global x\n    x = 1",
        "nonlocal stmt": "def f():\n    x = 1\n    def g():\n        nonlocal x\n        x = 2",
        "unknown fn call": "os_system('rm -rf /')",
        "breakpoint": "breakpoint()",
        "input": "input()",
    }

    ALLOW_CASES = {
        "plain math": "x = 1 + 1\nprint(x)",
        "tool call": "n = add(a=1, b=2)\nprint(n)",
        "control flow": "for i in range(3):\n    if i > 1:\n        print(i)",
        "while": "i = 0\nwhile i < 3:\n    i += 1\nprint(i)",
        "try/except": "try:\n    x = int('a')\nexcept ValueError:\n    print('bad')",
        "def + recursion": "def fib(n):\n    if n <= 1: return n\n    return fib(n-1)+fib(n-2)\nprint(fib(10))",
        "comprehension": "vals = [x*2 for x in range(4)]\nprint(vals)",
        "class def": "class P:\n    def hi(self):\n        return 'hi'\nprint(P().hi())",
        "str methods": "s = 'a,b,c'.split(',')\nprint(','.join(s))",
        "builtin funcs": "print(len([1,2]), sorted([3,1,2]), sum([1,2,3]))",
        "exception types": "try:\n    raise ValueError('x')\nexcept Exception as e:\n    print('caught')",
        "walrus": "if (n := 10) > 5:\n    print(n)",
        "lambda pure": "f = lambda x: x + 1\nprint(f(1))",
    }

    def test_all_deny_cases(self):
        for name, code in self.DENY_CASES.items():
            v = validate_code(code, allowed_tools=frozenset({"add"}))
            assert v, f"must DENY: {name} — got {v}"

    def test_all_allow_cases(self):
        for name, code in self.ALLOW_CASES.items():
            v = validate_code(code, allowed_tools=frozenset({"add"}))
            assert v == [], f"must ALLOW: {name} — got {v}"

    def test_syntax_error_is_violation(self):
        assert validate_code("def f(:\n    pass")

    def test_empty_and_whitespace(self):
        assert validate_code("", allowed_tools=frozenset({"add"})) == []


# ---------------------------------------------------------------- CodeMode 执行
class TestCodeExecutor:
    def _mk(self):
        import tempfile
        tmp = Path(tempfile.mkdtemp())
        def add(a=0, b=0):
            return a + b
        def read_file(path="", max_bytes=1000):
            return Path(path).read_text()[:max_bytes]
        ex = CodeExecutor({"add": add, "read_file": read_file},
                          audit_path=tmp / "audit.jsonl")
        return ex, tmp

    def test_happy_path_tool_chain(self):
        ex, tmp = self._mk()
        r = ex.execute("total = add(a=2, b=40)\nprint('sum =', total)")
        assert r["ok"] and r["verdict"] == "allow"
        assert "sum = 42" in r["result"]
        assert r["tools_called"] == ["add"]

    def test_deny_never_executes(self):
        ex, tmp = self._mk()
        r = ex.execute("import os\nprint(os.listdir('.'))")
        assert r["ok"] is False and r["verdict"] == "deny"
        assert r["result"] == ""                      # ★ 没有任何输出=根本没执行
        assert any("import" in v for v in r["violations"])

    def test_runtime_error_isolated(self):
        ex, tmp = self._mk()
        r = ex.execute("x = add(a='a', b=1)\nprint(x)")
        assert r["ok"] is False and r["verdict"] == "error"
        assert "TypeError" in r["result"]

    def test_namespace_isolation_between_runs(self):
        ex, tmp = self._mk()
        ex.execute("leak = 42")
        r = ex.execute("print(leak)")                 # 上一次的变量不在新命名空间
        assert r["ok"] is False and "NameError" in r["result"]

    def test_audit_trail_append_only(self):
        ex, tmp = self._mk()
        ex.execute("print(1)")
        ex.execute("import os")                       # deny 也记录
        ex.execute("1/0")                             # error 也记录
        lines = (tmp / "audit.jsonl").read_text().strip().splitlines()
        assert len(lines) == 3
        import json
        recs = [json.loads(ln) for ln in lines]
        assert [r["verdict"] for r in recs] == ["allow", "deny", "error"]
        assert recs[1]["violations"] and recs[1]["code"] == "import os"

    def test_output_truncation(self):
        ex = CodeExecutor({}, audit_path=None, max_output_chars=100)
        r = ex.execute("print('x' * 500)")
        assert r["ok"] and len(r["result"]) <= 130    # 截断 + 提示

    def test_tool_can_write_real_file(self):
        ex, tmp = self._mk()
        target = tmp / "out.txt"
        r = ex.execute(f"read_file(path='')") if False else ex.execute(
            "content = add(a=1, b=1)\nprint(content)")
        assert r["ok"]
        # 工具是真函数：注入 default_toolbox 的 write_file 真的落盘
        from core.tools import default_toolbox
        box = default_toolbox()
        write_fn = box._tools["write_file"].handler
        ex2 = CodeExecutor({"write_file": write_fn}, audit_path=None)
        r2 = ex2.execute(f"write_file(path={str(target)!r}, content='CodeAct 写的')")
        assert r2["ok"] and target.read_text() == "CodeAct 写的"


# ---------------------------------------------------------------- 守门集成
def test_run_python_tool_through_gatekeeper():
    """run_python 作为特殊 Action 过守门：read_only 层 → ASK 卡片 → 放行执行。"""
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.loop import AgentLoop
    from core.tools import Toolbox, default_toolbox
    from core.events import EventLog
    from guard.permissions import PermissionPolicy
    from guard.gatekeeper import PolicyGatekeeper
    import tempfile

    tmp = Path(tempfile.mkdtemp())
    work = tmp / "ws"; work.mkdir()

    ex = CodeExecutor({"add": lambda a=0, b=0: a + b}, audit_path=tmp / "code_audit.jsonl")
    box = default_toolbox()
    box.register(make_run_python_tool(ex))

    code = "print('code_mode result:', add(a=20, b=22))"
    backend = EchoBackend([
        {"tool_calls": [{"name": "run_python", "arguments": {"code": code}}]},
        {"text": "代码执行完成"},
    ])
    agent = Agent(spec=AgentSpec(name="coder", instructions="run code",
                                 include_tools=("run_python",)),
                  backend=backend, toolbox=box, workspace=str(work))
    gate = PolicyGatekeeper(PermissionPolicy.read_only(), audit_path=tmp / "audit.jsonl")
    loop = AgentLoop(agent, EventLog(tmp / "s.jsonl"), gate=gate)

    res = loop.run("跑代码")
    assert res.stopped_reason == "paused_ask"         # ★ run_python 是特殊 Action，照常过守门
    assert not (tmp / "code_audit.jsonl").exists(), "ASK 期间不得执行"

    loop.approve(res.pending_action_id)
    loop.resume()
    # 执行完成：代码审计 + 守门审计双落盘
    import json
    code_audits = [json.loads(ln) for ln in (tmp / "code_audit.jsonl").read_text().strip().splitlines()]
    assert len(code_audits) == 1 and code_audits[0]["verdict"] == "allow"
    assert code_audits[0]["tools_called"] == ["add"]
    assert "code_mode result: 42" in code_audits[0]["result"]
    guard_audits = [json.loads(ln) for ln in (tmp / "audit.jsonl").read_text().strip().splitlines()]
    assert any(a["tool"] == "run_python" for a in guard_audits)


def test_run_python_denies_malicious_code_even_at_danger_tier():
    """守门放行了 run_python，AST 白名单照样拦恶意代码——双保险缺一不可。"""
    from core.tools import Toolbox
    from core.tools import ToolResult

    ex = CodeExecutor({}, audit_path=None)
    box = Toolbox()
    tool = make_run_python_tool(ex)
    box.register(tool)
    out = box.call("run_python", {"code": "import subprocess\nsubprocess.run(['ls'])"})
    assert out.ok is False or "deny" in out.content
    assert "forbidden" in out.content
