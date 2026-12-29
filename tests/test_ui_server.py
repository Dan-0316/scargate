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
