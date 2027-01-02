//! Codex hooks and code-mode calls.

use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use scar_core::matcher::RuntimeEvent;
use scar_core::patch::{parse_apply_patch, unwrap_codex_code_mode};
use scar_core::schema::{ClientCapabilities, ClientId};
use serde_json::Value;

use crate::{add_command, ClientAdapter, MountScope};

#[derive(Debug, Default, Clone, Copy)]
pub struct CodexAdapter;

impl ClientAdapter for CodexAdapter {
    fn id(&self) -> ClientId {
        ClientId::Codex
    }

    fn capabilities(&self) -> ClientCapabilities {
        ClientCapabilities {
            client: self.id(),
            pre_ask: false,
            post_outcome: false,
            post_exit_code: false,
            post_stderr: false,
            post_tool_failure: false,
        }
    }

    fn config_path(&self, scope: &MountScope, home_dir: &Path) -> PathBuf {
        scope.base(home_dir).join(".codex").join("hooks.json")
    }

    fn check_prerequisites(&self, home_dir: &Path) -> Vec<String> {
        let path = home_dir.join(".codex").join("config.toml");
        let reason = match fs::read_to_string(&path) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => "missing config.toml",
            Err(e) => {
                return vec![format!(
                    "Cannot read {} to verify features.hooks or features.codex_hooks ({e})",
                    path.display()
                )]
            }
            Ok(text) => match toml::from_str::<toml::Table>(&text) {
                Err(_) => "invalid TOML",
                Ok(config) => {
                    let flags = ["hooks", "codex_hooks"].map(|key| {
                        config
                            .get("features")
                            .and_then(|f| f.get(key))
                            .and_then(toml::Value::as_bool)
                    });
                    if flags.contains(&Some(false)) {
                        "disabled by an explicit false setting"
                    } else if flags.contains(&Some(true)) {
                        return vec![];
                    } else {
                        "no explicit boolean hook setting"
                    }
                }
            },
        };
        vec![format!(
            "Codex hook configuration ({reason}). Check {} for features.hooks = true \
             (features.codex_hooks = true on older releases). Remove any conflicting false setting.",
            path.display()
        )]
    }
}

pub(crate) fn code_mode(input: &Value, event: &mut RuntimeEvent) {
    let Some(js) = input.as_str().or_else(|| {
        ["code", "js_code", "input"]
            .iter()
            .find_map(|k| input.get(k)?.as_str())
    }) else {
        event.parse_error = Some("missing code_mode source".into());
        return;
    };
    let calls = unwrap_codex_code_mode(js);
    event.exact_fingerprint = scar_core::sha256_hex(js.as_bytes());
    if calls.has_dynamic_calls {
        event.parse_error = Some("dynamic code_mode tool call".into());
    }
    if calls.calls_shell {
        event.tool = Some("shell".into());
        if calls.calls_patch {
            event.additional_tools.push("edit".into());
        }
    } else if calls.calls_patch {
        event.tool = Some("edit".into());
    }
    for cmd in &calls.commands {
        add_command(event, cmd);
    }
    if calls.commands.len() > 1 || !calls.patches.is_empty() {
        if let Some(shell) = &mut event.parsed_shell {
            // The outer result cannot prove that just the shell check succeeded.
            shell.has_compound_or_semi = true;
            for segment in &mut shell.segments {
                segment.status_attributable = false;
            }
        }
    }
    for patch in calls.patches {
        let targets = parse_apply_patch(&patch);
        event.write_targets.extend(targets.paths);
        if event.parse_error.is_none() {
            event.parse_error = targets.parse_error;
        }
    }
}

#[cfg(test)]
mod tests {
    use scar_core::matcher::matches_event_spec;
    use scar_core::schema::{Decision, Outcome, TriState};
    use serde_json::{from_value, json};
    use tempfile::tempdir;

    use super::*;

    const PATCH: &str = "*** Begin Patch\n*** Delete File: hidden.txt\n*** End Patch";

    fn pre(tool: &str, input: Value) -> RuntimeEvent {
        CodexAdapter
            .normalize_hook_payload(
                "PreToolUse",
                &json!({"tool_name":tool, "tool_input":input,"cwd":"/repo","session_id":"one"}),
            )
            .unwrap()
    }

