"""observe.replay_html — 轨迹可视化网页（0.4.0 新增）：EventLog JSONL → 纯前端时间线。

设计要点：
- **纯前端零依赖**：单文件 HTML + 原生 JS（无 CDN/无构建/无框架），file:// 直接打开；
- **后端只做一件事**：读 JSONL → 结构化 JSON（``TrajectoryPageBuilder``），
  渲染/过滤/展开全部在前端完成（框架不装第二个浏览器）；
- **数据契约与 observe.replay 对齐**：同一套 kind 语义（user/agent/action/
  observation/error/steer/compaction），前端按 kind 着色分组；
- **span 树**：observe.tracing 的 JSONL 一并读入，前端按 parent_id 组装成树；
- **checkpoint 标记**：orchestrate.graph CheckpointStore 的 JSONL 读入，
  时间线上对应 superstep 位置打标记；
- 脱敏红线：arguments/content 截断展示（前端点开单条看全文），密钥形态字符串
  （sk-/token=/password=）落盘前打码——网页可能被截图外发。
"""

from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

_SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|(?i:(api[_-]?key|token|password|secret|bearer)\s*[=:]\s*\S+))")

MAX_FIELD = 200          # 列表态字段截断（前端点开看全文）
MAX_EMBED = 20_000       # 全文态单字段上限（防异常大事件撑爆页面）

_KIND_LABEL = {
    "system_prompt": "SYS", "user_message": "用户", "agent_message": "助手",
    "action": "动作", "observation": "结果", "error": "错误",
    "steer": "转向", "compaction": "压缩", "metric": "指标",
}


def _tracing_dur(span_record: dict[str, Any]) -> Optional[float]:
    """tracing span 时长计算（同 observe.tracing._dur 口径；独立实现零复制）。"""
    from datetime import datetime as dt
    fmt = "%Y-%m-%dT%H:%M:%S.%f"
    try:
        a = dt.strptime(str(span_record.get("started_at", "")).split("+")[0][:26], fmt)
        b = dt.strptime(str(span_record.get("ended_at", "")).split("+")[0][:26], fmt)
        return round((b - a).total_seconds() * 1000.0, 3)
    except Exception:
        return None


def _mask(text: str) -> str:
    return _SECRET_RE.sub("***", text)


def _clip(value: Any, limit: int = MAX_FIELD) -> str:
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    s = _mask(s)
    return s if len(s) <= limit else s[:limit] + f"…(+{len(s) - limit}b)"


def _ts_sort_key(ts: str) -> str:
    return ts or ""


