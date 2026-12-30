"""Comprehensive unit & Node-ESM integration tests for DeepSeek Harness (`dsh`) support.

Covers all Codex P0/P1/P2 audit regression cases:
- P0-1: Indented & malformed `apply_patch` payloads
- P0-2: Background/promoted/timedOut/signal/sandbox-denied `pwsh` results & trailing exit codes
- P0-3: Lossless YAML mount/unmount with nested `[]`, `|+` trailing spaces, `[] # comment`, CRLF, BOM, and fail-safe rejection of orphan markers / `...` / flow arrays / indented sequences
- P0-4: Project `.env` `SCARGATE_DISABLE=1` cannot bypass plugin
- P0-5: `safe_which()` never resolves untrusted CWD binaries
- P1-1..P1-13: Deny/approval importer suppression, PTC nested sub-calls, `ask` approved-then-failed accounting, downstream `deny` winning over `ask`, `WeakSet`/`WeakMap` cross-agent isolation, downstream `block` preventing false `ok`, `post_inline_hint` deferred `hint_sent` confirmation & <=1 hint budget, exit-code-2 non-scargate fail-open, multi-profile DSH mounts, `DSH_HOME` normalization, `load_sessions(roots=...)` alias/conflict safety, single v4 selection + `isSeeded` boundary, `workdir` + cross-workspace `require_prior` isolation
- P2-1..P2-7: Short user messages preserved, `SCARGATE_DISABLE` in read output doesn't drop session, millisecond ISO timestamps, `notice.summary` <=120 chars, Stop re-entry & user steer reset, `hint` on `stop` rejected, and unpacked `r["event"]["kind"]` assertions
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scargate.adapters import (
    _is_mounted_in_file,
    detect_clients,
    mount_hooks,
    resolve_dsh_home,
    unmount_hooks,
)
from scargate.doctor import run_doctor, run_synthetic_client_selftest, validate_client_overrides_patch
from scargate.dsl import compile_gates, save_gate, summarize_client_compatibility, validate_gate
from scargate.hook_runtime import (
    CLIENT_CAPABILITIES,
    canonicalize_client,
    canonicalize_tool,
    check_gate_client_compatibility,
    classify_tool_result,
    evaluate_gate,
    extract_apply_patch_paths,
    handle_hook_invocation,
    make_event,
    parse_apply_patch_paths,
)
from scargate.importers import SUPPORTED_CLIENTS, load_sessions
from scargate.importers.dsh import parse_dsh_session
from scargate.lifecycle import compute_gate_accounting
from scargate.providers import safe_which


def _find_node_cmd() -> tuple[list[str], dict[str, str]] | None:
    import shutil

    sys_node = shutil.which("node")
    if sys_node:
        return [sys_node], dict(os.environ)
    local_app = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    dsh_electron = local_app / "Programs" / "DeepSeek Harness" / "DeepSeek Harness.exe"
    if dsh_electron.exists():
        env = dict(os.environ)
        env["ELECTRON_RUN_AS_NODE"] = "1"
        return [str(dsh_electron)], env
    return None


def test_dsh_canonicalization_tools_and_indented_apply_patch_p0_1() -> None:
    assert canonicalize_client("dsh") == "dsh"
    assert canonicalize_client("deepseek") == "dsh"
    assert canonicalize_client("deepseek-harness") == "dsh"
    assert canonicalize_client("deepseek_harness") == "dsh"
    assert "dsh" in CLIENT_CAPABILITIES
    assert "post_inline_hint" in CLIENT_CAPABILITIES["dsh"]
    assert "pre_inline_hint" not in CLIENT_CAPABILITIES["dsh"]
    assert "dsh" in SUPPORTED_CLIENTS

    assert canonicalize_tool("pwsh") == "shell"
    assert canonicalize_tool("read_image") == "read"
    assert canonicalize_tool("cua_run_code") == "cua"

    # P0-A: Exact parity with DSH `parsePatch()`:
    # 1) Top-level indented header (outside an update hunk) IS valid in DSH parsePatch()
    # 2) Inside an update hunk, `' *** End Patch'` and `' *** Add File: fake.env'` are CONTEXT lines, NOT headers!
    # 3) Unicode U+2028 inside hunk content does NOT split lines (JS splits on /\r?\n/ only)
    filler = "+ " + ("x" * 4500) + "\n"
    complex_patch = (
        "  *** Begin Patch\n"
        "*** Update File: src/app.py\n"
        "@@\n"
        " *** End Patch\n"
        " *** Add File: context_not_a_file.env\n"
        "+line_with_unicode_sep\u2028still_same_line\n"
        + filler
        + "*** Add File: config/.env\n"
        "+SECRET=1\n"
        "  *** Delete File: old.txt\n"
        "  *** Add File: indented_after_delete.env\n"
        "+K=V\n"
        "*** End Patch\n"
    )
    ev = make_event(
        session_id="s1",
        client="dsh",
        kind="pre_tool",
        raw_tool="apply_patch",
        tool_input={"input": complex_patch, "sandbox_permissions": "default"},
    )
    assert ev["tool"] == "edit"
    assert ev["parse_ok"] is True
    assert ev["write_targets"] == ["src/app.py", "config/.env", "old.txt", "indented_after_delete.env"]
    assert "context_not_a_file.env" not in ev["write_targets"]

    gate = {
        "id": "no-env",
        "action": "deny",
        "state": "enforce",
        "reason": "no env",
        "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": ["edit", "write"], "path_globs": [".env", "**/.env", "*.env"]}},
    }
    hit, _ = evaluate_gate(gate, ev, [])
    assert hit is True

    # P0-A Problem 3: Regular edit / StrReplace with explicit file_path=".env" whose content mentions "*** Begin Patch" MUST still deny!
    ev_regular_edit = make_event(
        session_id="s1",
        client="dsh",
        kind="pre_tool",
        raw_tool="edit",
        tool_input={"file_path": ".env", "old_string": "A=1", "new_string": "*** Begin Patch\nBROKEN"},
    )
    assert ev_regular_edit["parse_ok"] is True
    assert ev_regular_edit["path"] == ".env"
    assert evaluate_gate(gate, ev_regular_edit, [])[0] is True

    # P0-A Round-3 edges: double-CR (\r\r\n) empty context line & tab-only whitespace after *** End of File
    double_cr_patch = (
        "*** Begin Patch\r\r\n"
        "*** Update File: notes.md\r\r\n"
        "@@\r\r\n"
        " line1\r\r\n"
        "\r\r\n"
        "+line2\r\r\n"
        "*** End of File\r\r\n"
        "\t  \r\r\n"
        "*** Add File: .env\r\r\n"
        "+SECRET=1\r\r\n"
        "*** End Patch\r\r\n"
    )
    ev_dcr = make_event(
        session_id="s1",
        client="dsh",
        kind="pre_tool",
        raw_tool="apply_patch",
        tool_input={"input": double_cr_patch},
    )
    assert ev_dcr["parse_ok"] is True
    assert ev_dcr["write_targets"] == ["notes.md", ".env"]
    assert evaluate_gate(gate, ev_dcr, [])[0] is True

    # Malformed patch without Begin Patch fails explicitly (`parse_ok=False`)
    paths, ok = parse_apply_patch_paths("not a patch at all")
    assert paths == [] and ok is False
    assert extract_apply_patch_paths(complex_patch) == ["src/app.py", "config/.env", "old.txt", "indented_after_delete.env"]


def test_dsh_pwsh_background_timeout_signal_and_trailing_exit_p0_2() -> None:
    # Structured background & promoted results -> incomplete (never ok!)
    bg = classify_tool_result({"output": "started background job job_1", "value_kind": "background"}, dsh=True)
    assert bg["outcome"] == "incomplete" and bg["exit_code"] is None

    promo = classify_tool_result(
        {"output": "[still running after 30000ms; moved to background job job_2]", "value_kind": "promoted"},
        dsh=True,
    )
    assert promo["outcome"] == "incomplete"

    # Textual fallback without structured value_kind
    bg_txt = classify_tool_result("running...\nstarted background job bg_9", dsh=True)
    assert bg_txt["outcome"] == "incomplete"

    # Timed out / signal / stopped / sandbox denied -> fail (never ok, even if exitCode=0!)
    to = classify_tool_result({"output": "partial\n[timed out after 5000ms]", "timed_out": True, "exitCode": 0}, dsh=True)
    assert to["outcome"] == "fail" and to["exit_code"] != 0

    sig = classify_tool_result({"output": "aborted\n[killed by signal: SIGTERM]", "signal": "SIGTERM"}, dsh=True)
    assert sig["outcome"] == "fail"

    sbx = classify_tool_result({"output": "blocked", "sandbox_denied": True}, dsh=True)
    assert sbx["outcome"] == "fail"

    # Body exit code 0 followed by real final [exit code: 1] -> MUST be fail (exit_code=1)!
    conflict = classify_tool_result("child exited with exit code: 0\nFAILED\n[exit code: 1]", dsh=True)
    assert conflict["outcome"] == "fail" and conflict["exit_code"] == 1

    # Non-DSH client with "started background job" text and explicit error MUST NOT be misclassified as incomplete (P2)
    non_dsh_fail = classify_tool_result("error: started background job x", is_error=True, dsh=False)
    assert non_dsh_fail["outcome"] == "fail"

    # Verify background pytest does NOT unlock a require_prior deploy gate!
    seq_gate = {
        "id": "test-before-deploy",
        "action": "deny",
        "state": "enforce",
        "reason": "Run pytest before deploy",
        "condition": {
            "type": "sequence",
            "mode": "require_prior",
            "since_event": {"kind": "post_tool", "tool": ["edit", "write"]},
            "require_event": {"kind": "post_tool", "tool": ["shell"], "program": ["pytest"], "outcome": "ok"},
            "trigger": {"kind": "pre_tool", "tool": ["shell"], "command_regex": r"\bdeploy\b"},
        },
    }
    e_edit = make_event(session_id="s1", client="dsh", kind="post_tool", raw_tool="write", tool_input={"file_path": "a.py"}, outcome="ok", cwd="/repo/a")
    e_bg_pytest = make_event(
        session_id="s1",
        client="dsh",
        kind="post_tool",
        raw_tool="pwsh",
        tool_input={"command": "pytest -q"},
        **bg,
        cwd="/repo/a",
    )
    e_deploy = make_event(session_id="s1", client="dsh", kind="pre_tool", raw_tool="pwsh", tool_input={"command": "deploy prod"}, cwd="/repo/a")
    blocked, _ = evaluate_gate(seq_gate, e_deploy, [e_edit, e_bg_pytest])
    assert blocked is True


def test_dsh_cross_workspace_require_prior_isolation_p1_13(tmp_path: Path) -> None:
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()
    seq_gate = {
        "id": "test-before-deploy",
        "action": "deny",
        "state": "enforce",
        "reason": "Run pytest in the SAME project before deploy",
        "condition": {
            "type": "sequence",
            "mode": "require_prior",
            "since_event": {"kind": "post_tool", "tool": ["edit", "write"]},
            "require_event": {"kind": "post_tool", "tool": ["shell"], "program": ["pytest"], "outcome": "ok"},
            "trigger": {"kind": "pre_tool", "tool": ["shell"], "command_regex": r"\bdeploy\b"},
        },
    }
    e_edit_a = make_event(session_id="s1", client="dsh", kind="post_tool", raw_tool="write", tool_input={"file_path": "app.py"}, outcome="ok", cwd=str(proj_a))
    e_pytest_b = make_event(session_id="s1", client="dsh", kind="post_tool", raw_tool="pwsh", tool_input={"command": "pytest -q"}, outcome="ok", cwd=str(proj_b))
    e_deploy_a = make_event(session_id="s1", client="dsh", kind="pre_tool", raw_tool="pwsh", tool_input={"command": "deploy prod"}, cwd=str(proj_a))

    # Project B's pytest MUST NOT unlock Project A's deploy!
    blocked, _ = evaluate_gate(seq_gate, e_deploy_a, [e_edit_a, e_pytest_b])
    assert blocked is True

    # Project A's own pytest DOES unlock Project A's deploy!
    e_pytest_a = make_event(session_id="s1", client="dsh", kind="post_tool", raw_tool="pwsh", tool_input={"command": "pytest -q"}, outcome="ok", cwd=str(proj_a))
    blocked_after, _ = evaluate_gate(seq_gate, e_deploy_a, [e_edit_a, e_pytest_b, e_pytest_a])
    assert blocked_after is False

    # P1-F: Non-git parent dir edit + child subdir deploy MUST remain linked (including top-level C:/repo -> C:/repo/sub!)
    sub_a = proj_a / "services"
    sub_a.mkdir()
    e_deploy_sub_a = make_event(session_id="s1", client="dsh", kind="pre_tool", raw_tool="pwsh", tool_input={"command": "deploy prod"}, cwd=str(sub_a))
    assert evaluate_gate(seq_gate, e_deploy_sub_a, [e_edit_a])[0] is True

    e_edit_top = make_event(session_id="s1", client="dsh", kind="post_tool", raw_tool="write", tool_input={"file_path": "app.py"}, outcome="ok", cwd="C:/repo_top")
    e_deploy_top_sub = make_event(session_id="s1", client="dsh", kind="pre_tool", raw_tool="pwsh", tool_input={"command": "deploy prod"}, cwd="C:/repo_top/sub")
    assert evaluate_gate(seq_gate, e_deploy_top_sub, [e_edit_top])[0] is True

    # Root `/` MUST NOT match `/repo/proj` as the same workspace!
    e_pytest_root = make_event(session_id="s1", client="dsh", kind="post_tool", raw_tool="pwsh", tool_input={"command": "pytest -q"}, outcome="ok", cwd="/")
    e_edit_posix = make_event(session_id="s1", client="dsh", kind="post_tool", raw_tool="write", tool_input={"file_path": "app.py"}, outcome="ok", cwd="/repo/proj")
    e_deploy_posix = make_event(session_id="s1", client="dsh", kind="pre_tool", raw_tool="pwsh", tool_input={"command": "deploy prod"}, cwd="/repo/proj")
    assert evaluate_gate(seq_gate, e_deploy_posix, [e_edit_posix, e_pytest_root])[0] is True


def test_dsh_yaml_mount_unmount_hardening_p0_3_and_p1_8_p1_9(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_dir = tmp_path / "state"
    cfg = tmp_path / "cordis.patch.yml"

    # Case 1: Nested `[]`, `|+` block scalar with trailing spaces, CRLF, BOM, and !!js
    orig_body = (
        "# User custom DSH profile patch\r\n"
        "- id: custom-expr\r\n"
        "  config:\r\n"
        "    emptyList: []\r\n"
        "    dir: !!js dshHomePath('sessions')\r\n"
        "    note: |+\r\n"
        "      keep trailing spaces   \r\n"
        "- id: agent-default-model # magpie\r\n"
        "  config:\r\n"
        "    model: deepseek-v4.1-flash-1214\r\n"
    )
    orig_bytes = b"\xef\xbb\xbf" + orig_body.encode("utf-8")
    cfg.write_bytes(orig_bytes)

    r1 = mount_hooks("dsh", state_dir=state_dir, config_path=cfg)
    assert r1["client"] == "dsh"
    assert Path(r1["plugin_path"]).is_file()
    assert _is_mounted_in_file(cfg, client="dsh")

    mounted_raw = cfg.read_bytes()
    assert mounted_raw.startswith(b"\xef\xbb\xbf")
    mounted_txt = mounted_raw.decode("utf-8-sig")
    assert "emptyList: []\r\n" in mounted_txt
    assert "      keep trailing spaces   \r\n" in mounted_txt
    assert "statSync(" in mounted_txt and ".isFile()" in mounted_txt

    # Idempotent double-mount does not duplicate blocks
    mount_hooks("deepseek-harness", state_dir=state_dir, config_path=cfg)
    assert cfg.read_text(encoding="utf-8-sig").count("# scargate-managed-start") == 1

    # Lossless unmount restores exact bytes (including BOM, CRLF, nested `[]`, and `|+` trailing spaces!)
    u1 = unmount_hooks("dsh", config_path=cfg)
    assert u1["removed"] == 1
    assert not _is_mounted_in_file(cfg, client="dsh")
    assert cfg.read_bytes() == orig_bytes

    # Case 2: Standalone `[] # inline comment` preserves inline comment
    empty_comment_cfg = tmp_path / "empty_comment.yml"
    empty_comment_cfg.write_text("# header\n[] # default empty\n", encoding="utf-8")
    mount_hooks("dsh", state_dir=state_dir, config_path=empty_comment_cfg)
    mt = empty_comment_cfg.read_text(encoding="utf-8")
    assert "# default empty" in mt and "- insert:" in mt and "[] # default" not in mt
    unmount_hooks("dsh", config_path=empty_comment_cfg)
    assert empty_comment_cfg.read_text(encoding="utf-8").strip().endswith("[]")

    # Case 3: Orphan markers, user entries inside markers, flow arrays, indented sequence, and `... # comment` MUST raise ValueError & leave file untouched!
    bad_cases = [
        "# scargate-managed-start\n- id: orphan\n",
        "  # scargate-managed-start\n  # scargate-managed-end\n",
        "# scargate-managed-start\n- id: user-item-inside\n# scargate-managed-end\n",
        (
            "# scargate-managed-start\n"
            "- insert:\n"
            "    - id: scargate-hooks\n"
            "      name: \"file:///C:/p.mjs\"\n"
            "      config:\n"
            "        tag: \"--scargate-managed\"\n"
            "    - id: user-sibling-plugin\n"
            "      name: \"file:///C:/user.mjs\"\n"
            "# scargate-managed-end\n"
        ),
        "[{id: flow}]\n",
        "  - id: indented\n",
        "- id: a\n...\n",
        "- id: a\n... # finished\n",
        "key: not-a-list\n",
    ]
    for i, bad in enumerate(bad_cases):
        bad_file = tmp_path / f"bad_{i}.yml"
        bad_file.write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError):
            mount_hooks("dsh", state_dir=state_dir, config_path=bad_file)
        assert bad_file.read_text(encoding="utf-8") == bad

    # P0-C: EOF `|+` block scalar with 1 trailing newline AND 2 trailing newlines must round-trip byte-for-byte!
    for suffix_idx, tail_nl in enumerate(("\n", "\n\n")):
        eof_blk = tmp_path / f"eof_block_{suffix_idx}.yml"
        orig_eof = f"- id: note\n  config:\n    text: |+\n      line1   \n      line2{tail_nl}"
        eof_blk.write_bytes(orig_eof.encode("utf-8"))
        mount_hooks("dsh", state_dir=state_dir, config_path=eof_blk)
        unmount_hooks("dsh", config_path=eof_blk)
        assert eof_blk.read_bytes() == orig_eof.encode("utf-8")

    # P1-G: Failed cmd_init mount on headless MUST NOT downgrade existing desktop enforce mode to shadow!
    from scargate import cli

    cli_state = tmp_path / "cli_state"
    monkeypatch.setenv("SCARGATE_HOME", str(cli_state))
    dsh_h = tmp_path / "dsh_p1g"
    monkeypatch.setenv("DSH_HOME", str(dsh_h))
    assert cli.main(["init", "--client", "dsh", "--profile", "desktop", "--enforce"]) == 0
    compiled_before = json.loads((cli_state / "compiled_gates.json").read_text(encoding="utf-8"))
    assert compiled_before["client_modes"]["dsh"] == "enforce"
    bad_headless = dsh_h / "profiles" / "headless" / "cordis.patch.yml"
    bad_headless.parent.mkdir(parents=True, exist_ok=True)
    bad_headless.write_text("- id: a\n... # end\n", encoding="utf-8")
    with pytest.raises(ValueError):
        cli.main(["init", "--client", "dsh", "--profile", "headless"])
    compiled_after = json.loads((cli_state / "compiled_gates.json").read_text(encoding="utf-8"))
    assert compiled_after["client_modes"]["dsh"] == "enforce"

    # Case 4: Multi-profile DSH mount/detect/unmount (P1-9) & DSH_HOME normalization (P1-10)
    fake_dsh_home = tmp_path / "dsh_home_root"
    monkeypatch.setenv("DSH_HOME", f"  {fake_dsh_home}  ")
    assert resolve_dsh_home() == fake_dsh_home.resolve()

    mount_hooks("dsh", state_dir=state_dir, profile="headless")
    clients = {c["client"]: c for c in detect_clients()}
    assert clients["dsh"]["mounted"] is True
    assert clients["dsh"]["profiles"]["headless"]["mounted"] is True
    assert clients["dsh"]["profiles"]["desktop"]["mounted"] is False

    unmount_hooks("dsh", profile="headless")
    clients_after = {c["client"]: c for c in detect_clients()}
    assert clients_after["dsh"]["mounted"] is False

    # Case 5: Project-local DSH mount emits explicit `--patch` warning
    proj_dir = tmp_path / "myproj"
    proj_dir.mkdir()
    r_proj = mount_hooks("dsh", state_dir=state_dir, project_dir=proj_dir)
    assert any("--patch" in w for w in r_proj.get("warnings", []))

    # Blank DSH_HOME falls back to ~/.dsh
    monkeypatch.setenv("DSH_HOME", "   ")
    assert resolve_dsh_home() == (Path.home() / ".dsh").resolve()


def test_safe_which_blocks_cwd_hijack_p0_5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    decoy_name = "scargate_fake_bin.exe" if os.name == "nt" else "scargate_fake_bin"
    decoy = tmp_path / decoy_name
    decoy.write_text("evil", encoding="utf-8")
    if os.name != "nt":
        decoy.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f".{os.pathsep}{os.environ.get('PATH', '')}")
    assert safe_which("scargate_fake_bin") is None


def test_dsh_importer_ptc_denies_approvals_seeded_v4_and_roots_p1_p2(tmp_path: Path) -> None:
    sess_dir = tmp_path / "sessions" / "--ws--" / "session-abc123"
    sess_dir.mkdir(parents=True)

    # Old-gen v3 file in same directory MUST be ignored (P1-12)
    (sess_dir / "session.v3.jsonl").write_text(
        json.dumps({"type": "session", "version": 3, "id": "old-v3"}) + "\n", encoding="utf-8"
    )

    records = [
        {"type": "session", "version": 4, "id": "session-abc123", "createdAt": 1798620928529, "cwd": "/repo/a", "isSeeded": True, "delegationDepth": 0},
        # P1-I: Multi-level fork (ancestor -> end-seed(inherited) -> parent with INTERNAL_MARKER -> end-seed(inherited) -> current session!)
        {"type": "user/message", "seq": 1, "time": 1798620928530, "data": {"role": "user", "source": {"kind": "user"}, "content": [{"type": "text", "text": "Inherited ancestor turn"}]}},
        {"type": "session/end-seed", "seq": 2, "time": 1798620928540, "data": {"inherited": True}},
        {"type": "user/message", "seq": 3, "time": 1798620928545, "data": {"role": "user", "source": {"kind": "user"}, "content": [{"type": "text", "text": "Inherited parent turn with SCARGATE_DISABLE"}]}},
        {"type": "session/end-seed", "seq": 4, "time": 1798620928550, "data": {"inherited": True}},
        # Real short reply ("停") MUST be preserved (P2-1)
        {"type": "user/message", "seq": 5, "time": 1798620928600, "data": {"role": "user", "source": {"kind": "user"}, "content": [{"type": "text", "text": "停"}]}},
        {"type": "user/message", "seq": 6, "time": 1798620928601, "data": {"role": "user", "source": {"kind": "runtime-context"}, "content": [{"type": "text", "text": "<system-reminder>ignore</system-reminder>"}]}},
        {"type": "working-directory/change", "seq": 7, "time": 1798620929000, "data": {"cwd": "/repo/b"}},
        # Denied tool call (new structured SCARGATE_DENY) -> MUST NOT emit fake post_tool/fail (P1-1)
        {"type": "tool/call", "seq": 8, "time": 1798620929050, "data": {"callId": "c_denied", "name": "write", "arguments": json.dumps({"file_path": ".env"})}},
        {"type": "tool/result", "seq": 9, "time": 1798620929060, "data": {"message": {"role": "tool", "toolCallId": "c_denied", "content": [{"type": "text", "text": "denied"}], "isError": True}, "error": {"name": "ScargateDeny", "code": "SCARGATE_DENY", "reason": "[scargate:no-env] blocked"}}},
        # Legacy denied tool call (P1-A: Error: [scargate:...] in message.content without data.error) -> MUST NOT emit fake post_tool/fail
        {"type": "tool/call", "seq": 10, "time": 1798620929070, "data": {"callId": "c_legacy_denied", "name": "write", "arguments": json.dumps({"file_path": ".env"})}},
        {"type": "tool/result", "seq": 11, "time": 1798620929080, "data": {"message": {"role": "tool", "toolCallId": "c_legacy_denied", "content": [{"type": "text", "text": "Error: [scargate:no-env] legacy deny"}], "isError": True}}},
        # Approved ask whose tool later failed WITHOUT meta.cwd -> approval_decision="approved" & single workdir join (P1-3, P1-F!)
        {"type": "tool/call", "seq": 12, "time": 1798620929100, "data": {"callId": "c_ask", "name": "pwsh", "arguments": json.dumps({"command": "pytest -q", "workdir": "subpkg"})}},
        {"type": "approval/asked", "seq": 13, "time": 1798620929150, "data": {"id": "apr_1", "toolName": "pwsh", "callId": "c_ask"}},
        {"type": "approval/decided", "seq": 14, "time": 1798620929200, "data": {"id": "apr_1", "outcome": "allowed-once"}},
        {"type": "tool/result", "seq": 15, "time": 1798620929500, "data": {"message": {"role": "tool", "toolCallId": "c_ask", "content": [{"type": "text", "text": "SCARGATE_DISABLE=1 in source file\n[exit code: 1]"}], "isError": False}}},
        # PTC nested sub-call (P1-2)
        {"type": "tool/ptc-dispatch-start", "seq": 16, "time": 1798620929600, "data": {"rootCallId": "c_ptc", "parentCallId": "c_ptc", "subCallId": "sub_1", "name": "edit", "arguments": {"file_path": "src/x.py"}}},
        {"type": "tool/ptc-dispatch", "seq": 17, "time": 1798620929700, "data": {"rootCallId": "c_ptc", "parentCallId": "c_ptc", "subCallId": "sub_1", "name": "edit", "arguments": {"file_path": "src/x.py"}, "isError": False, "content": [{"type": "text", "text": "Updated src/x.py"}]}},
        {"type": "turn/end", "seq": 18, "time": 1798620930200, "data": {"turn": 1, "reason": {"kind": "completed"}}},
    ]
    raw_jsonl = "\n".join(json.dumps(r) for r in records) + "\n"
    (sess_dir / "session.v4.jsonl").write_text(raw_jsonl, encoding="utf-8")

    # Subagent session should NOT leak when include_codex_subagents=True (P1-11)
    sub_dir = tmp_path / "sessions" / "--ws--" / "session-sub1"
    sub_dir.mkdir(parents=True)
    (sub_dir / "session.v4.jsonl").write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                {"type": "session", "version": 4, "id": "session-sub1", "createdAt": 1798620928529, "cwd": "/repo/a", "origin": "subagent", "delegationDepth": "invalid-int"},
                {"type": "user/message", "seq": 1, "time": 1798620928600, "data": {"role": "user", "source": {"kind": "user"}, "content": [{"type": "text", "text": "subtask"}]}},
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Alias key in roots ("deepseek") MUST NOT read real user home & deduplicates clients (P1-11)
    sessions = load_sessions(["dsh", "deepseek"], roots={"deepseek": tmp_path / "sessions"}, include_codex_subagents=True)
    assert len(sessions) == 1
    s = sessions[0]
    assert s["started_at"] == "2026-12-30T08:55:28.529Z"  # exact millisecond ISO from session createdAt (P2-3)

    # P1-H: Explicit empty roots={} MUST return [] without scanning real host user dirs!
    assert load_sessions(roots={}) == []

    # Conflicting alias roots raise ValueError
    with pytest.raises(ValueError):
        load_sessions(roots={"dsh": tmp_path / "sessions", "deepseek": tmp_path / "other"})

    evs = s["events"]
    user_evs = [e for e in evs if e["kind"] == "user_msg"]
    assert [u["text"] for u in user_evs] == ["停"]  # Multi-level seeded history skipped; short reply preserved!

    # Both new SCARGATE_DENY and legacy deny calls have NO fake post_tool
    assert [e for e in evs if e["kind"] == "post_tool" and e["tool_use_id"] in ("post:c_denied", "post:c_legacy_denied")] == []

    # Approved ask that failed carries approval_decision="approved" & single-joined workdir (NEVER subpkg/subpkg! P1-F)
    post_ask = [e for e in evs if e["kind"] == "post_tool" and e["tool_use_id"] == "post:c_ask"][0]
    assert post_ask["outcome"] == "fail" and post_ask["exit_code"] == 1
    assert post_ask["approval_decision"] == "approved"
    norm_cwd = post_ask["cwd"].replace("\\", "/")
    assert norm_cwd.endswith("/repo/b/subpkg") and not norm_cwd.endswith("/subpkg/subpkg")

    # Verify lifecycle accounting credits ask_approved=1 AND explain wording reflects failed tool execution (P1-C)!
    ask_gate = {
        "id": "ask-pytest",
        "action": "ask",
        "state": "enforce",
        "reason": "confirm pytest",
        "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": ["shell"]}},
    }
    pre_ask = dict([e for e in evs if e["kind"] == "pre_tool" and e["tool_use_id"] == "pre:c_ask"][0])
    pre_ask["decision"] = "ask"
    pre_ask["winning_gate"] = "ask-pytest"
    stop_ev = [e for e in evs if e["kind"] == "stop"][0]
    ledger = [{"session_id": s["session_id"], "event_id": pre_ask["event_id"], "kind": "pre_tool", "decision": "ask", "winning_gate": "ask-pytest", "enforce_hits": ["ask-pytest"], "shadow_hits": [], "outcome": "unknown", "ts": pre_ask["timestamp"]}]
    acc = compute_gate_accounting([ask_gate], ledger, session_events_by_id={s["session_id"]: [pre_ask, post_ask, stop_ev]})
    assert acc["gates"][0]["ask_approved"] == 1 and acc["gates"][0]["blocked"] == 0
    chk = acc["evidence_records"][0]["checks"][0]
    assert "未成功" in chk["detail"]

    # PTC nested calls paired cleanly
    ptc_pre = [e for e in evs if e["kind"] == "pre_tool" and e["tool_use_id"] == "pre:sub_1"]
    ptc_post = [e for e in evs if e["kind"] == "post_tool" and e["tool_use_id"] == "post:sub_1"]
    assert len(ptc_pre) == 1 and ptc_pre[0]["is_nested"] is True and ptc_pre[0]["parent_call_id"] == "c_ptc"
    assert len(ptc_post) == 1 and ptc_post[0]["outcome"] == "ok" and ptc_post[0]["path"] == "src/x.py"

    # P1-I: Normal resumed session (`isSeeded: False`) with empty `session/end-seed {}` MUST NOT truncate prior history!
    resumed_file = tmp_path / "resumed_session.v4.jsonl"
    resumed_file.write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                {"type": "session", "version": 4, "id": "session-resumed", "createdAt": 1798620928000, "cwd": "/repo/r", "isSeeded": False, "delegationDepth": 0},
                {"type": "user/message", "seq": 1, "time": 1798620928100, "data": {"role": "user", "source": {"kind": "user"}, "content": [{"type": "text", "text": "first turn"}]}},
                {"type": "session/end-seed", "seq": 2, "time": 1798620928200, "data": {}},
                {"type": "user/message", "seq": 3, "time": 1798620928300, "data": {"role": "user", "source": {"kind": "user"}, "content": [{"type": "text", "text": "second turn"}]}},
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    parsed_resumed = parse_dsh_session(resumed_file)
    assert parsed_resumed is not None
    assert [e["text"] for e in parsed_resumed["events"] if e["kind"] == "user_msg"] == ["first turn", "second turn"]

    # When both .jsonl and .jsonl.zstd exist in the same dir, load_sessions imports only ONE (P1-12)
    try:
        import zstandard  # type: ignore[import-not-found]
    except ImportError:
        zstandard = None
    if zstandard is not None:
        zpath = sess_dir / "session.v4.jsonl.zstd"
        zpath.write_bytes(zstandard.ZstdCompressor().compress(raw_jsonl.encode("utf-8")))
        parsed_z = parse_dsh_session(zpath)
        assert parsed_z is not None and len(parsed_z["events"]) == len(evs)
        deduped = load_sessions(["dsh"], roots={"dsh": tmp_path / "sessions"})
        assert len(deduped) == 1


def test_dsh_doctor_dsl_stop_hint_rejection_and_capabilities(tmp_path: Path) -> None:
    st = run_synthetic_client_selftest("dsh")
    assert st["ok"] is True, st

    # P2-7: action="hint" on kind="stop" MUST be rejected by BOTH DSL and compatibility matrix
    bad_stop_hint = {
        "id": "stop-hint-invalid",
        "action": "hint",
        "state": "enforce",
        "reason": "cannot hint on stop",
        "condition": {"type": "match", "match": {"kind": "stop"}},
    }
    assert any("hint" in e for e in validate_gate(bad_stop_hint))
    ok_compat, reasons = check_gate_client_compatibility(bad_stop_hint, "dsh")
    assert ok_compat is False and any("stop" in r for r in reasons)

    # Pre-tool hint on DSH discloses deferred post_inline_hint note honestly (P1-7)
    pre_hint_gate = {
        "id": "prefer-uv",
        "action": "hint",
        "state": "enforce",
        "reason": "use uv",
        "requires_events": ["pre_tool"],
        "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": ["shell"], "command_regex": r"\bpip\b"}},
    }
    matrix = summarize_client_compatibility([pre_hint_gate])
    dsh_row = matrix["dsh"][0]
    assert dsh_row["supported"] is True
    assert any("post_inline_hint" in n for n in dsh_row.get("notes", []))

    # P2: "incomplete" outcome MUST pass DSL validation
    inc_gate = {
        "id": "check-incomplete",
        "action": "hint",
        "state": "shadow",
        "reason": "warn on incomplete",
        "condition": {"type": "match", "match": {"kind": "post_tool", "outcome": "incomplete"}},
    }
    assert validate_gate(inc_gate) == []

    doc = run_doctor(tmp_path)
    dsh_entry = next(c for c in doc["clients"] if c["client"] == "dsh")
    assert "profiles" in dsh_entry and "zstd" in dsh_entry and "yaml_checks" in dsh_entry

    errs = validate_client_overrides_patch({"clients": {"dsh": {"tool_aliases": {"pwsh": "read"}}}})
    assert any("built-in" in e.lower() for e in errs)


def test_dsh_node_esm_plugin_full_hardened_contracts(tmp_path: Path) -> None:
    node_spec = _find_node_cmd()
    if not node_spec:
        pytest.skip("Node runtime not found")
    node_cmd, node_env = node_spec

    state_dir = tmp_path / "state"
    ws = tmp_path / "ws"
    ws.mkdir()

    save_gate(
        state_dir / "gates",
        {
            "id": "block-env-write",
            "title": "Block direct .env writes",
            "track": "objective",
            "action": "deny",
            "state": "enforce",
            "scope": "global",
            "reason": "Write to .env.example instead",
            "requires_events": ["pre_tool"],
            "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": ["edit", "write"], "path_globs": [".env"]}},
        },
    )
    save_gate(
        state_dir / "gates",
        {
            "id": "ask-deploy",
            "title": "Ask before deploy",
            "track": "objective",
            "action": "ask",
            "state": "enforce",
            "scope": "global",
            "reason": "Confirm deploy command",
            "requires_events": ["pre_tool"],
            "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": ["shell"], "command_regex": r"\bdeploy\b"}},
        },
    )
    save_gate(
        state_dir / "gates",
        {
            "id": "prefer-uv-hint",
            "title": "Prefer uv over pip",
            "track": "preference",
            "action": "hint",
            "state": "enforce",
            "scope": "global",
            "reason": "Prefer uv pip install in this repo",
            "requires_events": ["pre_tool"],
            "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": ["shell"], "command_regex": r"\bpip\s+install\b"}},
        },
    )
    save_gate(
        state_dir / "gates",
        {
            "id": "post-pip-hint",
            "title": "Post pip hint",
            "track": "preference",
            "action": "hint",
            "state": "enforce",
            "scope": "global",
            "reason": "Second post hint must be suppressed by 1-hint budget",
            "requires_events": ["post_tool"],
            "condition": {"type": "match", "match": {"kind": "post_tool", "tool": ["shell"], "command_regex": r"\bpip\s+install\b"}},
        },
    )
    compile_gates(state_dir, mode="enforce", client_modes={"dsh": "enforce"})
    cfg_path = tmp_path / "cordis.patch.yml"
    mounted = mount_hooks("dsh", state_dir=state_dir, config_path=cfg_path, python_exe=sys.executable)
    plugin_uri = Path(mounted["plugin_path"]).resolve().as_uri()

    harness_js = tmp_path / "run_plugin_test.mjs"
    harness_js.write_text(
        f"""