    #[test]
    fn prereq_reads_only_the_home_feature_and_never_enables_it() {
        let root = tempdir().unwrap();
        let home = root.path();
        let config = home.join(".codex").join("config.toml");
        let check = || CodexAdapter.check_prerequisites(home);
        let missing = check();
        assert!(missing[0].contains("missing config.toml"));
        assert!(missing[0].contains("features.hooks = true"));
        assert!(missing[0].contains("features.codex_hooks = true"));
        assert!(!config.exists());
        fs::create_dir(config.parent().unwrap()).unwrap();
        for (text, reason) in [
            ("", "no explicit boolean"),
            ("features.hooks = 'true'", "no explicit boolean"),
            ("features.codex_hooks = 'true'", "no explicit boolean"),
            ("[broken", "invalid TOML"),
            ("[features]\nhooks = false", "disabled"),
            ("[features]\ncodex_hooks = false", "disabled"),
            ("[features]\nhooks = false\ncodex_hooks = false", "disabled"),
            ("[features]\nhooks = true\ncodex_hooks = false", "disabled"),
            ("[features]\nhooks = false\ncodex_hooks = true", "disabled"),
        ] {
            fs::write(&config, text).unwrap();
            let warnings = check();
            assert!(warnings[0].contains(reason), "{text}");
            assert!(warnings[0].contains("features.hooks = true"));
            assert!(warnings[0].contains("features.codex_hooks = true"));
            assert_eq!(fs::read_to_string(&config).unwrap(), text);
        }
        for text in [
            "features.hooks = true",
            "[features]\ncodex_hooks = true",
            "[features]\nhooks = true\ncodex_hooks = true",
        ] {
            fs::write(&config, text).unwrap();
            assert!(check().is_empty(), "{text}");
            assert_eq!(fs::read_to_string(&config).unwrap(), text);
        }
    }

    #[test]
    fn codex_reports_only_observed_status_and_never_promises_ask_or_failure_hooks() {
        let caps = CodexAdapter.capabilities();
        assert_eq!(caps.client, ClientId::Codex);
        assert!(
            !caps.pre_ask
                && !caps.post_outcome
                && !caps.post_exit_code
                && !caps.post_stderr
                && !caps.post_tool_failure
        );
        assert!(CodexAdapter
            .normalize_hook_payload("PostToolUseFailure", &json!({}))
            .is_err());
        let ask =
            CodexAdapter.emit_hook_output("PreToolUse", Decision::Ask, Some("Review this"), None);
        assert_eq!(ask.exit_code, 2);
        assert_eq!(ask.stderr, "[scargate:codex] Review this");
        assert!(ask.stdout.is_empty());
        for (response, outcome, code) in [
            (
                json!({"stdout":"OK","stderr":"error"}),
                Outcome::Unobserved,
                None,
            ),
            (
                json!({"stdout":"OK","exitCode":"0","success":true}),
                Outcome::Unobserved,
                None,
            ),
            (
                json!({"stdout":"OK","returncode":0}),
                Outcome::Unobserved,
                None,
            ),
            (json!({"stdout":"OK","exit_code":0}), Outcome::Ok, Some(0)),
            (json!({"stdout":"OK","exitCode":7}), Outcome::Fail, Some(7)),
            (json!({"stdout":"OK","is_error":true}), Outcome::Fail, None),
            (json!({"stdout":"OK","is_error":false}), Outcome::Ok, None),
            (json!("OK"), Outcome::Unobserved, None),
        ] {
            let e = CodexAdapter.normalize_hook_payload("PostToolUse",&json!({
                "tool_name":"exec_command", "tool_input":{"cmd":"pytest"}, "tool_response":response
            })).unwrap();
            assert_eq!((e.outcome, e.exit_code), (outcome, code), "{response}");
            assert_eq!(e.output_text.as_deref(), Some("OK"));
        }
        let e = CodexAdapter.normalize_hook_payload("PostToolUse",&json!({
            "tool_name":"Bash","tool_input":{"command":"pytest"},"stdout":"Error: text","exitCode":0
        })).unwrap();
        assert_eq!((e.outcome, e.exit_code), (Outcome::Ok, Some(0)));
        assert_eq!(e.output_text.as_deref(), Some("Error: text"));
    }

    #[test]
    fn dialect_comes_from_the_explicit_argv_wrapper_or_tool() {
        for tool in ["shell", "tools.exec_command", "shell_command"] {
            for (cmd, dialect) in [
                (json!("echo ok"), "unknown"),
                (json!(["git", "status"]), "unknown"),
                (json!(["bash", "-lc", "echo hi"]), "bash"),
                (json!(["/bin/sh", "-c", "echo hi"]), "bash"),
                (json!(["pwsh", "-Command", "echo hi"]), "power_shell"),
                (
                    json!([r"C:\Windows\System32\cmd.exe", "/c", "echo hi"]),
                    "cmd",
                ),
            ] {
                let e = pre(tool, json!({"cmd":cmd}));
                assert!(e.parse_ok, "{cmd}");
                let data = serde_json::to_value(&e).unwrap();
                assert_eq!(data["dialect"], dialect, "{tool}: {cmd}");
                assert_eq!(data["parsed_shell"]["dialect"], dialect, "{tool}: {cmd}");
            }
        }
        for event in [
            pre("PowerShell", json!({"command":"& 'rm' 'don''t.txt'"})),
            pre(
                "exec_command",
                json!({"cmd":["pwsh", "-Command", "rm", "don't.txt"]}),
            ),
            pre(
                "shell",
                json!({"cmd":["pwsh", "-c", "& 'rm' 'don''t.txt'"]}),
            ),
        ] {
            assert!(event.parse_ok);
            assert_eq!(event.write_targets, ["don't.txt"]);
            assert!(!event.parsed_shell.unwrap().has_compound_or_semi);
        }
    }

