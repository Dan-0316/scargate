"""Terminal audit formatter and zero-dependency single-file static HTML report."""

from __future__ import annotations

import html
from importlib.resources import files as resource_files
from pathlib import Path
from typing import Any

_EMBLEM_SVG = (
    '<svg viewBox="0 0 32 32" width="28" height="28" fill="none" aria-hidden="true">'
    '<path d="M3 29V8.5A5.5 5.5 0 0 1 8.5 3H17.5L11.5 9H9V29H3Z" fill="currentColor"/>'
    '<path d="M22.5 3H23.5A5.5 5.5 0 0 1 29 8.5V29H23V9H16.5L22.5 3Z" fill="currentColor"/>'
    '<path d="M18.5 15.5H23V21.5H12.5L18.5 15.5Z" fill="var(--brand-blade)"/>'
    "</svg>"
)

_WORDMARK_SVG = (
    '<svg viewBox="0 0 144 32" width="112" height="24" fill="none" aria-label="Scargate">'
    '<path d="M16.2 7.2L13.5 9.9C12.3 8.8 10.8 8.3 9.0 8.3C6.5 8.3 5.1 9.4 5.1 11.0C5.1 12.6 6.4 13.4 9.8 14.1C14.7 15.1 17.5 16.9 17.5 20.6C17.5 24.7 14.1 27.3 9.2 27.3C5.4 27.3 2.5 25.9 0.8 23.8L3.6 21.0C4.9 22.6 6.8 23.5 9.3 23.5C11.9 23.5 13.5 22.4 13.5 20.7C13.5 19.1 12.3 18.2 8.7 17.5C4.1 16.5 1.3 14.9 1.3 11.1C1.3 7.2 4.6 4.6 9.1 4.6C12.2 4.6 14.7 5.6 16.2 7.2Z" fill="currentColor"/>'
    '<path d="M33.8 14.4L31.1 16.8C30.2 15.5 28.9 14.8 27.2 14.8C24.5 14.8 22.8 16.8 22.8 19.5C22.8 22.2 24.5 24.1 27.2 24.1C28.9 24.1 30.3 23.3 31.3 22.0L34.0 24.3C32.4 26.3 30.0 27.4 27.0 27.4C22.2 27.4 19.0 24.1 19.0 19.5C19.0 14.8 22.3 11.5 27.1 11.5C30.0 11.5 32.3 12.6 33.8 14.4Z" fill="currentColor"/>'
    '<path d="M49.6 17.2V27H46.1V25.0C44.9 26.6 43.1 27.4 40.9 27.4C37.6 27.4 35.4 25.4 35.4 22.7C35.4 19.7 37.8 18.0 42.1 17.8L46.0 17.6V17.1C46.0 15.4 44.7 14.5 42.6 14.5C40.7 14.5 39.2 15.1 38.0 16.2L36.0 13.7C37.7 12.2 40.0 11.5 42.9 11.5C47.2 11.5 49.6 13.6 49.6 17.2ZM46.0 21.1V20.2L42.5 20.4C40.2 20.5 39.1 21.2 39.1 22.5C39.1 23.8 40.2 24.5 41.9 24.5C44.3 24.5 46.0 23.1 46.0 21.1Z" fill="currentColor"/>'
    '<path d="M53.1 11.9H56.6V14.4C57.7 12.4 59.4 11.5 61.8 11.5H62.8L60.4 15.0H60.0C57.8 15.0 56.8 16.6 56.8 19.6V27H53.1V11.9Z" fill="currentColor"/>'
    '<path d="M78.9 11.9V25.5C78.9 30.0 75.7 32.0 70.9 32.0C68.1 32.0 65.8 31.2 64.2 29.8L66.8 27.1C67.9 28.1 69.3 28.7 71.0 28.7C73.8 28.7 75.2 27.4 75.2 25.0V24.1C74.0 25.7 72.1 26.6 69.8 26.6C65.6 26.6 62.7 23.5 62.7 19.1C62.7 14.6 65.6 11.5 69.8 11.5C72.2 11.5 74.1 12.4 75.3 14.1V11.9H78.9ZM75.3 19.1C75.3 16.4 73.5 14.7 70.9 14.7C68.3 14.7 66.5 16.4 66.5 19.1C66.5 21.8 68.3 23.5 70.9 23.5C73.5 23.5 75.3 21.8 75.3 19.1Z" fill="currentColor"/>'
    '<path d="M96.2 17.2V27H92.7V25.0C91.5 26.6 89.7 27.4 87.5 27.4C84.2 27.4 82.0 25.4 82.0 22.7C82.0 19.7 84.4 18.0 88.7 17.8L92.6 17.6V17.1C92.6 15.4 91.3 14.5 89.2 14.5C87.3 14.5 85.8 15.1 84.6 16.2L82.6 13.7C84.3 12.2 86.6 11.5 89.5 11.5C93.8 11.5 96.2 13.6 96.2 17.2ZM92.6 21.1V20.2L89.1 20.4C86.8 20.5 85.7 21.2 85.7 22.5C85.7 23.8 86.8 24.5 88.5 24.5C90.9 24.5 92.6 23.1 92.6 21.1Z" fill="currentColor"/>'
    '<path d="M104.9 6.6V11.9H109.2V14.9H104.9V21.7C104.9 23.2 105.7 23.9 107.2 23.9C107.9 23.9 108.5 23.8 109.1 23.6V26.8C108.2 27.1 107.2 27.3 106.0 27.3C102.7 27.3 101.2 25.5 101.2 22.1V14.9H98.4L101.2 11.9V8.4L104.9 6.6Z" fill="currentColor"/>'
    '<path d="M126.2 20.5H114.8C115.2 22.8 117.0 24.2 119.6 24.2C121.3 24.2 122.7 23.6 123.7 22.5L125.9 24.7C124.3 26.5 122.1 27.4 119.3 27.4C114.3 27.4 111.1 24.1 111.1 19.5C111.1 14.8 114.3 11.5 119.0 11.5C123.7 11.5 126.3 14.7 126.3 19.3C126.3 19.7 126.3 20.1 126.2 20.5ZM114.9 17.8H122.6C122.3 15.7 120.9 14.5 118.9 14.5C116.8 14.5 115.3 15.7 114.9 17.8Z" fill="currentColor"/>'
    '<path d="M132.5 23.0H136.5L133.5 27.0H129.5L132.5 23.0Z" fill="var(--brand-blade)"/>'
    "</svg>"
)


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
        for sample in g.get("counterexamples", [])[:3]:
            lines.append(f"    [must allow] {sample['client']} {sample['event_id']} | {sample['preview']}")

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


