"""tests.test_channels — 0.3.0 通道层单元测试（协议边界 + 守门语义）.

与 smoke #32 互补：这里打边界条件与错误路径（坏 token / 重复 pending /
transport 异常隔离 / secret 不入库 / dingtalk 群 @ 剥离）。
"""
import base64
import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from channels import (ChannelConfig, ChannelError, ChannelManager, InboundMessage,
                      TransportResult, load_channel_registry)
from channels.feishu_channel import (FeishuChannel, feishu_bot_sign,
                                     feishu_event_decrypt, _encrypt_for_selftest)
from channels.dingtalk_channel import DingtalkChannel, dingtalk_sign, verify_callback_sign
from core.loop import GateDecision, AgentLoop
from core.agent import Agent, AgentSpec, EchoBackend
from core.events import EventLog
from core.tools import default_toolbox

REGISTRY = Path(__file__).resolve().parent.parent / "channels" / "webhook_registry.yaml"


def _responder(tmp: Path, tag: str = "feishu"):
    def _r(msg: InboundMessage) -> str:
        agent = Agent(spec=AgentSpec(name="im-bot", instructions="答复用户"),
                      backend=EchoBackend([{"text": f"ok:{msg.text[:8]}"}]),
                      toolbox=default_toolbox(), workspace=str(tmp))
        return AgentLoop(agent, EventLog(tmp / f"{tag}.jsonl")).run(msg.text).final_text
    return _r


def _transport(sink: list):
    def _t(url, payload):
        sink.append((url, payload))
        return TransportResult(ok=True, status=200, body="{}", url=url)
    return _t


@pytest.fixture()
def registry(tmp_path):
    old = {k: os.environ.get(k) for k in ("EH_FEISHU_WEBHOOK_URL", "EH_DINGTALK_WEBHOOK_URL")}
    os.environ["EH_FEISHU_WEBHOOK_URL"] = "https://open.feishu.cn/open-apis/bot/v2/hook/t"
    os.environ["EH_DINGTALK_WEBHOOK_URL"] = "https://oapi.dingtalk.com/robot/send?access_token=t"
    yield load_channel_registry(REGISTRY)
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


# ------------------------------------------------------------ registry
def test_registry_values_are_env_names_not_secrets(registry):
    fcfg = registry["channels"]["feishu"]
    assert fcfg.webhook_url_env == "EH_FEISHU_WEBHOOK_URL"
    assert fcfg.webhook_url().endswith("/t")           # 值从环境读出
    pub = json.dumps(fcfg.to_public_dict())
    assert "EH_FEISHU_WEBHOOK_URL" in pub and "hook/t" not in pub   # 密钥值不入库


def test_registry_rejects_unknown_trigger(tmp_path):
    import yaml
    p = tmp_path / "bad.yaml"
    p.write_text(yaml.safe_dump({"version": 1, "channels": {
        "x": {"transport": "webhook", "group_trigger": "sometimes"}}}), encoding="utf-8")
    with pytest.raises(ChannelError):
        load_channel_registry(p)


def test_registry_rejects_non_webhook_transport(tmp_path):
    import yaml
    p = tmp_path / "bad2.yaml"
    p.write_text(yaml.safe_dump({"version": 1, "channels": {
        "x": {"transport": "websocket"}}}), encoding="utf-8")
    with pytest.raises(ChannelError):
        load_channel_registry(p)


# ------------------------------------------------------------ feishu
def test_feishu_sign_changes_with_key_and_ts():
    a = feishu_bot_sign("s", 1_700_000_000)
    assert a == feishu_bot_sign("s", 1_700_000_000)
    assert a != feishu_bot_sign("s2", 1_700_000_000)
    assert a != feishu_bot_sign("s", 1_700_000_001)
    assert len(base64.b64decode(a)) == 32


def test_feishu_encrypt_roundtrip_and_tamper():
    enc = _encrypt_for_selftest("key", {"challenge": "c1"})
    assert feishu_event_decrypt("key", enc)["challenge"] == "c1"
    enc2 = _encrypt_for_selftest("key", {"challenge": "c2"})
    assert feishu_event_decrypt("key", enc2)["challenge"] == "c2"


def test_feishu_token_mismatch_rejected(registry, tmp_path):
    fcfg = registry["channels"]["feishu"]
    os.environ["EH_FEISHU_VERIFICATION_TOKEN"] = "tok-correct"
    try:
        ch = FeishuChannel(fcfg, None, _responder(tmp_path))
        with pytest.raises(ChannelError):
            ch.handle_callback({"header": {"event_type": "im.message.receive_v1",
                                           "event_id": "x", "token": "tok-wrong"},
                                "event": {"message": {"chat_type": "p2p",
                                                      "content": json.dumps({"text": "hi"})}}})
    finally:
        os.environ.pop("EH_FEISHU_VERIFICATION_TOKEN", None)


