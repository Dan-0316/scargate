//! Claude Code and Codex hook protocol adapters.

#![forbid(unsafe_code)]

use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};

use scar_core::matcher::{canonical_tool, RuntimeEvent};
use scar_core::patch::extract_edit_targets;
use scar_core::schema::{ClientCapabilities, ClientId, Decision, EventKind, Outcome};
use scar_core::sha256_hex;
use scar_core::shell::{parse_shell_with_dialect, ShellDialect};
use serde_json::{json, Value};
use tempfile::NamedTempFile;
use thiserror::Error;

pub mod claude;
pub mod codex;
pub use claude::ClaudeAdapter;
pub use codex::CodexAdapter;

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct HookOutput {
    pub exit_code: i32,
    pub stdout: String,
    pub stderr: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MountScope {
    Global,
    Project(PathBuf),
}

impl MountScope {
    fn base<'a>(&'a self, home: &'a Path) -> &'a Path {
        match self {
            Self::Global => home,
            Self::Project(dir) => dir,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MountMode {
    Shadow,
    Enforce,
}

impl MountMode {
    pub fn argument(self) -> &'static str {
        match self {
            Self::Shadow => "shadow",
            Self::Enforce => "enforce",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MountReport {
    pub config_path: PathBuf,
    pub backup_path: Option<PathBuf>,
    pub mode: MountMode,
    pub warnings: Vec<String>,
}

#[derive(Debug, Error)]
pub enum AdapterError {
    #[error(transparent)]
    Io(#[from] io::Error),
    #[error("invalid hook configuration at {path:?}: {reason}")]
    InvalidConfig { path: PathBuf, reason: String },
    #[error("cannot quote scar executable path {0:?}")]
    InvalidExecutable(PathBuf),
    #[error("unsupported hook event {0:?}")]
    UnsupportedEvent(String),
    #[error("expected a JSON object for the hook payload")]
    InvalidPayload,
}

fn client_name(id: ClientId) -> &'static str {
    match id {
        ClientId::Claude => "claude",
        ClientId::Codex => "codex",
    }
}

pub trait ClientAdapter {
    fn id(&self) -> ClientId;
    fn capabilities(&self) -> ClientCapabilities;
    fn config_path(&self, scope: &MountScope, home_dir: &Path) -> PathBuf;

    fn normalize_hook_payload(
        &self,
        event_name: &str,
        payload: &Value,
    ) -> Result<RuntimeEvent, AdapterError> {
        normalize_with_analysis(self.id(), event_name, payload, true)
    }

    /// Normalize a hook payload without running operation analysis / target classification,
    /// allowing `scar hook` to run both exactly once with the live `PathResolver`.
    fn normalize_hook_payload_raw(
        &self,
        event_name: &str,
        payload: &Value,
    ) -> Result<RuntimeEvent, AdapterError> {
        normalize_with_analysis(self.id(), event_name, payload, false)
    }

    /// The caller can supply a gate-tagged message. Untagged denials use the client ID.
    fn emit_hook_output(
        &self,
        event_name: &str,
        decision: Decision,
        message: Option<&str>,
        recovery_suffix: Option<&str>,
    ) -> HookOutput {
        emit(self.id(), event_name, decision, message, recovery_suffix)
    }

    fn mount(
        &self,
        scar_bin: &Path,
        scope: &MountScope,
        mode: MountMode,
        home_dir: &Path,
    ) -> Result<MountReport, AdapterError> {
        let config_path = update_path(self, scope, home_dir)?;
        let executable = quoted_executable(scar_bin, self.id())?;
        let (_, backup_path) = update_config(&config_path, self.id(), Some((&executable, mode)))?;
        Ok(MountReport {
            config_path,
            backup_path,
            mode,
            warnings: self.check_prerequisites(home_dir),
        })
    }

    fn uninstall(&self, scope: &MountScope, home_dir: &Path) -> Result<bool, AdapterError> {
        let path = update_path(self, scope, home_dir)?;
        Ok(update_config(&path, self.id(), None)?.0)
    }

    fn check_prerequisites(&self, _home_dir: &Path) -> Vec<String> {
        Vec::new()
    }
}

pub const EVENTS: [&str; 5] = [
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "UserPromptSubmit",
    "Stop",
];

fn update_path(
    adapter: &(impl ClientAdapter + ?Sized),
    scope: &MountScope,
    home: &Path,
) -> Result<PathBuf, AdapterError> {
    let path = adapter.config_path(scope, home);
    if let MountScope::Project(project) = scope {
        let global = adapter.config_path(&MountScope::Global, home);
        // Check the directories too, since neither config file needs to exist yet.
        for (local, user) in [
            (project.as_path(), home),
            (path.parent().unwrap(), global.parent().unwrap()),
            (&path, &global),
        ] {
            if local == user
                || (local.try_exists()?
                    && user.try_exists()?
                    && fs::canonicalize(local)? == fs::canonicalize(user)?)
            {
                return Err(AdapterError::InvalidConfig {
                    path: path.clone(),
                    reason: "project and global configurations refer to the same location".into(),
                });
            }
        }
    }
    Ok(path)
}

fn quoted_executable(path: &Path, client: ClientId) -> Result<String, AdapterError> {
    let text = path
        .to_str()
        .filter(|s| !s.is_empty() && !s.contains(['\0', '\n', '\r']))
        .ok_or_else(|| AdapterError::InvalidExecutable(path.into()))?;
    if cfg!(windows) {
        // Windows Codex evaluates hook commands in PowerShell. Claude expects
        // the quoted executable without PowerShell's call operator.
        if client == ClientId::Codex {
            let mut quoted = String::from("& '");
            for c in text.chars() {
                // PowerShell also treats typographic single quotes as delimiters.
                if matches!(c, '\'' | '\u{2018}'..='\u{201b}') {
                    quoted.push(c);
                }
                quoted.push(c);
            }
            quoted.push('\'');
            return Ok(quoted);
        }
        if text.contains('"') {
            return Err(AdapterError::InvalidExecutable(path.into()));
        }
        return Ok(format!("\"{text}\""));
    }
    let mut quoted = String::from("\"");
    for c in text.chars() {
        if matches!(c, '"' | '\\' | '$' | '`') {
            quoted.push('\\');
        }
        quoted.push(c);
    }
    quoted.push('"');
    Ok(quoted)
}

pub fn hook_argv(id: ClientId, event: &str, mode: MountMode) -> [&str; 8] {
    [
        "hook",
        "--client",
        client_name(id),
        "--event",
        event,
        "--mode",
        mode.argument(),
        "--scargate-managed",
    ]
}

fn hook_args(id: ClientId, event: &str, mode: MountMode) -> String {
    format!(" {}", hook_argv(id, event, mode).join(" "))
}

pub fn hook_command(
    path: &Path,
    id: ClientId,
    event: &str,
    mode: MountMode,
) -> Result<String, AdapterError> {
    Ok(format!(
        "{}{}",
        quoted_executable(path, id)?,
        hook_args(id, event, mode)
    ))
}

fn replace_file(path: &Path, bytes: &[u8], backup: bool) -> io::Result<()> {
    let mut tmp = NamedTempFile::new_in(path.parent().unwrap())?;
    tmp.write_all(bytes)?;
    tmp.as_file().sync_all()?;
    if backup {
        match tmp.persist_noclobber(path) {
            Err(e) if e.error.kind() == io::ErrorKind::AlreadyExists => {}
            result => {
                result.map_err(|e| e.error)?;
            }
        }
    } else {
        tmp.persist(path).map_err(|e| e.error)?;
    }
    Ok(())
}

fn update_config(
    path: &Path,
    id: ClientId,
    install: Option<(&str, MountMode)>,
) -> Result<(bool, Option<PathBuf>), AdapterError> {
    let invalid = |reason: String| AdapterError::InvalidConfig {
        path: path.to_owned(),
        reason,
    };
    let original = match fs::read(path) {
        Ok(bytes) => Some(bytes),
        Err(e) if e.kind() == io::ErrorKind::NotFound => None,
        Err(e) => return Err(e.into()),
    };
    let mut config: Value = match &original {
        Some(bytes) => serde_json::from_slice(bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(bytes))
            .map_err(|e| invalid(e.to_string()))?,
        None if install.is_none() => return Ok((false, None)),
        None => json!({}),
    };
    let root = config
        .as_object_mut()
        .ok_or_else(|| invalid("expected a JSON object".into()))?;
    let hooks = root
        .entry("hooks")
        .or_insert_with(|| json!({}))
        .as_object_mut()
        .ok_or_else(|| invalid("hooks must be an object".into()))?;
    let mut removed = false;
    for event in EVENTS {
        if id == ClientId::Codex && event == "PostToolUseFailure" {
            continue;
        }
        if !hooks.contains_key(event) && install.is_none() {
            continue;
        }
        let groups = hooks
            .entry(event)
            .or_insert_with(|| json!([]))
            .as_array_mut()
            .ok_or_else(|| invalid(format!("hooks.{event} must be an array")))?;
        let args = [MountMode::Shadow, MountMode::Enforce].map(|mode| hook_args(id, event, mode));
        // A user may have moved a managed action into a shared matcher group.
        // Delete only the tagged action, and only prune groups it emptied.
        groups.retain_mut(|group| {
            let Some(actions) = group.get_mut("hooks").and_then(Value::as_array_mut) else {
                return true;
            };
            let before = actions.len();
            actions.retain(|action| {
                let Some(command) = action.get("command").and_then(Value::as_str) else {
                    return true;
                };
                !(action["type"] == "command"
                    && args.iter().any(|suffix| {
                        command.strip_suffix(suffix).is_some_and(|exe| {
                            // Both legacy and PowerShell entries can be present during an upgrade.
                            (exe.starts_with('"') && exe.ends_with('"'))
                                || (exe.starts_with("& '") && exe.ends_with('\''))
                        })
                    }))
            });
            let changed = before != actions.len();
            removed |= changed;
            !changed || !actions.is_empty()
        });
        if let Some((exe, mode)) = install {
            let command = format!("{exe}{}", hook_args(id, event, mode));
            groups.push(json!({"hooks":[{"type":"command", "command":command}]}));
        } else if groups.is_empty() {
            hooks.remove(event);
        }
    }
    if install.is_none() && !removed {
        return Ok((false, None));
    }
    if hooks.is_empty() {
        root.remove("hooks");
    }

    let mut bytes = serde_json::to_vec_pretty(&config).expect("JSON value");
    bytes.push(b'\n');
    fs::create_dir_all(path.parent().unwrap())?;
    let mut backup = path.as_os_str().to_owned();
    backup.push(".scargate.orig.bak");
    let backup = PathBuf::from(backup);
    if let Some(orig) = &original {
        if install.is_some() && !removed {
            replace_file(&backup, orig, true)?;
        }
    }
    if original.as_ref() != Some(&bytes) {
        replace_file(path, &bytes, false)?;
    }
    Ok((true, backup.is_file().then_some(backup)))
}

fn emit(
    client: ClientId,
    name: &str,
    decision: Decision,
    message: Option<&str>,
    recovery: Option<&str>,
) -> HookOutput {
    if decision == Decision::Allow {
        return HookOutput::default();
    }
    let mut text = message.unwrap_or_default().to_owned();
    if let Some(suffix) = recovery.filter(|s| !s.is_empty()) {
        if !text.is_empty() {
            text.push('\n');
        }
        text.push_str(suffix);
    }
    let output = match (name, decision) {
        ("PreToolUse", Decision::Ask) if client == ClientId::Claude => json!({
            "hookEventName": name, "permissionDecision":"ask", "permissionDecisionReason":text
        }),
        (_, Decision::Deny | Decision::Ask) => {
            if !text.starts_with("[scargate:") {
                text = format!("[scargate:{}] {text}", client_name(client));
            }
            return HookOutput {
                exit_code: 2,
                stderr: text,
                stdout: String::new(),
            };
        }
        ("PostToolUse", Decision::Hint) if client == ClientId::Codex => {
            return HookOutput::default()
        }
        ("PreToolUse" | "UserPromptSubmit" | "PostToolUse", Decision::Hint) => json!({
            "hookEventName":name, "additionalContext":text
        }),
        _ => return HookOutput::default(),
    };
    HookOutput {
        stdout: json!({"hookSpecificOutput":output}).to_string(),
        ..Default::default()
    }
}

fn nonempty(value: &Value) -> Option<&str> {
    value.as_str().filter(|s| !s.trim().is_empty())
}

fn workspace(cwd: &str) -> String {
    let path = Path::new(cwd);
    if path.is_absolute() && path.is_dir() {
        for dir in path.ancestors().take(17) {
            if dir.join(".git").exists() || dir.join(".scargate").is_dir() {
                return dir.to_string_lossy().into_owned();
            }
        }
    }
    cwd.to_owned()
}

#[cfg(test)]
fn normalize(client: ClientId, name: &str, payload: &Value) -> Result<RuntimeEvent, AdapterError> {
    normalize_with_analysis(client, name, payload, true)
}

fn normalize_with_analysis(
    client: ClientId,
    name: &str,
    payload: &Value,
    run_analysis: bool,
) -> Result<RuntimeEvent, AdapterError> {
    if !payload.is_object() {
        return Err(AdapterError::InvalidPayload);
    }
    let kind = match name {
        "PreToolUse" => EventKind::PreTool,
        "PostToolUse" => EventKind::PostTool,
        "PostToolUseFailure" if client == ClientId::Claude => EventKind::PostToolFailure,
        "UserPromptSubmit" => EventKind::UserPromptSubmit,
        "Stop" => EventKind::Stop,
        _ => return Err(AdapterError::UnsupportedEvent(name.into())),
    };
    let cwd = match nonempty(&payload["cwd"]).or_else(|| nonempty(&payload["workspace_root"])) {
        Some(dir) => dir.to_owned(),
        None => std::env::current_dir()?.to_string_lossy().into_owned(),
    };
    let workspace_root = nonempty(&payload["workspace_root"])
        .map(str::to_owned)
        .unwrap_or_else(|| workspace(&cwd));
    let session_id = nonempty(&payload["session_id"])
        .map(str::to_owned)
        .unwrap_or_else(|| format!("anon-{}", &sha256_hex(cwd.as_bytes())[..16]));
    let tool_name = if matches!(kind, EventKind::UserPromptSubmit | EventKind::Stop) {
        None
    } else {
        nonempty(&payload["tool_name"]).or_else(|| nonempty(&payload["name"]))
    };
    let input = payload
        .get("tool_input")
        .or_else(|| payload.get("input"))
        .unwrap_or(&Value::Null);
    let mut event = RuntimeEvent {
        seq: 0,
        session_id,
        cwd,
        workspace_root,
        kind,
        invocation_id: match client {
            ClientId::Claude => nonempty(&payload["tool_use_id"]),
            ClientId::Codex => {
                nonempty(&payload["call_id"]).or_else(|| nonempty(&payload["item_id"]))
            }
        }
        .map(str::to_owned),
        outcome_source: None,
        stop_hook_active: kind == EventKind::Stop && payload["stop_hook_active"] == true,
        is_background: input["run_in_background"] == true,
        tool: tool_name.map(canonical_tool),
        additional_tools: Vec::new(),
        raw_command: None,
        dialect: ShellDialect::Unknown,
        parsed_shell: None,
        write_targets: Vec::new(),
        target_classes: Vec::new(),
        parse_ok: true,
        parse_error: None,
        outcome: Outcome::Unobserved,
        exit_code: None,
        signature: String::new(),
        exact_fingerprint: String::new(),
        output_text: None,
        workspace_witness: None,
        operations: None,
    };
    match event.tool.as_deref() {
        Some("exec" | "code_mode") if client == ClientId::Codex => {
            codex::code_mode(input, &mut event)
        }
        Some("shell") => {
            let tool = tool_name.unwrap();
            event.dialect = ShellDialect::from_program(tool.strip_prefix("tools.").unwrap_or(tool));
            match command_text(input, &mut event.dialect) {
                Some(cmd) if !cmd.trim().is_empty() => add_command(&mut event, &cmd),
                _ => event.parse_error = Some("missing or invalid shell command".into()),
            }
        }
        Some("edit" | "write") => {
            event.tool = Some("edit".into());
            let targets = extract_edit_targets(tool_name.unwrap(), input);
            event.parse_error = targets.parse_error;
            event.write_targets = targets.paths;
            if event.write_targets.is_empty() {
                event
                    .parse_error
                    .get_or_insert_with(|| "missing edit path".into());
            }
        }
        _ => {}
    }
    event.parse_ok = event.parse_error.is_none();
    if run_analysis {
        event.analyze_operations(None);
        event.classify_targets(None);
    }
    event.signature = event
        .parsed_shell
        .as_ref()
        .map(|s| &s.primary_signature)
        .filter(|s| !s.is_empty())
        .cloned()
        .unwrap_or_else(|| event.tool.as_deref().unwrap_or(name).to_owned());
    if event.exact_fingerprint.is_empty() {
        event.exact_fingerprint = match &event.raw_command {
            Some(cmd) => sha256_hex(cmd.as_bytes()),
            None => sha256_hex(
                &serde_json::to_vec(&(tool_name.unwrap_or(name), input)).expect("JSON value"),
            ),
        };
    }
    // Hash the original command, but keep literal input out of command regexes
    // and the SQLite history. The parsed segments retain the executable parts.
    if event.parsed_shell.as_ref().is_some_and(|shell| {
        shell
            .segments
            .iter()
            .flat_map(|s| &s.redirections)
            .any(|r| r.operator.contains("<<"))
    }) {
        event.raw_command = None;
    }
    if event
        .parsed_shell
        .as_ref()
        .is_some_and(|s| s.has_background_job)
    {
        event.is_background = true;
    }
    if matches!(kind, EventKind::PostTool | EventKind::PostToolFailure) {
        read_response(client, payload, &mut event);
    }
    Ok(event)
}

// argv is already tokenized. Quote each argument so a nested -c payload stays
// one word and literal metacharacters do not become new commands.
fn command_text(input: &Value, dialect: &mut ShellDialect) -> Option<String> {
    let cmd = input
        .get("cmd")
        .or_else(|| input.get("command"))
        .unwrap_or(input);
    if let Some(s) = cmd.as_str() {
        return Some(s.to_owned());
    }
    let argv = cmd.as_array()?;
    let wrapper = ShellDialect::from_program(argv.first()?.as_str()?);
    if wrapper != ShellDialect::Unknown {
        *dialect = wrapper;
    }
    let escape = if *dialect == ShellDialect::PowerShell {
        "''"
    } else {
        "'\\''"
    };
    let mut command = String::new();
    for part in argv {
        let arg = part.as_str()?;
        if !command.is_empty() {
            command.push(' ');
        }
        if !arg.is_empty()
            && arg
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"-_./:@+".contains(&b))
        {
            command.push_str(arg);
        } else {
            command.push('\'');
            command.push_str(&arg.replace('\'', escape));
            command.push('\'');
        }
    }
    Some(command)
}

fn add_command(event: &mut RuntimeEvent, cmd: &str) {
    let mut parsed = parse_shell_with_dialect(cmd, event.dialect);
    if parsed.segments.iter().any(|s| s.program == "apply_patch")
        && !event.additional_tools.iter().any(|t| t == "edit")
    {
        event.additional_tools.push("edit".into());
    }
    if event.parse_error.is_none() {
        event.parse_error = parsed.parse_error.clone();
    }
    event.write_targets.extend(
        parsed
            .segments
            .iter()
            .flat_map(|s| s.write_targets.iter().cloned()),
    );
    if let Some(raw) = &mut event.raw_command {
        raw.push('\n');
        raw.push_str(cmd);
    } else {
        event.raw_command = Some(cmd.into());
    }
    if let Some(all) = &mut event.parsed_shell {
        // A separate JS tool call must not consume the previous command's open quote or comment.
        all.parse_ok &= parsed.parse_ok;
        all.parse_error = all.parse_error.take().or(parsed.parse_error);
        all.has_compound_or_semi = true;
        all.has_inline_script |= parsed.has_inline_script;
        all.has_unknown_side_effects |= parsed.has_unknown_side_effects;
        all.has_background_job |= parsed.has_background_job;
        all.has_loop |= parsed.has_loop;
        if all.primary_signature.is_empty() {
            all.primary_signature = parsed.primary_signature;
        }
        all.segments.append(&mut parsed.segments);
    } else {
        event.parsed_shell = Some(parsed);
    }
}

fn read_response(client: ClientId, payload: &Value, event: &mut RuntimeEvent) {
    let response = &payload["tool_response"];
    let sources = [response, payload];
    let mut failure = (event.kind == EventKind::PostToolFailure).then_some("post_tool_failure");
    let mut success = None;
    let mut observe = |failed: bool, source: &'static str| {
        let slot = if failed { &mut failure } else { &mut success };
        slot.get_or_insert(source);
    };
    for src in sources {
        if nonempty(&src["backgroundTaskId"]).is_some()
            || nonempty(&src["background_task_id"]).is_some()
            || src["isAsync"] == true
        {
            event.is_background = true;
        }
        for key in ["exit_code", "exitCode", "returncode"] {
            if key == "returncode" && client != ClientId::Claude {
                continue;
            }
            if let Some(code) = src[key].as_i64().and_then(|n| i32::try_from(n).ok()) {
                event.exit_code.get_or_insert(code);
                observe(code != 0, "exit_code");
            }
        }
        if let Some(error) = src["is_error"].as_bool() {
            observe(error, "is_error");
        }
        if client == ClientId::Claude {
            if let Some((failed, source)) = claude::response_signal(src) {
                observe(failed, source);
            }
        }
    }
    event.outcome_source = failure.or(success).map(str::to_owned);
    event.outcome = if failure.is_some() {
        Outcome::Fail
    } else if success.is_some() {
        Outcome::Ok
    } else {
        Outcome::Unobserved
    };
    let stdout = response.as_str().or_else(|| {
        sources
            .iter()
            .find_map(|s| s["stdout"].as_str().or_else(|| s["output"].as_str()))
    });
    event.output_text = stdout.map(str::to_owned);
    if client == ClientId::Claude {
        claude::response_details(sources, event);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use scar_core::engine::evaluate_policy;
    use scar_core::schema::Policy;
    use tempfile::tempdir;

    const CLIENTS: [&dyn ClientAdapter; 2] = [&ClaudeAdapter, &CodexAdapter];

    fn read_config(path: &Path) -> Value {
        serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
    }

    #[test]
    fn invocation_and_outcome_provenance_follow_the_decisive_signal() {
        for (client, fields, want) in [
            (
                ClientId::Claude,
                json!({"tool_use_id":"t1","call_id":"other"}),
                Some("t1"),
            ),
            (
                ClientId::Codex,
                json!({"call_id":"c1","item_id":"other"}),
                Some("c1"),
            ),
            (
                ClientId::Codex,
                json!({"call_id":" ","item_id":"i1"}),
                Some("i1"),
            ),
            (ClientId::Claude, json!({"tool_use_id":"  "}), None),
            (ClientId::Codex, json!({"tool_use_id":"t1"}), None),
        ] {
            for name in ["PreToolUse", "PostToolUse"] {
                let e = normalize(client, name, &fields).unwrap();
                assert_eq!(e.invocation_id.as_deref(), want);
                assert_eq!(e.outcome_source, None);
            }
        }
        for (response, source) in [
            (json!({"exit_code":0}), "exit_code"),
            (json!({"exitCode":1}), "exit_code"),
            (json!({"is_error":true,"exit_code":0}), "is_error"),
            (
                json!({"hiddenRunFailure":"tests","interrupted":false}),
                "hidden_run_failure",
            ),
            (json!({"interrupted":false}), "interrupted"),
            (json!({"interrupted":true}), "interrupted"),
            (json!({"success":true}), "success_flag"),
            (json!({"error":"failed"}), "error_field"),
        ] {
            let payload = json!({"tool_use_id":"t1","tool_response":response});
            let e = normalize(ClientId::Claude, "PostToolUse", &payload).unwrap();
            assert_eq!(e.outcome_source.as_deref(), Some(source), "{payload}");
            let f = normalize(ClientId::Claude, "PostToolUseFailure", &payload).unwrap();
            assert_eq!(f.outcome_source.as_deref(), Some("post_tool_failure"));
        }
        let e = normalize(ClientId::Codex, "PostToolUse", &json!({"exit_code":1})).unwrap();
        assert_eq!(e.outcome_source.as_deref(), Some("exit_code"));
    }

    #[test]
    fn audit_classes_follow_the_exact_operands_including_literal_edits() {
        let classify = |tool: &str, input: Value| {
            let e = normalize(
                ClientId::Claude,
                "PreToolUse",
                &json!({"tool_name":tool,
                "cwd":"/repo", "tool_input":input}),
            )
            .unwrap();
            json!(e)["target_classes"].clone()
        };
        for tool in ["Edit", "Write", "MultiEdit", "NotebookEdit"] {
            let field = if tool == "NotebookEdit" {
                "notebook_path"
            } else {
                "file_path"
            };
            assert_eq!(
                classify(tool, json!({(field):"a*b"})),
                json!(["workspace"]),
                "{tool}"
            );
        }
        assert_eq!(
            classify(
                "Bash",
                json!({"command":"rm '$X' \"$X\" /tmp/out 2>/dev/null"})
            ),
            json!(["sink", "workspace", "dynamic", "outside"])
        );
        assert_eq!(
            classify(
                "PowerShell",
                json!({"command":"Set-Content a.py hi > $null"})
            ),
            json!(["sink", "workspace"])
        );
        assert_eq!(
            classify(
                "Bash",
                json!({"command":"apply_patch <<'PATCH'\n*** Begin Patch\n*** Add File: src/a.py\n+x\n*** End Patch\nPATCH"})
            ),
            json!(["workspace"])
        );
    }

    #[test]
    fn mount_remount_and_uninstall_keep_user_hooks_in_both_scopes() {
        for client in CLIENTS {
            let tmp = tempdir().unwrap();
            let home = tmp.path().join("user home");
            let bin = home.join("program files").join("scar.exe");
            let project = MountScope::Project(tmp.path().join("my project"));
            let global = client.config_path(&MountScope::Global, &home);
            let mut backups = Vec::new();
            let mut global_bytes = Vec::new();
            for (scope, mode) in [
                (&MountScope::Global, MountMode::Shadow),
                (&project, MountMode::Enforce),
            ] {
                let path = client.config_path(scope, &home);
                let expected = match client.id() {
                    ClientId::Claude => scope.base(&home).join(".claude").join("settings.json"),
                    ClientId::Codex => scope.base(&home).join(".codex").join("hooks.json"),
                };
                assert_eq!(path, expected);
                let initial = json!({"unrelated":{"name":mode.argument()}, "hooks":{
                    "PreToolUse":[{"matcher":"Bash","hooks":[
                        {"type":"command","command":"scar custom --mode shadow"},
                        {"type":"command","command":"echo --scargate-managed","timeout":7}
                    ]}],
                    "Stop":[{"hooks":[{"type":"command","command":"user stop"}]}],
                    "Other":[{"hooks":[{"type":"command","command":"other"}]}]
                }});
                let original = serde_json::to_vec(&initial).unwrap();
                fs::create_dir_all(path.parent().unwrap()).unwrap();
                fs::write(&path, &original).unwrap();
                let report = client.mount(&bin, scope, mode, &home).unwrap();
                assert_eq!(report.mode, mode);
                assert_eq!(report.config_path, path);
                let backup = report.backup_path.unwrap();
                assert_eq!(fs::read(&backup).unwrap(), original);
                assert_eq!(backup.parent(), path.parent());
                backups.push(backup.clone());

                let once = fs::read(&path).unwrap();
                let again = client.mount(&bin, scope, mode, &home).unwrap();
                assert_eq!(again.backup_path.as_ref(), Some(&backup));
                assert_eq!(fs::read(&path).unwrap(), once);
                let config = read_config(&path);
                let hooks = config["hooks"].as_object().unwrap();
                for event in EVENTS {
                    if event == "PostToolUseFailure" && client.id() == ClientId::Codex {
                        assert!(!hooks.contains_key(event));
                        continue;
                    }
                    let entries = hooks[event].as_array().unwrap();
                    let kept = initial["hooks"][event].as_array().map_or(0, Vec::len);
                    assert_eq!(entries.len(), kept + 1);
                    assert_eq!(
                        entries[kept]["hooks"][0]["command"],
                        hook_command(&bin, client.id(), event, mode).unwrap()
                    );
                }
                if *scope != MountScope::Global {
                    assert_eq!(fs::read(&global).unwrap(), global_bytes);
                }
                let newer = home.join("new dir").join("scar.exe");
                client.mount(&newer, scope, mode, &home).unwrap();
                let changed = read_config(&path);
                let pre = changed["hooks"]["PreToolUse"].as_array().unwrap();
                assert_eq!(pre.len(), 2);
                let cmd = pre[1]["hooks"][0]["command"].as_str().unwrap();
                assert!(
                    cmd.contains("new dir") && cmd.contains(&format!("--mode {}", mode.argument()))
                );
                assert_eq!(fs::read(backup).unwrap(), original);
                if *scope == MountScope::Global {
                    global_bytes = fs::read(&path).unwrap();
                } else {
                    assert!(client.uninstall(scope, &home).unwrap());
                    assert_eq!(read_config(&path), initial);
                    assert!(!client.uninstall(scope, &home).unwrap());
                    assert_eq!(fs::read(&global).unwrap(), global_bytes);
                }
            }
            assert_ne!(backups[0], backups[1]);
            assert!(client.uninstall(&MountScope::Global, &home).unwrap());
            assert_eq!(read_config(&global), read_config(&backups[0]));
            assert!(!client.uninstall(&MountScope::Global, &home).unwrap());
            assert!(!bin.exists());
        }
    }

    #[test]
    fn executable_quoting_matches_the_client_shell() {
        for client in CLIENTS {
            for invalid in ["", "bad\0name", "bad\nname", "bad\rname"] {
                assert!(matches!(
                    quoted_executable(Path::new(invalid), client.id()),
                    Err(AdapterError::InvalidExecutable(_))
                ));
            }
        }
        let bin = Path::new(r"C:\Program Files\O'Brien\$tools`(x)\scar.exe");
        let home = tempdir().unwrap();
        for client in CLIENTS {
            let expected = match (cfg!(windows), client.id()) {
                (true, ClientId::Codex) => r"& 'C:\Program Files\O''Brien\$tools`(x)\scar.exe'",
                (true, ClientId::Claude) => r#""C:\Program Files\O'Brien\$tools`(x)\scar.exe""#,
                (false, _) => r#""C:\\Program Files\\O'Brien\\\$tools\`(x)\\scar.exe""#,
            };
            let report = client
                .mount(bin, &MountScope::Global, MountMode::Enforce, home.path())
                .unwrap();
            let config = read_config(&report.config_path);
            assert_eq!(config["hooks"]["PreToolUse"][0]["hooks"][0]["command"],
                format!("{expected} hook --client {} --event PreToolUse --mode enforce --scargate-managed", client_name(client.id())));
        }
        let quoted = Path::new("a\"b");
        if cfg!(windows) {
            assert_eq!(
                quoted_executable(Path::new("O’Brien"), ClientId::Codex).unwrap(),
                "& 'O’’Brien'"
            );
            assert_eq!(
                quoted_executable(quoted, ClientId::Codex).unwrap(),
                "& 'a\"b'"
            );
            assert!(quoted_executable(quoted, ClientId::Claude).is_err());
        } else {
            for client in CLIENTS {
                assert_eq!(
                    quoted_executable(quoted, client.id()).unwrap(),
                    "\"a\\\"b\""
                );
            }
        }
    }

    #[test]
    fn codex_replaces_and_uninstalls_both_command_formats_in_shared_groups() {
        let home = tempdir().unwrap();
        let scope = MountScope::Global;
        let path = CodexAdapter.config_path(&scope, home.path());
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        let suffix = " hook --client codex --event PreToolUse --mode shadow --scargate-managed";
        let user = json!({"type":"command","command":"echo custom hook"});
        let original = json!({"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[
            {"type":"command","command":format!("\"legacy path\"{suffix}")},
            {"type":"command","command":format!("& 'O''Brien path'{suffix}")}, user
        ]}]}});
        let kept = json!({"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[user]}]}});
        let bytes = serde_json::to_vec(&original).unwrap();
        fs::write(&path, &bytes).unwrap();
        assert!(CodexAdapter.uninstall(&scope, home.path()).unwrap());
        assert_eq!(read_config(&path), kept);

        fs::write(&path, &bytes).unwrap();
        let bin = Path::new("new scar");
        CodexAdapter
            .mount(bin, &scope, MountMode::Enforce, home.path())
            .unwrap();
        let mounted = read_config(&path);
        let pre = mounted["hooks"]["PreToolUse"].as_array().unwrap();
        assert_eq!(pre.len(), 2);
        assert_eq!(pre[0], kept["hooks"]["PreToolUse"][0]);
        assert_eq!(
            pre[1]["hooks"][0]["command"],
            hook_command(bin, ClientId::Codex, "PreToolUse", MountMode::Enforce).unwrap()
        );
        assert!(CodexAdapter.uninstall(&scope, home.path()).unwrap());
        assert_eq!(read_config(&path), kept);
    }

    #[test]
    fn project_alias_cannot_update_or_remove_the_global_config() {
        for client in CLIENTS {
            let tmp = tempdir().unwrap();
            let home = tmp.path();
            let bin = home.join("scar");
            let global = client
                .mount(&bin, &MountScope::Global, MountMode::Shadow, home)
                .unwrap();
            let before = fs::read(&global.config_path).unwrap();
            fs::create_dir(home.join("child")).unwrap();
            let project = MountScope::Project(home.join("child").join(".."));
            assert!(client
                .mount(&bin, &project, MountMode::Enforce, home)
                .is_err());
            assert!(client.uninstall(&project, home).is_err());
            assert_eq!(fs::read(&global.config_path).unwrap(), before);
        }
    }

    #[test]
    fn fresh_config_and_user_actions_added_after_mount_survive_uninstall() {
        for client in CLIENTS {
            let tmp = tempdir().unwrap();
            let home = tmp.path();
            let bin = home.join("scar");
            let scope = MountScope::Global;
            assert!(!client.uninstall(&scope, home).unwrap());
            let report = client.mount(&bin, &scope, MountMode::Shadow, home).unwrap();
            assert_eq!(report.backup_path, None);
            assert!(client
                .mount(&bin, &scope, MountMode::Enforce, home)
                .unwrap()
                .backup_path
                .is_none());
            let file = report.config_path;
            let mut config = read_config(&file);
            let action = json!({"type":"command","command":"after mount"});
            config["hooks"]["PreToolUse"][0]["hooks"]
                .as_array_mut()
                .unwrap()
                .push(action.clone());
            config["other"] = json!(true);
            fs::write(&file, serde_json::to_vec(&config).unwrap()).unwrap();
            assert!(client.uninstall(&scope, home).unwrap());
            assert_eq!(
                read_config(&file),
                json!({"other":true,"hooks":{"PreToolUse":[{"hooks":[action]}]}})
            );
        }
    }

    #[test]
    fn uninstall_prunes_empty_groups_and_never_replaces_the_first_backup() {
        for client in CLIENTS {
            let tmp = tempdir().unwrap();
            let home = tmp.path();
            let bin = home.join("scar");
            let path = client.config_path(&MountScope::Global, home);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(&path, b"{}\n").unwrap();
            let install = || {
                client
                    .mount(&bin, &MountScope::Global, MountMode::Enforce, home)
                    .unwrap()
            };
            let first = install().backup_path.unwrap();
            assert!(client.uninstall(&MountScope::Global, home).unwrap());
            assert_eq!(read_config(&path), json!({}));
            fs::write(&path, br#"{"new":true}"#).unwrap();
            assert_eq!(install().backup_path, Some(first.clone()));
            assert_eq!(fs::read(&first).unwrap(), b"{}\n");
            assert!(client.uninstall(&MountScope::Global, home).unwrap());
            assert_eq!(read_config(&path), json!({"new":true}));
        }
    }

    #[test]
    fn broken_config_never_gets_replaced_on_install_or_removal() {
        for client in CLIENTS {
            let tmp = tempdir().unwrap();
            let home = tmp.path();
            let scope = MountScope::Global;
            let path = client.config_path(&scope, home);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            for bad in [
                "{",
                "[]",
                r#"{"hooks": null}"#,
                r#"{"hooks": []}"#,
                r#"{"hooks": "corrupt"}"#,
                r#"{"hooks":{"Stop":{}}}"#,
            ] {
                fs::write(&path, bad).unwrap();
                assert!(matches!(
                    client.mount(&home.join("scar"), &scope, MountMode::Enforce, home),
                    Err(AdapterError::InvalidConfig { .. })
                ));
                assert!(matches!(
                    client.uninstall(&scope, home),
                    Err(AdapterError::InvalidConfig { .. })
                ));
                assert_eq!(fs::read_to_string(&path).unwrap(), bad);
                assert_eq!(fs::read_dir(path.parent().unwrap()).unwrap().count(), 1);
            }
        }
    }

    #[test]
    fn anonymous_sessions_are_stable_per_cwd_and_explicit_ids_take_precedence() {
        for client in CLIENTS {
            let normalize = |cwd: &str, id: &str| {
                client
                    .normalize_hook_payload(
                        "UserPromptSubmit",
                        &json!({"cwd":cwd,"session_id":id,"prompt":"hello"}),
                    )
                    .unwrap()
            };
            let a = normalize("/repo/a", "");
            assert!(a.session_id.starts_with("anon-"));
            assert_eq!(a.session_id, normalize("/repo/a", "   ").session_id);
            assert_ne!(a.session_id, normalize("/repo/b", "").session_id);
            assert_eq!(normalize("/repo/b", "session-42").session_id, "session-42");
            assert_eq!(a.kind, EventKind::UserPromptSubmit);
            assert!(a.tool.is_none());
            assert!(matches!(
                client.normalize_hook_payload("Unknown", &json!({})),
                Err(AdapterError::UnsupportedEvent(_))
            ));
            assert!(matches!(
                client.normalize_hook_payload("Stop", &Value::Null),
                Err(AdapterError::InvalidPayload)
            ));
        }
    }

    #[test]
    fn workspace_identity_survives_subdirectory_changes() {
        let root = tempdir().unwrap();
        fs::create_dir(root.path().join(".git")).unwrap();
        let sub = root.path().join("tests");
        fs::create_dir(&sub).unwrap();
        let make = |dir: &Path| {
            ClaudeAdapter.normalize_hook_payload("PreToolUse",
            &json!({"cwd":dir,"session_id":"id","tool_name":"Bash","tool_input":{"command":"pytest"}})).unwrap()
        };
        assert_eq!(make(root.path()).workspace_root, make(&sub).workspace_root);
        assert_eq!(Path::new(&make(&sub).cwd), sub);
    }

    #[test]
    fn stop_continuation_is_emitted_only_once() {
        let policy: Policy = serde_json::from_value(json!({"gates":[{
            "id":"continue","trigger":{"kind":"stop"},"condition":{"type":"match"},
            "decision":"deny","message":"run tests","on_parse_error":"deny"
        }]}))
        .unwrap();
        for client in CLIENTS {
            for active in [false, true] {
                let event = client
                    .normalize_hook_payload("Stop", &json!({"stop_hook_active":active}))
                    .unwrap();
                assert_eq!(event.stop_hook_active, active);
                let report = evaluate_policy(&policy, &client.capabilities(), &event, &[], None);
                let output =
                    client.emit_hook_output("Stop", report.decision, Some("run tests"), None);
                if active {
                    assert_eq!(output, HookOutput::default());
                } else {
                    assert_eq!(output.exit_code, 2);
                    assert!(output.stdout.is_empty() && output.stderr.contains("run tests"));
                }
            }
        }
    }

    #[test]
    fn shared_allow_deny_and_hint_envelopes_are_exact() {
        for client in CLIENTS {
            let msg = Some("[scargate:avoid-push] do not push");
            let recovery = Some("[recovery:test]\n1. Run tests");
            assert_eq!(
                client.emit_hook_output("PreToolUse", Decision::Allow, msg, recovery),
                HookOutput::default()
            );
            assert_eq!(
                client.emit_hook_output("PreToolUse", Decision::Deny, msg, recovery),
                HookOutput {
                    exit_code: 2,
                    stdout: String::new(),
                    stderr: "[scargate:avoid-push] do not push\n[recovery:test]\n1. Run tests"
                        .into()
                }
            );
            for event in ["PreToolUse", "UserPromptSubmit"] {
                let output =
                    client.emit_hook_output(event, Decision::Hint, Some("use \"check\""), None);
                assert_eq!(output.exit_code, 0);
                assert!(output.stderr.is_empty());
                assert_eq!(
                    serde_json::from_str::<Value>(&output.stdout).unwrap(),
                    json!({
                        "hookSpecificOutput":{"hookEventName":event,"additionalContext":"use \"check\""}
                    })
                );
            }
        }
    }
}