    #[test]
    fn argv_keeps_the_shell_script_and_literal_arguments_separate() {
        for tool in ["Bash", "shell", "exec_command"] {
            let e = pre(
                tool,
                json!({"command":["bash","-lc","git push && echo hi > 'a b'"]}),
            );
            assert!(e.parse_ok, "{e:?}");
            assert_eq!(e.tool.as_deref(), Some("shell"));
            assert_eq!(e.signature, "shell:git:push");
            assert!(e.raw_command.unwrap().starts_with("bash -lc "));
            assert_eq!(e.write_targets, ["a b"]);
        }
        let e = pre(
            "exec_command",
            json!({"cmd":["rm", "don't touch.txt", "semi;colon", r"C:\src\a b"]}),
        );
        assert_eq!(
            e.write_targets,
            ["don't touch.txt", "semi;colon", r"C:\src\a b"]
        );
        assert!(!e.parsed_shell.unwrap().has_compound_or_semi);
        for bad in [
            json!({"command":["rm",3]}),
            json!({"cmd":[]}),
            json!({"cmd":"echo 'bad"}),
        ] {
            let e = pre("shell", bad);
            assert!(!e.parse_ok && e.parse_error.is_some());
        }
    }

    #[test]
    fn patch_inputs_and_partial_failures_preserve_known_paths() {
        for input in [json!(PATCH), json!({"input":PATCH}), json!({"patch":PATCH})] {
            let e = pre("apply_patch", input);
            assert_eq!(e.tool.as_deref(), Some("edit"));
            assert!(e.parse_ok);
            assert_eq!(e.write_targets, ["hidden.txt"]);
        }
        let bad = pre("apply_patch", json!(format!("{PATCH}\ninvalid")));
        assert!(!bad.parse_ok);
        assert_eq!(bad.write_targets, ["hidden.txt"]);
    }

    #[test]
    fn live_exec_combines_all_calls_and_preserves_each_commands_boundaries() {
        let js = format!(
            r#"
            // tools.exec_command({{ cmd:"ignored" }})
            await tools.exec_command({{cmd:"git push # don't swallow the next call"}});
            tools.apply_patch(`{PATCH}`);
            await tools.exec_command({{cmd: "1..3 | %{{python -c 'print(3)'}}"}});
            await tools.exec_command({{cmd: "tee -a '.env'"}});
            tools.apply_patch(`{PATCH_2}`);
        "#,
            PATCH_2 = PATCH.replace("hidden", "second")
        );
        let live = CodexAdapter
            .normalize_hook_payload(
                "PreToolUse",
                &json!({
                    "cwd":"/repo","session_id":"one","name":"exec","input":js
                }),
            )
            .unwrap();
        let replay = pre("code_mode", json!({"code":js}));
        assert_eq!(live.exact_fingerprint, replay.exact_fingerprint);
        for event in [&live, &replay] {
            assert!(event.parse_ok, "{event:?}");
            let shell = event.parsed_shell.as_ref().unwrap();
            assert_eq!(shell.primary_signature, "shell:git:push");
            assert!(shell.segments.iter().all(|s| !s.status_attributable));
            assert!(shell.has_loop && shell.has_inline_script);
            for name in ["git", "python", "tee"] {
                assert!(shell.segments.iter().any(|s| s.program == name));
            }
            assert_eq!(event.write_targets, [".env", "hidden.txt", "second.txt"]);
            assert!(!event.raw_command.as_ref().unwrap().contains("ignored"));
        }
        let only_patch = pre("exec", json!(format!("tools.apply_patch(`{PATCH}`)")));
        assert_eq!(only_patch.tool.as_deref(), Some("edit"));
        assert!(only_patch.parsed_shell.is_none());
    }

