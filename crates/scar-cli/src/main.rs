#![forbid(unsafe_code)]

mod doctor;
mod profile;
mod ui;

use std::env;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Instant;

use clap::{Parser, Subcommand, ValueEnum};
use scar_adapters::{
    ClaudeAdapter, ClientAdapter, CodexAdapter, HookOutput, MountMode, MountScope,
};
use scar_core::engine::{EvidenceFailure, GateOutcome};
use scar_core::matcher::canonical_tool;
use scar_core::path::PathResolver;
use scar_core::playbook::format_recovery_message;
use scar_core::redact::redact;
use scar_core::schema::{Condition, Decision, Effect, EventKind, Outcome, Policy};
use scar_store::accounting::{gate_accounting, playbook_stats_map};
use scar_store::db::{FeedbackLabel, InterventionInput};
use scar_store::trust::{load_effective_policy, PolicyFiles, Scope};
use scar_store::witness::capture_workspace_witness;
use scar_store::{Store, StoreError};
use serde_json::{json, Value};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;
const FP_WINDOW: usize = 100;

#[derive(Parser)]
#[command(
    name = "scar",
    version,
    about = "Scargate execution policies for coding agents"
)]
struct Cli {
    #[arg(long, global = true)]
    state_dir: Option<PathBuf>,
    #[command(subcommand)]
    command: Action,
}

#[derive(Clone, Copy, PartialEq, ValueEnum)]
enum Client {
    Claude,
    Codex,
}

impl Client {
    fn adapter(self) -> &'static dyn ClientAdapter {
        match self {
            Self::Claude => &ClaudeAdapter,
            Self::Codex => &CodexAdapter,
        }
    }

    fn name(self) -> &'static str {
        match self {
            Self::Claude => "claude",
            Self::Codex => "codex",
        }
    }
}

fn clients(selected: Option<Client>) -> impl Iterator<Item = Client> {
    [Client::Claude, Client::Codex]
        .into_iter()
        .filter(move |c| selected.is_none_or(|s| s == *c))
}

#[derive(Clone, Copy, ValueEnum)]
enum Mode {
    Shadow,
    Enforce,
}

impl Mode {
    fn mount_mode(self) -> MountMode {
        match self {
            Self::Shadow => MountMode::Shadow,
            Self::Enforce => MountMode::Enforce,
        }
    }
}

#[derive(Clone, Copy, ValueEnum, serde::Deserialize)]
enum Label {
    #[serde(rename = "false_positive", alias = "false-positive")]
    FalsePositive,
    #[serde(rename = "true_positive", alias = "true-positive")]
    TruePositive,
}

#[derive(Subcommand)]
enum Action {
    /// Process one client hook payload from stdin.
    Hook {
        #[arg(long)]
        client: Client,
        #[arg(long)]
        event: String,
        #[arg(long, default_value = "enforce")]
        mode: Mode,
        #[arg(long, hide = true)]
        scargate_managed: bool,
    },
    /// Install managed hooks without replacing other hooks.
    Init {
        #[arg(long)]
        client: Client,
        #[arg(long)]
        project: Option<PathBuf>,
        #[arg(long, default_value = "shadow")]
        mode: Mode,
    },
    /// Remove only Scargate-managed hook entries.
    Uninstall {
        #[arg(long)]
        client: Client,
        #[arg(long)]
        project: Option<PathBuf>,
    },
    /// Validate and approve the project's current policy files.
    Trust { project_dir: PathBuf },
    /// Check policy structure and client capabilities without changing trust.
    Validate {
        #[arg(long)]
        project: Option<PathBuf>,
        #[arg(long)]
        client: Option<Client>,
    },
    /// Show policy counts, pause state and version-specific feedback.
    Status {
        #[arg(long)]
        project: Option<PathBuf>,
        #[arg(long)]
        json: bool,
    },
    /// Inspect an intervention as it was recorded.
    Explain {
        intervention_id: i64,
        #[arg(long)]
        json: bool,
    },
    /// Label an intervention against the recorded rule version.
    Feedback {
        intervention_id: i64,
        label: Label,
        #[arg(long)]
        note: Option<String>,
    },
    /// Suspend enforcement in this state directory.
    Pause,
    /// Resume enforcement.
    Resume,
    /// Inspect mounts and time real hook subprocesses.
    Doctor {
        #[arg(long)]
        client: Option<Client>,
        #[arg(long)]
        project: Option<PathBuf>,
        #[arg(long)]
        json: bool,
    },
    /// Serve the local console. Port 0 asks the OS for a free port.
    Ui {
        #[arg(long, default_value_t = 0)]
        port: u16,
        #[arg(long)]
        project: Option<PathBuf>,
    },
    /// Export compiled test-option classifications (for CI contract verification).
    #[command(hide = true)]
    InspectOptions {
        #[arg(long)]
        tool: String,
    },
}

