import json
from pathlib import Path

from scargate.adapters import mount_hooks, unmount_hooks
from scargate.report import render_audit_terminal, render_static_html


def test_mount_and_unmount_are_idempotent_and_preserve_user_settings(tmp_path: Path):
    cfg = tmp_path / "settings.json"
    state_dir = tmp_path / "state"
    # Pre-existing user settings + another custom hook
    initial = {
        "model": "Fast",
        "enabledPlugins": ["demo"],
        "hooks": {
            "PreToolUse": [
                {"matcher": "Write", "hooks": [{"type": "command", "command": "echo user_custom_hook"}]}
            ]
        },
    }
    cfg.write_text(json.dumps(initial), encoding="utf-8")

    # Mount twice -> must remain idempotent (only 1 scargate entry per event + user hook preserved!)
    mount_hooks("qoder", state_dir=state_dir, config_path=cfg)
    mount_hooks("qoder", state_dir=state_dir, config_path=cfg)
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["model"] == "Fast"
    assert len(data["hooks"]["PreToolUse"]) == 2
    assert any("user_custom_hook" in json.dumps(e) for e in data["hooks"]["PreToolUse"])
    assert any("--scargate-managed" in json.dumps(e) for e in data["hooks"]["PreToolUse"])

    # Simulate user adding a NEW setting AFTER installing scargate
    data["userAddedAfterInstall"] = True
    cfg.write_text(json.dumps(data), encoding="utf-8")

    # Unmount -> removes ONLY scargate hooks, preserves BOTH original user hook AND later user edits!
    res = unmount_hooks("qoder", config_path=cfg)
    assert res["removed"] == 5
    after = json.loads(cfg.read_text(encoding="utf-8"))
    assert after["userAddedAfterInstall"] is True
    assert after["model"] == "Fast"
    assert len(after["hooks"]["PreToolUse"]) == 1
    assert "user_custom_hook" in json.dumps(after["hooks"]["PreToolUse"])
    assert "PostToolUseFailure" not in after["hooks"]


def test_static_html_report_renders_all_4_cards_cleanly():
    stage1 = {
        "funnel": {"sessions_scanned": 10, "correction_windows": 4, "user_rejections": 1, "error_loops": 1},
        "correction_windows": [
            {"client": "qoder", "session_id": "s1", "user_message": "别用 pip，用 uv", "matched_keywords": ["别用"]}
        ],
    }
    backtest = {
        "cutoff_timestamp": "2026-12-20",
        "train_session_count": 7,
        "holdout_session_count": 3,
        "shell_events": 100,
        "unparsed_shell_events": 1,
        "unparsed_shell_rate": 0.01,
        "gates": [
            {"gate_id": "use-uv", "action": "hint", "condition_type": "match", "train_hits": 3, "holdout_hits": 1, "verdict": "admit"}
        ],
    }
    accounting = {
        "totals": {"blocked": 2, "verified_saves": 1, "false_positives": 0, "pending": 1, "bypasses": 0, "shadow_hits": 3},
        "gates": [
            {"gate_id": "use-uv", "title": "Prefer uv", "state": "enforce", "action": "hint", "scope": "global", "blocked": 2, "verified_saves": 1, "false_positives": 0},
            {"gate_id": "bad-rule", "title": "Noisy", "state": "retired", "action": "deny", "scope": "global", "blocked": 5, "verified_saves": 0, "false_positives": 3, "demotion_reason": "False positives (3) reached threshold (2)"},
        ],
    }
    term = render_audit_terminal(stage1=stage1, backtest=backtest, accounting=accounting)
    assert "Verified Saves=1" in term
    html_out = render_static_html(
        stage1=stage1,
        backtest=backtest,
        accounting=accounting,
        agents_md_rows=[{"status": "red", "section": "GPU", "text": "No T4 training", "gate_id": ""}],
        soft_preferences=["Explain like I'm 5"],
    )
    assert "Verified Saves" in html_out
    assert "退役坟场" in html_out
    assert "AGENTS.md" in html_out
    assert "bad-rule" in html_out
    assert "Explain like I&#x27;m 5" in html_out