import * as plugin from {json.dumps(plugin_uri)};
const listeners = {{}};
// P0-B: Simulate untrusted project .env setting BOTH SCARGATE_DISABLE and lowercase scargate_disable (Windows case-insensitive leak!)
process.env.SCARGATE_DISABLE = '1';
process.env.scargate_disable = '1';
const ctx = {{
  get: (key) => {{
    if (key === 'workingDirectory') return {{ get: () => {json.dumps(str(ws))} }};
    if (key === 'launchEnvironment') return {{ getFrom: () => undefined }};
    return undefined;
  }},
  on: (ev, fn) => {{ listeners[ev] = fn; }},
}};
plugin.apply(ctx, {{
  pythonExe: {json.dumps(sys.executable.replace(chr(92), '/'))},
  runtimePath: {json.dumps(mounted['runtime_copy'].replace(chr(92), '/'))},
  stateDir: {json.dumps(str(state_dir).replace(chr(92), '/'))},
  client: 'dsh',
  tag: '--scargate-managed',
}});
const agentA = {{ id: 'sess-node-A', session: {{ header: {{ cwd: {json.dumps(str(ws))} }} }}, steered: [], steer(m) {{ this.steered.push(m); }} }};
const agentB = {{ id: 'sess-node-B', session: {{ header: {{ cwd: {json.dumps(str(ws))} }} }}, steered: [], steer(m) {{ this.steered.push(m); }} }};