fn open_store(state: &Path) -> Result<Store> {
    let path = state.join("state.db");
    match Store::open(&path) {
        Err(StoreError::Sql(e))
            if e.sqlite_error_code() == Some(rusqlite::ErrorCode::CannotOpen) =>
        {
            // A concurrent first opener may already have created the directory
            // between SQLite's failure and this check. Retry once in either case.
            if !state.try_exists()? {
                fs::create_dir_all(state)?;
            }
            Ok(Store::open(&path)?)
        }
        result => Ok(result?),
    }
}

fn evidence_detail(reason: &EvidenceFailure, condition: &Condition) -> String {
    use EvidenceFailure::*;
    match reason {
        MissingPrerequisite => {
            "No matching prerequisite was recorded. Run the required check first.".into()
        }
        FailedCheck { seq } => format!("Check #{seq} failed. Fix the failure and rerun it."),
        UnobservedResult { seq } => format!(
            "The required result of check #{seq} was not observed. Rerun it in the foreground."
        ),
        MaskedStatus { seq } => format!(
            "The shell masked the result of check #{seq}. Run it alone in the foreground without piping."
        ),
        UnparsedCheck { seq } => format!(
            "Scargate could not parse event #{seq}. Rerun the check as a separate command."
        ),
        PreviewOnlyCheck { seq, flags } => format!(
            "Check #{seq} used preview-only option(s) ({}) and did not execute tests. Rerun a real test command such as `pytest -q` before releasing.",
            flags.join(", ")
        ),
        UnrecognizedCheckOptions { seq, flags } => format!(
            "Check #{seq} used unrecognized or unsupported option(s) ({}) and was not credited as a release check. Rerun `pytest -q` (or enable `allow_unrecognized_test_options = true` if your team relies on this plugin flag).",
            flags.join(", ")
        ),
        CheckScopeMismatch { check_seq } => format!(
            "Check #{check_seq} ran in a different directory or narrowed scope and cannot authorize this release. Rerun tests for the release target or at the worktree root."
        ),
        UnresolvedCheckScope { seq } => format!(
            "Check #{seq} ran under an unresolved directory scope (such as a dynamic `cd`). Rerun the check from a literal directory or the worktree root."
        ),
        MutationAfterCheck { seq, segment } => format!(
            "Event #{seq} executed additional work (segment #{segment}) after the test command in the same shell invocation. Rerun the test as a standalone command."
        ),
        UnverifiedReleasePrefix { segment } => format!(
            "The release command contains an unverified command or workspace write before publishing (segment #{segment}). Run edits and tests separately before releasing."
        ),
        WorkspaceChanged { seq } => {
            format!("Event #{seq} changed the workspace. Rerun the check after the change.")
        }
        WorkspaceWitnessChanged { check_seq } => format!(
            "Workspace metadata differs from check #{check_seq}. Rerun the required check before releasing."
        ),
        UncertainMutation { seq } => format!(
            "Event #{seq} may have changed the workspace. Scargate could not verify the effects of an inline script or uncertain write. Review the changes and rerun the check before releasing."
        ),
        RetryLimitReached { observed, threshold } => {
            if matches!(condition,
                Condition::Count { event, reset_event: Some(reset), .. }
                if (event.kind == EventKind::PostToolFailure || event.outcome == Some(Outcome::Fail))
                    && (reset.effect == Some(Effect::WorkspaceWrite)
                        || reset.tool.as_deref().is_some_and(|t| canonical_tool(t) == "edit"))
            ) {
                let noun = if *observed == 1 { "failure" } else { "failures" };
                return format!(
                    "{observed} {noun} without an intervening edit (limit {threshold}). \
                     Inspect the failure and edit the code before retrying."
                );
            }
            format!(
                "Observed {observed} matching events (limit {threshold}). Review earlier attempts before retrying."
            )
        }
        ArmedBy { seq } => format!(
            "Event #{seq} activated this restriction. Complete the required release step first."
        ),
        SequenceMatched => {
            "The restricted sequence matched. Review the preceding actions before retrying.".into()
        }
    }
}