def _load_shared_tokens_css() -> str:
    return (resource_files("scargate") / "ui_assets" / "tokens.css").read_text(encoding="utf-8")


def _gate_flow_report_svg(blocked: int, saves: int, shadow_hits: int) -> str:
    others = max(0, blocked - saves)
    parts = [
        '<svg viewBox="0 0 460 220" fill="none" aria-hidden="true">',
        "<defs>",
        '<linearGradient id="rp-in" x1="0" y1="0" x2="1" y2="0">'
        '<stop offset="0%" stop-color="#8FAAC0" stop-opacity="0.1"/>'
        '<stop offset="100%" stop-color="#DCEBF0" stop-opacity="0.45"/></linearGradient>',
        '<linearGradient id="rp-ok" x1="0" y1="0" x2="1" y2="0">'
        '<stop offset="0%" stop-color="#8EDAC8" stop-opacity="0.95"/>'
        '<stop offset="100%" stop-color="#5AC1AA" stop-opacity="0.3"/></linearGradient>',
        '<linearGradient id="rp-ot" x1="0" y1="0" x2="1" y2="0">'
        '<stop offset="0%" stop-color="#7896AA" stop-opacity="0.65"/>'
        '<stop offset="100%" stop-color="#7896AA" stop-opacity="0.14"/></linearGradient>',
        "</defs>",
    ]
    if blocked > 0:
        total_h = 92
        top_y = 64
        ok_h = max(16, min(total_h - (16 if others > 0 else 0), round(total_h * saves / blocked))) if saves > 0 else 0
        other_h = total_h - ok_h if others > 0 else 0
        parts.append(f'<path d="M 10 {top_y} H 176 V {top_y + total_h} H 10 Z" fill="url(#rp-in)"/>')
        if ok_h > 0:
            t_top = 34
            t_bot = t_top + ok_h
            parts.append(
                f'<path d="M 218 {top_y} C 292 {top_y}, 310 {t_top}, 434 {t_top} '
                f'L 422 {t_bot} C 314 {t_bot}, 294 {top_y + ok_h}, 218 {top_y + ok_h} Z" fill="url(#rp-ok)"/>'
            )
            parts.append(f'<text x="424" y="24" text-anchor="end" fill="#8EDAC8" font-size="12.5" font-weight="600">合规恢复 {saves}</text>')
        if other_h > 0:
            oy0 = top_y + ok_h + (2 if ok_h > 0 else 0)
            oy1 = top_y + total_h
            ot_top = 186 - other_h
            parts.append(
                f'<path d="M 218 {oy0} C 288 {oy0}, 314 {ot_top}, 428 {ot_top} '
                f'L 418 186 C 310 186, 286 {oy1}, 218 {oy1} Z" fill="url(#rp-ot)"/>'
            )
            parts.append(f'<text x="424" y="206" text-anchor="end" fill="#98B2C4" font-size="12">其他拦截结果 {others}</text>')
        parts.append(f'<text x="12" y="54" fill="#98B2C4" font-size="12">命中拦截 {blocked}</text>')
    elif shadow_hits > 0:
        parts.append('<path d="M 14 94 H 424 L 414 130 H 14 Z" fill="url(#rp-ot)"/>')
        parts.append(f'<text x="422" y="84" text-anchor="end" fill="#8EDAC8" font-size="12.5">影子观察命中 {shadow_hits}</text>')
    else:
        parts.append('<line x1="24" y1="110" x2="424" y2="110" stroke="#98B2C4" stroke-opacity="0.3" stroke-dasharray="4 6"/>')
    parts.append('<path d="M 176 24 H 218 V 82 L 176 124 V 24 Z" fill="#0E2231" stroke="#A6C8DC" stroke-opacity="0.35" stroke-width="1.2"/>')
    parts.append('<path d="M 218 100 L 176 142 V 196 H 218 V 100 Z" fill="#0E2231" stroke="#A6C8DC" stroke-opacity="0.35" stroke-width="1.2"/>')
    parts.append('<path d="M 192 112 L 218 86 V 108 L 192 134 Z" fill="#8EDAC8"/>')
    parts.append("</svg>")
    return "".join(parts)