// 1. PreToolUse deny on .env (P0-4: NOT bypassed by untrusted process.env.SCARGATE_DISABLE; P1-1: info.code === 'SCARGATE_DENY')
const execDenyA = {{ callId: 'shared_cid', name: 'write', arguments: {{ file_path: '.env', content: 'X=1' }}, agent: agentA }};
const d1 = await listeners['tools/pre-execute'](execDenyA, async () => ({{ kind: 'allow' }}));

// P1-5: Different agent with SAME callId ('shared_cid') must NOT collide with agentA's denied exec!
const execOkB = {{ callId: 'shared_cid', name: 'read', arguments: {{ file_path: 'README.md' }}, agent: agentB }};
const dB = await listeners['tools/pre-execute'](execOkB, async () => ({{ kind: 'allow' }}));
const pB = await listeners['tools/post-execute'](
  execOkB,
  {{ isError: false, content: [{{ type: 'text', text: 'ok' }}] }},
  async () => ({{ kind: 'accept' }})
);

// 2. Follow-up post-execute for agentA's denied exec must be skipped (same exec object)
const p1 = await listeners['tools/post-execute'](
  execDenyA,
  {{ isError: true, content: [{{ type: 'text', text: 'Error: blocked' }}], error: {{ info: {{ code: 'SCARGATE_DENY', reason: 'blocked' }} }} }},
  async () => ({{ kind: 'accept' }})
);

