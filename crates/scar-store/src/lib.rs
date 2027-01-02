//! SQLite event storage, workspace trust and gate accounting.

#![forbid(unsafe_code)]

use std::path::PathBuf;

use thiserror::Error;

pub mod accounting;
pub mod db;
pub mod trust;
pub mod witness;
pub use db::Store;

#[derive(Debug, Error)]
pub enum StoreError {
    #[error(transparent)]
    Sql(#[from] rusqlite::Error),
    #[error(transparent)]
    Io(#[from] std::io::Error),
    #[error(transparent)]
    Json(#[from] serde_json::Error),
    #[error(transparent)]
    Validation(#[from] scar_core::schema::ValidationError),
    #[error("unsupported database schema version {0}")]
    SchemaVersion(i64),
    #[error("SQLite could not enable WAL (journal mode {0})")]
    JournalMode(String),
    #[error("evaluation and gate snapshot refer to different gates")]
    GateMismatch,
    #[error("symbolic links and reparse points are not allowed in policy directories: {0:?}")]
    Symlink(PathBuf),
    #[error("invalid policy path: {0:?}")]
    InvalidPath(PathBuf),
    #[error("policy file changed while reading: {0:?}")]
    FileChanged(PathBuf),
    #[error("invalid policy file {path:?}: {reason}")]
    Policy { path: PathBuf, reason: String },
}

#[cfg(test)]
mod fixtures {
    use scar_core::engine::{GateEvaluation, GateOutcome};
    use scar_core::matcher::RuntimeEvent;
    use scar_core::schema::{Decision, EventKind, Gate, Outcome, Playbook};
    use serde_json::{from_value, json};

    pub fn event(kind: EventKind) -> RuntimeEvent {
        RuntimeEvent {
            seq: 0,
            session_id: "s".into(),
            workspace_root: "/repo".into(),
            cwd: "/repo".into(),
            kind,
            invocation_id: None,
            outcome_source: None,
            stop_hook_active: false,
            is_background: false,
            tool: Some("shell".into()),
            additional_tools: vec![],
            raw_command: Some("git push".into()),
            dialect: Default::default(),
            parsed_shell: None,
            write_targets: vec![],
            target_classes: vec![],
            parse_ok: true,
            parse_error: None,
            outcome: Outcome::Unobserved,
            exit_code: None,
            signature: "shell:git:push".into(),
            exact_fingerprint: "digest".into(),
            output_text: None,
            workspace_witness: None,
            operations: None,
        }
    }

    pub fn gate(id: &str) -> Gate {
        from_value(json!({
            "id":id, "trigger":{"kind":"pre_tool","tool":"shell"},
            "condition":{"type":"match"}, "decision":"deny", "message":"run tests"
        }))
        .unwrap()
    }

    pub fn evaluation(gate: &Gate) -> GateEvaluation {
        GateEvaluation {
            gate_id: gate.id.clone(),
            decision: Decision::Deny,
            outcome: GateOutcome::Triggered,
            reason: None,
        }
    }

    pub fn book(id: &str) -> Playbook {
        from_value(json!({
            "id":id, "trigger":{"kind":"pre_tool","tool":"shell"}, "steps":["run checks"]
        }))
        .unwrap()
    }
}