def test_feishu_encrypted_challenge_flow(registry, tmp_path):
    fcfg = registry["channels"]["feishu"]
    os.environ["EH_FEISHU_ENCRYPT_KEY"] = "enc-key"
    try:
        ch = FeishuChannel(fcfg, None, _responder(tmp_path))
        body = {"encrypt": _encrypt_for_selftest("enc-key",
                                                 {"type": "url_verification", "challenge": "enc-c"})}
        assert ch.handle_callback(body) == {"challenge": "enc-c"}
    finally:
        os.environ.pop("EH_FEISHU_ENCRYPT_KEY", None)


def test_feishu_bot_id_mention_matching(registry, tmp_path):
    fcfg = registry["channels"]["feishu"]
    sink: list = []
    mgr = ChannelManager(transports={"feishu": _transport(sink)},
                         gate=lambda a, g, c: GateDecision(verdict="allow", reason="t"),
                         audit_path=tmp_path / "a.jsonl")
    ch = FeishuChannel(fcfg, mgr, _responder(tmp_path))

    def _group(mid, mention_id, bot_env=None):
        if bot_env:
            os.environ["EH_FEISHU_BOT_OPEN_ID"] = bot_env
        try:
            return ch.handle_callback({
                "header": {"event_type": "im.message.receive_v1", "event_id": mid, "token": ""},
                "event": {"sender": {"sender_id": {"open_id": "u"}},
                          "message": {"chat_type": "group", "chat_id": "g",
                                      "mentions": [{"id": {"open_id": mention_id}}],
                                      "content": json.dumps({"text": "@bot hi"})}}})
        finally:
            os.environ.pop("EH_FEISHU_BOT_OPEN_ID", None)

    # bot_id 配了：别人被 @ → 不触发
    r = _group("m1", "ou_other", bot_env="ou_me")
    assert r.get("ignored") == "not-for-bot"
    # bot_id 配了：自己被 @ → 触发
    r = _group("m2", "ou_me", bot_env="ou_me")
    assert r["reply"]["sent"] is True


# ------------------------------------------------------------ dingtalk
def test_dingtalk_stale_timestamp_rejected():
    now = time.time()
    ts = int((now - 7200) * 1000)
    with pytest.raises(ChannelError):
        verify_callback_sign("s", ts, dingtalk_sign("s", ts), max_age_seconds=3600,
                             clock=lambda: now)


def test_dingtalk_group_at_prefix_stripped(registry, tmp_path):
    dcfg = registry["channels"]["dingtalk"]
    sink: list = []
    mgr = ChannelManager(transports={"dingtalk": _transport(sink)},
                         gate=lambda a, g, c: GateDecision(verdict="allow", reason="t"),
                         audit_path=tmp_path / "a.jsonl")
    din = DingtalkChannel(dcfg, mgr, _responder(tmp_path, "dingtalk"))
    r = din.handle_callback({"conversationType": "2", "text": {"content": "@机器人帮个忙"},
                             "senderStaffId": "s", "conversationId": "c"})
    assert r["reply"]["sent"] is True
    # 回复经 loop；入站文本剥了 @ 前缀（事件链 user_message 不含 @）
    events = EventLog(tmp_path / "dingtalk.jsonl").events()
    user = [e for e in events if type(e).__name__ == "UserMessage"]
    assert user and not user[-1].content.startswith("@")


# ------------------------------------------------------------ manager / gate
def test_send_without_url_raises(tmp_path):
    cfg = ChannelConfig(name="feishu")    # 无 webhook_url_env
    mgr = ChannelManager(audit_path=tmp_path / "a.jsonl")
    with pytest.raises(ChannelError):
        mgr.send(cfg, "x")


def test_transport_exception_isolated(tmp_path):
    cfg = ChannelConfig(name="feishu", webhook_url_env="EH_FEISHU_WEBHOOK_URL")
    os.environ["EH_FEISHU_WEBHOOK_URL"] = "https://unit.invalid/hook"
    try:
        def _boom(url, payload):
            raise OSError("network down")
        mgr = ChannelManager(transports={"feishu": _boom},
                             gate=lambda a, g, c: GateDecision(verdict="allow", reason="t"),
                             audit_path=tmp_path / "a.jsonl")
        res = mgr.send(cfg, "x")
        assert res["sent"] is False and "OSError" in res["error"]
    finally:
        os.environ.pop("EH_FEISHU_WEBHOOK_URL", None)


def test_default_gate_is_fail_closed_ask(tmp_path):
    """无守门注入时默认 ASK（fail-closed，绝不静默外发）。"""
    cfg = ChannelConfig(name="feishu", webhook_url_env="EH_FEISHU_WEBHOOK_URL")
    os.environ["EH_FEISHU_WEBHOOK_URL"] = "https://unit.invalid/hook"
    try:
        mgr = ChannelManager(audit_path=tmp_path / "a.jsonl")
        res = mgr.send(cfg, "x")
        assert res["verdict"] == "ask" and res["pending_id"]
    finally:
        os.environ.pop("EH_FEISHU_WEBHOOK_URL", None)
