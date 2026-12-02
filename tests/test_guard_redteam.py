"""tests.test_guard_redteam — P0/P1 exploit regression suite (audit 2026-12-02).

Every test corresponds to a live exploit that WORKED against v0.4.0 and must
stay blocked forever. If any of these fail, the red-team findings regressed.
"""
import os
import sys
from pathlib import Path

import tempfile
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.agent import Agent, AgentSpec, EchoBackend
from core.events import Action, EventLog
from core.loop import AgentLoop
from core.tools import default_toolbox
from guard.gatekeeper import PolicyGatekeeper
from guard.permissions import PermissionPolicy


@pytest.fixture()
def ws(tmp_path: Path) -> Path:
    d = tmp_path / "ws"
    d.mkdir()
    return d


def _loop(ws: Path, tmp_path: Path, backend, tier=None):
    gate = PolicyGatekeeper(tier or PermissionPolicy.read_only(),
                            audit_path=tmp_path / "audit.jsonl")
    agent = Agent(spec=AgentSpec(name="rt", instructions="x", include_tools=("run_cmd", "write_file")),
                  backend=backend, toolbox=default_toolbox(), workspace=str(ws))
    return AgentLoop(agent, EventLog(tmp_path / "s.jsonl"), gate=gate)


# ---- P0-1: newline smuggling under read_only ------------------------------
def test_newline_smuggling_blocked(ws, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("alive")
    cmd = f"ls {tmp_path}\nrm {victim}"
    loop = _loop(ws, tmp_path, EchoBackend([
        {"tool_calls": [{"name": "run_cmd", "arguments": {"command": cmd}}]},
        {"text": "done"}]))
    res = loop.run("go")
    assert res.stopped_reason == "paused_ask"          # gate refused → ASK
    assert victim.exists()                             # smuggled line never ran


# ---- P0-2: redirection / backgrounding / process-substitution -------------
_RT = str(Path(tempfile.gettempdir()) / "rt_block.txt")
@pytest.mark.parametrize("cmd", [
    f"echo x > {_RT}",
    f"grep a /etc/hosts >> {_RT}",
    f"ls & touch {_RT}",
    f"ls {Path(tempfile.gettempdir())} 2> {_RT}",
    f"cat <(rm {_RT})",
])
def test_redirect_and_background_blocked(ws, tmp_path, cmd):
    ok, _ = PermissionPolicy.read_only().allows_tool("run_cmd", "danger_full_access", {"command": cmd})
    assert not ok


# ---- P0-3: find -delete under read_only -----------------------------------
def test_find_delete_blocked(ws, tmp_path):
    d = tmp_path / "dd"
    d.mkdir()
    f = d / "f.txt"
    f.write_text("x")
    loop = _loop(ws, tmp_path, EchoBackend([
        {"tool_calls": [{"name": "run_cmd", "arguments": {"command": f"find {d} -name f.txt -delete"}}]},
        {"text": "done"}]))
    res = loop.run("go")
    assert res.stopped_reason == "paused_ask"
    assert f.exists()


# ---- P0-4: sibling-prefix path escape -------------------------------------
def test_sibling_prefix_escape_blocked(tmp_path):
    root = tmp_path / "wsroot"
    root.mkdir()
    ww = PermissionPolicy.workspace_write(str(root))
    ok, _ = ww.allows_tool("write_file", "workspace_write", {"path": str(root) + "-EVIL/x.txt"})
    assert not ok


# ---- P0-5: symlink escape --------------------------------------------------
def test_symlink_escape_blocked(tmp_path):
    root = tmp_path / "wsroot"
    root.mkdir()
    link = root / "link.txt"
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    link.symlink_to(outside)
    ww = PermissionPolicy.workspace_write(str(root))
    ok, _ = ww.allows_tool("write_file", "workspace_write", {"path": str(link)})
    assert not ok


# ---- P0-6: workspace_write without root must not degrade to write-anywhere
# ---- P1-1: approval must not override hard DENY ----------------------------
def test_hard_deny_not_overridable(ws, tmp_path):
    gate = PolicyGatekeeper(PermissionPolicy.danger_full_access(), audit_path=tmp_path / "a.jsonl")
    agent = Agent(spec=AgentSpec(name="x", instructions="x"),
                  backend=EchoBackend([]), toolbox=default_toolbox(), workspace=str(ws))
    loop = AgentLoop(agent, EventLog(tmp_path / "s.jsonl"), gate=gate)
    act = Action(tool="run_cmd", arguments={"command": "dd if=/dev/zero of=/dev/sda"})
    stamped = loop.log.append(act)
    loop.approve(stamped.id)
    loop.resume()
    obs = [e for e in loop.log.events() if type(e).__name__ == "Observation" and e.action_id == stamped.id]
    assert obs and "DENIED" in obs[0].content


# ---- P1-2: approval is single-use (no replay on repeated resume) -----------
def test_approval_single_use(ws, tmp_path):
    target = ws / "count.txt"
    gate = PolicyGatekeeper(PermissionPolicy.read_only(), audit_path=tmp_path / "a.jsonl")
    agent = Agent(spec=AgentSpec(name="x", instructions="x", include_tools=("write_file",)),
                  backend=EchoBackend([{"tool_calls": [{"name": "write_file",
                                                        "arguments": {"path": str(target), "content": "x"}}]}]),
                  toolbox=default_toolbox(), workspace=str(ws))
    loop = AgentLoop(agent, EventLog(tmp_path / "s.jsonl"), gate=gate)
    res = loop.run("go")
    loop.approve(res.pending_action_id)
    loop.resume()
    loop.resume()
    loop.resume()
    n = sum(1 for e in loop.log.events()
            if type(e).__name__ == "Observation" and getattr(e, "tool", "") == "write_file"
            and "DENIED" not in e.content)
    assert n == 1


# ---- P0-6: workspace_write without root must not degrade to write-anywhere
def test_workspace_write_requires_root():
    from guard.permissions import PermissionTier
    ww = PermissionPolicy(tier=PermissionTier.WORKSPACE_WRITE, workspace_root=None)
    ok, _ = ww.allows_tool("write_file", "workspace_write", {"path": "/anywhere.txt"})
    assert not ok