fn hook(
    state: &Path,
    client: Client,
    name: &str,
    mode: Mode,
    start: Instant,
) -> Result<HookOutput> {
    let mut profile = profile::Profile::start(start);
    let payload: Value = serde_json::from_reader(io::stdin().lock())?;
    profile.cli_us = profile.lap();
    let mut store = open_store(state)?;
    if store.is_paused()? {
        return Ok(HookOutput::default());
    }
    profile.store_open_us = profile.lap();
    let adapter = client.adapter();
    let mut event = adapter.normalize_hook_payload_raw(name, &payload)?;
    profile.normalize_us = profile.lap();
    if event.stop_hook_active {
        store.record_event_and_intervention(adapter.id(), &event, None)?;
        return Ok(HookOutput::default());
    }
    let root = Path::new(&event.workspace_root);
    let cwd = root.join(&event.cwd);
    let project = root.is_dir().then_some(root);
    // A missing project directory has no rules to enforce. A dangling link
    // still counts as present and must follow the normal trust checks.
    let policy_root = match fs::symlink_metadata(root.join(".scargate")) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => None,
        _ => project,
    };
    let effective = load_effective_policy(state, policy_root, &store)?;
    let policy = effective.policy();
    let has_project = project.is_some();
    let cwd_is_dir = has_project && (event.cwd.is_empty() || cwd == root || cwd.is_dir());
    let resolver = cwd_is_dir.then(|| PathResolver::lazy(root, &cwd));
    profile.policy_load_us = profile.lap();
    event.analyze_operations(resolver.as_ref());
    event.classify_targets(resolver.as_ref());
    profile.analyze_us = profile.lap();
    let mut plan = policy.prepare_hook(&event, resolver.as_ref());
    profile.plan_us = profile.lap();
    let window = store.load_hook_history(
        &event.session_id,
        &event.workspace_root,
        500,
        policy,
        plan.history,
        || profile.history_probe_us = profile.lap(),
    )?;
    profile.history_decode_us = profile.lap();
    profile.history_rows = window.events.len();
    profile.history_json_bytes = window.decoded_bytes;
    let history_truncated = window.history_truncated;

    // Freeze history before sampling. A producer also needs its own baseline in a fresh session.
    if has_project
        && (plan.produces_witness
            || plan.consumes_witness && window.events.iter().any(|e| e.workspace_witness.is_some()))
    {
        event.workspace_witness = Some(capture_workspace_witness(
            Path::new(&event.workspace_root),
            Some(state),
        ));
        profile.witness_captured = true;
        profile.witness_us = profile.lap();
    }
    let report = plan.evaluate(
        &adapter.capabilities(),
        &event,
        &window.events,
        resolver.as_ref(),
    );
    profile.evaluate_us = profile.lap();
    let shadow = matches!(mode, Mode::Shadow);
    let gate = report.winning_gate.as_ref();
    // An exception without a winner still belongs in the audit trail.
    let evaluation = report
        .evaluations
        .iter()
        .find(|e| gate.is_none_or(|g| g.id == e.gate_id));
    let selected = if let Some(gate) = gate.filter(|_| {
        matches!(report.decision, Decision::Deny | Decision::Ask)
            && !policy.playbooks.is_empty()
            && evaluation.is_some_and(|e| matches!(e.outcome, GateOutcome::Triggered))
    }) {
        effective.select_playbook_cached(&event, gate, &cwd, &mut plan.matchers, |books| {
            playbook_stats_map(&store, books.iter().copied())
        })?
    } else {
        None
    };
    let recovery = selected
        .map(|p| format_recovery_message(p, report.decision))
        .filter(|s| !s.is_empty());
    let mut message = None;
    let intervention = if let Some(evaluation) = evaluation {
        let rule = gate
            .or_else(|| policy.gates.iter().find(|g| g.id == evaluation.gate_id))
            .ok_or("missing evaluated gate")?;
        message = match &evaluation.outcome {
            GateOutcome::ParseError { reason, .. } => {
                let advice = if reason == "workspace scope is unresolved" {
                    "Check the working directory and retry from the project root."
                } else {
                    "Fix the input or split the command into simpler steps and retry."
                };
                Some(format!("[scargate:parse-error] Scargate could not verify this action ({reason}). {advice}"))
            }
            GateOutcome::Triggered => {
                let mut text = format!("[scargate:{}] {}", rule.id, rule.message);
                if let Some(reason) = &evaluation.reason {
                    text.push(' ');
                    if history_truncated && matches!(reason, EvidenceFailure::MissingPrerequisite) {
                        text.push_str("No matching prerequisite was found in the last 500 events. Earlier history was truncated. Rerun the required check.");
                    } else {
                        text.push_str(&evidence_detail(reason, &rule.condition));
                    }
                }
                Some(text)
            }
            GateOutcome::AllowedByException { .. } => None,
        };
        Some(InterventionInput {
            evaluation,
            gate: rule,
            playbook: selected.filter(|_| recovery.is_some()),
            elapsed_us: start.elapsed().as_micros() as u64,
        })
    } else {
        None
    };
    profile.playbook_us = profile.lap();
    store.record_hook(adapter.id(), &event, intervention, shadow)?;
    profile.persist_us = profile.lap();
    // Diagnostics are best effort, even when the output directory is unwritable.
    let _ = profile.save(Path::new(&event.workspace_root));
    let decision = if shadow {
        Decision::Allow
    } else {
        report.decision
    };
    Ok(adapter.emit_hook_output(name, decision, message.as_deref(), recovery.as_deref()))
}

