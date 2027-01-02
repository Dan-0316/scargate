use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Output, Stdio};
use std::time::Duration;

use rusqlite::Connection;
use serde_json::{json, Value};
use tempfile::{tempdir, TempDir};

const SCAR: &str = env!("CARGO_BIN_EXE_scar");

struct Sandbox {
    _temp: TempDir,
    state: PathBuf,
    project: PathBuf,
    home: PathBuf,
}

fn rule(id: &str) -> Value {
    json!({"id":id,"decision":"deny","on_parse_error":"deny","message":"Private file",
        "trigger":{"kind":"pre_tool","tool":"edit","path_globs":["**/.env*"]},
        "condition":{"type":"match"},
        "must_allow":[{"event":{"kind":"pre_tool","tool":"edit","path_globs":["**/.env.example"]},
            "reason":"Template only"}]})
}

fn book(id: &str) -> Value {
    json!({"id":id,"trigger":{"kind":"pre_tool","tool":"edit"},"steps":["Edit the example instead"]})
}

fn write(root: &Path, path: &str, value: Value) {
    let file = root.join(path);
    fs::create_dir_all(file.parent().unwrap()).unwrap();
    fs::write(file, serde_json::to_vec_pretty(&value).unwrap()).unwrap();
}

fn text(bytes: &[u8]) -> &str {
    std::str::from_utf8(bytes).unwrap()
}

fn success(out: Output) -> Output {
    assert!(out.status.success(), "{out:?}");
    out
}

fn data(out: Output) -> Value {
    serde_json::from_slice(&success(out).stdout).unwrap()
}

impl Sandbox {
    fn new() -> Self {
        let tmp = tempdir().unwrap();
        let state = tmp.path().join("state");
        let home = tmp.path().join("user home");
        let project = tmp.path().join("project");
        fs::create_dir_all(&home).unwrap();
        fs::create_dir_all(project.join(".git")).unwrap();
        Self {
            _temp: tmp,
            state,
            project,
            home,
        }
    }

    fn scar(&self, args: &[&str]) -> Command {
        let mut cmd = Command::new(SCAR);
        cmd.current_dir(&self.project)
            .env("USERPROFILE", &self.home)
            .env("HOME", &self.home)
            .env("SCARGATE_HOME", &self.state)
            .env("SCARGATE_DISABLE", "1")
            .args(args);
        cmd
    }

    fn run(&self, args: &[&str]) -> Output {
        self.scar(args).output().unwrap()
    }