    #[test]
    fn here_input_is_not_duplicated_in_serialized_tokens_or_redirects() {
        for cmd in [
            "cat <<< 'private input' <<< 'another value'",
            "cat 3<<< 'private input'",
            "cat > \"$(cat <<'EOF'\nprivate input\nEOF\n)\"",
        ] {
            let event = pre("shell", json!({"cmd":cmd}));
            assert!(event.parse_ok, "{cmd}");
            assert!(
                !serde_json::to_string(&event)
                    .unwrap()
                    .contains("private input"),
                "{cmd}"
            );
            assert_eq!(
                event.exact_fingerprint,
                scar_core::sha256_hex(cmd.as_bytes())
            );
        }
    }

    #[test]
    fn shell_heredocs_use_the_same_patch_parser_as_direct_edits() {
        let cmd = format!("apply_patch <<'PATCH'\n{PATCH}\nPATCH");
        let js = format!("tools.exec_command({{cmd:`{cmd}`}})");
        for e in [
            pre("exec_command", json!({"cmd":cmd})),
            pre("exec", json!(js)),
        ] {
            assert!(e.parse_ok, "{e:?}");
            assert_eq!(e.write_targets, ["hidden.txt"]);
            assert_eq!(e.additional_tools, ["edit"]);
        }
    }

    #[test]
    fn shell_patches_after_connectors_keep_their_edit_identity_and_trailing_commands() {
        let body = "*** Begin Patch\n*** Update File: .env\n@@\n-a\n+b\n*** End Patch";
        let cmd = format!("cd repo && apply_patch <<'PATCH'\n{body}\nPATCH\nrm -rf .");
        let js = format!("tools.exec_command({{cmd:`{cmd}`}})");
        for e in [
            pre("exec_command", json!({"cmd":cmd})),
            pre("exec", json!(js)),
        ] {
            assert!(e.parse_ok, "{e:?}");
            assert_eq!(e.additional_tools, ["edit"]);
            assert_eq!(e.write_targets, [".env", "."]);
            let shell = e.parsed_shell.unwrap();
            assert_eq!(shell.segments[1].program, "apply_patch");
            assert_eq!(shell.segments[2].program, "rm");
        }
        let damaged = pre(
            "shell",
            json!({"cmd": "apply_patch <<'P'\n*** Begin Patch\n*** Update File: .env\nbad\nP"}),
        );
        assert!(!damaged.parse_ok);
        assert_eq!(damaged.additional_tools, ["edit"]);
        assert_eq!(damaged.write_targets, [".env"]);
        assert!(pre("shell", json!({"cmd":"cat <<'P'\napply_patch\nP"}))
            .additional_tools
            .is_empty());
    }

    #[test]
    fn malformed_and_dynamic_calls_cannot_hide_later_literal_targets() {
        let js = format!(
            r#"tools.exec_command({{cmd: "echo 'bad"}}); tools.exec_command({{cmd:x}});
            tools.exec_command({{cmd:"rm known"}}); tools.apply_patch(`{PATCH}`)"#
        );
        let event = pre("exec", json!({"input":js}));
        assert!(!event.parse_ok);
        assert!(event.parse_error.unwrap().contains("dynamic"));
        assert_eq!(event.write_targets, ["known", "hidden.txt"]);
        assert!(event
            .parsed_shell
            .unwrap()
            .segments
            .iter()
            .any(|s| s.program == "rm"));
        let dynamic = pre("code_mode", json!("tools.exec_command({cmd: someone()})"));
        assert!(!dynamic.parse_ok && dynamic.parse_error.is_some());
    }

    #[test]
    fn mixed_code_mode_cannot_hide_a_patch_from_an_edit_gate() {
        let js = format!("tools.exec_command({{cmd:'git push'}}); tools.apply_patch(`{PATCH}`)");
        let event = pre("exec", json!(js));
        let edit = from_value(json!({"kind":"pre_tool","tool":"edit","path_globs":["hidden.txt"]}))
            .unwrap();
        let shell =
            from_value(json!({"kind":"pre_tool","tool":"shell","command_regex":"^git push"}))
                .unwrap();
        assert_eq!(matches_event_spec(&shell, &event, None), TriState::Matched);
        assert_eq!(matches_event_spec(&edit, &event, None), TriState::Matched);
        assert!(!scar_core::engine::is_valid_evidence(&event));
        let policy = from_value(json!({"gates":[{
            "id":"protect","decision":"deny","message":"protected","on_parse_error":"deny",
            "trigger":edit,"condition":{"type":"match"},
            "must_allow":[{"event":shell,"reason":"only allow the command by itself"}]
        }]}))
        .unwrap();
        let result = scar_core::engine::evaluate_policy(
            &policy,
            &CodexAdapter.capabilities(),
            &event,
            &[],
            None,
        );
        assert_eq!(result.decision, Decision::Deny);
        let dynamic = pre("exec", json!("tools.apply_patch(patchVariable)"));
        assert_eq!(matches_event_spec(&edit, &dynamic, None), TriState::Unknown);
    }
}