fn policy_files(state: &Path, project: Option<&Path>) -> Result<(PolicyFiles, PolicyFiles)> {
    let global = PolicyFiles::read(state)?;
    let local = match project {
        Some(root) => {
            if !root.is_dir() {
                return Err(format!("Invalid project directory: {}", root.display()).into());
            }
            let dir = root.join(".scargate");
            if dir.try_exists()?
                && state.try_exists()?
                && fs::canonicalize(&dir)? == fs::canonicalize(state)?
            {
                return Err("Project and global policies refer to the same directory".into());
            }
            PolicyFiles::read(&dir)?
        }
        None => PolicyFiles::default(),
    };
    Ok((global, local))
}

fn combined(global: &PolicyFiles, local: &PolicyFiles) -> Result<Policy> {
    let mut policy = global.policy()?;
    let project = local.policy()?;
    policy.gates.extend(project.gates);
    policy.playbooks.extend(project.playbooks);
    policy.validate()?;
    Ok(policy)
}

fn compatibility(policy: &Policy, client: Client) -> Vec<String> {
    let caps = client.adapter().capabilities();
    let mut errors = Vec::new();
    for gate in &policy.gates {
        if let Err(e) = gate.validate_for(&caps) {
            errors.push(format!("{} gate {}: {e}", client.name(), gate.id));
        }
    }
    for book in &policy.playbooks {
        if let Err(e) = book.validate_for(&caps) {
            errors.push(format!("{} playbook {}: {e}", client.name(), book.id));
        }
    }
    errors
}

fn feedback(store: &Store, id: i64, label: Label, note: Option<&str>) -> Result<Value> {
    let item = store.get_intervention(id)?.ok_or("unknown intervention")?;
    let label = match label {
        Label::FalsePositive => FeedbackLabel::FalsePositive,
        Label::TruePositive => FeedbackLabel::TruePositive,
    };
    store.record_feedback(id, label, note)?;
    let a = gate_accounting(store, &item.gate_id, &item.gate_sha256, FP_WINDOW)?;
    Ok(
        json!({"gate_id":item.gate_id, "gate_sha256":item.gate_sha256,"interventions":a.interventions,
        "false_positives":a.false_positives,"true_positives":a.true_positives,"fp_rate":a.false_positive_rate()}),
    )
}

