//! Claude Code settings and hook capabilities.

use std::path::{Path, PathBuf};

use scar_core::matcher::RuntimeEvent;
use scar_core::schema::{ClientCapabilities, ClientId};
use serde_json::Value;

use crate::{nonempty, ClientAdapter, MountScope};

#[derive(Debug, Default, Clone, Copy)]
pub struct ClaudeAdapter;

impl ClientAdapter for ClaudeAdapter {
    fn id(&self) -> ClientId {
        ClientId::Claude
    }

    fn capabilities(&self) -> ClientCapabilities {
        ClientCapabilities {
            client: self.id(),
            pre_ask: true,
            post_outcome: true,
            post_exit_code: false,
            post_stderr: true,
            post_tool_failure: true,
        }
    }

    fn config_path(&self, scope: &MountScope, home_dir: &Path) -> PathBuf {
        scope.base(home_dir).join(".claude").join("settings.json")
    }
}

pub(super) fn response_signal(src: &Value) -> Option<(bool, &'static str)> {
    if nonempty(&src["hiddenRunFailure"]).is_some() || src["hiddenRunFailure"] == true {
        Some((true, "hidden_run_failure"))
    } else if nonempty(&src["error"]).is_some() || src["error"] == true || src["error"].is_object()
    {
        Some((true, "error_field"))
    } else if src["interrupted"] == true {
        Some((true, "interrupted"))
    } else if let Some(success) = src["success"].as_bool() {
        Some((!success, "success_flag"))
    } else {
        // Claude Code can report successful Bash completion without an exit code.
        (src["interrupted"] == false).then_some((false, "interrupted"))
    }
}

pub(super) fn response_details(sources: [&Value; 2], event: &mut RuntimeEvent) {
    for field in ["stderr", "error"] {
        if let Some(extra) = sources
            .iter()
            .find_map(|s| nonempty(&s[field]).or_else(|| nonempty(&s[field]["message"])))
        {
            let output = event.output_text.get_or_insert_default();
            if !output.is_empty() {
                output.push('\n');
            }
            output.push_str(extra);
        }
    }
}

#[cfg(test)]
mod tests {
    use scar_core::schema::{Decision, EventKind, Outcome};
    use serde_json::json;

    use super::*;

    #[test]
    fn explicit_shell_names_survive_tool_normalization() {
        for (name, dialect) in [
            ("Bash", "bash"),
            ("sh", "bash"),
            ("PowerShell", "power_shell"),
            ("pwsh", "power_shell"),
            ("cmd", "cmd"),
        ] {
            let event = ClaudeAdapter
                .normalize_hook_payload(
                    "PreToolUse",
                    &json!({"tool_name":name, "tool_input":{"command":"echo ok"}}),
                )
                .unwrap();
            assert_eq!(event.tool.as_deref(), Some("shell"));
            let data = serde_json::to_value(&event).unwrap();
            assert_eq!(data["dialect"], dialect, "{name}");
            assert_eq!(data["parsed_shell"]["dialect"], dialect, "{name}");
        }
        let event = ClaudeAdapter.normalize_hook_payload(
            "PreToolUse",
            &json!({"tool_name":"Bash", "tool_input":{"command":r"echo $'a\'b' && rm -rf . #'"}})
        ).unwrap();
        assert!(event.parse_ok);
        assert_eq!(event.write_targets, ["."]);
    }

