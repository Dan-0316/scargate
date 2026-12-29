"""Terminal audit formatter and zero-dependency single-file static HTML 4-card dashboard."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any


def render_audit_terminal(
    *,
    stage1: dict[str, Any],
    backtest: dict[str, Any],
    accounting: dict[str, Any] | None = None,
    agents_md_rows: list[dict[str, Any]] | None = None,
    hook_errors: int = 0,
) -> str:
    lines: list[str] = []
    f = stage1.get("funnel") or {}
    lines.append("=" * 68)
    lines.append("  scargate (吃一堑，长一闸) — Read-Only Audit & Backtest Report")
    lines.append("=" * 68)
    lines.append(
        f"  Sessions scanned : {f.get('sessions_scanned', 0)}  "
        f"(train={backtest.get('train_session_count', 0)}, holdout={backtest.get('holdout_session_count', 0)})"
    )
    lines.append(
        f"  Signals mined    : {f.get('correction_windows', 0)} correction windows | "
        f"{f.get('user_rejections', 0)} user rejections | {f.get('error_loops', 0)} >=3x error loops"
    )
    lines.append(
        f"  Shell parser     : {backtest.get('shell_events', 0)} shell calls | "
        f"unparsed={backtest.get('unparsed_shell_events', 0)} "
        f"({backtest.get('unparsed_shell_rate', 0.0) * 100:.2f}%)"
    )
    lines.append(f"  Hook runtime err : {hook_errors} (fail-open errors logged)")
    lines.append("")

    if accounting:
        t = accounting.get("totals") or {}
        lines.append(
            f"  Live Accounting  : Blocked={t.get('blocked', 0)} | "
            f"Verified Saves={t.get('verified_saves', 0)} | "
            f"False Positives={t.get('false_positives', 0)} | "
            f"Pending={t.get('pending', 0)} | Shadow Hits={t.get('shadow_hits', 0)}"
        )
        lines.append("")

    lines.append("  [Gate Backtest Results (Temporal Split)]")
    lines.append(f"  {'Gate ID':<32} {'Cond/Act':<15} {'Train':>6} {'Holdout':>8}  {'Verdict'}")
    lines.append("  " + "-" * 72)
    for g in backtest.get("gates") or []:
        ca = f"{g.get('condition_type', '')}/{g.get('action', '')}"
        lines.append(
            f"  {g.get('gate_id', ''):<32} {ca:<15} {g.get('train_hits', 0):>6} "
            f"{g.get('holdout_hits', 0):>8}  {g.get('verdict', '')}"
        )

    if agents_md_rows:
        lines.append("")
        lines.append(f"  [AGENTS.md Audit Matrix] ({len(agents_md_rows)} tracked rules)")
        for row in agents_md_rows[:12]:
            status = row.get("status", "yellow").upper()
            lines.append(f"  [{status:<6}] {row.get('text', '')[:76]}")

    lines.append("=" * 68)
    return "\n".join(lines)


def _svg_sparkline(points: list[int], width: int = 320, height: int = 72) -> str:
    if not points:
        points = [0, 0]
    if len(points) == 1:
        points = [points[0], points[0]]
    mx = max(max(points), 1)
    step = width / (len(points) - 1)
    coords = []
    for i, val in enumerate(points):
        x = round(i * step, 1)
        y = round(height - 10 - (val / mx) * (height - 20), 1)
        coords.append(f"{x},{y}")
    poly = " ".join(coords)
    return (
        f'<svg viewBox="0 0 {width} {height}" class="spark">'
        f'<polyline fill="none" stroke="#10b981" stroke-width="2.5" points="{poly}" />'
        f"</svg>"
    )


def render_static_html(
    *,
    stage1: dict[str, Any],
    backtest: dict[str, Any],
    accounting: dict[str, Any],
    agents_md_rows: list[dict[str, Any]] | None = None,
    soft_preferences: list[str] | None = None,
    hook_errors: int = 0,
) -> str:
    """Render zero-dependency single-file static HTML report containing all 4 core cards."""
    totals = accounting.get("totals") or {}
    gates = accounting.get("gates") or []
    bt_by_id = {g["gate_id"]: g for g in (backtest.get("gates") or [])}
    funnel = stage1.get("funnel") or {}

    active_gates = [g for g in gates if g.get("state") in ("enforce", "shadow", "candidate")]
    retired_gates = [g for g in gates if g.get("state") == "retired" or g.get("recommended_state") == "retired"]

    def esc(x: Any) -> str:
        return html.escape(str(x or ""))

    # Card 2: Before (mined scars) vs After (verified saves / backtest hits) timeline rows
    timeline_html = []
    for w in (stage1.get("correction_windows") or [])[:8]:
        timeline_html.append(
            f'<div class="tl-item scar">'
            f'<div class="tl-badge red">吃一堑 · {esc(w.get("client"))}</div>'
            f'<div class="tl-body"><strong>{esc(w.get("user_message")[:120])}</strong>'
            f'<div class="muted">keywords: {esc(", ".join(w.get("matched_keywords") or []))} · session {esc(str(w.get("session_id"))[:10])}</div></div>'
            f"</div>"
        )
    for g in gates:
        bt = bt_by_id.get(g["gate_id"], {})
        if g.get("verified_saves", 0) > 0 or bt.get("holdout_hits", 0) > 0:
            timeline_html.append(
                f'<div class="tl-item gate">'
                f'<div class="tl-badge green">长一闸 · {esc(g.get("gate_id"))}</div>'
                f'<div class="tl-body"><strong>Verified Saves: {g.get("verified_saves", 0)} · Holdout Hits: {bt.get("holdout_hits", 0)}</strong>'
                f'<div class="muted">state={esc(g.get("state"))} · action={esc(g.get("action"))} · scope={esc(g.get("scope"))}</div></div>'
                f"</div>"
            )
    if not timeline_html:
        timeline_html.append('<div class="muted">暂无历史对照样本。运行 <code>scar audit</code> 或 <code>scar mine</code> 导入会话。</div>')

    # Card 3: Active gates & Retired graveyard rows
    gate_rows_html = []
    for g in active_gates:
        bt = bt_by_id.get(g["gate_id"], {})
        st = g.get("state", "shadow")
        pill_cls = {"enforce": "green", "shadow": "amber", "candidate": "slate"}.get(st, "slate")
        gate_rows_html.append(
            f"<tr>"
            f"<td><code>{esc(g['gate_id'])}</code><div class='muted'>{esc(g.get('title'))}</div></td>"
            f"<td><span class='pill {pill_cls}'>{esc(st)}</span> <span class='pill slate'>{esc(g.get('action'))}</span></td>"
            f"<td><span class='pill slate'>{esc(g.get('scope'))}</span></td>"
            f"<td>{bt.get('train_hits', 0)} / {bt.get('holdout_hits', 0)}</td>"
            f"<td>{g.get('blocked', 0)} / <strong class='ok'>{g.get('verified_saves', 0)}</strong> / <span class='bad'>{g.get('false_positives', 0)}</span></td>"
            f"</tr>"
        )

    graveyard_html = []
    for g in retired_gates:
        reason = g.get("demotion_reason") or "Manually retired / bypassed"
        graveyard_html.append(
            f'<div class="grave-item"><strong><code>{esc(g["gate_id"])}</code></strong> '
            f'<span class="pill red">retired</span><div class="muted">{esc(reason)}</div></div>'
        )
    if not graveyard_html:
        graveyard_html.append('<div class="muted">退役坟场目前为空（当误拦或绕过达阈值时，门禁将自动降级/退役并在此留档）。</div>')

    # Card 4: AGENTS.md health matrix
    agents_rows_html = []
    for r in agents_md_rows or []:
        st = r.get("status", "yellow")
        cls = {"red": "red", "yellow": "amber", "green": "green"}.get(st, "amber")
        label = {"red": "红 · 曾被无视/未强制", "yellow": "黄 · 影子/待验证", "green": "绿 · 已门禁强制"}.get(st, st)
        agents_rows_html.append(
            f"<tr><td><span class='pill {cls}'>{esc(label)}</span></td>"
            f"<td>{esc(r.get('section', 'General'))}</td>"
            f"<td>{esc(r.get('text', ''))}</td>"
            f"<td>{esc(r.get('gate_id') or '—')}</td></tr>"
        )
    if not agents_rows_html:
        agents_rows_html.append('<tr><td colspan="4" class="muted">未指定 AGENTS.md，或暂未匹配到关联规则（可传 <code>--agents-md AGENTS.md</code>）。</td></tr>')

    soft_html = "".join(f"<li>{esc(p)} <span class='pill slate'>软偏好 · 未强制</span></li>" for p in (soft_preferences or []))
    if not soft_html:
        soft_html = '<li class="muted">暂无不可判定软偏好记录。</li>'

    # Sparkline points from train vs holdout hit counts
    spark_pts = [max(0, int(g.get("train_hits", 0))) for g in (backtest.get("gates") or [])] or [0, 0]

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>scargate — 吃一堑，长一闸 体检与功劳面板</title>
<style>
  :root {{ --bg:#0b1020; --card:#131a2e; --border:#24304d; --text:#e5ecf6; --muted:#93a4c3; --green:#10b981; --amber:#f59e0b; --red:#ef4444; --blue:#38bdf8; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--text); line-height:1.5; }}
  .wrap {{ max-width:1120px; margin:0 auto; padding:28px 20px 60px; }}
  header {{ display:flex; justify-content:space-between; align-items:flex-end; flex-wrap:wrap; gap:12px; margin-bottom:24px; border-bottom:1px solid var(--border); padding-bottom:16px; }}
  h1 {{ margin:0; font-size:24px; letter-spacing:-0.02em; }}
  .sub {{ color:var(--muted); font-size:13px; margin-top:4px; }}
  .grid-4 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:14px; margin-bottom:20px; }}
  .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }}
  .kpi .lbl {{ color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.04em; }}
  .kpi .val {{ font-size:28px; font-weight:700; margin-top:4px; }}
  .ok {{ color:var(--green); }} .warn {{ color:var(--amber); }} .bad {{ color:var(--red); }} .info {{ color:var(--blue); }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:20px; margin-bottom:20px; }}
  .card h2 {{ margin:0 0 12px; font-size:16px; display:flex; justify-content:space-between; align-items:center; }}
  .muted {{ color:var(--muted); font-size:12.5px; }}
  table {{ width:100%; border-collapse:collapse; font-size:13.5px; }}
  th, td {{ text-align:left; padding:10px 8px; border-bottom:1px solid var(--border); vertical-align:top; }}
  th {{ color:var(--muted); font-weight:600; font-size:12px; }}
  .pill {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11.5px; font-weight:600; }}
  .pill.green {{ background:rgba(16,185,129,.15); color:var(--green); }}
  .pill.amber {{ background:rgba(245,158,11,.15); color:var(--amber); }}
  .pill.red {{ background:rgba(239,68,68,.15); color:var(--red); }}
  .pill.slate {{ background:rgba(148,163,184,.14); color:#cbd5e1; }}
  .tl-item {{ display:flex; gap:12px; align-items:flex-start; padding:10px 0; border-bottom:1px dashed var(--border); }}
  .tl-item:last-child {{ border-bottom:none; }}
  .tl-badge {{ min-width:136px; text-align:center; padding:4px 8px; border-radius:8px; font-size:12px; font-weight:600; }}
  .tl-badge.red {{ background:rgba(239,68,68,.15); color:var(--red); }}
  .tl-badge.green {{ background:rgba(16,185,129,.15); color:var(--green); }}
  .grave-item {{ padding:10px 12px; border:1px solid var(--border); border-radius:10px; margin-bottom:8px; background:rgba(239,68,68,.04); }}
  .spark {{ width:100%; max-width:320px; height:64px; }}
  code {{ background:rgba(148,163,184,.14); padding:1px 5px; border-radius:4px; font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:12px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>scargate · 吃一堑，长一闸</h1>
      <div class="sub">零常驻后台 · 零向量库 · 100% 本地离线面板 · 扫描会话 {funnel.get("sessions_scanned", 0)} 个（训练 {backtest.get("train_session_count", 0)} / 留出 {backtest.get("holdout_session_count", 0)}）</div>
    </div>
    <div class="muted">Shell 未解析率：{backtest.get("unparsed_shell_rate", 0.0) * 100:.2f}% · 钩子异常放行：{hook_errors}</div>
  </header>

  <section class="grid-4">
    <div class="kpi"><div class="lbl">Verified Saves（拦截后合规完成）</div><div class="val ok">{totals.get("verified_saves", 0)}</div><div class="muted">严格 5 条件核验，不虚报</div></div>
    <div class="kpi"><div class="lbl">硬拦截 / 未决（Blocked / Pending）</div><div class="val info">{totals.get("blocked", 0)} / {totals.get("pending", 0)}</div><div class="muted">影子观察命中：{totals.get("shadow_hits", 0)}</div></div>
    <div class="kpi"><div class="lbl">诚实误拦数（False Positives）</div><div class="val bad">{totals.get("false_positives", 0)}</div><div class="muted">绕过数：{totals.get("bypasses", 0)}（超阈值自动退役）</div></div>
    <div class="kpi"><div class="lbl">历史纠偏窗口（Mined Scars）</div><div class="val warn">{funnel.get("correction_windows", 0)}</div><div class="muted">拒绝 {funnel.get("user_rejections", 0)} · 连错循环 {funnel.get("error_loops", 0)}</div></div>
  </section>

  <section class="card">
    <h2>① 功劳与回测趋势 <span class="muted">时间切分点：{esc(backtest.get("cutoff_timestamp") or "N/A")}</span></h2>
    {_svg_sparkline(spark_pts)}
    <div class="muted">说明：Verified Saves 仅表示“拦截后未绕过且有确定性合规恢复证据并正常结束”，反事实因果提升由在线对照实验报告。</div>
  </section>

  <section class="card">
    <h2>② “吃一堑 vs 长一闸”前后对照时间线</h2>
    {"".join(timeline_html)}
  </section>

  <section class="card">
    <h2>③ 门禁功勋榜 & 退役坟场 <span class="muted">活跃 Enforce 上限 15 条</span></h2>
    <table>
      <thead><tr><th>门禁 ID / 说明</th><th>状态 / 动作</th><th>作用域</th><th>回测（训练 / 留出）</th><th>拦截 / Saves / 误拦</th></tr></thead>
      <tbody>{"".join(gate_rows_html) or '<tr><td colspan="5" class="muted">暂无门禁规则。</td></tr>'}</tbody>
    </table>
    <h3 style="margin:18px 0 8px;font-size:14px;color:var(--muted);">🪦 退役坟场（自动降级 / 淘汰留档）</h3>
    {"".join(graveyard_html)}
  </section>

  <section class="card">
    <h2>④ AGENTS.md 红黄绿体检矩阵 & 个人软偏好卡</h2>
    <table>
      <thead><tr><th>状态</th><th>章节</th><th>规则内容</th><th>对应门禁</th></tr></thead>
      <tbody>{"".join(agents_rows_html)}</tbody>
    </table>
    <h3 style="margin:18px 0 8px;font-size:14px;color:var(--muted);">📝 个人软偏好卡（不可确定化，诚实标注未强制）</h3>
    <ul>{soft_html}</ul>
  </section>
</div>
</body>
</html>
"""


def write_static_report(out_path: Path, **kwargs: Any) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render_static_html(**kwargs), encoding="utf-8")
    return out_path
