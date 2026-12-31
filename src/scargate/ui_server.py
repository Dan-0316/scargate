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
from importlib.resources import files as resource_files
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from scargate import __version__
from scargate.adapters import detect_clients
from scargate.backtest import CONTROL_WARNINGS, backtest_gates_temporal, needs_file_control, replay_controls
from scargate.dsl import (
    MAX_ACTIVE_ENFORCE_BUDGET,
    compile_gates,
    load_trusted_rules,
    save_gate,
    set_gate_mode,
    validate_gate,
)
from scargate.importers import SUPPORTED_CLIENTS, load_sessions
from scargate.lifecycle import (
    _read_jsonl,
    apply_lifecycle_transitions,
    compute_gate_accounting,
    compute_playbook_accounting,
    explain_event,
    load_feedback_map,
    load_playbook_feedback_map,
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
from scargate.refine import apply_refinement, preview_refinements

ALLOWED_ACTIONS = {"set_mode", "reconcile", "pin_preview", "pin_save", "mark_feedback", "refine_preview", "refine_apply"}
ALLOWED_UI_PROVIDERS = {"auto", "qodercli", "claude", "codex", "agy", "byok"}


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
        self.launch_token = secrets.token_urlsafe(24)
        self.token = secrets.token_urlsafe(24)
        self.csp_nonce = secrets.token_urlsafe(16)
        self._lock = threading.Lock()
        self._preview_cache: dict[str, dict[str, Any]] = {}
        self._refine_cache: dict[str, tuple[Path | None, dict]] = {}

    def get_sessions(self) -> list[dict[str, Any]]:
        if self._sessions is None:
            self._sessions = load_sessions(self.clients)
        return self._sessions

    def exchange_launch_token(self, token: str) -> bool:
        with self._lock:
            if not token or not _safe_eq(token, self.launch_token):
                return False
            self.launch_token = ""
            return True

    def build_state(self) -> dict[str, Any]:
        with self._lock:
            sessions = self.get_sessions()
            stage1 = extract_stage1_signals(sessions)
            gates, playbooks, warnings = load_trusted_rules(self.state_dir, self.project_dir)
            compiled_path = self.state_dir / "compiled_gates.json"
            compiled = json.loads(compiled_path.read_text(encoding="utf-8-sig")) if compiled_path.exists() else {}
            bt = backtest_gates_temporal(gates, sessions, split_ratio=0.7)
            ledger = _read_jsonl(self.state_dir / "ledger.jsonl")
            fb = load_feedback_map(self.state_dir)
            pb_fb = load_playbook_feedback_map(self.state_dir)
            accounting = compute_gate_accounting(gates, ledger, state_dir=self.state_dir, feedback_map=fb)
            pb_stats = compute_playbook_accounting(
                playbooks, ledger, accounting, feedback_map=fb, playbook_feedback_map=pb_fb,
                state_dir=self.state_dir, project_dir=self.project_dir,
            )
            stats_by_id = {row["playbook_id"]: row for row in pb_stats["playbooks"]}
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

            acc_map = {g["gate_id"]: g for g in accounting["gates"]}
            gate_cards = [{**g, "id": g["id"].removeprefix("project:"), "runtime_id": g["id"],
                           "backtest": result, "accounting": acc_map.get(g["id"], {})}
                          for g, result in zip(gates, bt["gates"])]

            return {
                "version": __version__,
                "mode": compiled.get("mode", "shadow"),
                "client_modes": compiled.get("client_modes", {}),
                "warnings": warnings,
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
                "playbooks": [
                    {**{k: pb[k] for k in ("id", "title", "state", "scope", "gate_ids")},
                     "accounting": stats_by_id[pb["id"]]}
                    for pb in playbooks
                ],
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
                        set_gate_mode(g, new_mode)
                        if new_mode == "enforce" and (replay_controls(g) or needs_file_control(g)):
                            result = backtest_gates_temporal([g], self.get_sessions())["gates"][0]
                            if result["verdict"] in CONTROL_WARNINGS:
                                raise ValueError(f"{result['verdict']} · 放行检查未通过。请先修正规则或使用 scar review。")
                        save_gate(gdir, g)
                        _, _, warns = compile_gates(self.state_dir, project_dir=self.project_dir if scope == "project" else None)
                        return {"ok": True, "gate_id": gid, "state": g["state"], "action": g["action"], "warnings": warns}
                raise ValueError(f"Gate '{gid}' not found")

            if action == "reconcile":
                res = apply_lifecycle_transitions(self.state_dir, project_dir=self.project_dir)
                return {"ok": True, "transitions": res["transitions"], "warnings": res["warnings"]}

            if action == "mark_feedback":
                gid = str(body.get("gate_id") or "")
                eid = str(body.get("event_id") or "")
                lbl = str(body.get("label") or "")
                if lbl not in ("false_positive", "true_save", "mute", "unhelpful"):
                    raise ValueError("Invalid feedback label")
                record_feedback(self.state_dir, eid, gid, lbl, note=str(body.get("note") or ""))
                return {"ok": True}

            if action == "refine_preview":
                scope = body.get("scope", "global")
                if scope not in ("global", "project") or (scope == "project" and self.project_dir is None):
                    raise ValueError("Invalid refinement scope or missing project directory")
                project = self.project_dir if scope == "project" else None
                result = preview_refinements(self.state_dir, str(body.get("gate_id") or ""),
                                             self.get_sessions(), project_dir=project)
                pid = secrets.token_urlsafe(12)
                self._refine_cache[pid] = (project, result)
                if len(self._refine_cache) > 20:
                    self._refine_cache.pop(next(iter(self._refine_cache)))
                return {"ok": True, "preview_id": pid, "result": result}

            if action == "refine_apply":
                if set(body) != {"action", "preview_id", "pick"}:
                    raise ValueError("refine_apply only accepts preview_id and pick")
                pid = str(body["preview_id"])
                if pid not in self._refine_cache:
                    raise ValueError("Invalid or expired preview_id. Run refine_preview first.")
                project, preview = self._refine_cache.pop(pid)
                return apply_refinement(self.state_dir, preview, self.get_sessions(),
                                        pick=body["pick"], project_dir=project)

            if action == "pin_preview":
                rule_text = str(body.get("rule") or "").strip()
                if not rule_text:
                    raise ValueError("Rule text is required")
                scope = str(body.get("scope") or "global")
                if scope not in ("global", "project"):
                    raise ValueError("Invalid scope")
                if scope == "project" and self.project_dir is None:
                    raise ValueError("No project directory configured for project scope")
                prov_name = str(body["provider"]).lower() if body.get("provider") else None
                if prov_name and prov_name not in ALLOWED_UI_PROVIDERS:
                    raise ValueError(f"Provider must be one of {sorted(ALLOWED_UI_PROVIDERS)}")
                prov = self._provider_override or build_provider(
                    {"provider": prov_name, "model": body.get("model")}, state_dir=self.state_dir
                )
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
                cached = self._preview_cache[pid]
                if (cached.get("enforceable") and body.get("state") == "enforce"
                        and cached["temporal_backtest"]["gates"][0]["verdict"] == "reject_counterexample"):
                    raise ValueError("reject_counterexample · 规则会拦截应放行的操作。请先保存为观察模式。")
                del self._preview_cache[pid]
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
                _, _, warns = compile_gates(self.state_dir, project_dir=self.project_dir if scope == "project" else None)
                return {"ok": True, "saved_path": str(saved), "gate_id": gate["id"], "state": gate["state"], "warnings": warns}

        raise ValueError("Unhandled action")


def _load_ui_asset(name: str) -> str:
    return (resource_files("scargate") / "ui_assets" / name).read_text(encoding="utf-8")


def _render_ui_html(token: str = "", csp_nonce: str = "") -> str:
    del token  # Browser session authenticates via HttpOnly SameSite=Strict cookie only.
    html = _load_ui_asset("index.html")
    tokens_css = _load_ui_asset("tokens.css")
    app_css = _load_ui_asset("app.css")
    app_js = _load_ui_asset("app.js")
    return (
        html.replace("__SCARGATE_NONCE__", csp_nonce)
        .replace("/*__SCARGATE_TOKENS_CSS__*/", tokens_css)
        .replace("/*__SCARGATE_APP_CSS__*/", app_css)
        .replace("/*__SCARGATE_APP_JS__*/", app_js)
    )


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
                if qtok and ctx.exchange_launch_token(qtok):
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
                body = _render_ui_html("", ctx.csp_nonce).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header(
                    "Content-Security-Policy",
                    (
                        f"default-src 'self'; "
                        f"img-src 'self' data:; "
                        f"script-src 'nonce-{ctx.csp_nonce}'; "
                        f"style-src 'nonce-{ctx.csp_nonce}'; "
                        f"base-uri 'none'; "
                        f"form-action 'none'; "
                        f"frame-ancestors 'none'"
                    ),
                )
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return

            if parsed.path in ("/api/state", "/api/explain"):
                if not self._valid_api_token():
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Missing or invalid scargate token"})
                    return
                if parsed.path == "/api/state":
                    self._send_json(HTTPStatus.OK, ctx.build_state())
                    return
                try:
                    with ctx._lock:
                        result = explain_event(
                            ctx.state_dir, query.get("event_id", [""])[0],
                            gate_id=query.get("gate_id", [None])[0], project_dir=ctx.project_dir,
                        )
                except (OSError, ValueError):
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Could not read local evidence"})
                    return
                status = {"ok": HTTPStatus.OK, "not_found": HTTPStatus.NOT_FOUND,
                          "ambiguous": HTTPStatus.CONFLICT, "invalid": HTTPStatus.BAD_REQUEST}
                self._send_json(status[result["status"]], result)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            try:
                length = int(self.headers.get("Content-Length") or "0")
                if length < 0 or length > 262_144:
                    raise ValueError("Invalid Content-Length")
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                return
            if not self._valid_host() or not self._valid_origin_for_post() or not self._valid_api_token():
                # Closing with unread request bytes can reset the connection on Windows before the 403 arrives.
                self.connection.settimeout(1)
                self.rfile.read(length)
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid Host, Origin or scargate token"})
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
    url = f"http://127.0.0.1:{server.server_port}/?token={ctx.launch_token}"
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