    #[test]
    fn historical_python_heredocs_and_test_appends_keep_real_commands_only() {
        for (head, after, inline, targets) in [
            ("python - <<'EOF'", "", true, vec![]),
            ("cd \"work dir\" && python - <<'PY'", "", true, vec![]),
            ("cd repo && git diff && python - <<'EOF'", "", true, vec![]),
            ("cd repo && sed -n 1,2p a.py && sed -n 3,4p b.py && python - <<'PY'", "", true, vec![]),
            ("cd repo && python -m ruff check . && python -m ruff format --check .; python - <<'PY'", "git status", true, vec![]),
            ("python -m pytest tests -q && python - <<'PY'", "git diff --check", true, vec![]),
            ("cd repo && python -m pytest -q 2>&1 | tail -5 && python - <<'EOF'", "", true, vec![]),
            ("cat > /tmp/demo.py <<'EOF'", "PYTHONPATH=src python /tmp/demo.py", false, vec!["/tmp/demo.py"]),
            ("cd repo && cat >> tests/test_formatting.py <<'EOF'", "python -m pytest -q", false, vec!["tests/test_formatting.py"]),
            ("cd repo && cat >> tests/test_formatting.py <<'EOF'", "python -m pytest -q 2>&1 | tail -20", false, vec!["tests/test_formatting.py"]),
        ] {
            let tag = if head.ends_with("'PY'") { "PY" } else { "EOF" };
            let command = format!("{head}\n# don't read ``min`` as shell\nif a > b: print('x')\n{tag}\n{after}");
            let e = ClaudeAdapter.normalize_hook_payload(
                "PreToolUse", &json!({"tool_name":"Bash","tool_input":{"command":command}}),
            ).unwrap();
            assert!(e.parse_ok, "{head}: {:?}", e.parse_error);
            assert_eq!(e.write_targets, targets, "{head}");
            let shell = e.parsed_shell.unwrap();
            assert_eq!(shell.has_inline_script, inline, "{head}");
            if !after.is_empty() {
                let last = shell.segments.last().unwrap();
                assert!(after.contains(&last.program), "{head}: {last:?}");
            }
        }
    }

    #[test]
    fn nested_commit_messages_are_data_and_do_not_bloat_replay() {
        let body = "don't interpret `git push --dry-run` or a > b\n".repeat(100);
        for before in [
            "cd repo && git add a && ",
            "cd repo && git switch -c fix && git add a && ",
            "cd repo && git add a && git status --short && ",
            "cd repo && python -m pytest && git diff --stat && git checkout -b fix && git add a && ",
        ] {
            let command = format!("{before}git commit -m \"$(cat <<'EOF'\n{body}EOF\n)\" && git status --short && git log -1");
            let e = ClaudeAdapter.normalize_hook_payload(
                "PreToolUse", &json!({"tool_name":"Bash","tool_input":{"command":command}}),
            ).unwrap();
            assert!(e.parse_ok && e.write_targets.is_empty(), "{before}: {:?}", e.parse_error);
            assert_eq!(e.exact_fingerprint, scar_core::sha256_hex(command.as_bytes()));
            assert!(!serde_json::to_string(&e).unwrap().contains("don't interpret"));
            let shell = e.parsed_shell.unwrap();
            assert!(shell.segments.iter().any(|s| s.program == "cat" && s.is_nested));
            assert!(!shell.segments.iter().any(|s| s.args.iter().any(|arg| arg == "push")));
            assert_eq!(shell.segments.last().unwrap().args, ["log", "-1"]);
        }
    }

    #[test]
    fn live_bash_payloads_report_completion_without_an_exit_code() {
        let completed = json!({
            "hook_event_name":"PostToolUse","tool_name":"Bash","tool_input":{"command":"echo ok"},
            "tool_response":{"stdout":"ok","stderr":"","interrupted":false,"isImage":false,"noOutputExpected":false}
        });
        let event = ClaudeAdapter
            .normalize_hook_payload("PostToolUse", &completed)
            .unwrap();
        assert_eq!((event.outcome, event.exit_code), (Outcome::Ok, None));
        assert_eq!(event.output_text.as_deref(), Some("ok"));

        let mut interrupted = completed.clone();
        interrupted["tool_response"] = json!({"stdout":"partial","interrupted":true});
        let event = ClaudeAdapter
            .normalize_hook_payload("PostToolUse", &interrupted)
            .unwrap();
        assert_eq!((event.outcome, event.exit_code), (Outcome::Fail, None));
        assert_eq!(event.output_text.as_deref(), Some("partial"));

        let failure = json!({
            "hook_event_name":"PostToolUseFailure","tool_name":"Bash","tool_input":{"command":"exit 1"},
            "error":"Exit code 1\n\n\n(Bash returned no output)","is_interrupt":false
        });
        let event = ClaudeAdapter
            .normalize_hook_payload("PostToolUseFailure", &failure)
            .unwrap();
        assert_eq!((event.outcome, event.exit_code), (Outcome::Fail, None));
        assert_eq!(event.output_text.as_deref(), failure["error"].as_str());
    }