class TrajectoryPageBuilder:
    """EventLog/trace/checkpoint JSONL → 自包含 HTML（或结构化 JSON）。"""

    def __init__(self, title: str = "Einstein-Harness 轨迹回放") -> None:
        self.title = title

    # ------------------------------------------------------------ 数据装载
    def collect(self, log_path: str | Path,
                trace_path: Optional[str | Path] = None,
                checkpoint_path: Optional[str | Path] = None) -> dict[str, Any]:
        """三源合一 → 结构化 dict（后端边界到此为止，渲染交给前端）。"""
        log_path = Path(log_path)
        if not log_path.exists():
            raise FileNotFoundError(f"event log not found: {log_path}")

        events: list[dict[str, Any]] = []
        for ln in log_path.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            rec = json.loads(ln)
            kind = str(rec.get("kind") or "unknown")
            entry: dict[str, Any] = {
                "seq": rec.get("seq"),
                "id": rec.get("id"),
                "kind": kind,
                "label": _KIND_LABEL.get(kind, kind),
                "ts": rec.get("ts"),
                "parent_id": rec.get("parent_id"),
            }
            if kind in ("user_message", "agent_message", "system_prompt", "steer"):
                entry["text"] = _clip(rec.get("content", ""), MAX_EMBED)
            elif kind == "action":
                entry["tool"] = rec.get("tool", "")
                entry["arguments"] = _clip(rec.get("arguments", {}), MAX_EMBED)
                if rec.get("thought"):
                    entry["thought"] = _clip(rec["thought"], 400)
            elif kind == "observation":
                entry["tool"] = rec.get("tool", "")
                entry["content"] = _clip(rec.get("content", ""), MAX_EMBED)
                entry["is_error"] = bool(rec.get("is_error"))
            elif kind == "error":
                entry["source"] = rec.get("source", "")
                entry["text"] = _clip(rec.get("message", ""), MAX_EMBED)
            elif kind == "compaction":
                entry["snapshot"] = Path(rec.get("snapshot_path", "")).name
                entry["anchors_n"] = len(rec.get("anchors") or [])
                entry["covered_upto_seq"] = rec.get("covered_upto_seq")
            events.append(entry)

        # --- trace/span 树（observe.tracing JSONL，可选） ---
        # span 每个写两行（start+end append-only），复用 Tracer.records() 同款
        # "按 id 取最新一行"投影，与 tracing 自身的读取视图一致。
        spans: list[dict[str, Any]] = []
        if trace_path and Path(trace_path).exists():
            latest: dict[tuple, dict[str, Any]] = {}
            order: list[tuple] = []
            for ln in Path(trace_path).read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                rec = json.loads(ln)
                key = (rec.get("record"), rec.get("id"))
                if key not in latest:
                    order.append(key)
                latest[key] = rec
            for rec in (latest[k] for k in order):
                if rec.get("record") != "span" or not rec.get("ended_at"):
                    continue          # 未关闭的 span 不进树（与 Tracer.tree 口径一致）
                spans.append({
                    "id": rec.get("id"), "trace_id": rec.get("trace_id"),
                    "parent_id": rec.get("parent_id"), "name": _clip(rec.get("name", ""), 120),
                    "kind": rec.get("kind", ""), "status": rec.get("status", ""),
                    "error": _clip(rec.get("error") or "", 200),
                    "started_at": rec.get("started_at"), "ended_at": rec.get("ended_at"),
                    "duration_ms": rec.get("duration_ms") or _tracing_dur(rec),
                })

        # --- checkpoint 标记（orchestrate.graph CheckpointStore JSONL，可选） ---
        checkpoints: list[dict[str, Any]] = []
        if checkpoint_path and Path(checkpoint_path).exists():
            for ln in Path(checkpoint_path).read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                rec = json.loads(ln)
                checkpoints.append({
                    "checkpoint_id": rec.get("checkpoint_id"),
                    "graph_id": rec.get("graph_id"),
                    "superstep": rec.get("superstep"),
                    "status": rec.get("status", "checkpoint"),
                    "ts": rec.get("ts"),
                    "pending_nodes": rec.get("pending_nodes") or [],
                })

        counts: dict[str, int] = {}
        for e in events:
            counts[e["kind"]] = counts.get(e["kind"], 0) + 1
        return {
            "title": self.title,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source": {"log": log_path.name, "trace": Path(trace_path).name if trace_path else "",
                       "checkpoint": Path(checkpoint_path).name if checkpoint_path else ""},
            "summary": {"total": len(events), "by_kind": counts,
                        "spans": len(spans), "checkpoints": len(checkpoints)},
            "events": events,
            "spans": spans,
            "checkpoints": checkpoints,
        }

    # ------------------------------------------------------------ 产物
    def build_json(self, log_path: str | Path, trace_path: Optional[str | Path] = None,
                   checkpoint_path: Optional[str | Path] = None) -> str:
        data = self.collect(log_path, trace_path, checkpoint_path)
        return json.dumps(data, ensure_ascii=False)

    def build_html(self, log_path: str | Path, trace_path: Optional[str | Path] = None,
                   checkpoint_path: Optional[str | Path] = None,
                   out_path: Optional[str | Path] = None) -> str:
        """自包含单文件 HTML：数据内嵌为 <script> JSON（file:// 可直接打开）。"""
        data_json = self.build_json(log_path, trace_path, checkpoint_path)
        # 内嵌安全：闭合 </script> 字面量打散
        safe_json = data_json.replace("</script>", "<\\/script>").replace("<!--", "<\\!--")
        page = _HTML_TMPL.replace("__TITLE__", html.escape(self.title)).replace("__DATA__", safe_json)
        if out_path:
            p = Path(out_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(page, encoding="utf-8")
        return page


_HTML_TMPL = r"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<title>__TITLE__</title>
<style>
  :root { --bg:#0d1117; --panel:#161b22; --border:#30363d; --fg:#e6edf3; --dim:#8b949e;
          --user:#58a6ff; --agent:#3fb950; --action:#d29922; --obs:#8b949e;
          --err:#f85149; --steer:#bc8cff; --compact:#db6d28; --ckpt:#f778ba; }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--fg);
         font: 13px/1.5 "SF Mono", Menlo, Consolas, "PingFang SC", monospace; }
  header { padding:14px 20px; border-bottom:1px solid var(--border); background:var(--panel);
           position:sticky; top:0; z-index:5; }
  header h1 { margin:0 0 6px; font-size:15px; }
  .meta { color:var(--dim); font-size:11px; }
  .legend { margin-top:6px; display:flex; flex-wrap:wrap; gap:10px; font-size:11px; }
  .legend b { font-weight:600; }
  main { padding:14px 20px 60px; }
  .toolbar { display:flex; gap:8px; flex-wrap:wrap; margin-bottom:12px; align-items:center; }
  .toolbar input, .toolbar select, .toolbar button {
      background:var(--panel); color:var(--fg); border:1px solid var(--border);
      border-radius:6px; padding:5px 9px; font:inherit; font-size:12px; }
  .toolbar input { min-width:220px; }
  .ev { border:1px solid var(--border); border-left:3px solid var(--dim); border-radius:6px;
        background:var(--panel); margin:7px 0; padding:8px 10px; cursor:pointer; }
  .ev:hover { border-color:var(--dim); }
  .ev.user   { border-left-color: var(--user); }
  .ev.agent  { border-left-color: var(--agent); }
  .ev.action { border-left-color: var(--action); }
  .ev.observation { border-left-color: var(--obs); }
  .ev.error  { border-left-color: var(--err); background:#2d1214; }
  .ev.steer  { border-left-color: var(--steer); }
  .ev.compaction { border-left-color: var(--compact); background:#241a10; }
  .ev .head { display:flex; gap:8px; align-items:baseline; flex-wrap:wrap; }
  .ev .seq { color:var(--dim); font-size:11px; min-width:44px; }
  .ev .tag { font-size:11px; border:1px solid var(--border); border-radius:4px; padding:0 5px; }
  .ev.user .tag { color:var(--user); } .ev.agent .tag { color:var(--agent); }
  .ev.action .tag { color:var(--action); } .ev.error .tag { color:var(--err); }
  .ev.steer .tag { color:var(--steer); } .ev.compaction .tag { color:var(--compact); }
  .ev .tool { color:var(--action); font-weight:600; }
  .ev .body { margin-top:5px; white-space:pre-wrap; word-break:break-word; color:var(--fg); }
  .ev .full { display:none; margin-top:6px; padding-top:6px; border-top:1px dashed var(--border);
              white-space:pre-wrap; word-break:break-word; color:var(--dim); font-size:12px; }
  .ev.open .full { display:block; }
  .ckpt-mark { margin:4px 0 4px 44px; color:var(--ckpt); font-size:11px;
               border:1px dashed var(--ckpt); border-radius:6px; display:inline-block; padding:2px 8px; }
  .span-tree { margin:18px 0 8px; }
  .span-tree h2, .ckpt-list h2 { font-size:13px; border-bottom:1px solid var(--border); padding-bottom:4px; }
  .span { margin:3px 0 3px 0; font-size:12px; }
  .span .bar { display:inline-block; height:8px; border-radius:4px; background:#2f81f7;
               vertical-align:middle; min-width:4px; }
  .span.err .bar { background:var(--err); }
  .span .name { color:var(--fg); margin-right:6px; }
  .span .dur { color:var(--dim); }
  .ckpt-list { margin-top:14px; }
  .empty { color:var(--dim); font-style:italic; }
  footer { color:var(--dim); font-size:11px; padding:10px 20px; border-top:1px solid var(--border); }
</style>
</head>
<body>
<header>
  <h1>__TITLE__</h1>
  <div class="meta" id="meta"></div>
  <div class="legend">
    <b style="color:var(--user)">■ 用户</b> <b style="color:var(--agent)">■ 助手</b>
    <b style="color:var(--action)">■ 动作</b> <b style="color:var(--obs)">■ 结果</b>
    <b style="color:var(--err)">■ 错误</b> <b style="color:var(--steer)">■ 转向</b>
    <b style="color:var(--compact)">■ 无损压缩</b> <b style="color:var(--ckpt)">■ checkpoint</b>
  </div>
</header>
<main>
  <div class="toolbar">
    <input id="q" type="search" placeholder="过滤：文本 / 工具名…">
    <select id="kindSel"><option value="">全部类型</option></select>
    <label style="color:var(--dim);font-size:12px"><input type="checkbox" id="errOnly"> 只看错误</label>
    <span id="count" class="meta"></span>
  </div>
  <div id="timeline"></div>
  <div class="span-tree"><h2>Span 树（trace）</h2><div id="spanTree"></div></div>
  <div class="ckpt-list"><h2>Checkpoint（编排层）</h2><div id="ckptList"></div></div>
</main>
<footer>Einstein-Harness 0.4.0 · 纯前端零依赖 · 数据已脱敏（密钥形态打码）· 生成于 <span id="gen"></span></footer>
<script>
const DATA = __DATA__;

function esc(s){ const d=document.createElement("div"); d.textContent = s==null?"":String(s); return d.innerHTML; }
function short(s, n){ s = s==null?"":String(s); return s.length>n ? s.slice(0,n)+"…" : s; }

const kindSel = document.getElementById("kindSel");
const kinds = Object.keys(DATA.summary.by_kind || {});
kinds.forEach(k=>{ const o=document.createElement("option"); o.value=k; o.textContent=k; kindSel.appendChild(o); });

document.getElementById("meta").textContent =
  `事件 ${DATA.summary.total} · ` +
  Object.entries(DATA.summary.by_kind||{}).map(([k,v])=>`${k}:${v}`).join(" · ") +
  ` · spans ${DATA.summary.spans} · checkpoints ${DATA.summary.checkpoints}` +
  ` · 源: ${DATA.source.log}${DATA.source.trace?" + "+DATA.source.trace:""}${DATA.source.checkpoint?" + "+DATA.source.checkpoint:""}`;
document.getElementById("gen").textContent = DATA.generated_at;

function render(){
  const q = document.getElementById("q").value.toLowerCase();
  const kind = kindSel.value;
  const errOnly = document.getElementById("errOnly").checked;
  const tl = document.getElementById("timeline");
  tl.innerHTML = "";
  let shown = 0;
  (DATA.events||[]).forEach(ev=>{
    const blob = JSON.stringify(ev).toLowerCase();
    if (q && !blob.includes(q)) return;
    if (kind && ev.kind!==kind) return;
    if (errOnly && !(ev.is_error || ev.kind==="error")) return;
    shown++;
    const div = document.createElement("div");
    div.className = "ev " + ev.kind;
    let head = `<span class="seq">#${ev.seq}</span><span class="tag">${esc(ev.label||ev.kind)}</span>`;
    if (ev.ts) head += `<span class="meta">${esc(short(ev.ts,19))}</span>`;
    if (ev.tool) head += `<span class="tool">${esc(ev.tool)}()</span>`;
    if (ev.is_error) head += `<span class="tag" style="color:var(--err)">ERR</span>`;
    let body = "";
    if (ev.text!=null) body = ev.text;
    else if (ev.arguments!=null) body = typeof ev.arguments==="string"?ev.arguments:JSON.stringify(ev.arguments,null,1);
    else if (ev.content!=null) body = ev.content;
    if (ev.kind==="compaction")
      body = `📎 快照 ${ev.snapshot||""} · 锚点 ${ev.anchors_n} · 覆盖至 seq ${ev.covered_upto_seq}`;
    if (ev.kind==="error" && ev.source) body = `[${ev.source}] ` + body;
    div.innerHTML = head + `<div class="body">${esc(short(body, 280))}</div><div class="full">${esc(body)}</div>`;
    div.addEventListener("click", ()=>div.classList.toggle("open"));
    tl.appendChild(div);
    // checkpoint 标记：插在该 seq 之后（按 covered/挂载策略简化为顺序穿插）
  });
  document.getElementById("count").textContent = `显示 ${shown}/${DATA.summary.total}`;
  if (!shown) tl.innerHTML = `<div class="empty">无匹配事件</div>`;
}
["q","kindSel","errOnly"].forEach(id=>{
  document.getElementById(id).addEventListener("input", render);
});

// checkpoint 时间线穿插（按 ts 排序后按 seq 位置近似插入：checkpoint 无 seq，独立区块展示）
(function(){
  const box = document.getElementById("ckptList");
  const cps = DATA.checkpoints||[];
  if (!cps.length){ box.innerHTML = `<div class="empty">无 checkpoint 记录</div>`; return; }
  cps.forEach(cp=>{
    const d = document.createElement("div");
    d.className = "ckpt-mark";
    d.textContent = `◉ cp ${cp.checkpoint_id} · superstep ${cp.superstep} · ${cp.status}` +
                    (cp.pending_nodes && cp.pending_nodes.length ? ` · pending: ${cp.pending_nodes.join(",")}` : "");
    box.appendChild(d);
  });
})();

// span 树渲染：parent_id → 缩进树 + 时长条
(function(){
  const box = document.getElementById("spanTree");
  const spans = (DATA.spans||[]).slice();
  if (!spans.length){ box.innerHTML = `<div class="empty">无 trace/span 记录</div>`; return; }
  const byParent = {};
  spans.forEach(s=>{ const k = s.parent_id || ""; (byParent[k] = byParent[k]||[]).push(s); });
  const maxDur = Math.max(1, ...spans.map(s=>s.duration_ms||0));
  function emit(parent, depth){
    (byParent[parent]||[]).forEach(s=>{
      const d = document.createElement("div");
      d.className = "span" + (s.status==="error" ? " err" : "");
      const w = Math.round((s.duration_ms||0)/maxDur*260)+4;
      d.style.marginLeft = (depth*18)+"px";
      d.innerHTML = `<span class="name">${esc(s.name)}</span>` +
        `<span class="bar" style="width:${w}px"></span>` +
        ` <span class="dur">${s.duration_ms!=null? s.duration_ms.toFixed(1)+"ms":"…"}</span>` +
        (s.status==="error" ? ` <span style="color:var(--err)">${esc(short(s.error||"",80))}</span>` : "");
      box.appendChild(d);
      emit(s.id, depth+1);
    });
  }
  emit("", 0);
})();

render();
</script>
</body>
</html>
"""