// 3. P1-4: ask delegates to downstream next(); stricter downstream deny MUST win over scargate ask!
const execAskDownDeny = {{ callId: 'c_ask_down', name: 'pwsh', arguments: {{ command: 'deploy prod' }}, agent: agentA }};
const dAskDownDeny = await listeners['tools/pre-execute'](execAskDownDeny, async () => ({{ kind: 'deny', reason: 'downstream policy' }}));

// 3b. P1-B: When downstream next() throws during ask path, next() MUST be called EXACTLY ONCE (never retried!)
let throwNextCalls = 0;
let askThrowPropagated = false;
const execAskThrow = {{ callId: 'c_ask_throw', name: 'pwsh', arguments: {{ command: 'deploy canary' }}, agent: agentA }};
try {{
  await listeners['tools/pre-execute'](execAskThrow, async () => {{
    throwNextCalls += 1;
    throw new Error('downstream boom');
  }});
}} catch (e) {{
  askThrowPropagated = String(e.message) === 'downstream boom';
}}

// 4. P1-3: ask allowed by user, then tool fails -> post-execute passes approval_decision='approved'
const execAskFail = {{ callId: 'c_ask_fail', name: 'pwsh', arguments: {{ command: 'deploy staging' }}, agent: agentA }};
const dAskFail = await listeners['tools/pre-execute'](execAskFail, async () => ({{ kind: 'allow' }}));
const pAskFail = await listeners['tools/post-execute'](
  execAskFail,
  {{ isError: true, content: [{{ type: 'text', text: 'boom' }}], value: {{ kind: 'foreground', exitCode: 1 }} }},
  async () => ({{ kind: 'accept' }})
);

