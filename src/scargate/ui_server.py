"""On-demand local 4-tab console (`scar ui`) — zero background daemon, zero Node/npm build.

SECURITY CONTRACT (hardened per Cantus Checkpoint #3):
- Bind strictly to 127.0.0.1 on an ephemeral random port (`port=0`).
- Root URL `/?token=<launch_token>` exchanges token into an `HttpOnly; SameSite=Strict` cookie
  and redirects to `/` (preventing token leakage in browser history); `/api/*` accepts header
  `X-Scargate-Token` or that HttpOnly cookie (never `?token=` query string!).
- Strictly validate `Host`, `Origin` (on POST), `Content-Type: application/json`, and safe `Content-Length`.
- Byte-encoded `secrets.compare_digest` (safe against non-ASCII `TypeError`).
- ZERO inline `onclick` handlers (eliminates stored XSS from untrusted repo gate IDs); strict CSP with per-launch nonce.
- `pin_save` validates via `validate_gate`, binds to server-side `pin_preview` cache, rejects missing `project_dir`,
  and uses a `threading.Lock` around all file writes.
"""

from __future__ import annotations

import json
import secrets
import threading
import webbrowser
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from scargate import __version__
from scargate.adapters import detect_clients
from scargate.backtest import backtest_gates_temporal
from scargate.dsl import (
    MAX_ACTIVE_ENFORCE_BUDGET,
    compile_gates,
    load_gates_dir,
    save_gate,
    validate_gate,
)
from scargate.importers import SUPPORTED_CLIENTS, load_sessions
from scargate.lifecycle import (
    _read_jsonl,
    apply_lifecycle_transitions,
    compute_gate_accounting,
    load_feedback_map,
    record_feedback,
)
from scargate.miner import (
    archive_soft_preference,
    extract_stage1_signals,
    load_soft_preferences,
    parse_agents_md_rules,
    pin_rule,
)
from scargate.providers import build_provider

ALLOWED_ACTIONS = {"set_mode", "reconcile", "pin_preview", "pin_save", "mark_feedback"}
ALLOWED_UI_PROVIDERS = {"auto", "qodercli", "claude", "byok"}


