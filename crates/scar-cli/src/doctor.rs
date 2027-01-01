//! Check only commands that match our own mount contract. Never evaluate a
//! command string from a project's hooks file in a shell.

use std::env;
use std::fs;
use std::io::{self, Write};
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::Instant;

use scar_adapters::{hook_argv, hook_command, MountMode, MountScope, EVENTS};
use serde_json::{json, Value};
use tempfile::tempdir;

use crate::{clients, combined, compatibility, open_store, policy_files, Client, Result};

fn mounts(client: Client, home: &Path, project: Option<&Path>, exe: &Path) -> Result<Vec<Value>> {
    let adapter = client.adapter();
    let mut configs = Vec::new();
    let scopes =
        std::iter::once(MountScope::Global).chain(project.map(|p| MountScope::Project(p.into())));
    for scope in scopes {
        let path = adapter.config_path(&scope, home);
        let data = match fs::read(&path) {
            Ok(bytes) => bytes,
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                configs.push(json!({"path":path,"installed":false,"stale":false,"commands":[]}));
                continue;
            }
            Err(e) => return Err(e.into()),
        };
        let parsed =
            serde_json::from_slice::<Value>(data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&data))?;
        if !parsed.is_object() || parsed.get("hooks").is_some_and(|h| !h.is_object()) {
            return Err(format!("invalid hook configuration at {}", path.display()).into());
        }
        let mut commands = Vec::new();
        let mut missing = Vec::new();
        let mut stale = false;
        for event in EVENTS {
            if event == "PostToolUseFailure" && !adapter.capabilities().post_tool_failure {
                continue;
            }
            let expected = hook_command(exe, adapter.id(), event, MountMode::Enforce)?;
            let shadow = hook_command(exe, adapter.id(), event, MountMode::Shadow)?;
            let mut found = 0;
            for group in parsed["hooks"][event].as_array().into_iter().flatten() {
                for action in group["hooks"].as_array().into_iter().flatten() {
                    let Some(cmd) = action["command"]
                        .as_str()
                        .filter(|c| c.ends_with(" --scargate-managed"))
                    else {
                        continue;
                    };
                    found += 1;
                    let current = action["type"] == "command" && (cmd == expected || cmd == shadow);
                    stale |= !current;
                    let mode = [MountMode::Shadow, MountMode::Enforce]
                        .into_iter()
                        .find(|m| {
                            cmd.ends_with(&format!(" --mode {} --scargate-managed", m.argument()))
                        })
                        .map(MountMode::argument);
                    commands
                        .push(json!({"event":event,"command":cmd,"current":current,"mode":mode}));
                }
            }
            if found != 1 {
                missing.push(event);
            }
        }
        stale |= !commands.is_empty() && !missing.is_empty();
        configs.push(
            json!({"path":path,"installed":!commands.is_empty(),"stale":stale,
            "missing_or_duplicate":missing,"commands":commands}),
        );
    }
    Ok(configs)
}

fn probe(
    client: Client,
    exe: &Path,
    state: &Path,
    workspace: &Path,
    mounted: Option<MountMode>,
    deny: bool,
) -> Result<f64> {
    let cmd = if deny {
        "echo blocked > .env"
    } else {
        "echo allowed > .env.example"
    };
    let (tool, args) = match client {
        Client::Claude => ("Bash", json!({"command":cmd})),
        Client::Codex => ("exec_command", json!({"cmd":cmd})),
    };
    let input = serde_json::to_vec(&json!({
        "session_id":"doctor", "cwd":workspace, "workspace_root":workspace,
        "tool_name":tool, "tool_input":args
    }))?;
    let mut process = Command::new(exe);
    let mode = mounted.unwrap_or(MountMode::Enforce);
    // Preserve the exact argv of a verified mount while redirecting its ledger.
    if mounted.is_some() {
        process.env("SCARGATE_HOME", state);
    } else {
        process.arg("--state-dir").arg(state);
    }
    process
        .args(hook_argv(client.adapter().id(), "PreToolUse", mode))
        .current_dir(workspace)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let start = Instant::now();
    let mut child = process.spawn()?;
    child.stdin.take().unwrap().write_all(&input)?;
    let output = child.wait_with_output()?;
    let elapsed = start.elapsed().as_secs_f64() * 1000.0;
    let err = String::from_utf8_lossy(&output.stderr);
    let blocked = deny && mode == MountMode::Enforce;
    let valid = output.stdout.is_empty()
        && if blocked {
            output.status.code() == Some(2)
                && err.contains("[scargate:doctor-block] Protected file")
                && err.contains("[recovery:doctor-fix]")
                && err.contains("Use .env.example")
        } else {
            output.status.success() && err.is_empty()
        };
    if !valid {
        return Err(format!(
            "{} hook self-test failed for {cmd:?} ({}) {err}",
            client.name(),
            output.status
        )
        .into());
    }
    Ok(elapsed)
}