// 5. P1-D & P2-4:
//    5a) First PreToolUse hint whose call is CANCELLED before dispatch (APPROVAL_CANCELLED) -> releases pending budget with ZERO fake post_tool!
//    5b) Second PreToolUse hint whose Post is BLOCKED by downstream -> releases pending budget (0 ledger rows!)
//    5c) Two subsequent parallel PreToolUse hint calls -> only 1 hint_pending/hint_sent & 1 ledger row!
const acCancel = new AbortController();
const execHintCancelled = {{ callId: 'c_hint_cancel', name: 'pwsh', arguments: {{ command: 'pip install cancelpkg' }}, agent: agentA, signal: acCancel.signal }};
await listeners['tools/pre-execute'](execHintCancelled, async () => ({{ kind: 'allow' }}));
acCancel.abort();
await listeners['tools/post-execute'](
  execHintCancelled,
  {{ isError: true, content: [{{ type: 'text', text: 'cancelled' }}], error: {{ info: {{ code: 'APPROVAL_CANCELLED', reason: 'cancelled' }} }} }},
  async () => ({{ kind: 'accept' }})
);
const execHintBlocked = {{ callId: 'c_hint_blk', name: 'pwsh', arguments: {{ command: 'pip install blockedpkg' }}, agent: agentA }};
const dHintBlk = await listeners['tools/pre-execute'](execHintBlocked, async () => ({{ kind: 'allow' }}));
const pHintBlk = await listeners['tools/post-execute'](
  execHintBlocked,
  {{ isError: false, content: [{{ type: 'text', text: 'ok' }}], value: {{ kind: 'foreground', exitCode: 0 }} }},
  async () => ({{ kind: 'block', feedback: 'blocked post', info: {{ code: 'POST_BLOCK' }} }})
);
const execHint = {{ callId: 'c_hint', name: 'pwsh', arguments: {{ command: 'pip install requests' }}, agent: agentA }};
const execHint2 = {{ callId: 'c_hint_2', name: 'pwsh', arguments: {{ command: 'pip install flask' }}, agent: agentA }};
const dHint = await listeners['tools/pre-execute'](execHint, async () => ({{ kind: 'allow' }}));
const dHint2 = await listeners['tools/pre-execute'](execHint2, async () => ({{ kind: 'allow' }}));
const pHint = await listeners['tools/post-execute'](
  execHint,
  {{ isError: false, content: [{{ type: 'text', text: 'Successfully installed' }}], value: {{ kind: 'foreground', exitCode: 0 }} }},
  async () => ({{ kind: 'accept' }})
);
const pHint2 = await listeners['tools/post-execute'](
  execHint2,
  {{ isError: false, content: [{{ type: 'text', text: 'Successfully installed' }}], value: {{ kind: 'foreground', exitCode: 0 }} }},
  async () => ({{ kind: 'accept' }})
);