class UIContext:
    def __init__(
        self,
        *,
        state_dir: Path,
        clients: list[str] | tuple[str, ...] = SUPPORTED_CLIENTS,
        agents_md: Path | None = None,
        project_dir: Path | None = None,
        sessions: list[dict[str, Any]] | None = None,
        provider_override: Any = None,
    ) -> None:
        self.state_dir = state_dir
        self.clients = list(clients)
        self.agents_md = agents_md
        self.project_dir = project_dir
        self._sessions = sessions
        self._provider_override = provider_override
        self.token = secrets.token_urlsafe(24)
        self.csp_nonce = secrets.token_urlsafe(16)
        self._lock = threading.Lock()
        self._preview_cache: dict[str, dict[str, Any]] = {}

    def get_sessions(self) -> list[dict[str, Any]]:
        if self._sessions is None:
            self._sessions = load_sessions(self.clients)
        return self._sessions

    def _current_mode(self) -> str:
        comp = self.state_dir / "compiled_gates.json"
        if not comp.exists():
            return "shadow"
        # Fail loudly on corrupt compiled file instead of silently downgrading to shadow
        data = json.loads(comp.read_text(encoding="utf-8-sig"))
        return str(data.get("mode", "shadow"))

    def build_state(self) -> dict[str, Any]:
        with self._lock:
            sessions = self.get_sessions()
            stage1 = extract_stage1_signals(sessions)
            gates = load_gates_dir(self.state_dir / "gates", scope="global")
            if self.project_dir is not None:
                gates.extend(load_gates_dir(self.project_dir / ".scargate" / "gates", scope="project"))
            bt = backtest_gates_temporal(gates, sessions, split_ratio=0.7)
            ledger = _read_jsonl(self.state_dir / "ledger.jsonl")
            fb = load_feedback_map(self.state_dir)
            accounting = compute_gate_accounting(gates, ledger, state_dir=self.state_dir, feedback_map=fb)
            hook_errors = len(_read_jsonl(self.state_dir / "errors.jsonl"))
            soft_prefs = load_soft_preferences(self.state_dir)

            agents_rows: list[dict[str, Any]] = []
            if self.agents_md and self.agents_md.exists():
                by_line = {
                    str((g.get("provenance") or {}).get("agents_md_line") or ""): g
                    for g in gates
                    if (g.get("provenance") or {}).get("agents_md_line")
                }
                for r in parse_agents_md_rules(self.agents_md):
                    linked = by_line.get(str(r["line"]))
                    st = ("green" if linked.get("state") == "enforce" else "yellow") if linked else "red"
                    agents_rows.append({**r, "status": st, "gate_id": linked["id"] if linked else ""})

            bt_map = {g["gate_id"]: g for g in bt["gates"]}
            acc_map = {g["gate_id"]: g for g in accounting["gates"]}
            gate_cards = [{**g, "backtest": bt_map.get(g["id"], {}), "accounting": acc_map.get(g["id"], {})} for g in gates]

            return {
                "version": __version__,
                "mode": self._current_mode(),
                "max_enforce_budget": MAX_ACTIVE_ENFORCE_BUDGET,
                "hook_errors": hook_errors,
                "funnel": stage1["funnel"],
                "scars_preview": stage1["correction_windows"][:12],
                "backtest_summary": {
                    "cutoff": bt["cutoff_timestamp"],
                    "train_sessions": bt["train_session_count"],
                    "holdout_sessions": bt["holdout_session_count"],
                    "unparsed_shell_rate": bt["unparsed_shell_rate"],
                },
                "totals": accounting["totals"],
                "gates": gate_cards,
                "agents_md_rows": agents_rows,
                "soft_preferences": soft_prefs,
                "clients": detect_clients(),
            }

    def run_action(self, body: dict[str, Any]) -> dict[str, Any]:
        action = str(body.get("action") or "")
        if action not in ALLOWED_ACTIONS:
            raise ValueError(f"Action '{action}' is not in whitelist {sorted(ALLOWED_ACTIONS)}")

        with self._lock:
            if action == "set_mode":
                gid = str(body.get("gate_id") or "")
                new_mode = str(body.get("new_mode") or "")
                scope = str(body.get("scope") or "global")
                if new_mode not in ("enforce", "shadow", "hint", "retired"):
                    raise ValueError("Invalid new_mode")
                if scope == "project" and self.project_dir is None:
                    raise ValueError("No project directory configured for project scope")
                gdir = (self.project_dir / ".scargate" / "gates") if (scope == "project" and self.project_dir) else (self.state_dir / "gates")
                for f in sorted(gdir.glob("*.json")) if gdir.exists() else []:
                    g = json.loads(f.read_text(encoding="utf-8-sig"))
                    if g.get("id") == gid:
                        if new_mode == "hint":
                            if g.get("action") != "hint":
                                g["original_action"] = g.get("action", "deny")
                            g["action"] = "hint"
                            g["state"] = "enforce"
                        elif new_mode == "enforce":
                            if g.get("action") == "hint" and g.get("original_action") in ("deny", "ask"):
                                g["action"] = g["original_action"]
                            g["state"] = "enforce"
                        else:
                            g["state"] = new_mode
                        save_gate(gdir, g)
                        _, _, warns = compile_gates(self.state_dir, project_dir=self.project_dir, mode=self._current_mode())
                        return {"ok": True, "gate_id": gid, "state": g["state"], "action": g["action"], "warnings": warns}
                raise ValueError(f"Gate '{gid}' not found")

            if action == "reconcile":
                res = apply_lifecycle_transitions(self.state_dir, project_dir=self.project_dir)
                return {"ok": True, "transitions": res["transitions"]}

            if action == "mark_feedback":
                gid = str(body.get("gate_id") or "")
                eid = str(body.get("event_id") or "")
                lbl = str(body.get("label") or "")
                if lbl not in ("false_positive", "true_save", "mute"):
                    raise ValueError("Invalid feedback label")
                record_feedback(self.state_dir, eid, gid, lbl, note=str(body.get("note") or ""))
                return {"ok": True}

            if action == "pin_preview":
                rule_text = str(body.get("rule") or "").strip()
                if not rule_text:
                    raise ValueError("Rule text is required")
                scope = str(body.get("scope") or "global")
                if scope not in ("global", "project"):
                    raise ValueError("Invalid scope")
                if scope == "project" and self.project_dir is None:
                    raise ValueError("No project directory configured for project scope")
                prov_name = str(body.get("provider") or "auto").lower()
                if prov_name not in ALLOWED_UI_PROVIDERS:
                    raise ValueError(f"Provider must be one of {sorted(ALLOWED_UI_PROVIDERS)}")
                prov = self._provider_override or build_provider({"provider": prov_name, "model": str(body.get("model") or "fast")})
                res = pin_rule(rule_text, prov, self.get_sessions(), scope=scope)
                pid = secrets.token_urlsafe(12)
                self._preview_cache[pid] = res
                # Bound cache size
                if len(self._preview_cache) > 20:
                    self._preview_cache.pop(next(iter(self._preview_cache)))
                return {"ok": True, "preview_id": pid, "result": res}

            if action == "pin_save":
                # P0-14: Bind strictly to a validated server-side `pin_preview` result!
                pid = str(body.get("preview_id") or "")
                if pid not in self._preview_cache:
                    raise ValueError("Invalid or expired preview_id; run pin_preview first")
                cached = self._preview_cache.pop(pid)
                if not cached.get("enforceable"):
                    archive_soft_preference(
                        self.state_dir,
                        str(cached.get("soft_text") or ""),
                        reason=str(cached.get("reason") or "Pinned soft preference"),
                    )
                    return {"ok": True, "archived_soft": True}
                gate = dict(cached["gate"])
                req_state = str(body.get("state") or "shadow")
                if req_state not in ("shadow", "enforce"):
                    raise ValueError("pin_save state must be 'shadow' or 'enforce'")
                scope = str(gate.get("scope") or "global")
                if scope == "project" and self.project_dir is None:
                    raise ValueError("No project directory configured for project scope")
                gate["state"] = req_state
                errs = validate_gate(gate)
                if errs:
                    raise ValueError(f"Invalid gate schema: {'; '.join(errs)}")
                gdir = (self.project_dir / ".scargate" / "gates") if (scope == "project" and self.project_dir) else (self.state_dir / "gates")
                saved = save_gate(gdir, gate)
                _, _, warns = compile_gates(self.state_dir, project_dir=self.project_dir, mode=self._current_mode())
                return {"ok": True, "saved_path": str(saved), "gate_id": gate["id"], "state": gate["state"], "warnings": warns}

        raise ValueError("Unhandled action")