def _bar_svg(train_hits: int, holdout_hits: int, max_val: int) -> str:
    mx = max(max_val, 1)
    w = 220
    tw = max(8, round(train_hits / mx * w)) if train_hits > 0 else 0
    hw = max(8, round(holdout_hits / mx * w)) if holdout_hits > 0 else 0
    bars = [
        f'<rect x="0" y="2" width="{w}" height="7" rx="2" fill="var(--surface-inset)"/>',
        f'<rect x="0" y="14" width="{w}" height="7" rx="2" fill="var(--surface-inset)"/>',
    ]
    if tw > 0:
        bars.append(f'<polygon points="0,2 {tw},2 {max(0, tw - 5)},9 0,9" fill="var(--bar-train)"/>')
    if hw > 0:
        bars.append(f'<polygon points="0,14 {hw},14 {max(0, hw - 5)},21 0,21" fill="var(--bar-holdout)"/>')
    return f'<svg viewBox="0 0 {w} 23" width="{w}" height="23" fill="none" aria-hidden="true">{"".join(bars)}</svg>'


def render_static_html(
    *,
    stage1: dict[str, Any],
    backtest: dict[str, Any],
    accounting: dict[str, Any],
    agents_md_rows: list[dict[str, Any]] | None = None,
    soft_preferences: list[str] | None = None,
    hook_errors: int = 0,
) -> str:
    """Render zero-dependency single-file static HTML report aligned with v3.0 visual identity."""
    totals = accounting.get("totals") or {}
    gates = accounting.get("gates") or []
    bt_gates = backtest.get("gates") or []
    bt_by_id = {g["gate_id"]: g for g in bt_gates}
    funnel = stage1.get("funnel") or {}

    active_gates = [g for g in gates if g.get("state") in ("enforce", "shadow", "candidate")]
    retired_gates = [g for g in gates if g.get("state") == "retired" or g.get("recommended_state") == "retired"]
    ev_records = [r for r in (accounting.get("evidence_records") or []) if r.get("verdict") == "verified_save"][:6]

    def esc(x: Any) -> str:
        return html.escape(str(x or ""))

    max_bt = max([max(int(g.get("train_hits", 0)), int(g.get("holdout_hits", 0))) for g in bt_gates] or [1])

    # Evidence zero-JS expandable timelines
    ev_html = []
    for rec in ev_records:
        evs = rec.get("events") or {}
        steps = []
        for k, label in (
            ("intervention", "门禁拦截"),
            ("prerequisite", "前置条件通过"),
            ("recovery", "合规恢复成功"),
            ("stop", "本轮正常结束"),
        ):
            ev = evs.get(k)
            if ev:
                steps.append(
                    f'<li class="rp-step"><span class="mono">{esc(ev.get("preview") or ev.get("tool") or ev.get("kind"))}</span>'
                    f'<span class="text-muted"> — {label}</span></li>'
                )
        ev_html.append(
            f'<details class="rp-fold"><summary>'
            f'<span><strong>{esc(rec.get("gate_id"))}</strong> · <code>{esc(str(rec.get("event_id"))[:16])}</code></span>'
            f'<span class="text-ok">局部恢复已核验</span></summary>'
            f'<ul class="rp-steps">{"".join(steps)}</ul></details>'
        )
    if not ev_html:
        for w in (stage1.get("correction_windows") or [])[:6]:
            ev_html.append(
                f'<div class="rp-scar"><span class="text-danger">{esc(w.get("client"))}</span>'
                f'<span>{esc(str(w.get("user_message") or "")[:120])}</span></div>'
            )

    # Gate performance + honest train/holdout chamfered bars
    gate_rows = []
    for g in active_gates:
        bt = bt_by_id.get(g["gate_id"], {})
        tr = int(bt.get("train_hits", 0))
        ho = int(bt.get("holdout_hits", 0))
        gate_rows.append(
            f"<tr>"
            f"<td><strong>{esc(g.get('title') or g['gate_id'])}</strong><div class='mono text-muted'>{esc(g['gate_id'])}</div></td>"
            f"<td>{esc(g.get('state'))} / {esc(g.get('action'))}<div class='mono'>{esc(bt.get('verdict', ''))}</div></td>"
            f"<td>{_bar_svg(tr, ho, max_bt)}</td>"
            f"<td class='num'>{tr} / <strong class='text-ok'>{ho}</strong></td>"
            f"<td class='num'>{g.get('blocked', 0)} / <strong class='text-ok'>{g.get('verified_saves', 0)}</strong> / <span class='text-danger'>{g.get('false_positives', 0)}</span></td>"
            f"</tr>"
        )

    retired_html = []
    for g in retired_gates:
        reason = g.get("demotion_reason") or "Manually retired / bypassed"
        retired_html.append(
            f'<div class="rp-retired"><div><code>{esc(g["gate_id"])}</code></div>'
            f'<div class="text-muted">{esc(reason)}</div></div>'
        )
    if not retired_html:
        retired_html.append('<div class="text-muted">当前无已退役门禁。</div>')

    agents_html = []
    for r in agents_md_rows or []:
        st = r.get("status", "yellow")
        cls = {"red": "text-danger", "yellow": "text-warn", "green": "text-ok"}.get(st, "text-warn")
        label = {"red": "未关联", "yellow": "已关联 · 观察", "green": "已关联 · 启用"}.get(st, st)
        agents_html.append(
            f"<tr><td class='{cls}'>{esc(label)}</td>"
            f"<td>{esc(r.get('section', 'General'))}</td>"
            f"<td>{esc(r.get('text', ''))}</td>"
            f"<td><code>{esc(r.get('gate_id') or '—')}</code></td></tr>"
        )
    if not agents_html:
        agents_html.append('<tr><td colspan="4" class="text-muted">未指定 AGENTS.md。</td></tr>')

    soft_html = "".join(
        f'<li class="rp-soft"><span>{esc(p)}</span><span class="text-muted">未强制</span></li>'
        for p in (soft_preferences or [])
    ) or '<li class="text-muted">暂无个人偏好记录。</li>'

    blocked = int(totals.get("blocked", 0))
    saves = int(totals.get("verified_saves", 0))
    shadow_hits = int(totals.get("shadow_hits", 0))
    tokens_css = _load_shared_tokens_css()

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<meta name="color-scheme" content="light dark" />
<link rel="icon" href="data:," />
<title>Scargate · 运行与核验报告</title>
<style>
{tokens_css}
.rp-wrap {{ max-width: 1008px; margin: 0 auto; padding: 56px 32px 80px; }}
.rp-brand {{ display: flex; align-items: center; justify-content: space-between; margin-bottom: 36px; color: var(--ink-1); }}
.rp-lockup {{ display: inline-flex; align-items: center; gap: 10px; }}
.rp-hero {{ background: linear-gradient(140deg, var(--mineral-bg), var(--mineral-bg-2)); color: var(--mineral-ink); border-radius: 20px; padding: 32px 36px; display: grid; grid-template-columns: 240px minmax(0, 1fr); gap: 24px; align-items: center; margin-bottom: 32px; }}
.rp-hero-k {{ font-size: 14px; color: var(--mineral-muted); }}
.rp-hero-num {{ font-size: 56px; font-weight: 600; letter-spacing: -0.03em; line-height: 1.05; margin-top: 6px; }}
.rp-hero-sub {{ margin-top: 10px; font-size: 13.5px; color: var(--celadon); }}
.rp-metrics {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; margin-bottom: 44px; }}
.rp-metric {{ background: var(--surface); border: 1px solid var(--border-subtle); border-radius: 14px; padding: 18px 20px; }}
.rp-metric-k {{ font-size: 13px; color: var(--ink-3); }}
.rp-metric-v {{ margin-top: 4px; font-size: 26px; font-weight: 600; font-variant-numeric: tabular-nums; }}
.rp-sec {{ margin-bottom: 44px; }}
.rp-sec h2 {{ font-size: 20px; font-weight: 600; margin-bottom: 16px; }}
.rp-fold {{ background: var(--surface); border: 1px solid var(--border-subtle); border-radius: 12px; padding: 14px 18px; margin-bottom: 10px; }}
.rp-fold summary {{ display: flex; justify-content: space-between; align-items: center; cursor: pointer; list-style: none; }}
.rp-steps {{ margin: 12px 0 0; padding-left: 18px; display: flex; flex-direction: column; gap: 6px; font-size: 14px; }}
.rp-scar {{ display: flex; gap: 14px; padding: 12px 16px; background: var(--surface); border: 1px solid var(--border-subtle); border-radius: 11px; margin-bottom: 8px; font-size: 14px; }}
.rp-retired {{ display: flex; justify-content: space-between; gap: 16px; padding: 12px 16px; border-top: 1px solid var(--border-subtle); font-size: 14px; }}
.rp-soft-ul {{ list-style: none; margin: 0; padding: 0; }}
.rp-soft {{ display: flex; justify-content: space-between; padding: 11px 16px; border-top: 1px solid var(--border-subtle); font-size: 14px; }}
.rp-meta-grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; padding: 18px 20px; font-size: 13.5px; color: var(--ink-2); }}
@media (max-width: 780px) {{
  .rp-hero, .rp-metrics, .rp-meta-grid {{ grid-template-columns: 1fr; }}
}}
</style>
</head>
<body>
<div class="rp-wrap">
  <header class="rp-brand">
    <div class="rp-lockup">{_EMBLEM_SVG}{_WORDMARK_SVG}</div>
    <span class="text-muted">门禁运行报告</span>
  </header>

  <section class="rp-hero">
    <div>
      <div class="rp-hero-k">Verified Saves · 拦截后局部恢复，不代表整个任务完成</div>
      <div class="rp-hero-num num">{saves}</div>
      <div class="rp-hero-sub">严格五步核验 · 离线单文件报告</div>
    </div>
    <div>{_gate_flow_report_svg(blocked, saves, shadow_hits)}</div>
  </section>

  <section class="rp-metrics">
    <div class="rp-metric"><div class="rp-metric-k">硬拦截</div><div class="rp-metric-v">{blocked}</div></div>
    <div class="rp-metric"><div class="rp-metric-k">待核验</div><div class="rp-metric-v">{totals.get("pending", 0)}</div></div>
    <div class="rp-metric"><div class="rp-metric-k">误拦</div><div class="rp-metric-v text-danger">{totals.get("false_positives", 0)}</div></div>
    <div class="rp-metric"><div class="rp-metric-k">绕过</div><div class="rp-metric-v">{totals.get("bypasses", 0)}</div></div>
  </section>

  <section class="rp-sec">
    <h2>门禁表现与历史回测</h2>
    <div class="surface table-scroll">
      <table class="data-table">
        <thead><tr><th>门禁</th><th>状态 / 动作</th><th>训练 vs 留出</th><th class="num">训练 / 留出</th><th class="num">拦截 / Saves / 误拦</th></tr></thead>
        <tbody>{"".join(gate_rows) or '<tr><td colspan="5" class="text-muted">暂无活跃门禁规则。</td></tr>'}</tbody>
      </table>
    </div>
  </section>

  <section class="rp-sec">
    <h2>核验样例与历史纠偏</h2>
    {"".join(ev_html) or '<div class="surface empty-card">暂无样例记录。</div>'}
  </section>

  <section class="rp-sec">
    <h2>AGENTS.md 规则</h2>
    <div class="surface table-scroll">
      <table class="data-table">
        <thead><tr><th>关联状态</th><th>章节</th><th>规则内容</th><th>对应门禁</th></tr></thead>
        <tbody>{"".join(agents_html)}</tbody>
      </table>
    </div>
  </section>

  <section class="rp-sec">
    <h2>退役坟场与个人偏好</h2>
    <div class="surface">
      {"".join(retired_html)}
      <ul class="rp-soft-ul">{soft_html}</ul>
    </div>
  </section>

  <section class="rp-sec">
    <h2>数据与统计口径</h2>
    <div class="surface rp-meta-grid">
      <div>扫描会话：{funnel.get("sessions_scanned", 0)}（训练 {backtest.get("train_session_count", 0)} / 留出 {backtest.get("holdout_session_count", 0)}）</div>
      <div>时间切分点：{esc(backtest.get("cutoff_timestamp") or "N/A")}</div>
      <div>Shell 未解析率：{backtest.get("unparsed_shell_rate", 0.0) * 100:.2f}% · 异常放行：{hook_errors}</div>
    </div>
  </section>
</div>
</body>
</html>
"""


def write_static_report(out_path: Path, **kwargs: Any) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render_static_html(**kwargs), encoding="utf-8")
    return out_path