fn state_json(state: &Path, project: Option<&Path>, store: &Store) -> Result<Value> {
    let (global, local) = policy_files(state, project)?;
    let trust = project.map(|p| local.trust_status(store, p)).transpose()?;
    let global = global.policy()?;
    let local = local.policy()?;
    let mut gates = vec![];
    let mut playbooks = vec![];
    for (scope, policy) in [(Scope::Global, &global), (Scope::Project, &local)] {
        for gate in &policy.gates {
            let hash = gate.snapshot_sha256();
            let a = gate_accounting(store, &gate.id, &hash, FP_WINDOW)?;
            gates.push(json!({"id":gate.id,"scope":scope,"gate":gate,"sha256":hash,
                "accounting":a,"fp_rate":a.false_positive_rate()}));
        }
        let stats = playbook_stats_map(store, &policy.playbooks)?;
        for book in &policy.playbooks {
            let s = stats[&book.id];
            playbooks.push(
                json!({"id":book.id,"scope":scope,"playbook":book,"sha256":book.snapshot_sha256(),
                "stats":s,"score":s.score()}),
            );
        }
    }
    let recent = store.list_interventions(50)?;
    Ok(json!({
        "paused":store.is_paused()?, "project":project.map(std::path::absolute).transpose()?, "project_trust":trust,
        "global_gates":global.gates.len(), "global_playbooks":global.playbooks.len(),
        "project_gates":local.gates.len(), "project_playbooks":local.playbooks.len(),
        "gates":gates, "playbooks":playbooks, "recent_intervention_count":recent.len(),
        "recent_interventions":recent,
    }))
}

fn explain(store: &Store, id: i64) -> Result<Value> {
    let i = store.get_intervention(id)?.ok_or("unknown intervention")?;
    let audited = store.get_audited_event(i.event_id)?;
    let gate: Value = serde_json::from_str(&i.gate_snapshot_json)?;
    let book: Option<Value> = i
        .playbook_snapshot_json
        .as_deref()
        .map(serde_json::from_str)
        .transpose()?;
    Ok(
        json!({"id":id, "gate_id":i.gate_id, "gate_sha256":i.gate_sha256, "gate_snapshot":gate,
        "playbook_id":i.playbook_id,"playbook_sha256":i.playbook_sha256,"playbook_snapshot":book,
        "decision":i.decision,"outcome_kind":i.outcome_kind,"shadow":i.shadow,"elapsed_us":i.elapsed_us,
        "event_id":i.event_id,"created_at_ms":i.created_at_ms,
        "evidence_failure":audited.evidence_failure,"event":audited.event}),
    )
}