fn latency(times: &mut [f64]) -> Value {
    times.sort_by(f64::total_cmp);
    let percentile = |p: usize| times[(times.len() * p).div_ceil(100) - 1];
    json!({"samples":times.len(),"p50_ms":percentile(50),"p95_ms":percentile(95)})
}

pub fn run(
    home: &Path,
    state: &Path,
    selected: Option<Client>,
    project: Option<&Path>,
    as_json: bool,
) -> Result<bool> {
    let exe = env::current_exe()?;
    let temp = tempdir()?;
    let dir = temp.path().join("state");
    let work = temp.path().join("work");
    fs::create_dir(&work)?;
    fs::create_dir_all(dir.join("gates"))?;
    fs::create_dir(dir.join("playbooks"))?;
    fs::write(
        dir.join("gates/guard.json"),
        serde_json::to_vec(&json!({
            "id":"doctor-block","decision":"deny","message":"Protected file","on_parse_error":"deny",
            "trigger":{"kind":"pre_tool","tool":"shell","path_globs":[".env"]},"condition":{"type":"match"}
        }))?,
    )?;
    fs::write(
        dir.join("playbooks/recovery.json"),
        serde_json::to_vec(&json!({
            "id":"doctor-fix","steps":["Use .env.example"],"trigger":{"kind":"pre_tool","tool":"shell"}
        }))?,
    )?;
    let (global, local) = policy_files(state, project)?;
    let policy = combined(&global, &local)?;
    let mut reports = Vec::new();
    let mut all = Vec::new();
    let mut ok = true;
    for client in clients(selected) {
        let mut warnings = client.adapter().check_prerequisites(home);
        warnings.extend(compatibility(&policy, client));
        let configs = mounts(client, home, project, &exe)?;
        let stale = configs.iter().any(|m| m["stale"] == true);
        ok &= !stale;
        let mounted = |mode: MountMode| {
            configs
                .iter()
                .flat_map(|m| m["commands"].as_array().unwrap())
                .any(|entry| {
                    entry["current"] == true
                        && entry["event"] == "PreToolUse"
                        && entry["mode"] == mode.argument()
                })
        };
        let measure = |mode| {
            (0..10)
                .map(|i| probe(client, &exe, &dir, &work, mode, i % 2 == 0))
                .collect::<Result<Vec<_>>>()
        };
        let enforce = mounted(MountMode::Enforce);
        let mut times = measure(enforce.then_some(MountMode::Enforce))?;
        all.extend(&times);
        let shadow = mounted(MountMode::Shadow);
        let shadow_latency = if shadow {
            let mut samples = measure(Some(MountMode::Shadow))?;
            let latest = open_store(&dir)?.list_interventions(5)?;
            if latest.len() != 5 || latest.iter().any(|i| !i.shadow || i.decision != "deny") {
                return Err("shadow probe did not record the predicted denials".into());
            }
            Some(latency(&mut samples))
        } else {
            None
        };
        reports.push(
            json!({"client":client.name(),"prerequisites":warnings,"mounts":configs,"stale":stale,
            "enforce_mounted":enforce,"shadow_verified":shadow,"shadow_latency":shadow_latency,
            "deny_ok":true,"allow_ok":true,"recovery_ok":true,"latency":latency(&mut times)}),
        );
    }
    let summary = latency(&mut all);
    let report = json!({"ok":ok,"executable":exe,"clients":reports,"latency":summary,
        "p50_ms":summary["p50_ms"],"p95_ms":summary["p95_ms"]});
    if as_json {
        println!("{report}");
    } else {
        println!("Scargate doctor · {}", exe.display());
        for client in &reports {
            println!(
                "{}  deny / allow / recovery passed   p50 {:.2} ms  p95 {:.2} ms  (10 processes)",
                client["client"].as_str().unwrap(),
                client["latency"]["p50_ms"].as_f64().unwrap(),
                client["latency"]["p95_ms"].as_f64().unwrap()
            );
            if let Some(shadow) = client["shadow_latency"].as_object() {
                println!(
                    "  mounted shadow passed   p50 {:.2} ms  p95 {:.2} ms  (10 processes)",
                    shadow["p50_ms"].as_f64().unwrap(),
                    shadow["p95_ms"].as_f64().unwrap()
                );
            }
            for warning in client["prerequisites"].as_array().unwrap() {
                println!("  warning: {warning}");
            }
            for config in client["mounts"].as_array().unwrap() {
                let status = if config["stale"] == true {
                    "STALE"
                } else if config["installed"] == true {
                    "current"
                } else {
                    "not installed"
                };
                println!("  {status}  {}", config["path"]);
                for action in config["commands"].as_array().unwrap() {
                    println!("    {}", action["command"].as_str().unwrap());
                }
            }
        }
    }
    Ok(ok)
}