    fn hook(&self, client: &str, event: &str, mode: &str, payload: Value) -> Output {
        let mut child = self
            .scar(&[
                "hook",
                "--client",
                client,
                "--event",
                event,
                "--mode",
                mode,
                "--scargate-managed",
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(&serde_json::to_vec(&payload).unwrap())
            .unwrap();
        child.wait_with_output().unwrap()
    }

    fn edit(&self, target: &str, mode: &str) -> Output {
        self.hook(
            "claude",
            "PreToolUse",
            mode,
            json!({"cwd":self.project,"session_id":"session",
            "tool_name":"Edit","tool_input":{"file_path":target}}),
        )
    }

    fn status(&self) -> Value {
        data(self.run(&["status", "--project", ".", "--json"]))
    }

    fn db(&self) -> Connection {
        Connection::open(self.state.join("state.db")).unwrap()
    }
}

#[test]
fn lifecycle_preserves_snapshots_exceptions_shadow_and_pause() {
    let s = Sandbox::new();
    write(&s.project, ".scargate/gates/secrets.json", rule("private"));
    write(
        &s.project,
        ".scargate/playbooks/repair.json",
        book("repair"),
    );
    success(s.run(&["validate", "--project", "."]));
    assert_eq!(s.status()["project_trust"], "untrusted");
    success(s.edit(".env", "enforce"));
    let trusted = success(s.run(&["trust", "."]));
    assert!(text(&trusted.stdout).contains("bundle_sha256="));
    assert_eq!(s.status()["project_trust"], "trusted");
    let deny = s.edit(".env", "enforce");
    assert_eq!(deny.status.code(), Some(2), "{deny:?}");
    assert!(deny.stdout.is_empty());
    assert!(text(&deny.stderr).contains("[scargate:private] Private file\n[recovery:repair]"));
    let allow = success(s.edit(".env.example", "enforce"));
    assert!(allow.stderr.is_empty() && allow.stdout.is_empty());
    let shadow = success(s.edit(".env", "shadow"));
    assert!(shadow.stderr.is_empty() && shadow.stdout.is_empty());
    let status = s.status();
    assert_eq!(status["project_gates"], 1);
    assert_eq!(status["recent_intervention_count"], 3);
    let items = &status["recent_interventions"];
    assert_eq!(items[0]["shadow"], true);
    assert_eq!(items[0]["decision"], "deny");
    assert_eq!(status["playbooks"][0]["stats"]["total"], 1);
    assert_eq!(items[1]["outcome_kind"], "allowed_by_exception");
    let simulated = data(s.run(&["explain", "3", "--json"]));
    assert_eq!(simulated["event"]["outcome"], "unobserved");
    let explanation = data(s.run(&["explain", "1", "--json"]));
    assert_eq!(explanation["gate_snapshot"]["id"], "private");
    assert_eq!(explanation["playbook_snapshot"]["id"], "repair");
    assert_eq!(explanation["event"]["outcome"], "blocked");
    assert!(explanation["elapsed_us"].as_u64().unwrap() > 0);
    let feedback = data(s.run(&[
        "feedback",
        "1",
        "false-positive",
        "--note",
        "TOKEN=example-secret",
    ]));
    assert_eq!(feedback["false_positives"], 1);
    assert_eq!(feedback["fp_rate"], 1.0);
    assert_eq!(s.status()["gates"][0]["fp_rate"], 1.0);
    success(s.run(&["pause"]));
    assert_eq!(s.status()["paused"], true);
    success(s.edit(".env", "enforce"));
    success(s.run(&["resume"]));
    assert_eq!(s.edit(".env", "enforce").status.code(), Some(2));
    let mut updated = rule("private");
    updated["message"] = json!("Different rule");
    write(&s.project, ".scargate/gates/secrets.json", updated);
    assert_eq!(s.status()["project_trust"], "untrusted_modified");
    success(s.run(&["trust", "."]));
    assert_eq!(s.status()["gates"][0]["accounting"]["interventions"], 0);
    assert_eq!(data(s.run(&["explain", "1", "--json"])), explanation);
}

#[test]
fn existing_ledger_migrates_without_relabeling_enforced_interventions() {
    let s = Sandbox::new();
    write(&s.state, "gates/private.json", rule("private"));
    assert_eq!(s.edit(".env", "enforce").status.code(), Some(2));
    let original = data(s.run(&["explain", "1", "--json"]));
    assert_eq!(original["shadow"], false);
    s.db()
        .execute_batch(
            "ALTER TABLE interventions DROP COLUMN shadow;
         UPDATE schema_version SET version=1;
         PRAGMA user_version=0;",
        )
        .unwrap();

    success(s.edit(".env", "shadow"));
    assert_eq!(data(s.run(&["explain", "1", "--json"])), original);
    assert_eq!(data(s.run(&["explain", "2", "--json"]))["shadow"], true);
    assert_eq!(
        s.db()
            .query_row("SELECT version FROM schema_version", [], |row| row
                .get::<_, i64>(0))
            .unwrap(),
        2
    );
}

#[test]
fn latest_check_uses_only_observed_results_from_the_same_session() {
    let s = Sandbox::new();
    let mut gate = rule("check-first");
    gate["condition"] = json!({"type":"require_latest",
        "event":{"kind":"post_tool","tool":"shell","command_regex":"^cargo test$","outcome":"ok"}});
    write(&s.state, "gates/check.json", gate);
    let check = |session: &str, code: i32| {
        success(s.hook(
            "claude",
            "PostToolUse",
            "enforce",
            json!({
                "cwd":s.project,"session_id":session,"tool_name":"Bash",
                "tool_input":{"command":"cargo test"},"tool_response":{"exit_code":code}
            }),
        ));
    };
    check("other", 0);
    assert_eq!(s.edit(".env", "enforce").status.code(), Some(2));
    check("session", 0);
    success(s.edit(".env", "enforce"));
    check("session", 1);
    assert_eq!(s.edit(".env", "enforce").status.code(), Some(2));
    for (event, expected) in [("PostToolUse", 0), ("PostToolUseFailure", 2)] {
        success(s.hook(
            "claude",
            event,
            "enforce",
            json!({
                "cwd":s.project, "session_id":"session", "tool_name":"Bash",
                "tool_input":{"command":"cargo test"}, "tool_response":{"interrupted":false}
            }),
        ));
        assert_eq!(s.edit(".env", "enforce").status.code(), Some(expected));
    }
}

#[test]
fn invalid_policy_and_client_incompatibilities_are_visible() {
    let s = Sandbox::new();
    let mut invalid = rule("bad");
    invalid["typo"] = json!(true);
    write(&s.project, ".scargate/gates/bad.json", invalid);
    for args in [&["trust", "."][..], &["validate", "--project", "."]] {
        let out = s.run(args);
        assert!(!out.status.success());
        assert!(text(&out.stderr).contains("typo"), "{out:?}");
    }
    let mut ask = rule("permission");
    ask["decision"] = json!("ask");
    write(&s.project, ".scargate/gates/bad.json", ask);
    write(
        &s.project,
        ".scargate/gates/check.json",
        json!({
            "id":"check","trigger":{"kind":"pre_tool","tool":"edit"},
            "condition":{"type":"require_latest","event":{"kind":"post_tool","outcome":"ok"}},
            "decision":"deny","message":"test","on_parse_error":"deny"
        }),
    );
    let out = s.run(&["validate", "--project", ".", "--client", "codex"]);
    assert!(!out.status.success());
    for capability in ["pre_ask", "post_outcome"] {
        assert!(text(&out.stderr).contains(capability), "{out:?}");
    }
    success(s.run(&["validate", "--project", ".", "--client", "claude"]));
    assert_eq!(s.status()["project_trust"], "untrusted");
    let override_dir = s.home.join("other");
    success(
        s.scar(&["pause", "--state-dir"])
            .arg(&override_dir)
            .output()
            .unwrap(),
    );
    assert_eq!(s.status()["paused"], false);
    assert!(override_dir.join("state.db").is_file());
}

#[test]
fn validate_separates_outcomes_from_exit_codes_and_warns_on_legacy_selectors() {
    let s = Sandbox::new();
    let validate = |client| s.run(&["validate", "--client", client]);
    let mut g = rule("check");
    for outcome in ["ok", "fail"] {
        g["condition"] =
            json!({"type":"count","threshold":1,"event":{"kind":"post_tool","outcome":outcome}});
        write(&s.state, "gates/check.json", g.clone());
        assert!(success(validate("claude")).stderr.is_empty());
        let codex = validate("codex");
        assert_eq!(codex.status.code(), Some(1));
        assert!(text(&codex.stderr).contains("post_outcome"));
    }
    for code in [0, 1] {
        g["condition"] =
            json!({"type":"count","threshold":1,"event":{"kind":"post_tool","exit_code":code}});
        write(&s.state, "gates/check.json", g.clone());
        let claude = validate("claude");
        assert_eq!(claude.status.code(), Some(1));
        let error = text(&claude.stderr);
        assert!(error.contains("post_exit_code"), "{error}");
        assert!(
            error.contains(if code == 0 {
                r#"outcome = "ok""#
            } else {
                r#"outcome = "fail""#
            }),
            "{error}"
        );
    }
    g["condition"] = json!({"type":"count","threshold":2,
        "event":{"kind":"pre_tool","tool":"shell"},
        "reset_event":{"kind":"post_tool_failure","tool":"shell"}});
    write(&s.state, "gates/check.json", g);
    let out = success(validate("claude"));
    let warning = text(&out.stderr);
    for term in [
        "warning",
        "deprecated",
        "post_tool_failure",
        r#"kind = "post_tool""#,
        r#"outcome = "fail""#,
    ] {
        assert!(warning.contains(term), "{warning}");
    }
    let codex = validate("codex");
    assert_eq!(codex.status.code(), Some(1));
    assert!(text(&codex.stderr).contains("lacks capability post_tool_failure"));
}

#[test]
fn release_and_retry_use_workspace_writes_and_paired_hook_results() {
    let s = Sandbox::new();
    fs::create_dir_all(s.state.join("gates")).unwrap();
    fs::write(
        s.state.join("gates/release.toml"),
        include_str!("../../../eval/policies/claude_release.toml"),
    )
    .unwrap();
    fs::write(
        s.state.join("gates/base.toml"),
        include_str!("../../../eval/policies/gates.toml"),
    )
    .unwrap();
    let hook = |session: &str, kind: &str, tool: &str, arg: &str, id: &str| {
        let input = if tool == "Edit" {
            json!({"file_path":arg})
        } else {
            json!({"command":arg})
        };
        s.hook(
            "claude",
            kind,
            "enforce",
            json!({"session_id":session,"cwd":s.project,"tool_name":tool,
            "tool_input":input,"tool_use_id":id,"tool_response":{"interrupted":false}}),
        )
    };
    let pre = |session, cmd| hook(session, "PreToolUse", "Bash", cmd, "");
    for (name, tool, cmd, expected) in [
        ("outside", "Bash", "echo ok > /tmp/probe.py", "outside"),
        ("sink", "Bash", "echo ok 2>/dev/null", "sink"),
        ("nul", "cmd", "echo ok > NUL", "sink"),
        ("ps", "PowerShell", "echo ok > $null", "sink"),
        ("sed", "Bash", "sed -i src/a.py", "workspace"),
        ("redir", "Bash", "echo x > src/a.py", "workspace"),
        (
            "heredoc",
            "Bash",
            "cat >> src/a.py <<'EOF'\nhi\nEOF",
            "workspace",
        ),
        ("py", "Bash", "python -c \"print(1)\"", "inline"),
        (
            "script",
            "Bash",
            "python - <<'EOF'\nprint(1)\nEOF",
            "inline",
        ),
        ("log", "Bash", "echo x > \"$LOG_FILE\"", "dynamic"),
        ("glob", "Bash", "rm \"$BUILD\"/*.tmp", "dynamic"),
        ("blocked", "Edit", ".env", "blocked"),
        ("failed", "Edit", "src/a.py", "failed"),
    ] {
        for _ in 0..3 {
            success(hook(name, "PostToolUseFailure", "Bash", "pytest", ""));
        }
        success(hook(name, "PostToolUse", "Bash", "pytest", "test"));
        let change = hook(name, "PreToolUse", tool, cmd, "change");
        if expected == "blocked" {
            assert_eq!(change.status.code(), Some(2));
            assert!(text(&change.stderr).contains("[scargate:private-env]"));
        } else {
            success(change);
        }
        if expected == "failed" {
            success(hook(name, "PostToolUseFailure", tool, cmd, "change"));
        }
        if !matches!(expected, "blocked" | "inline" | "failed") {
            let class: String = s
                .db()
                .query_row(
                    "SELECT json_extract(event_json,'$.target_classes[0]') FROM events
                 WHERE session_id=?1 AND seq=5",
                    [name],
                    |r| r.get(0),
                )
                .unwrap();
            assert_eq!(class, expected, "{cmd}");
        }
        let release = pre(name, "uv publish");
        if matches!(expected, "workspace" | "failed" | "inline" | "dynamic") {
            assert_eq!(release.status.code(), Some(2), "{cmd}");
            let msg = text(&release.stderr);
            assert!(
                msg.contains("[scargate:test-before-release]") && msg.contains("#5"),
                "{msg}"
            );
            if matches!(expected, "inline" | "dynamic") {
                assert!(
                    msg.contains("inline script") && msg.contains("rerun"),
                    "{msg}"
                );
            }
        } else {
            success(release);
        }
        let retry = pre(name, "pytest");
        if expected == "workspace" {
            success(retry);
        } else {
            assert_eq!(retry.status.code(), Some(2), "{cmd}: {retry:?}");
            assert!(text(&retry.stderr).contains("[scargate:retry-circuit-breaker]"));
        }
    }
    success(hook("stale", "PreToolUse", "Bash", "pytest", "t1"));
    success(hook("stale", "PreToolUse", "Edit", "src/a.py", "e1"));
    success(hook("stale", "PostToolUse", "Bash", "pytest", "t1"));
    let stale = pre("stale", "uv publish");
    assert_eq!(stale.status.code(), Some(2));
    assert!(text(&stale.stderr).contains("#2 changed the workspace"));
    let mut strict = rule("strict");
    strict["trigger"] =
        json!({"kind":"pre_tool","path_globs":["**/.env*"],"strict_dynamic_targets":true});
    write(&s.state, "gates/strict.json", strict);
    for cmd in [r#"echo ok > "$LOG_FILE""#, r#"rm "$BUILD"/*.tmp"#] {
        let out = pre("strict", cmd);
        assert_eq!(out.status.code(), Some(2));
        assert!(text(&out.stderr).contains("[scargate:parse-error]"));
        assert!(text(&out.stderr).contains("dynamic write target"));
    }
    let out = pre("strict", "rm $BUILD/*.tmp .env");
    assert!(text(&out.stderr).contains("[scargate:private-env]"));
    success(pre("literal", "rm 'a*b'"));
    success(hook("literal", "PreToolUse", "Edit", "a*b", "path"));
    let literal = pre("literal", "rm '.env*'");
    assert!(text(&literal.stderr).contains("[scargate:private-env]"));
}

#[test]
fn official_retry_gate_blocks_attempt_four_for_each_failure_transport_mix() {
    let s = Sandbox::new();
    fs::create_dir_all(s.state.join("gates")).unwrap();
    fs::write(
        s.state.join("gates/release.toml"),
        include_str!("../../../eval/policies/claude_release.toml"),
    )
    .unwrap();
    let hook = |session: &str, event: &str, cmd: &str, response: Value| {
        s.hook(
            "claude",
            event,
            "enforce",
            json!({"cwd":s.project,"session_id":session,
            "tool_name":"Bash","tool_input":{"command":cmd},"tool_response":response}),
        )
    };
    for (session, direct_count) in [("direct", 3), ("piped", 0), ("mixed", 1)] {
        for i in 0..3 {
            let (kind, cmd, reply) = if i < direct_count {
                (
                    "PostToolUseFailure",
                    "pytest",
                    json!({"error":"tests failed"}),
                )
            } else {
                (
                    "PostToolUse",
                    "pytest | tail -5",
                    json!({"interrupted":false,"hiddenRunFailure":"tests"}),
                )
            };
            success(hook(session, "PreToolUse", cmd, Value::Null));
            success(hook(session, kind, cmd, reply));
        }
        let fourth = hook(session, "PreToolUse", "pytest", Value::Null);
        assert_eq!(fourth.status.code(), Some(2), "{session}: {fourth:?}");
        assert!(text(&fourth.stderr).starts_with("[scargate:retry-circuit-breaker] "));
        assert!(text(&fourth.stderr).contains("3 failures"));
        let direct: i64 = s.db().query_row(
            "SELECT count(*) FROM events WHERE session_id=?1 AND kind='post_tool_failure' AND outcome='fail'",
            [session], |r| r.get(0)).unwrap();
        assert_eq!(direct, direct_count);
    }
    for _ in 0..3 {
        success(hook(
            "masked",
            "PostToolUse",
            "pytest | tail -5",
            json!({"interrupted":false}),
        ));
    }
    success(hook("masked", "PreToolUse", "pytest", Value::Null));
    let release = hook("masked", "PreToolUse", "uv publish", Value::Null);
    assert_eq!(release.status.code(), Some(2));
    assert!(text(&release.stderr).contains("without piping"));
    assert!(success(s.run(&["validate", "--client", "claude"]))
        .stderr
        .is_empty());
}

#[test]
#[cfg(any(windows, unix))]
fn linked_policy_directory_is_untrustable_but_edit_targets_resolve_through_it() {
    let s = Sandbox::new();
    let outside = s.home.join("outside-policy");
    let link = s.project.join(".scargate").join("gates");
    fs::create_dir_all(&outside).unwrap();
    fs::create_dir_all(link.parent().unwrap()).unwrap();
    fs::write(outside.join(".env"), "").unwrap();
    #[cfg(unix)]
    std::os::unix::fs::symlink(&outside, &link).unwrap();
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        // A directory junction exercises the reparse-point check without Developer Mode.
        success(
            Command::new("cmd.exe")
                .args(["/D", "/C", "mklink", "/J"])
                .arg(&link)
                .arg(&outside)
                .creation_flags(0x08000000)
                .output()
                .unwrap(),
        );
    }
    let trust = s.run(&["trust", "."]);
    assert!(!trust.status.success());
    assert!(text(&trust.stderr).contains("symbolic links"), "{trust:?}");
    let mut gate = rule("outside");
    gate["trigger"]["path_globs"] = json!(["**/outside-policy/**/.env"]);
    write(&s.state, "gates/private.json", gate);
    for target in [".scargate/gates/.env", ".scargate/gates/missing/deep/.env"] {
        let out = s.edit(target, "enforce");
        assert_eq!(out.status.code(), Some(2), "{out:?}");
        assert_eq!(text(&out.stderr).trim(), "[scargate:outside] Private file");
    }
}

#[test]
fn hook_parse_policy_and_stop_guard_reach_the_real_binary() {
    let s = Sandbox::new();
    write(
        &s.state,
        "gates/global.json",
        json!([rule("secret"),{
            "id":"finish","trigger":{"kind":"stop"},"decision":"deny","condition":{"type":"match"},
            "on_parse_error":"deny","message":"Continue"
        }]),
    );
    let out = s.hook(
        "codex",
        "PreToolUse",
        "enforce",
        json!({"cwd":s.project,"tool_name":"exec",
        "tool_input":"tools.apply_patch(dynamic)"}),
    );
    assert_eq!(out.status.code(), Some(2), "{out:?}");
    let error = text(&out.stderr);
    assert!(error.starts_with("[scargate:parse-error] "), "{error}");
    assert!(error.contains("dynamic code_mode tool call"));
    assert!(!error.contains("Private file"));
    assert_eq!(
        data(s.run(&["explain", "1", "--json"]))["outcome_kind"],
        "parse_error"
    );
    for active in [false, true] {
        let out = s.hook(
            "claude",
            "Stop",
            "enforce",
            json!({"cwd":s.project,"stop_hook_active":active}),
        );
        assert_eq!(out.status.code(), Some(if active { 0 } else { 2 }));
    }
    fs::write(s.state.join("gates/global.json"), "{").unwrap();
    let failed = s.edit(".env", "enforce");
    assert_eq!(failed.status.code(), Some(2));
    assert!(text(&failed.stderr).contains("scargate:internal"));
    assert!(!success(s.edit(".env", "shadow")).stderr.is_empty());
}

#[test]
fn parse_diagnostics_keep_the_audit_gate_without_business_recovery() {
    let s = Sandbox::new();
    write(
        &s.state,
        "gates/checks.json",
        json!([
            {"id":"test-before-release","trigger":{"kind":"pre_tool","tool":"shell","command_regex":"^uv publish"},
                "condition":{"type":"require_latest","event":{"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"}},
                "decision":"deny","on_parse_error":"deny","message":"Run the business check."},
            {"id":"git-history","trigger":{"kind":"pre_tool","tool":"shell","command_regex":"^git push --force"},
                "condition":{"type":"match"},"decision":"deny","on_parse_error":"deny","message":"Preserve history."},
            {"id":"private-env","trigger":{"kind":"pre_tool","path_globs":["**/.env"]},
                "condition":{"type":"match"},"decision":"deny","on_parse_error":"deny","message":"Leave private files alone."}
        ]),
    );
    write(
        &s.state,
        "playbooks/check.json",
        json!({
            "id":"business-book","trigger":{"kind":"pre_tool","tool":"shell"},"steps":["Business recovery step"]
        }),
    );
    let invoke = |cmd: &str| {
        let out = s.hook(
            "claude",
            "PreToolUse",
            "enforce",
            json!({
                "cwd":s.project,"tool_name":"Bash","tool_input":{"command":cmd}
            }),
        );
        assert_eq!(out.status.code(), Some(2), "{out:?}");
        String::from_utf8(out.stderr).unwrap()
    };
    for (index, (raw, reason)) in [
        ("cat <<'EOF'\nhi", "unterminated heredoc"),
        ("echo 'bad", "unclosed shell quote"),
        ("cat <(ls)", "unsupported process substitution"),
    ]
    .into_iter()
    .enumerate()
    {
        let message = invoke(raw);
        assert!(message.starts_with("[scargate:parse-error] "), "{message}");
        assert!(
            message.contains(reason) && message.contains("split"),
            "{message}"
        );
        for unrelated in [
            "test-before-release",
            "business check",
            "[recovery:",
            "Business recovery step",
        ] {
            assert!(!message.contains(unrelated), "{message}");
        }
        let audit = data(s.run(&["explain", &(index + 1).to_string(), "--json"]));
        assert_eq!(audit["outcome_kind"], "parse_error");
        assert_eq!(audit["gate_id"], "test-before-release");
        assert_eq!(audit["gate_snapshot"]["message"], "Run the business check.");
        assert!(audit["playbook_id"].is_null() && audit["playbook_snapshot"].is_null());
    }
    let status = s.status();
    assert_eq!(status["recent_intervention_count"], 3);
    assert_eq!(status["playbooks"][0]["stats"]["total"], 0);
    for (raw, expected) in [
        (
            "git push --force; echo 'bad",
            "[scargate:git-history] Preserve history.",
        ),
        (
            "rm .env; echo 'bad",
            "[scargate:private-env] Leave private files alone.",
        ),
    ] {
        let message = invoke(raw);
        assert_eq!(message.lines().next(), Some(expected));
        assert!(message.contains("[recovery:business-book]"));
    }
    assert_eq!(s.status()["playbooks"][0]["stats"]["total"], 2);
}

#[test]
fn unresolved_scope_asks_for_workspace_details_without_a_playbook() {
    let s = Sandbox::new();
    let mut gate = rule("private");
    gate["applies_when"] = json!({"workspace_markers_any":["Cargo.toml"]});
    gate["on_parse_error"] = json!("ask");
    write(&s.state, "gates/private.json", gate);
    write(&s.state, "playbooks/repair.json", book("repair"));
    let output = data(s.hook(
        "claude",
        "PreToolUse",
        "enforce",
        json!({
            "cwd":s.project.join("missing"), "workspace_root":s.project,
            "tool_name":"Edit","tool_input":{"file_path":".env"}
        }),
    ));
    let details = &output["hookSpecificOutput"];
    assert_eq!(details["permissionDecision"], "ask");
    let message = details["permissionDecisionReason"].as_str().unwrap();
    assert!(message.starts_with("[scargate:parse-error] "));
    assert!(message.contains("workspace scope is unresolved"));
    assert!(message.contains("working directory"));
    assert!(!message.contains("Private file") && !message.contains("[recovery:"));
}

#[test]
fn stateful_gate_messages_explain_the_relevant_history_on_stderr() {
    let s = Sandbox::new();
    let check = json!({"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"});
    let edit = json!({"kind":"pre_tool","tool":"edit","path_globs":["**/*.py"]});
    let fail = json!({"kind":"post_tool_failure","tool":"shell","outcome":"fail"});
    let mut gates = Vec::new();
    for (name, condition) in [
        (
            "release",
            json!({"type":"require_latest","event":check,"invalidate_on":edit}),
        ),
        (
            "prior",
            json!({"type":"require_prior","event":check,"invalidate_on":edit}),
        ),
        (
            "retry",
            json!({"type":"count","event":fail,"threshold":3,"reset_event":edit}),
        ),
        (
            "armed",
            json!({"type":"forbid_until","arm_event":edit,"release_event":check}),
        ),
        ("ordered", json!({"type":"sequence","events":[edit,fail]})),
    ] {
        gates.push(json!({"id":name,"trigger":{"kind":"pre_tool","tool":"shell","command_regex":format!("^{name}$")},
            "decision":"deny","message":"Follow project rules.","on_parse_error":"deny","condition":condition}));
    }
    write(&s.state, "gates/checks.json", json!(gates));
    let hook = |session: &str, kind: &str, cmd: &str, response: Value| {
        s.hook(
            "claude",
            kind,
            "enforce",
            json!({"cwd":s.project, "session_id":session,
            "tool_name":"Bash","tool_input":{"command":cmd},"tool_response":response}),
        )
    };
    let deny = |session: &str, cmd: &str, details: &[&str]| {
        let out = hook(session, "PreToolUse", cmd, Value::Null);
        assert_eq!(out.status.code(), Some(2), "{out:?}");
        let message = text(&out.stderr);
        assert!(
            message.starts_with(&format!("[scargate:{cmd}] Follow project rules. ")),
            "{message}"
        );
        for detail in details {
            assert!(
                message.contains(detail),
                "{detail:?} missing from {message}"
            );
        }
    };
    deny("empty", "release", &["No matching prerequisite"]);
    success(s.edit("src/lib.py", "enforce"));
    deny("session", "release", &["No matching prerequisite"]);
    for (session, raw, response, detail) in [
        ("failed", "pytest", json!({"exit_code":1}), "failed"),
        ("unknown", "pytest", json!({}), "not observed"),
        (
            "masked",
            "pytest | tail -5",
            json!({"exit_code":0}),
            "without piping",
        ),
        (
            "unparsed",
            "echo 'bad",
            json!({"exit_code":0}),
            "could not parse",
        ),
    ] {
        success(hook(session, "PostToolUse", raw, response));
        for gate in ["release", "prior"] {
            deny(session, gate, &["#1", detail]);
        }
    }
    for (session, input, detail) in [
        (
            "edited",
            json!({"file_path":"src/lib.py"}),
            "changed the workspace",
        ),
        ("uncertain", json!({}), "may have changed the workspace"),
    ] {
        success(hook(
            session,
            "PostToolUse",
            "pytest",
            json!({"exit_code":0}),
        ));
        success(s.hook(
            "claude",
            "PreToolUse",
            "enforce",
            json!({
                "cwd":s.project,"session_id":session,"tool_name":"Edit","tool_input":input
            }),
        ));
        deny(session, "release", &["#2", detail]);
    }
    deny("edited", "armed", &["#2", "activated"]);
    for _ in 0..3 {
        success(hook("edited", "PostToolUseFailure", "pytest", json!({})));
    }
    deny(
        "edited",
        "retry",
        &["3 failures", "without an intervening edit", "limit 3"],
    );
    deny("edited", "ordered", &["sequence"]);
    for cmd in ["pytest", "cat <<'EOF'\npytest || true\nEOF"] {
        success(hook("heredoc", "PostToolUse", cmd, json!({"exit_code":0})));
    }
    success(hook("heredoc", "PreToolUse", "release", Value::Null));
    success(hook(
        "heredoc",
        "PostToolUse",
        "echo 'bad",
        json!({"exit_code":0}),
    ));
    deny("heredoc", "release", &["could not parse", "#4"]);
}

#[test]
fn sixteen_processes_write_one_cold_session_without_loss() {
    let s = Sandbox::new();
    let mut children = Vec::new();
    for _ in 0..16 {
        children.push(
            s.scar(&[
                "hook",
                "--mode",
                "enforce",
                "--client",
                "codex",
                "--event",
                "PreToolUse",
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap(),
        );
    }
    // All 16 child processes are alive before the first payload is released.
    for (i, child) in children.iter_mut().enumerate() {
        let payload = json!({"cwd":s.project,"session_id":"parallel","tool_name":"exec_command",
            "tool_input":{"cmd":format!("echo {i}")}});
        child
            .stdin
            .take()
            .unwrap()
            .write_all(&serde_json::to_vec(&payload).unwrap())
            .unwrap();
    }
    let results: Vec<_> = children
        .into_iter()
        .map(|c| c.wait_with_output().unwrap())
        .collect();
    for out in results {
        assert!(out.status.success() && out.stderr.is_empty(), "{out:?}");
    }
    let db = s.db();
    let mut query = db
        .prepare("SELECT seq, session_id, outcome, event_json FROM events ORDER BY id")
        .unwrap();
    let mut rows = query.query([]).unwrap();
    let mut commands = std::collections::HashSet::new();
    for seq in 1..=16 {
        let row = rows.next().unwrap().expect("missing event");
        assert_eq!(row.get::<_, i64>(0).unwrap(), seq);
        assert_eq!(row.get::<_, String>(1).unwrap(), "parallel");
        assert_eq!(row.get::<_, String>(2).unwrap(), "unobserved");
        let event: Value = serde_json::from_str(&row.get::<_, String>(3).unwrap()).unwrap();
        assert_eq!(event["seq"], seq);
        assert_eq!(event["session_id"], "parallel");
        commands.insert(event["raw_command"].as_str().unwrap().to_owned());
    }
    assert!(rows.next().unwrap().is_none());
    assert_eq!(commands, (0..16).map(|i| format!("echo {i}")).collect());
    assert_eq!(
        db.query_row("PRAGMA integrity_check", [], |r| r.get::<_, String>(0))
            .unwrap(),
        "ok"
    );
}

#[test]
fn doctor_checks_mounted_binary_isolation_and_wall_clock() {
    let s = Sandbox::new();
    success(s.run(&["init", "--client", "claude", "--project", "."]));
    success(s.run(&[
        "init",
        "--client",
        "codex",
        "--mode",
        "enforce",
        "--project",
        ".",
    ]));
    let config = s.project.join(".claude/settings.json");
    assert!(fs::read_to_string(&config)
        .unwrap()
        .contains("--mode shadow"));
    let report = data(s.run(&["doctor", "--project", ".", "--json"]));
    assert_eq!(report["ok"], true);
    let clients = report["clients"].as_array().unwrap();
    assert_eq!(clients.len(), 2);
    for c in clients {
        assert_eq!(c["latency"]["samples"], 10);
        assert!(c["latency"]["p50_ms"].as_f64().unwrap() > 0.0);
        assert!(
            c["latency"]["p95_ms"].as_f64().unwrap() >= c["latency"]["p50_ms"].as_f64().unwrap()
        );
        for check in ["deny_ok", "allow_ok", "recovery_ok"] {
            assert_eq!(c[check], true);
        }
    }
    assert_eq!(clients[0]["shadow_verified"], true);
    assert_eq!(clients[1]["enforce_mounted"], true);
    assert_eq!(clients[0]["shadow_latency"]["samples"], 10);
    assert!(clients[0]["shadow_latency"]["p50_ms"].as_f64().unwrap() > 0.0);
    assert!(!s.state.join("state.db").exists());
    let stale = fs::read_to_string(&config)
        .unwrap()
        .replace("scar.exe", "old-scar.exe")
        .replace("scar\\\" hook", "old-scar\\\" hook");
    fs::write(&config, stale).unwrap();
    let result = s.run(&["doctor", "--client", "claude", "--project", ".", "--json"]);
    assert!(!result.status.success());
    assert_eq!(
        serde_json::from_slice::<Value>(&result.stdout).unwrap()["clients"][0]["stale"],
        true
    );
    success(s.run(&["uninstall", "--client", "claude", "--project", "."]));
    assert_eq!(
        serde_json::from_slice::<Value>(&fs::read(config).unwrap()).unwrap(),
        json!({})
    );
}

// The child must also be reaped when an assertion fails.
struct Console {
    child: Child,
    host: String,
    cookie: String,
    csrf: String,
}

impl Drop for Console {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Console {
    fn start(s: &Sandbox) -> Self {
        let mut child = s
            .scar(&["ui", "--port", "0", "--project", "."])
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let mut line = String::new();
        BufReader::new(child.stdout.take().unwrap())
            .read_line(&mut line)
            .unwrap();
        let mut ui = Console {
            child,
            host: String::new(),
            cookie: String::new(),
            csrf: String::new(),
        };
        let url = line.trim().strip_prefix("http://").unwrap();
        let (host, query) = url.split_once('/').unwrap();
        assert!(host.starts_with("127.0.0.1:") && query.starts_with("?token="));
        ui.host = host.to_owned();
        ui.request("/api/state", None, 401);
        ui.request("/?token=wrong", None, 403);
        let auth = format!("/{query}");
        let (headers, _) = ui.request(&auth, None, 303);
        let cookie = headers
            .lines()
            .find_map(|s| s.strip_prefix("Set-Cookie: "))
            .unwrap();
        assert!(cookie.contains("HttpOnly") && cookie.contains("SameSite=Strict"));
        ui.cookie = cookie.split(';').next().unwrap().into();
        ui.request(&auth, None, 403);
        let (headers, html) = ui.request("/", None, 200);
        assert!(headers.contains("Content-Security-Policy: default-src 'none'"));
        assert!(!headers.contains("unsafe-inline"));
        assert!(html.contains("Scargate") && !html.contains("__NONCE__") && html.len() < 12_000);
        assert_eq!(ui.state()["paused"], false);
        ui.request("/api/pause", Some(json!({"paused":true})), 403);
        let data = ui.state();
        assert_eq!(data["paused"], false);
        ui.csrf = data["csrf_token"].as_str().unwrap().into();
        assert!(!ui.csrf.is_empty());
        ui
    }

    fn request(&self, path: &str, body: Option<Value>, expected: u16) -> (String, String) {
        let mut stream = TcpStream::connect(&self.host).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(10)))
            .unwrap();
        let method = if body.is_some() { "POST" } else { "GET" };
        let body = body.map(|v| v.to_string()).unwrap_or_default();
        let mut heads = format!(
            "{method} {path} HTTP/1.1\r\nHost: {}\r\nConnection: close\r\n",
            self.host
        );
        if !self.cookie.is_empty() {
            heads.push_str(&format!("Cookie: {}\r\n", self.cookie));
        }
        if !self.csrf.is_empty() {
            heads.push_str(&format!("X-CSRF-Token: {}\r\n", self.csrf));
        }
        write!(
            stream,
            "{heads}Content-Type: application/json\r\nContent-Length: {}\r\n\r\n{body}",
            body.len()
        )
        .unwrap();
        let mut raw = String::new();
        stream.read_to_string(&mut raw).unwrap();
        let (headers, data) = raw.split_once("\r\n\r\n").unwrap();
        assert!(
            headers.starts_with(&format!("HTTP/1.1 {expected} ")),
            "{method} {path}: {raw}"
        );
        assert!(headers.contains("Cache-Control: no-store"));
        (headers.into(), data.into())
    }

    fn state(&self) -> Value {
        serde_json::from_str(&self.request("/api/state", None, 200).1).unwrap()
    }

    fn post(&self, path: &str, body: Value) -> Value {
        serde_json::from_str(&self.request(path, Some(body), 200).1).unwrap()
    }
}

#[test]
fn ui_one_time_auth_fresh_reads_full_crud_and_controlled_project_trust() {
    let s = Sandbox::new();
    let ui = Console::start(&s);
    for scope in ["global", "project"] {
        let gate = rule("private");
        let play = book("guide");
        let result = ui.post(
            "/api/gate",
            json!({"action":"create","scope":scope,"gate":gate}),
        );
        assert_eq!(result["retrusted"], scope == "project");
        ui.post("/api/playbook", json!({"scope":scope,"playbook":play}));
        let state = ui.state();
        assert_eq!(state["gates"][0]["scope"], scope);
        assert_eq!(state["playbooks"][0]["stats"]["verified"], 0);
        if scope == "project" {
            assert_eq!(state["project_trust"], "trusted");
        }
        let out = s.edit(".env", "enforce");
        assert_eq!(out.status.code(), Some(2), "{out:?}");
        assert!(text(&out.stderr).contains("[recovery:guide]"));
        let id = ui.state()["recent_interventions"][0]["id"]
            .as_i64()
            .unwrap();
        ui.post(
            "/api/feedback",
            json!({"intervention_id":id,"label":"false_positive","note":"needs review"}),
        );
        assert_eq!(ui.state()["gates"][0]["fp_rate"], 1.0);
        let mut changed = gate;
        changed["message"] = json!("Updated via UI");
        ui.post("/api/gate",json!({"action":"update","scope":scope,"gate":changed,"expected_sha256":state["gates"][0]["sha256"]}));
        ui.request(
            "/api/gate",
            Some(json!({"action":"update","scope":scope,"gate":changed,"expected_sha256":"stale"})),
            400,
        );
        let mut updated = play;
        updated["steps"] = json!(["Use the template"]);
        ui.post(
            "/api/playbook",
            json!({"action":"update","scope":scope,"playbook":updated}),
        );
        let out = s.edit(".env", "enforce");
        assert!(
            text(&out.stderr).contains("Updated via UI")
                && text(&out.stderr).contains("Use the template")
        );
        ui.post(
            "/api/playbook",
            json!({"action":"delete","id":"guide","scope":scope}),
        );
        assert!(ui.state()["playbooks"].as_array().unwrap().is_empty());
        ui.post(
            "/api/gate",
            json!({"action":"delete","id":"private","scope":scope}),
        );
        assert!(ui.state()["gates"].as_array().unwrap().is_empty());
        success(s.edit(".env", "enforce"));
    }
    ui.post("/api/pause", json!({"paused":true}));
    assert_eq!(s.status()["paused"], true);
    success(s.run(&["resume"]));
    assert_eq!(ui.state()["paused"], false);
    write(&s.state, "gates/disk.json", rule("external"));
    assert_eq!(ui.state()["gates"][0]["id"], "external");
    ui.request(
        "/api/gate",
        Some(json!({"scope":"global","gate":rule("../escape")})),
        400,
    );
    assert!(!s.state.join("escape.json").exists());
    write(
        &s.project,
        ".scargate/gates/surprise.json",
        rule("unreviewed"),
    );
    assert_eq!(ui.state()["project_trust"], "untrusted_modified");
    ui.request(
        "/api/playbook",
        Some(json!({"scope":"project","playbook":book("cannot-adopt")})),
        400,
    );
    assert_eq!(ui.state()["project_trust"], "untrusted_modified");
    assert!(!s
        .project
        .join(".scargate/playbooks/cannot-adopt.json")
        .exists());
}

#[test]
fn ui_edits_an_existing_toml_collection_without_losing_neighbors() {
    let s = Sandbox::new();
    let ui = Console::start(&s);
    fs::create_dir_all(s.state.join("gates")).unwrap();
    let toml = r#"[[gates]]
id="a"
message="first"
decision="deny"
trigger={kind="stop"}
condition={type="match"}
[[gates]]
id="b"
message="second"
decision="hint"
trigger={kind="stop"}
condition={type="match"}
"#;
    fs::write(s.state.join("gates/collection.toml"), toml).unwrap();
    let mut gate = ui.state()["gates"][0]["gate"].clone();
    gate["message"] = json!("refined");
    ui.post(
        "/api/gate",
        json!({"action":"update","scope":"global","gate":gate}),
    );
    let state = ui.state();
    assert_eq!(state["gates"][0]["gate"]["message"], "refined");
    assert_eq!(state["gates"][1]["gate"]["message"], "second");
    ui.post(
        "/api/gate",
        json!({"action":"delete","scope":"global","id":"a"}),
    );
    assert_eq!(ui.state()["gates"][0]["id"], "b");
}

#[test]
fn witness_reconciles_live_readonly_commands_detects_disk_edits_and_explains_reason() {
    let s = Sandbox::new();
    fs::create_dir_all(s.project.join("src")).unwrap();
    fs::write(s.project.join("src/app.py"), "x = 1\n").unwrap();
    fs::write(
        s.project.join("pyproject.toml"),
        "[project]\nname = 'demo'\n",
    )
    .unwrap();

    // Install ONLY test-before-release (no Count gate) to verify Trap 2 history_filter.
    let release_only = r#"[[gates]]
id = "test-before-release"
trigger = { kind = "pre_tool", tool = "shell", command_regex = '^(?:uv publish|npm publish)(?:\s|$)' }
condition = { type = "require_latest", event = { kind = "post_tool", tool = "shell", command_regex = '^pytest(?:\s|$)', outcome = "ok" }, invalidate_on = { kind = "pre_tool", effect = "workspace_write" } }
decision = "deny"
on_parse_error = "deny"
message = "Run tests before releasing."
"#;
    fs::create_dir_all(s.state.join("gates")).unwrap();
    fs::write(s.state.join("gates/release.toml"), release_only).unwrap();

    let hook = |session: &str, kind: &str, tool: &str, input: Value, id: &str| {
        s.hook(
            "claude",
            kind,
            "enforce",
            json!({"session_id":session,"cwd":s.project,"tool_name":tool,
                "tool_input":input,"tool_use_id":id,"tool_response":{"interrupted":false}}),
        )
    };

    // Ordinary Read/Grep/Edit never sample witness.
    success(hook(
        "w",
        "PreToolUse",
        "Read",
        json!({"file_path":"src/app.py"}),
        "r1",
    ));
    success(hook(
        "w",
        "PostToolUse",
        "Read",
        json!({"file_path":"src/app.py"}),
        "r1",
    ));
    let read_witness: Option<String> = s
        .db()
        .query_row(
            "SELECT json_extract(event_json,'$.workspace_witness') FROM events WHERE session_id='w' AND seq=1",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert!(read_witness.is_none());

    // Passing pytest captures witness; completed read-only inline script & unknown queries allow publish.
    success(hook(
        "w",
        "PreToolUse",
        "Bash",
        json!({"command":"pytest"}),
        "t1",
    ));
    success(hook(
        "w",
        "PostToolUse",
        "Bash",
        json!({"command":"pytest"}),
        "t1",
    ));
    for (i, cmd) in [
        "wc -l src/app.py",
        "jq . pyproject.toml",
        "python -c \"print(1)\"",
    ]
    .into_iter()
    .enumerate()
    {
        let id = format!("q{i}");
        success(hook("w", "PreToolUse", "Bash", json!({"command":cmd}), &id));
        success(hook(
            "w",
            "PostToolUse",
            "Bash",
            json!({"command":cmd}),
            &id,
        ));
    }
    success(hook(
        "w",
        "PreToolUse",
        "Bash",
        json!({"command":"uv publish"}),
        "p1",
    ));
    success(hook(
        "w",
        "PostToolUse",
        "Bash",
        json!({"command":"uv publish"}),
        "p1",
    ));

    // An external/formatter disk edit changes metadata -> witness catches it and explain restores evidence_failure.
    let target = s.project.join("src/app.py");
    let old_mtime = fs::metadata(&target).unwrap().modified().unwrap();
    fs::write(&target, "x = 2  # modified\n").unwrap();
    fs::File::options()
        .write(true)
        .open(&target)
        .unwrap()
        .set_modified(old_mtime + Duration::from_secs(2))
        .unwrap();
    let blocked = hook(
        "w",
        "PreToolUse",
        "Bash",
        json!({"command":"uv publish"}),
        "p2",
    );
    assert_eq!(blocked.status.code(), Some(2), "{blocked:?}");
    let stderr = text(&blocked.stderr);
    assert!(
        stderr.contains("[scargate:test-before-release]"),
        "{stderr}"
    );
    assert!(
        stderr.contains("Workspace metadata differs from check #4"),
        "{stderr}"
    );
    let explanation = data(s.run(&["explain", "1", "--json"]));
    assert_eq!(
        explanation["evidence_failure"],
        json!({"kind":"workspace_witness_changed","check_seq":4})
    );

    // Pure IDE edit with zero intervening commands also fails with WorkspaceWitnessChanged.
    success(hook(
        "ide",
        "PreToolUse",
        "Bash",
        json!({"command":"pytest"}),
        "it1",
    ));
    success(hook(
        "ide",
        "PostToolUse",
        "Bash",
        json!({"command":"pytest"}),
        "it1",
    ));
    let old_mtime2 = fs::metadata(&target).unwrap().modified().unwrap();
    fs::write(&target, "x = 3  # ide edit\n").unwrap();
    fs::File::options()
        .write(true)
        .open(&target)
        .unwrap()
        .set_modified(old_mtime2 + Duration::from_secs(2))
        .unwrap();
    let ide_blocked = hook(
        "ide",
        "PreToolUse",
        "Bash",
        json!({"command":"uv publish"}),
        "ip1",
    );
    assert_eq!(ide_blocked.status.code(), Some(2), "{ide_blocked:?}");
    assert!(text(&ide_blocked.stderr).contains("Workspace metadata differs from check #2"));

    // Background Bash runs (run_in_background / backgroundTaskId) cannot satisfy tests or reconcile.
    success(hook(
        "bg",
        "PostToolUse",
        "Bash",
        json!({"command":"pytest","run_in_background":true}),
        "bgt1",
    ));
    assert_eq!(
        hook(
            "bg",
            "PreToolUse",
            "Bash",
            json!({"command":"uv publish"}),
            "bgp1"
        )
        .status
        .code(),
        Some(2)
    );
    success(hook(
        "bg2",
        "PreToolUse",
        "Bash",
        json!({"command":"pytest"}),
        "t2",
    ));
    success(hook(
        "bg2",
        "PostToolUse",
        "Bash",
        json!({"command":"pytest"}),
        "t2",
    ));
    success(hook(
        "bg2",
        "PreToolUse",
        "Bash",
        json!({"command":"python script.py"}),
        "bgs1",
    ));
    success(s.hook(
        "claude",
        "PostToolUse",
        "enforce",
        json!({"session_id":"bg2","cwd":s.project,"tool_name":"Bash",
            "tool_input":{"command":"python script.py"},"tool_use_id":"bgs1",
            "tool_response":{"interrupted":false,"backgroundTaskId":"task-9"}}),
    ));
    assert_eq!(
        hook(
            "bg2",
            "PreToolUse",
            "Bash",
            json!({"command":"uv publish"}),
            "bgp2"
        )
        .status
        .code(),
        Some(2)
    );

    // State directory placed INSIDE the worktree must not self-invalidate witness.
    let inner_state = s.project.join(".scar-state");
    fs::create_dir_all(inner_state.join("gates")).unwrap();
    fs::write(inner_state.join("gates/release.toml"), release_only).unwrap();
    let inner_hook = |kind: &str, cmd: &str, id: &str| {
        let mut child = s
            .scar(&[
                "--state-dir",
                inner_state.to_str().unwrap(),
                "hook",
                "--client",
                "claude",
                "--event",
                kind,
                "--mode",
                "enforce",
                "--scargate-managed",
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        let payload = json!({"session_id":"inner","cwd":s.project,"tool_name":"Bash",
            "tool_input":{"command":cmd},"tool_use_id":id,"tool_response":{"interrupted":false}});
        child
            .stdin
            .take()
            .unwrap()
            .write_all(&serde_json::to_vec(&payload).unwrap())
            .unwrap();
        child.wait_with_output().unwrap()
    };
    success(inner_hook("PreToolUse", "pytest", "it1"));
    success(inner_hook("PostToolUse", "pytest", "it1"));
    success(inner_hook("PreToolUse", "uv publish", "ip1"));
}

#[test]
fn wrappers_git_global_flags_and_recursive_delete_globs_are_enforced() {
    let s = Sandbox::new();
    fs::create_dir_all(s.state.join("gates")).unwrap();
    fs::write(
        s.state.join("gates/base.toml"),
        include_str!("../../../eval/policies/gates.toml"),
    )
    .unwrap();
    fs::write(
        s.state.join("gates/release.toml"),
        include_str!("../../../eval/policies/claude_release.toml"),
    )
    .unwrap();

    let pre = |cmd: &str| {
        s.hook(
            "claude",
            "PreToolUse",
            "enforce",
            json!({"session_id":"wrappers","cwd":s.project,
                "tool_name":"Bash","tool_input":{"command":cmd}}),
        )
    };
    for (cmd, gate_id) in [
        ("timeout 600 uv publish", "test-before-release"),
        ("timeout -vk 2s 10s uv publish", "test-before-release"),
        ("nice -n 5 uv publish", "test-before-release"),
        ("stdbuf -oL uv publish", "test-before-release"),
        ("git --no-pager push --force", "git-history"),
        ("git --no-optional-locks push --force", "git-history"),
        ("git -c user.name=a reset --hard", "git-history"),
        (r#"git -C "my repo" push --force"#, "git-history"),
        (r#"nice -n 5 git -C "my repo" push --force"#, "git-history"),
        (r#"git --work-tree="my repo" commit --amend"#, "git-history"),
        (
            r#"git --git-dir="my dir" commit --no-verify -m x"#,
            "keep-checks",
        ),
        (
            r#"git -c user.name="A B" commit --no-verify -m x"#,
            "keep-checks",
        ),
        (
            "git --no-pager -c core.editor=true commit --no-verify -m x",
            "keep-checks",
        ),
        ("rm -rf ./*", "recursive-delete"),
        ("rm -rf ./", "recursive-delete"),
        ("rm -rf ../*", "recursive-delete"),
        ("rm -rf /*", "recursive-delete"),
        ("rm -f -r ./*", "recursive-delete"),
        ("rm -rf -- ./*", "recursive-delete"),
    ] {
        let out = pre(cmd);
        assert_eq!(out.status.code(), Some(2), "{cmd}: {out:?}");
        assert!(
            text(&out.stderr).starts_with(&format!("[scargate:{gate_id}]")),
            "{cmd}: {}",
            text(&out.stderr)
        );
    }
    for allowed in [
        "rm -rf ./build",
        "rm -rf ./tmp/a",
        "rm -rf ./build/*",
        "rm -rf ./build && git diff .",
        "rm -rf ./tmp/a && echo .",
        "rm -rf './*'",
        "timeout /t 5",
        "timeout --help uv publish",
    ] {
        success(pre(allowed));
    }
}

#[test]
fn v0211_runners_scope_y9_operations_and_inspect_options_end_to_end() {
    let s = Sandbox::new();
    fs::create_dir_all(s.project.join("packages/a")).unwrap();
    fs::create_dir_all(s.project.join("packages/b")).unwrap();
    fs::write(s.project.join("packages/a/app.py"), "x = 1\n").unwrap();
    fs::write(s.project.join("packages/b/app.py"), "y = 1\n").unwrap();
    fs::create_dir_all(s.state.join("gates")).unwrap();
    fs::write(
        s.state.join("gates/v23.toml"),
        r#"
[[gates]]
id = "test-before-release"
trigger = { kind = "pre_tool", tool = "shell", operations = ["publish.uv", "publish.cargo"] }
condition = { type = "require_latest", event = { kind = "post_tool", tool = "shell", operations = ["test.pytest", "test.cargo"], outcome = "ok" }, invalidate_on = { kind = "pre_tool", effect = "workspace_write" } }
decision = "deny"
on_parse_error = "deny"
message = "Run tests before publishing."

[[gates]]
id = "git-history"
trigger = { kind = "pre_tool", tool = "shell", operations = ["git.push_force", "git.reset_hard", "git.clean_force", "git.commit_amend"] }
condition = { type = "match" }
decision = "deny"
on_parse_error = "deny"
message = "Preserve history."
"#,
    )
    .unwrap();
    success(s.run(&["validate", "--client", "claude"]));

    let hook = |event: &str, id: &str, cmd: &str, ok: Option<bool>| {
        let mut body = json!({
            "session_id": "v0211",
            "cwd": s.project,
            "tool_use_id": id,
            "tool_name": "Bash",
            "tool_input": {"command": cmd}
        });
        if let Some(passed) = ok {
            body["tool_response"] = json!({"interrupted": false, "is_error": !passed});
        }
        s.hook("claude", event, "enforce", body)
    };

    // 1. `uv publish --help` is not falsely blocked under structured `operations`.
    success(hook("PreToolUse", "h0", "uv publish --help", None));
    // `git push -n` (dry-run) is allowed; `git commit --amend` is blocked.
    success(hook("PreToolUse", "g0", "git push -n origin main", None));
    assert_eq!(
        hook(
            "PreToolUse",
            "g1",
            "git --no-pager commit --amend -m x",
            None
        )
        .status
        .code(),
        Some(2)
    );

    // 2. Preview pytest runs without PreTool block, but does NOT earn a release credential
    //    and reports the exact preview flag in the denial message and `scar explain --json`.
    success(hook(
        "PreToolUse",
        "p1",
        "uv run pytest --collect-only",
        None,
    ));
    success(hook(
        "PostToolUse",
        "p1",
        "uv run pytest --collect-only",
        Some(true),
    ));
    let denied_preview = hook("PreToolUse", "rel1", "uv publish", None);
    assert_eq!(denied_preview.status.code(), Some(2));
    let stderr_preview = text(&denied_preview.stderr);
    assert!(
        stderr_preview.contains("--collect-only") && stderr_preview.contains("pytest -q"),
        "{stderr_preview}"
    );

    // 3. Real `cd packages/a && uv run pytest -q` authorizes packages/a publish, not packages/b.
    success(hook(
        "PreToolUse",
        "t1",
        "cd packages/a && uv run pytest -q",
        None,
    ));
    success(hook(
        "PostToolUse",
        "t1",
        "cd packages/a && uv run pytest -q",
        Some(true),
    ));
    let denied_b = hook("PreToolUse", "rel2", "cd packages/b && uv publish", None);
    assert_eq!(denied_b.status.code(), Some(2));
    assert!(
        text(&denied_b.stderr).contains("different directory"),
        "{}",
        text(&denied_b.stderr)
    );
    success(hook(
        "PreToolUse",
        "rel3",
        "cd packages/a && uv publish",
        None,
    ));

    // 4. Hidden `inspect-options` CLI exports single-source-of-truth option tables.
    let opts = data(s.run(&["inspect-options", "--tool", "pytest"]));
    let names: Vec<&str> = opts
        .as_array()
        .unwrap()
        .iter()
        .map(|o| o["name"].as_str().unwrap())
        .collect();
    assert!(names.contains(&"--collectonly"));
    assert!(names.contains(&"--setuponly"));
    assert!(names.contains(&"--setupplan"));

    // 5. R2 P1-1: Real adapter -> CLI -> matcher path keeps directory-independent `.env`
    //    protection even after `scar-adapters` pre-classifies `target_classes` under dynamic `cd`.
    fs::write(
        s.state.join("gates/env.toml"),
        r#"
[[gates]]
id = "private-env"
trigger = { kind = "pre_tool", tool = "shell", path_globs = ["**/.env", "**/.env.*"], exclude_globs = ["**/.env.example"] }
condition = { type = "match" }
decision = "deny"
on_parse_error = "deny"
message = "Never write private .env files."
"#,
    )
    .unwrap();
    success(s.run(&["validate", "--client", "claude"]));
    assert_eq!(
        hook(
            "PreToolUse",
            "env1",
            r#"cd "$VAR" && echo X=1 > .env"#,
            None
        )
        .status
        .code(),
        Some(2),
        "dynamic cd must not strip .env protection in real CLI pipeline"
    );
    success(hook(
        "PreToolUse",
        "env2",
        r#"cd "$VAR" && echo X=1 > .env.example"#,
        None,
    ));
    success(hook(
        "PreToolUse",
        "env3",
        r#"cd "$VAR" && echo X=1 > readme.txt"#,
        None,
    ));
}

#[test]
fn hook_profiling_is_opt_in_numeric_and_does_not_change_the_protocol() {
    let s = Sandbox::new();
    let dir = s.home.join("profiles");
    fs::create_dir(&dir).unwrap();
    let invoke = |value: &str, out: &Path| {
        let mut child = s
            .scar(&[
                "hook",
                "--event",
                "PreToolUse",
                "--mode",
                "enforce",
                "--client",
                "claude",
                "--scargate-managed",
            ])
            .env("SCARGATE_PROFILE", value)
            .env("SCARGATE_PROFILE_DIR", out)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        serde_json::to_writer(
            child.stdin.take().unwrap(),
            &json!({
                "cwd":s.project, "session_id":"private-session", "tool_name":"Bash",
                "tool_input":{"command":"git status"}
            }),
        )
        .unwrap();
        success(child.wait_with_output().unwrap())
    };
    let off = invoke("0", &dir);
    assert_eq!(fs::read_dir(&dir).unwrap().count(), 0);
    let on = invoke("1", &dir);
    assert_eq!((off.stdout, off.stderr), (on.stdout, on.stderr));
    let file = fs::read_dir(&dir).unwrap().next().unwrap().unwrap().path();
    let profile: Value = serde_json::from_slice(&fs::read(file).unwrap()).unwrap();
    assert!(profile["persist_us"].is_u64());
    assert!(profile
        .as_object()
        .unwrap()
        .values()
        .all(|v| v.is_u64() || v.is_boolean()));
    invoke("1", &s.project);
    assert_eq!(fs::read_dir(&s.project).unwrap().count(), 1);
}