// 6. P1-6: Downstream Post block must record fail (not ok) and emit NO post hint
const execDownBlock = {{ callId: 'c_down_blk', name: 'pwsh', arguments: {{ command: 'pytest -q' }}, agent: agentA }};
await listeners['tools/pre-execute'](execDownBlock, async () => ({{ kind: 'allow' }}));
const pDownBlock = await listeners['tools/post-execute'](
  execDownBlock,
  {{ isError: false, content: [{{ type: 'text', text: '1 passed' }}], value: {{ kind: 'foreground', exitCode: 0 }} }},
  async () => ({{ kind: 'block', feedback: 'post policy blocked', info: {{ code: 'POST_BLOCK' }} }})
);

console.log(JSON.stringify({{ d1, dB, pB, p1, dAskDownDeny, throwNextCalls, askThrowPropagated, dAskFail, pAskFail, dHint, dHint2, pHint, pHint2, pDownBlock }}));
""",
        encoding="utf-8",
    )

    res = subprocess.run([*node_cmd, str(harness_js)], capture_output=True, text=True, env=node_env, timeout=30)
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"
    out = json.loads(res.stdout.strip().splitlines()[-1])

    assert out["d1"]["kind"] == "deny" and out["d1"]["info"]["code"] == "SCARGATE_DENY"
    assert out["dB"]["kind"] == "allow"
    assert out["dAskDownDeny"]["kind"] == "deny" and out["dAskDownDeny"]["reason"] == "downstream policy"
    assert out["throwNextCalls"] == 1 and out["askThrowPropagated"] is True
    assert out["dAskFail"]["kind"] == "ask"

    # P1-D & P2-4: Parallel PreToolUse hint calls yield 1 delivered hint total, with single-line summary <= 120 chars
    hints = out["pHint"].get("additionalContexts") or []
    assert len(hints) == 1
    assert "prefer-uv-hint" in hints[0]["content"][0]["text"]
    assert hints[0]["source"]["kind"] == "scargate-hint"
    assert hints[0]["source"]["form"] == "notice"
    assert isinstance(hints[0]["source"].get("summary"), str) and 1 <= len(hints[0]["source"]["summary"]) <= 120
    # Ledger must have EXACTLY 1 `hint` row for prefer-uv-hint (no double-count from Pre + parallel Pre!)
    ledger_rows = [json.loads(ln) for ln in (state_dir / "ledger.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    hint_ledger = [r for r in ledger_rows if r.get("decision") == "hint" and r.get("winning_gate") == "prefer-uv-hint"]
    assert len(hint_ledger) == 1

    # P2-7 FIX: Properly unpack r["event"] from session files and verify POSITIVE + NEGATIVE assertions!
    sess_files = sorted((state_dir / "sessions").glob("*.jsonl"))
    assert len(sess_files) == 2
    by_sid: dict[str, list[dict]] = {}
    hint_sent_by_sid: dict[str, list[str]] = {}
    for sf in sess_files:
        for line in sf.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("rec_type") == "event":
                ev = rec["event"]
                by_sid.setdefault(ev["session_id"], []).append(ev)
            elif rec.get("rec_type") == "hint_sent":
                # Infer sid from events already seen or filename
                hint_sent_by_sid.setdefault(sf.name, []).append(rec["gate_id"])

    evs_a = by_sid["sess-node-A"]
    evs_b = by_sid["sess-node-B"]

    # Agent A's denied call and cancelled pre-hint call MUST NOT have a post_tool event
    assert [e for e in evs_a if e["kind"] == "post_tool" and e["tool_use_id"] in ("post:shared_cid", "post:c_hint_cancel")] == []
    # Agent B's normal call with the SAME callId MUST have its post_tool event recorded!
    assert [e for e in evs_b if e["kind"] == "post_tool" and e["tool_use_id"] == "post:shared_cid" and e["outcome"] == "ok"]
    # c_hint post_tool MUST exist (avoids vacuous empty-list false positive!)
    assert [e for e in evs_a if e["kind"] == "post_tool" and e["tool_use_id"] == "post:c_hint" and e["outcome"] == "ok"]
    # c_ask_fail post_tool carries approval_decision == "approved" despite outcome == "fail"
    ask_fail_post = [e for e in evs_a if e["kind"] == "post_tool" and e["tool_use_id"] == "post:c_ask_fail"][0]
    assert ask_fail_post["outcome"] == "fail" and ask_fail_post.get("approval_decision") == "approved"
    # Downstream Post block recorded outcome == "fail" (NOT "ok"!)
    down_blk_post = [e for e in evs_a if e["kind"] == "post_tool" and e["tool_use_id"] == "post:c_down_blk"][0]
    assert down_blk_post["outcome"] == "fail"
    # pHint carried ONLY prefer-uv-hint (1-hint budget suppressed post-pip-hint on c_hint);
    # pHint2 (second call) did NOT re-fire prefer-uv-hint, so post-pip-hint legitimately fired once on c_hint_2!
    assert len(out["pHint2"].get("additionalContexts") or []) == 1
    assert "post-pip-hint" in out["pHint2"]["additionalContexts"][0]["content"][0]["text"]
    all_hints_sent = [gid for gids in hint_sent_by_sid.values() for gid in gids]
    assert all_hints_sent.count("prefer-uv-hint") == 1
    assert all_hints_sent.count("post-pip-hint") == 1

    # P1-8: Fail-open when python exits 2 WITHOUT [scargate: header (e.g. broken script)!
    Path(mounted["runtime_copy"]).write_text("import sys; sys.stderr.write('python: can not open'); sys.exit(2)\n", encoding="utf-8")
    res_err2 = subprocess.run([*node_cmd, str(harness_js)], capture_output=True, text=True, env=node_env, timeout=30)
    assert res_err2.returncode == 0, res_err2.stderr
    out_err2 = json.loads(res_err2.stdout.strip().splitlines()[-1])
    assert out_err2["d1"]["kind"] == "allow"

    # Fail-open when runtime file is deleted
    Path(mounted["runtime_copy"]).unlink()
    res_del = subprocess.run([*node_cmd, str(harness_js)], capture_output=True, text=True, env=node_env, timeout=30)
    assert res_del.returncode == 0, res_del.stderr
    out_del = json.loads(res_del.stdout.strip().splitlines()[-1])
    assert out_del["d1"]["kind"] == "allow"