    #[test]
    fn hidden_failure_overrides_successful_pipeline_completion() {
        for (reason, expected) in [
            (json!("tests"), Outcome::Fail),
            (json!("other"), Outcome::Fail),
            (json!(true), Outcome::Fail),
            (json!(false), Outcome::Ok),
        ] {
            let event = ClaudeAdapter
                .normalize_hook_payload(
                    "PostToolUse",
                    &json!({"tool_name":"Bash","tool_input":{"command":"pytest | tail -5"},
                        "tool_response":{"interrupted":false,"hiddenRunFailure":reason}}),
                )
                .unwrap();
            assert_eq!(
                (event.outcome, event.exit_code),
                (expected, None),
                "{reason}"
            );
        }
    }

    #[test]
    fn interruption_signals_never_override_failure_evidence() {
        for response in [
            json!({"interrupted":false,"exit_code":1}),
            json!({"interrupted":false,"is_error":true}),
            json!({"interrupted":false,"success":false}),
            json!({"interrupted":false,"error":{"message":"denied"}}),
            json!({"interrupted":true,"success":true,"exit_code":0}),
        ] {
            let event = ClaudeAdapter
                .normalize_hook_payload(
                    "PostToolUse",
                    &json!({"tool_name":"Bash","tool_response":response}),
                )
                .unwrap();
            assert_eq!(event.outcome, Outcome::Fail, "{response}");
        }
        let mut input = json!({"tool_name":"Bash","tool_response":{"interrupted":false}});
        let outcome = |name, payload: &Value| {
            ClaudeAdapter
                .normalize_hook_payload(name, payload)
                .unwrap()
                .outcome
        };
        assert_eq!(outcome("PostToolUseFailure", &input), Outcome::Fail);
        input["error"] = json!("top-level failure");
        assert_eq!(outcome("PostToolUse", &input), Outcome::Fail);
    }

    #[test]
    fn full_hook_capabilities_and_bash_metadata() {
        let caps = ClaudeAdapter.capabilities();
        assert_eq!(caps.client, ClientId::Claude);
        assert!(
            caps.pre_ask
                && caps.post_outcome
                && !caps.post_exit_code
                && caps.post_stderr
                && caps.post_tool_failure
        );
        let input = json!({"cwd":"repo","session_id":"abc","tool_name":"Bash",
            "tool_input":{"command":"sudo git push --force > .env"}});
        let pre = ClaudeAdapter
            .normalize_hook_payload("PreToolUse", &input)
            .unwrap();
        assert_eq!(pre.tool.as_deref(), Some("shell"));
        assert_eq!(pre.kind, EventKind::PreTool);
        assert_eq!(pre.outcome, Outcome::Unobserved);
        assert_eq!(pre.signature, "shell:git:push");
        assert_eq!(pre.write_targets, [".env"]);
        assert_eq!(pre.exact_fingerprint.len(), 64);
        let mut output = input;
        output["tool_response"] = json!({"stdout":"passed","stderr":"warning","exit_code":0});
        let post = ClaudeAdapter
            .normalize_hook_payload("PostToolUse", &output)
            .unwrap();
        assert_eq!(post.exact_fingerprint, pre.exact_fingerprint);
        assert_eq!(post.outcome, Outcome::Ok);
        assert_eq!(post.exit_code, Some(0));
        assert_eq!(post.output_text.as_deref(), Some("passed\nwarning"));
    }