def _render_ui_html(token: str, csp_nonce: str) -> str:
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>scargate 控制台 · 吃一堑，长一闸</title>
<style>
  :root {{ --bg:#0b1020; --card:#131a2e; --border:#24304d; --text:#e5ecf6; --muted:#93a4c3; --green:#10b981; --amber:#f59e0b; --red:#ef4444; --blue:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--text); }}
  .wrap {{ max-width:1160px; margin:0 auto; padding:22px 20px 60px; }}
  header {{ display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; border-bottom:1px solid var(--border); padding-bottom:14px; margin-bottom:18px; }}
  h1 {{ margin:0; font-size:21px; }}
  .tabs {{ display:flex; gap:8px; flex-wrap:wrap; margin-bottom:18px; }}
  .tab {{ background:var(--card); color:var(--muted); border:1px solid var(--border); padding:8px 14px; border-radius:10px; cursor:pointer; font-size:13.5px; font-weight:600; }}
  .tab.active {{ color:var(--text); border-color:var(--blue); background:rgba(56,189,248,.12); }}
  .panel {{ display:none; }} .panel.active {{ display:block; }}
  .grid-4 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin-bottom:18px; }}
  .kpi, .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; margin-bottom:16px; }}
  .kpi .lbl {{ color:var(--muted); font-size:12px; }} .kpi .val {{ font-size:26px; font-weight:700; margin-top:4px; }}
  .ok {{ color:var(--green); }} .warn {{ color:var(--amber); }} .bad {{ color:var(--red); }} .info {{ color:var(--blue); }} .muted {{ color:var(--muted); font-size:12.5px; }}
  .pill {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11.5px; font-weight:600; }}
  .pill.green {{ background:rgba(16,185,129,.15); color:var(--green); }} .pill.amber {{ background:rgba(245,158,11,.15); color:var(--amber); }}
  .pill.red {{ background:rgba(239,68,68,.15); color:var(--red); }} .pill.slate {{ background:rgba(148,163,184,.14); color:#cbd5e1; }}
  button.btn {{ background:#1d2844; color:var(--text); border:1px solid var(--border); padding:5px 10px; border-radius:8px; cursor:pointer; font-size:12px; margin-right:4px; }}
  button.btn:hover {{ border-color:var(--blue); }}
  button.btn.primary {{ background:var(--green); color:#04130d; border-color:var(--green); font-weight:700; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ text-align:left; padding:9px 8px; border-bottom:1px solid var(--border); vertical-align:top; }}
  th {{ color:var(--muted); font-size:12px; }}
  select, textarea {{ width:100%; background:#0e1528; color:var(--text); border:1px solid var(--border); border-radius:8px; padding:10px; font-size:13.5px; }}
  pre {{ background:#090e1a; padding:12px; border-radius:8px; overflow:auto; font-size:12px; border:1px solid var(--border); }}
  .lane-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); gap:12px; }}
  .gate-card {{ background:#0f1629; border:1px solid var(--border); border-radius:10px; padding:12px; margin-bottom:10px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div><h1>scargate 控制台 · 吃一堑，长一闸</h1><div class="muted" id="hdr-sub">加载本地账本中...</div></div>
    <div><button class="btn" data-ui-cmd="reconcile">执行生命周期自动降级同步</button><button class="btn" data-ui-cmd="refresh">刷新</button></div>
  </header>

  <nav class="tabs" id="tab-bar">
    <button class="tab active" data-tab="overview">📊 功劳与体检总览</button>
    <button class="tab" data-tab="gates">🛡️ 门禁控制台</button>
    <button class="tab" data-tab="lab">⚡ 定向进化实验室</button>
    <button class="tab" data-tab="clients">🔌 客户端与提供方设置</button>
  </nav>

  <section id="tab-overview" class="panel active">
    <div class="grid-4" id="kpis"></div>
    <div class="card"><h3>“吃一堑 vs 长一闸”近期纠偏样本</h3><div id="scars-list"></div></div>
    <div class="card"><h3>AGENTS.md 红黄绿体检表</h3><table><thead><tr><th>状态</th><th>章节</th><th>规则</th><th>关联门禁</th></tr></thead><tbody id="agents-body"></tbody></table></div>
    <div class="card"><h3>📝 个人软偏好卡（未强制）</h3><ul id="soft-list"></ul></div>
  </section>

  <section id="tab-gates" class="panel"><div class="lane-grid" id="lanes"></div></section>

  <section id="tab-lab" class="panel">
    <div class="card">
      <h3>⚡ 输入一句自然语言规矩 → 翻译 DSL + 1 秒历史离线回测</h3>
      <p class="muted">离线回测全程 0 Token 在本地运行；仅翻译规矩本身会调用所选提供方。</p>
      <textarea id="pin-input" rows="3" placeholder="输入你想给 AI 立的规矩..."></textarea>
      <div style="margin-top:10px;display:flex;gap:8px;align-items:center;">
        <select id="pin-scope" style="width:180px;"><option value="global">全局作用域 (~/.scargate)</option><option value="project">项目作用域 (.scargate)</option></select>
        <button class="btn primary" data-ui-cmd="pin-preview">翻译并回测历史</button>
      </div>
      <div id="pin-result" style="margin-top:14px;"></div>
    </div>
  </section>

  <section id="tab-clients" class="panel">
    <div class="card">
      <h3>本机已探测 AI 客户端（安全只读视图 · 复制命令执行挂载/卸载）</h3>
      <table><thead><tr><th>客户端</th><th>支持状态</th><th>已安装</th><th>已挂载</th><th>配置文件</th><th>一键复制命令</th></tr></thead><tbody id="clients-body"></tbody></table>
    </div>
  </section>
</div>
<script nonce="{csp_nonce}">
const TOKEN = {json.dumps(token)};
let LAST_PREVIEW_ID = null;

function esc(s) {{ return String(s ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c])); }}
async function apiGet(path) {{
  const r = await fetch(path, {{ headers: {{ 'X-Scargate-Token': TOKEN }} }});
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}}
async function apiPost(payload) {{
  const r = await fetch('/api/action', {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json', 'X-Scargate-Token': TOKEN }},
    body: JSON.stringify(payload)
  }});
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || 'Request failed');
  return data;
}}
document.addEventListener('click', async (ev) => {{
  const btn = ev.target.closest('button');
  if (!btn) return;
  if (btn.dataset.tab) {{
    document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
    document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
    document.getElementById('tab-' + btn.dataset.tab).classList.add('active');
    btn.classList.add('active');
    return;
  }}
  if (btn.dataset.mode && btn.dataset.gateId) {{
    if (btn.dataset.mode === 'retired' && !confirm('确认退役门禁 ' + btn.dataset.gateId + ' ？')) return;
    await apiPost({{ action: 'set_mode', gate_id: btn.dataset.gateId, scope: btn.dataset.scope, new_mode: btn.dataset.mode }});
    await refresh();
    return;
  }}
  const cmd = btn.dataset.uiCmd;
  if (cmd === 'refresh') {{ await refresh(); }}
  else if (cmd === 'reconcile') {{
    const res = await apiPost({{ action: 'reconcile' }});
    alert(res.transitions.length ? ('已降级 ' + res.transitions.length + ' 条门禁') : '当前无需降级');
    await refresh();
  }}
  else if (cmd === 'pin-preview') {{
    const rule = document.getElementById('pin-input').value.trim();
    if (!rule) return;
    const out = document.getElementById('pin-result');
    out.innerHTML = '<div class="muted">正在翻译并跑本地离线回测...</div>';
    try {{
      const res = await apiPost({{ action: 'pin_preview', rule, scope: document.getElementById('pin-scope').value }});
      LAST_PREVIEW_ID = res.preview_id;
      const p = res.result;
      if (!p.enforceable) {{
        out.innerHTML = `<div class="gate-card"><span class="pill slate">软偏好 · 未强制</span><p>${{esc(p.reason)}}</p><button class="btn primary" data-ui-cmd="pin-save" data-save-state="shadow">归档到个人软偏好卡</button></div>`;
      }} else {{
        const bt = p.backtest || {{}};
        const samples = (bt.sample_hits || []).slice(0,5).map(s => `<li><code>[${{esc(s.client)}}:${{esc(s.session_id)}}]</code> ${{esc(s.preview)}}</li>`).join('');
        out.innerHTML = `<div class="gate-card"><div><strong>${{esc(p.gate.id)}}</strong> · 历史离线回测命中 <strong>${{bt.total_hits ?? 0}}</strong> 次（跨 ${{bt.sessions_hit ?? 0}} 个会话）</div><pre>${{esc(JSON.stringify(p.gate, null, 2))}}</pre><ul>${{samples || '<li class="muted">历史会话中未命中</li>'}}</ul><button class="btn primary" data-ui-cmd="pin-save" data-save-state="shadow">保存为影子观察</button><button class="btn" data-ui-cmd="pin-save" data-save-state="enforce">直接开启硬拦截</button></div>`;
      }}
    }} catch (e) {{ out.innerHTML = `<div class="bad">失败：${{esc(e.message)}}</div>`; }}
  }}
  else if (cmd === 'pin-save' && LAST_PREVIEW_ID) {{
    await apiPost({{ action: 'pin_save', preview_id: LAST_PREVIEW_ID, state: btn.dataset.saveState || 'shadow' }});
    LAST_PREVIEW_ID = null;
    alert('已保存并重新编译！');
    await refresh();
  }}
}});
async function refresh() {{
  const s = await apiGet('/api/state');
  const enCnt = s.gates.filter(g => g.state === 'enforce').length;
  document.getElementById('hdr-sub').textContent = `v${{s.version}} · 模式=${{s.mode}} · Enforce ${{enCnt}}/${{s.max_enforce_budget}} · 会话=${{s.funnel.sessions_scanned}} · 异常=${{s.hook_errors}}`;
  document.getElementById('kpis').innerHTML = `
    <div class="kpi"><div class="lbl">Verified Saves（拦截后合规完成）</div><div class="val ok">${{s.totals.verified_saves}}</div></div>
    <div class="kpi"><div class="lbl">硬拦截 / 未决</div><div class="val info">${{s.totals.blocked}} / ${{s.totals.pending}}</div></div>
    <div class="kpi"><div class="lbl">诚实误拦 / 绕过</div><div class="val bad">${{s.totals.false_positives}} / ${{s.totals.bypasses}}</div></div>
    <div class="kpi"><div class="lbl">历史纠偏窗口</div><div class="val warn">${{s.funnel.correction_windows}}</div></div>`;
  document.getElementById('scars-list').innerHTML = (s.scars_preview || []).map(w => `<div style="padding:6px 0;border-bottom:1px dashed var(--border);"><span class="pill red">${{esc(w.client)}}</span> <strong>${{esc(w.user_message)}}</strong></div>`).join('') || '<div class="muted">暂无样本</div>';
  document.getElementById('agents-body').innerHTML = (s.agents_md_rows || []).map(r => `<tr><td><span class="pill ${{r.status==='green'?'green':r.status==='red'?'red':'amber'}}">${{esc(r.status)}}</span></td><td>${{esc(r.section)}}</td><td>${{esc(r.text)}}</td><td><code>${{esc(r.gate_id||'—')}}</code></td></tr>`).join('') || '<tr><td colspan="4" class="muted">未指定 AGENTS.md</td></tr>';
  document.getElementById('soft-list').innerHTML = (s.soft_preferences || []).map(p => `<li>${{esc(p)}} <span class="pill slate">软偏好 · 未强制</span></li>`).join('') || '<li class="muted">暂无软偏好</li>';
  const groups = [['candidate','📝 待批阅候选'],['shadow','👁️ 影子观察'],['enforce','🛡️ 强制生效'],['retired','🪦 退役坟场']];
  document.getElementById('lanes').innerHTML = groups.map(([st, title]) => {{
    const items = s.gates.filter(g => g.state === st);
    const cards = items.map(g => {{
      const bt = g.backtest || {{}}; const ac = g.accounting || {{}};
      return `<div class="gate-card"><div><strong><code>${{esc(g.id)}}</code></strong> <span class="pill slate">${{esc(g.action)}}</span> <span class="pill slate">${{esc(g.scope)}}</span></div><div class="muted" style="margin:4px 0;">${{esc(g.reason)}}</div><div class="muted">回测: train=${{bt.train_hits??0}} / holdout=${{bt.holdout_hits??0}} (${{esc(bt.verdict||'—')}}) · Saves=${{ac.verified_saves??0}} FP=${{ac.false_positives??0}}</div><div style="margin-top:8px;"><button class="btn" data-gate-id="${{esc(g.id)}}" data-scope="${{esc(g.scope)}}" data-mode="enforce">Enforce</button><button class="btn" data-gate-id="${{esc(g.id)}}" data-scope="${{esc(g.scope)}}" data-mode="shadow">Shadow</button><button class="btn" data-gate-id="${{esc(g.id)}}" data-scope="${{esc(g.scope)}}" data-mode="hint">Hint</button><button class="btn" data-gate-id="${{esc(g.id)}}" data-scope="${{esc(g.scope)}}" data-mode="retired">Retire</button></div></div>`;
    }}).join('') || '<div class="muted">空</div>';
    return `<div class="card"><h3>${{title}} (${{items.length}})</h3>${{cards}}</div>`;
  }}).join('');
  document.getElementById('clients-body').innerHTML = (s.clients || []).map(c => `<tr><td><strong>${{esc(c.client)}}</strong></td><td><span class="pill ${{c.support_level==='verified'?'green':'amber'}}">${{esc(c.support_level)}}</span></td><td>${{c.installed?'✅':'—'}}</td><td>${{c.mounted?'✅':'未挂载'}}</td><td><code>${{esc(c.config_path)}}</code></td><td><code>scar init --client ${{esc(c.client)}} --shadow</code></td></tr>`).join('');
}}
refresh();
</script>
</body>
</html>"""


def _safe_eq(a: str, b: str) -> bool:
    return secrets.compare_digest(a.encode("utf-8", "replace"), b.encode("utf-8", "replace"))


def create_ui_server(ctx: UIContext, *, port: int = 0) -> ThreadingHTTPServer:
    """Create localhost-only HTTP server with Host/Origin/Cookie/Token/CSP hardening."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _allowed_hosts(self) -> set[str]:
            p = self.server.server_port
            return {f"127.0.0.1:{p}", f"localhost:{p}"}

        def _valid_host(self) -> bool:
            return (self.headers.get("Host") or "").strip().lower() in self._allowed_hosts()

        def _valid_origin_for_post(self) -> bool:
            origin = (self.headers.get("Origin") or "").strip().lower()
            if not origin:
                return True  # Non-browser CLI/curl clients omit Origin; token header still required
            return origin in {f"http://{h}" for h in self._allowed_hosts()}

        def _cookie_token(self) -> str:
            raw = self.headers.get("Cookie") or ""
            if not raw:
                return ""
            c = SimpleCookie()
            try:
                c.load(raw)
                return c["scargate_tok"].value if "scargate_tok" in c else ""
            except Exception:
                return ""

        def _valid_api_token(self) -> bool:
            hdr = self.headers.get("X-Scargate-Token") or ""
            ck = self._cookie_token()
            return _safe_eq(hdr, ctx.token) or _safe_eq(ck, ctx.token)

        def _send_json(self, status: int, data: dict[str, Any]) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if not self._valid_host():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid Host header"})
                return
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)

            if parsed.path == "/":
                qtok = (query.get("token") or [""])[0]
                if qtok and _safe_eq(qtok, ctx.token):
                    # Exchange query token into HttpOnly SameSite=Strict cookie and strip from URL
                    self.send_response(HTTPStatus.FOUND)
                    self.send_header("Set-Cookie", f"scargate_tok={ctx.token}; HttpOnly; SameSite=Strict; Path=/")
                    self.send_header("Location", "/")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return
                if not self._valid_api_token():
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Missing or invalid scargate token"})
                    return
                body = _render_ui_html(ctx.token, ctx.csp_nonce).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Security-Policy", f"default-src 'self'; script-src 'nonce-{ctx.csp_nonce}'; style-src 'unsafe-inline'")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return

            if parsed.path == "/api/state":
                if not self._valid_api_token():
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Missing or invalid scargate token"})
                    return
                self._send_json(HTTPStatus.OK, ctx.build_state())
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            if not self._valid_host() or not self._valid_origin_for_post():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid Host or Origin header"})
                return
            if not self._valid_api_token():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Missing or invalid scargate token"})
                return
            parsed = urlparse(self.path)
            if parsed.path != "/api/action":
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                return
            ctype = (self.headers.get("Content-Type") or "").lower()
            if "application/json" not in ctype:
                self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Content-Type must be application/json"})
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
                if length < 0 or length > 262_144:
                    raise ValueError("Invalid Content-Length")
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                result = ctx.run_action(body if isinstance(body, dict) else {})
                self._send_json(HTTPStatus.OK, result)
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def run_ui_server(
    *,
    state_dir: Path,
    clients: list[str] | tuple[str, ...] = SUPPORTED_CLIENTS,
    agents_md: Path | None = None,
    project_dir: Path | None = None,
    open_browser: bool = True,
) -> None:
    ctx = UIContext(state_dir=state_dir, clients=clients, agents_md=agents_md, project_dir=project_dir)
    server = create_ui_server(ctx, port=0)
    url = f"http://127.0.0.1:{server.server_port}/?token={ctx.token}"
    print(f"scargate UI running (on-demand, press Ctrl+C to stop): {url}")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped scargate UI (0 background processes remaining).")
    finally:
        server.server_close()
