"""Security and functional tests for hardened `scar ui` local console (Cantus CP3 P0-13 & P0-14)."""

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from scargate.dsl import compile_gates, load_gates_dir, save_gate
from scargate.providers import LLMProvider
from scargate.ui_server import UIContext, create_ui_server


class _FakePinProvider(LLMProvider):
    name = "fake"

    def complete(self, prompt: str, *, system: str = "") -> str:
        return json.dumps(
            {
                "enforceable": True,
                "gate": {
                    "id": "use-uv-instead-pip",
                    "title": "Prefer uv over pip",
                    "track": "preference",
                    "action": "hint",
                    "state": "candidate",
                    "reason": "Use uv pip install instead of pip install.",
                    "applies_when": {"workspace_types": ["python_project"]},
                    "condition": {"type": "match", "match": {"tool": "shell", "program": "pip"}},
                },
            }
        )


def test_ui_server_security_hardening_and_preview_bound_pin_save(tmp_path: Path):
    save_gate(
        tmp_path / "gates",
        {
            "id": "demo-gate",
            "action": "deny",
            "state": "shadow",
            "reason": "Demo reason",
            "condition": {"type": "match", "match": {"tool": "shell", "program": "rm"}},
        },
    )
    compile_gates(tmp_path, mode="shadow")

    ctx = UIContext(state_dir=tmp_path, sessions=[], provider_override=_FakePinProvider())
    server = create_ui_server(ctx, port=0)
    port = server.server_port
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"

        launch_url = f"{base}/?token={ctx.launch_token}"
        assert ctx.launch_token != ctx.token
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        with opener.open(launch_url, timeout=5) as resp:
            assert resp.geturl() == f"{base}/" and resp.status == 200
        with opener.open(f"{base}/api/state", timeout=5) as resp:
            assert resp.status == 200
        try:
            urllib.request.urlopen(launch_url, timeout=5)
            raise AssertionError("A used launch token must not issue another session cookie")
        except urllib.error.HTTPError as e:
            assert e.code == 403

        # 1. Missing token -> 403; query token on /api/state also rejected (header/cookie only!)
        for url in (f"{base}/api/state", f"{base}/api/state?token={ctx.token}"):
            try:
                urllib.request.urlopen(url, timeout=5)
                raise AssertionError(f"Expected 403 on {url}")
            except urllib.error.HTTPError as e:
                assert e.code == 403

        # 2. Bad Host header & bad Origin header -> 403 even WITH valid token
        req_bad_host = urllib.request.Request(f"{base}/api/state", headers={"Host": "evil.com", "X-Scargate-Token": ctx.token})
        try:
            urllib.request.urlopen(req_bad_host, timeout=5)
            raise AssertionError("Expected 403 on bad Host")
        except urllib.error.HTTPError as e:
            assert e.code == 403

        req_bad_orig = urllib.request.Request(
            f"{base}/api/action",
            data=b'{"action":"reconcile"}',
            headers={"Content-Type": "application/json", "Origin": "http://evil.com", "X-Scargate-Token": ctx.token},
            method="POST",
        )
        try:
            urllib.request.urlopen(req_bad_orig, timeout=5)
            raise AssertionError("Expected 403 on bad Origin")
        except urllib.error.HTTPError as e:
            assert e.code == 403

        # 3. HTML has NO inline onclick handlers (P0-13 XSS fix) and sets CSP nonce
        req_root = urllib.request.Request(f"{base}/", headers={"X-Scargate-Token": ctx.token})
        with urllib.request.urlopen(req_root, timeout=5) as resp:
            assert resp.status == 200
            assert "nonce-" in (resp.headers.get("Content-Security-Policy") or "")
            html = resp.read().decode("utf-8")
            assert "onclick=" not in html

        # 4. P0-14: pin_save WITHOUT valid preview_id rejected (cannot smuggle arbitrary gate JSON!)
        req_raw_save = urllib.request.Request(
            f"{base}/api/action",
            data=json.dumps({"action": "pin_save", "gate": {"id": "../../evil"}}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Scargate-Token": ctx.token},
            method="POST",
        )
        try:
            urllib.request.urlopen(req_raw_save, timeout=5)
            raise AssertionError("Expected 400 without valid preview_id")
        except urllib.error.HTTPError as e:
            assert e.code == 400

        # 5. Reversible hint toggle: deny -> hint -> enforce restores deny!
        for mode in ("hint", "enforce"):
            req = urllib.request.Request(
                f"{base}/api/action",
                data=json.dumps({"action": "set_mode", "gate_id": "demo-gate", "scope": "global", "new_mode": mode}).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Scargate-Token": ctx.token},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=5).read()
        restored = load_gates_dir(tmp_path / "gates", scope="global")[0]
        assert restored["state"] == "enforce" and restored["action"] == "deny"

        # 6. Legitimate pin_preview -> pin_save with preview_id succeeds!
        req_p = urllib.request.Request(
            f"{base}/api/action",
            data=json.dumps({"action": "pin_preview", "rule": "Prefer uv over pip"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Scargate-Token": ctx.token},
            method="POST",
        )
        pid = json.loads(urllib.request.urlopen(req_p, timeout=5).read().decode("utf-8"))["preview_id"]
        req_s = urllib.request.Request(
            f"{base}/api/action",
            data=json.dumps({"action": "pin_save", "preview_id": pid, "state": "shadow"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Scargate-Token": ctx.token},
            method="POST",
        )
        res_s = json.loads(urllib.request.urlopen(req_s, timeout=5).read().decode("utf-8"))
        assert res_s["gate_id"] == "use-uv-instead-pip" and res_s["state"] == "shadow"
    finally:
        server.shutdown()
        server.server_close()


def test_ui_assets_packaging_and_zero_unsafe_patterns():
    from importlib.resources import files as resource_files
    import re

    assets_dir = resource_files("scargate") / "ui_assets"
    required = ("tokens.css", "app.css", "index.html", "app.js")
    for name in required:
        text = (assets_dir / name).read_text(encoding="utf-8")
        assert text.strip(), f"{name} must not be empty"
        assert "innerHTML" not in text, f"{name} must not contain innerHTML"
        assert "onclick=" not in text.lower(), f"{name} must not contain inline onclick="
        assert "http://" not in text.lower() and "https://" not in text.lower(), f"{name} must not reference external URLs"
        assert not re.search(r"\bstyle\s*=", text, re.IGNORECASE), f"{name} must not contain inline style="

    app_js = (assets_dir / "app.js").read_text(encoding="utf-8")
    assert "credentials: 'same-origin'" in app_js
    assert "X-Scargate-Token" not in app_js
    assert "const TOKEN" not in app_js
    assert not re.search(r"\b(alert|confirm|prompt)\s*\(", app_js)


def test_ui_server_strict_csp_no_token_leak_and_cookie_only_flow(tmp_path: Path):
    import re

    save_gate(
        tmp_path / "gates",
        {
            "id": "demo-cookie-gate",
            "action": "deny",
            "state": "shadow",
            "reason": "Demo cookie flow",
            "condition": {"type": "match", "match": {"tool": "shell", "program": "rm"}},
        },
    )
    compile_gates(tmp_path, mode="shadow")

    ctx = UIContext(state_dir=tmp_path, sessions=[], provider_override=_FakePinProvider())
    server = create_ui_server(ctx, port=0)
    port = server.server_port
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        launch_token = ctx.launch_token
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        with opener.open(f"{base}/?token={launch_token}", timeout=5) as resp:
            assert resp.status == 200
            assert resp.geturl() == f"{base}/"
            csp = resp.headers.get("Content-Security-Policy") or ""
            assert f"script-src 'nonce-{ctx.csp_nonce}'" in csp
            assert f"style-src 'nonce-{ctx.csp_nonce}'" in csp
            assert "'unsafe-inline'" not in csp
            assert "base-uri 'none'" in csp
            assert "form-action 'none'" in csp
            assert "frame-ancestors 'none'" in csp

            html = resp.read().decode("utf-8")
            assert ctx.token not in html
            assert launch_token not in html
            assert "__SCARGATE_" not in html
            assert "innerHTML" not in html
            assert "onclick=" not in html.lower()
            assert not re.search(r"\bstyle\s*=", html, re.IGNORECASE)
            scripts = re.findall(r"<script\b[^>]*>", html, re.IGNORECASE)
            styles = re.findall(r"<style\b[^>]*>", html, re.IGNORECASE)
            assert scripts and all(f'nonce="{ctx.csp_nonce}"' in tag for tag in scripts)
            assert styles and all(f'nonce="{ctx.csp_nonce}"' in tag for tag in styles)

        # Cookie-only POST without X-Scargate-Token header succeeds on valid Origin
        req_rec = urllib.request.Request(
            f"{base}/api/action",
            data=json.dumps({"action": "reconcile"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        with opener.open(req_rec, timeout=5) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8"))["ok"] is True

        req_mode = urllib.request.Request(
            f"{base}/api/action",
            data=json.dumps({"action": "set_mode", "gate_id": "demo-cookie-gate", "scope": "global", "new_mode": "hint"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        with opener.open(req_mode, timeout=5) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8"))["action"] == "hint"
    finally:
        server.shutdown()
        server.server_close()