    #[test]
    fn edit_tools_keep_all_paths_including_notebooks() {
        for (tool, input, paths) in [
            ("Edit", json!({"file_path":"a"}), vec!["a"]),
            (
                "Write",
                json!({"file_path":"a","content":"text"}),
                vec!["a"],
            ),
            (
                "MultiEdit",
                json!({"edits":[{"file_path":"a"},{"path":"b"}]}),
                vec!["a", "b"],
            ),
            (
                "NotebookEdit",
                json!({"notebook_path":"a.ipynb"}),
                vec!["a.ipynb"],
            ),
        ] {
            let e = ClaudeAdapter
                .normalize_hook_payload("PreToolUse", &json!({"tool_name":tool,"tool_input":input}))
                .unwrap();
            assert!(e.parse_ok);
            assert_eq!(e.tool.as_deref(), Some("edit"));
            assert_eq!(e.write_targets, paths);
        }
        let bad = ClaudeAdapter
            .normalize_hook_payload("PreToolUse", &json!({"tool_name":"Edit","tool_input":{}}))
            .unwrap();
        assert!(!bad.parse_ok && bad.parse_error.is_some());
    }

    #[test]
    fn failure_event_or_structured_error_beats_positive_status() {
        let failure = ClaudeAdapter
            .normalize_hook_payload(
                "PostToolUseFailure",
                &json!({
                    "tool_name":"Bash","tool_input":{"command":"pytest"},"error":"timed out"
                }),
            )
            .unwrap();
        assert_eq!(failure.kind, EventKind::PostToolFailure);
        assert_eq!(failure.outcome, Outcome::Fail);
        assert_eq!(failure.exit_code, None);
        assert_eq!(failure.output_text.as_deref(), Some("timed out"));

        for (response, outcome, exit_code) in [
            (json!({"exit_code":0}), Outcome::Ok, Some(0)),
            (json!({"exitCode":2}), Outcome::Fail, Some(2)),
            (json!({"returncode":5}), Outcome::Fail, Some(5)),
            (json!({"success":true}), Outcome::Ok, None),
            (json!({"is_error":false}), Outcome::Ok, None),
            (
                json!({"is_error":true,"exit_code":0}),
                Outcome::Fail,
                Some(0),
            ),
            (
                json!({"stdout":"error: sample test fixture"}),
                Outcome::Unobserved,
                None,
            ),
            (
                json!({"stderr":"warning only","error":""}),
                Outcome::Unobserved,
                None,
            ),
            (
                json!("error: this is text inside a file"),
                Outcome::Unobserved,
                None,
            ),
        ] {
            let e = ClaudeAdapter
                .normalize_hook_payload(
                    "PostToolUse",
                    &json!({
                        "tool_name":"Read","tool_response":response
                    }),
                )
                .unwrap();
            assert_eq!((e.outcome, e.exit_code), (outcome, exit_code), "{response}");
        }
        let top = ClaudeAdapter
            .normalize_hook_payload(
                "PostToolUse",
                &json!({
                    "tool_name":"Read","exit_code":0,"is_error":true,"error":{"message":"denied"}
                }),
            )
            .unwrap();
        assert_eq!(top.outcome, Outcome::Fail);
        assert_eq!(top.output_text.as_deref(), Some("denied"));
    }

    #[test]
    fn permission_prompt_and_post_tool_hint_emit_json_on_stdout_only() {
        let ask = ClaudeAdapter.emit_hook_output(
            "PreToolUse",
            Decision::Ask,
            Some("Proceed?"),
            Some("Run checks"),
        );
        assert_eq!(ask.exit_code, 0);
        assert!(ask.stderr.is_empty());
        assert_eq!(
            serde_json::from_str::<Value>(&ask.stdout).unwrap(),
            json!({
                "hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"ask",
                "permissionDecisionReason":"Proceed?\nRun checks"}
            })
        );
        let hint =
            ClaudeAdapter.emit_hook_output("PostToolUse", Decision::Hint, Some("Try again"), None);
        assert_eq!(
            serde_json::from_str::<Value>(&hint.stdout).unwrap(),
            json!({
                "hookSpecificOutput":{"hookEventName":"PostToolUse","additionalContext":"Try again"}
            })
        );
        assert!(hint.stderr.is_empty());
    }
}