fn execute(cli: Cli, start: Instant) -> Result<ExitCode> {
    let home = env::home_dir().ok_or("cannot determine home directory")?;
    let state = cli
        .state_dir
        .or_else(|| {
            env::var_os("SCARGATE_HOME")
                .filter(|s| !s.is_empty())
                .map(PathBuf::from)
        })
        .unwrap_or_else(|| home.join(".scargate"));
    match cli.command {
        Action::Hook {
            client,
            event,
            mode,
            ..
        } => {
            let response = match hook(&state, client, &event, mode, start) {
                Ok(response) => response,
                Err(e) => HookOutput {
                    exit_code: if matches!(mode, Mode::Shadow) { 0 } else { 2 },
                    stderr: format!("[scargate:internal] {}", redact(&e.to_string())),
                    stdout: String::new(),
                },
            };
            if !response.stdout.is_empty() {
                println!("{}", response.stdout);
            }
            if !response.stderr.is_empty() {
                eprintln!("{}", response.stderr);
            }
            return Ok(ExitCode::from(response.exit_code as u8));
        }
        Action::Init {
            client,
            project,
            mode,
        } => {
            let scope = project.map_or(MountScope::Global, MountScope::Project);
            let report =
                client
                    .adapter()
                    .mount(&env::current_exe()?, &scope, mode.mount_mode(), &home)?;
            println!(
                "Mounted {} ({}) at {}",
                client.name(),
                report.mode.argument(),
                report.config_path.display()
            );
            if let Some(path) = report.backup_path {
                println!("Original config backed up at {}", path.display());
            }
            for warning in report.warnings {
                eprintln!("warning: {warning}");
            }
        }
        Action::Uninstall { client, project } => {
            let scope = project.map_or(MountScope::Global, MountScope::Project);
            let removed = client.adapter().uninstall(&scope, &home)?;
            let path = client.adapter().config_path(&scope, &home);
            println!(
                "{} {}",
                if removed {
                    "Removed managed hooks from"
                } else {
                    "No managed hooks at"
                },
                path.display()
            );
        }
        Action::Trust { project_dir } => {
            let root = fs::canonicalize(project_dir)?;
            let (global, local) = policy_files(&state, Some(&root))?;
            combined(&global, &local)?;
            let policy = local.policy()?;
            let d = local.approve(&open_store(&state)?, &root)?;
            println!(
                "Trusted {} ({} gates, {} playbooks)\nbundle_sha256={}",
                root.display(),
                policy.gates.len(),
                policy.playbooks.len(),
                d.bundle_sha256
            );
        }
        Action::Validate { project, client } => {
            let (global, local) = policy_files(&state, project.as_deref())?;
            let policy = combined(&global, &local)?;
            if policy
                .event_specs()
                .any(|spec| spec.kind == EventKind::PostToolFailure)
            {
                eprintln!(
                    "warning: kind = \"post_tool_failure\" is deprecated and matches only direct failure callbacks. \
                     Use kind = \"post_tool\", outcome = \"fail\" to include failures reported by PostToolUse. \
                     Review reset, release and exception rules before widening them."
                );
            }
            let mut incompatible = false;
            for c in clients(client) {
                for issue in compatibility(&policy, c) {
                    eprintln!(
                        "{}: {issue}",
                        if client.is_some() { "error" } else { "warning" }
                    );
                    incompatible = true;
                }
            }
            println!(
                "Validated {} gates and {} playbooks",
                policy.gates.len(),
                policy.playbooks.len()
            );
            if incompatible && client.is_some() {
                return Ok(ExitCode::FAILURE);
            }
        }
        Action::Status { project, json } => {
            let data = state_json(&state, project.as_deref(), &open_store(&state)?)?;
            if json {
                println!("{data}");
            } else {
                println!("Paused: {}\nGlobal: {} gates, {} playbooks\nProject: {} gates, {} playbooks (trust: {})\nRecent interventions: {}",
                    data["paused"],data["global_gates"],data["global_playbooks"],data["project_gates"],data["project_playbooks"],
                    data["project_trust"].as_str().unwrap_or("not selected"), data["recent_intervention_count"]);
                for gate in data["gates"].as_array().unwrap() {
                    let rate = gate["fp_rate"]
                        .as_f64()
                        .map(|n| format!("{:.1}%", n * 100.0))
                        .unwrap_or_else(|| "no labels".into());
                    println!("{}  false positives: {rate}", gate["id"]);
                }
            }
        }
        Action::Explain {
            intervention_id,
            json,
        } => {
            let data = explain(&open_store(&state)?, intervention_id)?;
            if json {
                println!("{data}");
            } else {
                println!("{}", serde_json::to_string_pretty(&data)?);
            }
        }
        Action::Feedback {
            intervention_id,
            label,
            note,
        } => println!(
            "{}",
            feedback(
                &open_store(&state)?,
                intervention_id,
                label,
                note.as_deref()
            )?
        ),
        Action::Pause | Action::Resume => {
            let paused = matches!(cli.command, Action::Pause);
            open_store(&state)?.set_paused(paused)?;
            println!("{}", if paused { "Paused" } else { "Resumed" });
        }
        Action::Doctor {
            client,
            project,
            json,
        } => {
            if !doctor::run(&home, &state, client, project.as_deref(), json)? {
                return Ok(ExitCode::FAILURE);
            }
        }
        Action::Ui { port, project } => ui::serve(&state, project.as_deref(), port)?,
        Action::InspectOptions { tool } => {
            let Some(options) = scar_core::operation::classified_options_for(&tool) else {
                return Err(format!("unknown tool for inspect-options: {tool}").into());
            };
            println!("{}", serde_json::to_string_pretty(&options)?);
        }
    }
    Ok(ExitCode::SUCCESS)
}

fn main() -> ExitCode {
    let start = Instant::now();
    match execute(Cli::parse(), start) {
        Ok(code) => code,
        Err(error) => {
            eprintln!("scar: {}", redact(&error.to_string()));
            ExitCode::FAILURE
        }
    }
}
