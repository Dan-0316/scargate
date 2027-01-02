//! One connection per hook. SQLite serializes writers across processes.

use std::borrow::Cow;
use std::path::Path;
use std::time::{Duration, Instant};

use chrono::Utc;
use rusqlite::{
    params, Connection, ErrorCode, FileControl, OptionalExtension, Row, TransactionBehavior,
    MAIN_DB,
};
use scar_core::engine::{EvidenceFailure, GateEvaluation, GateOutcome, HistoryNeed};
use scar_core::matcher::{canonical_tool, RuntimeEvent};
use scar_core::redact::{redact, redact_cow};
use scar_core::schema::{ClientId, Decision, EventKind, Gate, Outcome, Playbook, Policy};
use scar_core::shell::parse_shell_with_dialect;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::StoreError;

const BUSY_TIMEOUT: Duration = Duration::from_millis(15000);
const SCHEMA_VERSION: i64 = 2;
const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS schema_version(version INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL, workspace_root TEXT NOT NULL, seq INTEGER NOT NULL,
    client TEXT NOT NULL, kind TEXT NOT NULL, tool TEXT, signature TEXT NOT NULL,
    outcome TEXT NOT NULL, exit_code INTEGER, event_json TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL, UNIQUE(session_id, seq)
);
CREATE INDEX IF NOT EXISTS events_history ON events(session_id, workspace_root, seq);
CREATE INDEX IF NOT EXISTS events_signature ON events(session_id, workspace_root, kind, signature);
CREATE TABLE IF NOT EXISTS interventions (
    id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES events(id),
    session_id TEXT NOT NULL, workspace_root TEXT NOT NULL,
    gate_id TEXT NOT NULL, gate_sha256 TEXT NOT NULL, gate_snapshot_json TEXT NOT NULL,
    decision TEXT NOT NULL,
    outcome_kind TEXT NOT NULL CHECK(outcome_kind IN ('triggered','allowed_by_exception','parse_error')),
    playbook_id TEXT, playbook_sha256 TEXT, playbook_snapshot_json TEXT,
    elapsed_us INTEGER NOT NULL, created_at_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS interventions_event ON interventions(event_id);
CREATE INDEX IF NOT EXISTS interventions_gate ON interventions(gate_id, gate_sha256, created_at_ms);
CREATE INDEX IF NOT EXISTS interventions_book ON interventions(playbook_id, playbook_sha256, created_at_ms);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY, intervention_id INTEGER NOT NULL REFERENCES interventions(id),
    gate_id TEXT NOT NULL, gate_sha256 TEXT NOT NULL,
    label TEXT NOT NULL CHECK(label IN ('false_positive','true_positive')),
    note TEXT, created_at_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS feedback_intervention ON feedback(intervention_id, id);
CREATE TABLE IF NOT EXISTS trusted_projects (
    workspace_root TEXT PRIMARY KEY, bundle_sha256 TEXT NOT NULL,
    fast_fingerprint TEXT NOT NULL, trusted_at_ms INTEGER NOT NULL, policy_json TEXT
);
CREATE TABLE IF NOT EXISTS control_state (
    key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at_ms INTEGER NOT NULL
);
INSERT INTO schema_version(version) SELECT 1 WHERE NOT EXISTS(SELECT 1 FROM schema_version);";

pub struct Store {
    pub(crate) conn: Connection,
}

#[derive(Debug, Clone, Copy)]
pub struct InterventionInput<'a> {
    pub gate: &'a Gate,
    pub evaluation: &'a GateEvaluation,
    pub playbook: Option<&'a Playbook>,
    pub elapsed_us: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct RecordedEvent {
    pub event_id: i64,
    pub seq: u64,
    pub intervention_id: Option<i64>,
}

#[derive(Debug, Default)]
pub struct HistoryWindow {
    pub decoded_bytes: usize,
    pub events: Vec<RuntimeEvent>,
    pub history_truncated: bool,
}

// Keep the evaluated cause in the audit JSON, separate from the hashed policy.
// RuntimeEvent readers ignore this extra key when loading historical evidence.
#[derive(Serialize)]
struct AuditedEvent<'a> {
    #[serde(flatten)]
    event: &'a RuntimeEvent,
    #[serde(skip_serializing_if = "Option::is_none")]
    evidence_failure: Option<&'a EvidenceFailure>,
}

/// Owned audit record deserialized from `events.event_json` for inspection (`scar explain`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AuditedEventRecord {
    #[serde(flatten)]
    pub event: RuntimeEvent,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub evidence_failure: Option<EvidenceFailure>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Intervention {
    pub id: i64,
    pub event_id: i64,
    pub session_id: String,
    pub workspace_root: String,
    pub gate_id: String,
    pub gate_sha256: String,
    pub gate_snapshot_json: String,
    pub decision: String,
    pub shadow: bool,
    pub outcome_kind: String,
    pub playbook_id: Option<String>,
    pub playbook_sha256: Option<String>,
    pub playbook_snapshot_json: Option<String>,
    pub elapsed_us: u64,
    pub created_at_ms: i64,
}

impl Intervention {
    fn read(row: &Row<'_>) -> rusqlite::Result<Self> {
        Ok(Self {
            id: row.get("id")?,
            event_id: row.get("event_id")?,
            session_id: row.get("session_id")?,
            workspace_root: row.get("workspace_root")?,
            gate_id: row.get("gate_id")?,
            gate_sha256: row.get("gate_sha256")?,
            gate_snapshot_json: row.get("gate_snapshot_json")?,
            decision: row.get("decision")?,
            shadow: row.get("shadow")?,
            outcome_kind: row.get("outcome_kind")?,
            playbook_id: row.get("playbook_id")?,
            playbook_sha256: row.get("playbook_sha256")?,
            playbook_snapshot_json: row.get("playbook_snapshot_json")?,
            elapsed_us: row.get("elapsed_us")?,
            created_at_ms: row.get("created_at_ms")?,
        })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FeedbackLabel {
    FalsePositive,
    TruePositive,
}

pub(crate) fn now_ms() -> i64 {
    Utc::now().timestamp_millis()
}

fn tag(value: impl Serialize) -> String {
    serde_json::to_value(value)
        .expect("enum tag")
        .as_str()
        .expect("unit variant")
        .into()
}

fn scrub_string(text: &mut String) -> bool {
    if let Cow::Owned(clean) = redact_cow(text) {
        if clean != *text {
            *text = clean;
            return true;
        }
    }
    false
}

/// Redact decoded values before JSON escaping. Never edit the serialized
/// document with a regex, which could consume quotes or split an escape.
pub(crate) fn sanitized_snapshot(snapshot: &impl Serialize) -> Result<(String, bool), StoreError> {
    fn scrub(value: &mut Value, changed: &mut bool) {
        match value {
            Value::String(text) => *changed |= scrub_string(text),
            Value::Array(items) => items.iter_mut().for_each(|v| scrub(v, changed)),
            Value::Object(fields) => fields.values_mut().for_each(|v| scrub(v, changed)),
            _ => {}
        }
    }
    let mut value = serde_json::to_value(snapshot)?;
    let mut changed = false;
    scrub(&mut value, &mut changed);
    let json = if changed {
        serde_json::to_string(&value)?
    } else {
        serde_json::to_string(snapshot)?
    };
    Ok((json, changed))
}

fn sanitized_event(event: &RuntimeEvent) -> RuntimeEvent {
    let mut clean = event.clone();
    for text in [
        &mut clean.raw_command,
        &mut clean.output_text,
        &mut clean.parse_error,
        &mut clean.tool,
        &mut clean.invocation_id,
        &mut clean.outcome_source,
    ]
    .into_iter()
    .flatten()
    {
        scrub_string(text);
    }
    scrub_string(&mut clean.signature);
    scrub_string(&mut clean.exact_fingerprint);
    for path in &mut clean.write_targets {
        scrub_string(path);
    }
    if let Some(parsed) = &mut clean.parsed_shell {
        // A credential may span several argv entries. Never persist the original
        // tokens beside a sanitized command. Keep the original safety flags.
        let raw_changed = clean.raw_command != event.raw_command;
        let orig_segments = event
            .parsed_shell
            .as_ref()
            .map(|p| p.segments.as_slice())
            .unwrap_or(&[]);
        if raw_changed {
            let mut segments =
                parse_shell_with_dialect(clean.raw_command.as_deref().unwrap(), parsed.dialect)
                    .segments;
            let same_count = segments.len() == parsed.segments.len();
            for (i, segment) in segments.iter_mut().enumerate() {
                segment.status_attributable &= same_count && parsed.segments[i].status_attributable;
            }
            parsed.segments = segments;
        }
        if let Some(ops) = &mut clean.operations {
            scar_core::operation::degrade_after_redaction(
                ops,
                orig_segments,
                &parsed.segments,
                raw_changed,
                &mut |text| {
                    scrub_string(text);
                },
            );
        }
        scrub_string(&mut parsed.primary_signature);
        if let Some(error) = &mut parsed.parse_error {
            scrub_string(error);
        }
        for segment in &mut parsed.segments {
            scrub_string(&mut segment.program);
            if event.raw_command.is_none()
                && [&segment.raw_tokens, &segment.args].iter().any(|parts| {
                    let joined = parts.join(" ");
                    redact_cow(&joined) != joined
                })
            {
                segment.raw_tokens.clear();
                segment.args = vec!["[REDACTED]".into()];
            }
            for arg in segment
                .args
                .iter_mut()
                .chain(&mut segment.raw_tokens)
                .chain(&mut segment.write_targets)
            {
                scrub_string(arg);
            }
            for redirect in &mut segment.redirections {
                scrub_string(&mut redirect.target);
            }
        }
    }
    clean
}

impl Store {
    pub fn open(db_path: &Path) -> Result<Self, StoreError> {
        Self::initialize(Connection::open(db_path)?, false)
    }

    pub fn open_in_memory() -> Result<Self, StoreError> {
        Self::initialize(Connection::open_in_memory()?, true)
    }

    fn initialize(mut conn: Connection, memory: bool) -> Result<Self, StoreError> {
        conn.busy_timeout(BUSY_TIMEOUT)?;
        if !memory {
            // Keep WAL sidecars between short-lived hook processes.
            conn.file_control(Some(MAIN_DB), FileControl::PersistWal(&mut 1))?;
        }
        // WAL and user_version persist. Connection settings must be applied on every open.
        match conn.pragma_query_one::<i64>(None, "user_version")? {
            SCHEMA_VERSION => {}
            0 | 1 => Self::migrate(&mut conn, memory)?,
            other => return Err(StoreError::SchemaVersion(other)),
        }
        conn.execute_batch("PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON;")?;
        Ok(Self { conn })
    }

    fn migrate(conn: &mut Connection, memory: bool) -> Result<(), StoreError> {
        // On simultaneous first opens, a journal-mode upgrade can return BUSY
        // without invoking SQLite's busy handler.
        let start = Instant::now();
        let mode: String = loop {
            match conn.query_row("PRAGMA journal_mode=WAL", [], |r| r.get(0)) {
                Err(e)
                    if e.sqlite_error_code() == Some(ErrorCode::DatabaseBusy)
                        && start.elapsed() < BUSY_TIMEOUT =>
                {
                    std::thread::sleep(Duration::from_millis(10))
                }
                result => break result?,
            }
        };
        if !memory && mode != "wal" {
            return Err(StoreError::JournalMode(mode));
        }
        let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        // Legacy v1 and v2 files both have user_version=0. Inspect the ledger
        // under the write lock, after any concurrent first opener has finished.
        tx.execute_batch(SCHEMA)?;
        match tx.query_row("SELECT MAX(version) FROM schema_version", [], |r| {
            r.get::<_, i64>(0)
        })? {
            1 => tx.execute_batch(
                "ALTER TABLE interventions ADD COLUMN shadow INTEGER NOT NULL DEFAULT 0;
                 UPDATE schema_version SET version=2 WHERE version=1;",
            )?,
            SCHEMA_VERSION => {}
            other => return Err(StoreError::SchemaVersion(other)),
        }
        tx.pragma_update(None, "user_version", SCHEMA_VERSION)?;
        tx.commit()?;
        Ok(())
    }

    pub fn record_event_and_intervention(
        &mut self,
        client: ClientId,
        event: &RuntimeEvent,
        intervention: Option<InterventionInput<'_>>,
    ) -> Result<RecordedEvent, StoreError> {
        self.record_hook(client, event, intervention, false)
    }

    pub fn record_hook(
        &mut self,
        client: ClientId,
        event: &RuntimeEvent,
        intervention: Option<InterventionInput<'_>>,
        shadow: bool,
    ) -> Result<RecordedEvent, StoreError> {
        let mut event = sanitized_event(event);
        // Keep hashing and policy redaction outside the serialized write transaction.
        let gate = intervention.map(|i| i.gate);
        let book = intervention
            .filter(|i| matches!(i.evaluation.outcome, GateOutcome::Triggered))
            .and_then(|i| i.playbook);
        let gate_json = gate
            .map(sanitized_snapshot)
            .transpose()?
            .map(|(json, _)| json);
        let book_json = book
            .map(sanitized_snapshot)
            .transpose()?
            .map(|(json, _)| json);
        let gate_sha256 = gate.map(Gate::snapshot_sha256);
        let book_sha256 = book.map(Playbook::snapshot_sha256);
        if let Some(input) = intervention {
            if input.gate.id != input.evaluation.gate_id {
                return Err(StoreError::GateMismatch);
            }
            if !shadow
                && event.kind == EventKind::PreTool
                && input.evaluation.decision == Decision::Deny
            {
                event.outcome = Outcome::Blocked;
            }
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let now = now_ms();
        event.seq = tx.query_row(
            "SELECT COALESCE(MAX(seq),0)+1 FROM events WHERE session_id=?1",
            [&event.session_id],
            |r| r.get(0),
        )?;
        let event_json = serde_json::to_string(&AuditedEvent {
            event: &event,
            evidence_failure: intervention.and_then(|input| input.evaluation.reason.as_ref()),
        })?;
        let event_id = tx.prepare_cached(
            "INSERT INTO events(session_id,workspace_root,seq,client,kind,tool,signature,outcome,exit_code,event_json,created_at_ms)
             VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11)")?.insert(params![
            event.session_id, event.workspace_root, event.seq, tag(client), tag(event.kind),
            event.tool.as_deref().map(canonical_tool), event.signature, tag(event.outcome), event.exit_code, event_json, now
        ])?;
        let intervention_id = if let Some(input) = intervention {
            let InterventionInput {
                gate,
                evaluation,
                elapsed_us,
                ..
            } = input;
            let kind = match evaluation.outcome {
                GateOutcome::Triggered => "triggered",
                GateOutcome::AllowedByException { .. } => "allowed_by_exception",
                GateOutcome::ParseError { .. } => "parse_error",
            };
            Some(tx.prepare_cached(
                "INSERT INTO interventions(event_id,session_id,workspace_root,gate_id,gate_sha256,
                  gate_snapshot_json,decision,outcome_kind,playbook_id,playbook_sha256,
                  playbook_snapshot_json,elapsed_us,created_at_ms,shadow)
                 VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14)")?.insert(params![
                event_id, event.session_id, event.workspace_root, gate.id, gate_sha256,
                gate_json, tag(evaluation.decision), kind,
                book.map(|b| &b.id), book_sha256, book_json, elapsed_us, now, shadow
            ])?)
        } else {
            None
        };
        tx.commit()?;
        Ok(RecordedEvent {
            event_id,
            seq: event.seq,
            intervention_id,
        })
    }

    pub fn load_recent_history(
        &self,
        session_id: &str,
        workspace_root: &str,
        limit: usize,
    ) -> Result<Vec<RuntimeEvent>, StoreError> {
        let mut stmt = self.conn.prepare_cached(
            "SELECT event_json FROM events WHERE session_id=?1 AND workspace_root=?2
             ORDER BY seq DESC LIMIT ?3",
        )?;
        let mut history = stmt
            .query_and_then(params![session_id, workspace_root, limit], |row| {
                let val = row.get_ref(0)?;
                let json = val.as_str().map_err(|e| {
                    rusqlite::Error::FromSqlConversionFailure(0, val.data_type(), Box::new(e))
                })?;
                Ok::<_, StoreError>(serde_json::from_str(json)?)
            })?
            .collect::<Result<Vec<_>, _>>()?;
        history.reverse();
        Ok(history)
    }

    /// Limit first. Filtering must not pull older evidence back into the window.
    pub fn load_policy_history(
        &self,
        session_id: &str,
        workspace_root: &str,
        limit: usize,
        policy: &Policy,
    ) -> Result<Vec<RuntimeEvent>, StoreError> {
        Ok(self
            .load_policy_history_window(session_id, workspace_root, limit, policy)?
            .events)
    }

    /// Post-only requirements cannot use any credential if neither result transport
    /// is present. All other conditions retain the full policy-filtered window.
    pub fn load_hook_history(
        &self,
        session_id: &str,
        workspace_root: &str,
        limit: usize,
        policy: &Policy,
        need: HistoryNeed,
        probe_finished: impl FnOnce(),
    ) -> Result<HistoryWindow, StoreError> {
        match need {
            HistoryNeed::None => return Ok(HistoryWindow::default()),
            HistoryNeed::Full => {
                return self.load_policy_history_window(session_id, workspace_root, limit, policy)
            }
            HistoryNeed::PostResults => {}
        }

        // Pin both reads to one deferred snapshot. No witness sampling or write
        // transaction is allowed until it is released.
        let snapshot = self.conn.unchecked_transaction()?;
        // Newest results are common. Stop at the first candidate, without
        // fetching its JSON, and let the normal reader compute the cutoff.
        let has_candidate = snapshot.query_row(
            "SELECT EXISTS(
                SELECT 1 FROM (
                    SELECT kind, outcome FROM events WHERE session_id=?1 AND workspace_root=?2
                    ORDER BY seq DESC LIMIT ?3
                ) WHERE outcome!='blocked' AND kind IN ('post_tool','post_tool_failure')
             )",
            params![session_id, workspace_root, limit],
            |row| row.get::<_, bool>(0),
        )?;
        // A pre-tool baseline still affects sampling. The ledger stores that flag
        // only in JSON. Inspect it only on a miss, and propagate malformed JSON.
        let (truncated, pre_baseline) = if has_candidate {
            (false, false)
        } else {
            snapshot.query_row(
                "WITH cutoff AS MATERIALIZED (
                    SELECT seq FROM events WHERE session_id=?1 AND workspace_root=?2
                    ORDER BY seq DESC LIMIT 1 OFFSET ?3
                 )
                 SELECT EXISTS(SELECT 1 FROM cutoff), EXISTS(
                    SELECT 1 FROM events WHERE session_id=?1 AND workspace_root=?2
                      AND seq>COALESCE((SELECT seq FROM cutoff),-1)
                      AND kind='pre_tool' AND outcome!='blocked' AND (
                          json_type(event_json, '$.workspace_witness') IS NOT NULL
                          OR json_type(event_json, '$.parsed_shell') IS NULL)
                 )",
                params![session_id, workspace_root, limit],
                |row| Ok((row.get::<_, bool>(0)?, row.get::<_, bool>(1)?)),
            )?
        };
        probe_finished();
        let window = if has_candidate || pre_baseline {
            self.load_policy_history_window(session_id, workspace_root, limit, policy)?
        } else {
            HistoryWindow {
                history_truncated: truncated,
                ..HistoryWindow::default()
            }
        };
        snapshot.commit()?;
        Ok(window)
    }

    pub fn load_policy_history_window(
        &self,
        session_id: &str,
        workspace_root: &str,
        limit: usize,
        policy: &Policy,
    ) -> Result<HistoryWindow, StoreError> {
        let filter = serde_json::to_string(&policy.history_filter())?;
        // Seek the first excluded sequence in the covering index. The range above it
        // is bounded before filtering and already ordered, without sorting event JSON.
        // The cutoff row signals truncation even if no candidates survive the filter.
        let mut stmt = self.conn.prepare_cached(
            "WITH cutoff AS MATERIALIZED (
                SELECT seq FROM events WHERE session_id=?1 AND workspace_root=?2
                ORDER BY seq DESC LIMIT 1 OFFSET ?3
             ), wanted(kind, tool) AS MATERIALIZED (
                SELECT DISTINCT value ->> 0, value ->> 1 FROM json_each(?4)
             )
             SELECT seq, event_json FROM events AS recent
             WHERE session_id=?1 AND workspace_root=?2 AND seq>COALESCE((SELECT seq FROM cutoff),-1)
               AND outcome!='blocked' AND EXISTS (
                 SELECT 1 FROM wanted WHERE wanted.kind=recent.kind AND (
                     wanted.tool IS NULL OR wanted.tool=recent.tool
                     OR instr(recent.event_json, '\"additional_tools\"')>0
                 )
             )
             UNION ALL SELECT seq, NULL FROM cutoff ORDER BY seq ASC",
        )?;
        let mut rows = stmt.query(params![session_id, workspace_root, limit, filter])?;
        let mut events = Vec::new();
        let mut decoded_bytes = 0;
        let mut history_truncated = false;
        while let Some(row) = rows.next()? {
            let val = row.get_ref(1)?;
            if let Some(json) = val.as_str_or_null().map_err(|e| {
                rusqlite::Error::FromSqlConversionFailure(1, val.data_type(), Box::new(e))
            })? {
                decoded_bytes += json.len();
                events.push(serde_json::from_str(json)?);
            } else {
                history_truncated = true;
            }
        }
        Ok(HistoryWindow {
            decoded_bytes,
            events,
            history_truncated,
        })
    }

    pub fn get_event(&self, id: i64) -> Result<RuntimeEvent, StoreError> {
        let mut stmt = self
            .conn
            .prepare_cached("SELECT event_json FROM events WHERE id=?1")?;
        let mut rows = stmt.query([id])?;
        let row = rows.next()?.ok_or(rusqlite::Error::QueryReturnedNoRows)?;
        let val = row.get_ref(0)?;
        let json = val.as_str().map_err(|e| {
            rusqlite::Error::FromSqlConversionFailure(0, val.data_type(), Box::new(e))
        })?;
        Ok(serde_json::from_str(json)?)
    }

    pub fn get_audited_event(&self, id: i64) -> Result<AuditedEventRecord, StoreError> {
        let mut stmt = self
            .conn
            .prepare_cached("SELECT event_json FROM events WHERE id=?1")?;
        let mut rows = stmt.query([id])?;
        let row = rows.next()?.ok_or(rusqlite::Error::QueryReturnedNoRows)?;
        let val = row.get_ref(0)?;
        let json = val.as_str().map_err(|e| {
            rusqlite::Error::FromSqlConversionFailure(0, val.data_type(), Box::new(e))
        })?;
        Ok(serde_json::from_str(json)?)
    }

    pub fn get_intervention(&self, id: i64) -> Result<Option<Intervention>, StoreError> {
        Ok(self
            .conn
            .query_row(
                "SELECT * FROM interventions WHERE id=?1",
                [id],
                Intervention::read,
            )
            .optional()?)
    }

    pub fn list_interventions(&self, limit: usize) -> Result<Vec<Intervention>, StoreError> {
        let mut stmt = self
            .conn
            .prepare_cached("SELECT * FROM interventions ORDER BY id DESC LIMIT ?1")?;
        let rows = stmt.query_map([limit], Intervention::read)?;
        Ok(rows.collect::<Result<_, _>>()?)
    }

    pub fn record_feedback(
        &self,
        intervention_id: i64,
        label: FeedbackLabel,
        note: Option<&str>,
    ) -> Result<i64, StoreError> {
        Ok(self.conn.query_row(
            "INSERT INTO feedback(intervention_id,gate_id,gate_sha256,label,note,created_at_ms)
             SELECT id, gate_id, gate_sha256, ?2, ?3, ?4 FROM interventions WHERE id=?1 RETURNING id",
            params![intervention_id,tag(label),note.map(redact),now_ms()], |r| r.get(0))?)
    }

    pub fn is_paused(&self) -> Result<bool, StoreError> {
        Ok(self.conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM control_state WHERE key='paused' AND value='1')",
            [],
            |r| r.get(0),
        )?)
    }

    pub fn set_paused(&self, paused: bool) -> Result<(), StoreError> {
        self.conn.execute(
            "INSERT INTO control_state(key,value,updated_at_ms) VALUES('paused',?1,?2)
             ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at_ms=excluded.updated_at_ms",
             params![if paused { "1" } else { "0" }, now_ms()])?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use std::collections::HashSet;
    use std::sync::{Arc, Barrier};
    use std::thread;

    use tempfile::tempdir;

    use super::*;
    use crate::fixtures::*;

    #[test]
    fn wal_concurrent_writers_keep_every_session_sequence_and_intervention() {
        const THREADS: usize = 16;
        const PER_THREAD: usize = 64;
        const TOTAL: usize = THREADS * PER_THREAD;
        let tmp = tempdir().unwrap();
        let db = tmp.path().join("state.db");
        let barrier = Arc::new(Barrier::new(THREADS));
        let workers: Vec<_> = (0..THREADS)
            .map(|worker| {
                let db = db.clone();
                let start = Arc::clone(&barrier);
                thread::spawn(move || -> Result<Vec<u64>, StoreError> {
                    let gate = gate("guard");
                    let evaluation = evaluation(&gate);
                    let input = InterventionInput {
                        gate: &gate,
                        evaluation: &evaluation,
                        playbook: None,
                        elapsed_us: 4,
                    };
                    let mut e = event(EventKind::PreTool);
                    start.wait();
                    let mut store = Store::open(&db)?;
                    let mut seqs = Vec::new();
                    for i in 0..PER_THREAD {
                        e.signature = format!("worker-{worker}-{i}");
                        let recorded = store.record_event_and_intervention(
                            ClientId::Codex,
                            &e,
                            Some(input),
                        )?;
                        assert!(recorded.intervention_id.is_some());
                        seqs.push(recorded.seq);
                    }
                    assert!(seqs.windows(2).all(|s| s[0] < s[1]));
                    Ok(seqs)
                })
            })
            .collect();
        let mut seqs: Vec<_> = workers
            .into_iter()
            .flat_map(|w| w.join().unwrap().unwrap())
            .collect();
        seqs.sort_unstable();
        assert!(seqs.iter().copied().eq(1..=TOTAL as u64));
        let store = Store::open(&db).unwrap();
        let events = store.load_recent_history("s", "/repo", TOTAL + 1).unwrap();
        assert!(events.iter().map(|e| e.seq).eq(1..=TOTAL as u64));
        assert_eq!(
            events
                .iter()
                .map(|e| &e.signature)
                .collect::<HashSet<_>>()
                .len(),
            TOTAL
        );
        assert!(events.iter().all(|e| e.outcome == Outcome::Blocked));
        let ids: usize = store.conn.query_row(
            "SELECT COUNT(DISTINCT event_id) FROM interventions JOIN events ON event_id=events.id", [], |r| r.get(0)
        ).unwrap();
        assert_eq!(ids, TOTAL);
        let check: String = store
            .conn
            .query_row("PRAGMA integrity_check", [], |r| r.get(0))
            .unwrap();
        assert_eq!(check, "ok");
    }

    #[test]
    fn disk_pragmas_schema_and_pause_survive_reopening() {
        let tmp = tempdir().unwrap();
        let file = tmp.path().join("state.db");
        {
            let store = Store::open(&file).unwrap();
            let db = &store.conn;
            assert_eq!(
                db.pragma_query_one::<String>(None, "journal_mode").unwrap(),
                "wal"
            );
            for (name, value) in [
                ("busy_timeout", BUSY_TIMEOUT.as_millis() as i32),
                ("user_version", 2),
                ("foreign_keys", 1),
                ("synchronous", 1),
            ] {
                assert_eq!(db.pragma_query_one::<i32>(None, name).unwrap(), value);
            }
            assert!(!store.is_paused().unwrap());
            store.set_paused(true).unwrap();
        }
        assert!(tmp.path().join("state.db-wal").is_file());
        assert!(tmp.path().join("state.db-shm").is_file());
        let store = Store::open(&file).unwrap();
        for (key, value) in [
            ("busy_timeout", BUSY_TIMEOUT.as_millis() as i32),
            ("synchronous", 1),
            ("foreign_keys", 1),
        ] {
            assert_eq!(
                store.conn.pragma_query_one::<i32>(None, key).unwrap(),
                value
            );
        }
        assert!(store.is_paused().unwrap());
        store.set_paused(false).unwrap();
        assert!(!store.is_paused().unwrap());
        assert_eq!(
            store
                .conn
                .query_row("SELECT COUNT(*) FROM schema_version", [], |r| r
                    .get::<_, i32>(0))
                .unwrap(),
            1
        );
        assert!(store
            .record_feedback(99, FeedbackLabel::TruePositive, None)
            .is_err());
    }

    #[test]
    fn legacy_v2_is_stamped_once_and_future_versions_are_refused() {
        let tmp = tempdir().unwrap();
        let file = tmp.path().join("state.db");
        let old = Store::open(&file).unwrap();
        old.set_paused(true).unwrap();
        old.conn.pragma_update(None, "user_version", 0).unwrap();
        drop(old);
        let current = Store::open(&file).unwrap();
        assert!(current.is_paused().unwrap());
        assert_eq!(
            current
                .conn
                .pragma_query_one::<i64>(None, "user_version")
                .unwrap(),
            2
        );
        current.conn.pragma_update(None, "user_version", 3).unwrap();
        drop(current);
        assert!(matches!(
            Store::open(&file),
            Err(StoreError::SchemaVersion(3))
        ));
    }

    #[test]
    fn failed_intervention_rolls_back_the_event_and_its_sequence() {
        let mut store = Store::open_in_memory().unwrap();
        let e = event(EventKind::PreTool);
        let g = gate("guard");
        let input = InterventionInput {
            gate: &g,
            evaluation: &evaluation(&g),
            playbook: None,
            elapsed_us: u64::MAX,
        };
        assert!(store
            .record_event_and_intervention(ClientId::Claude, &e, Some(input))
            .is_err());
        assert!(store
            .load_recent_history("s", "/repo", 10)
            .unwrap()
            .is_empty());
        assert!(store.list_interventions(10).unwrap().is_empty());
        let next = store
            .record_event_and_intervention(ClientId::Claude, &e, None)
            .unwrap();
        assert_eq!(next.seq, 1);
        assert!(next.intervention_id.is_none());
    }

    #[test]
    fn indexed_history_is_session_sequenced_and_workspace_filtered() {
        let mut store = Store::open_in_memory().unwrap();
        for (session, root, expected) in [
            ("s", "/repo", 1),
            ("s", "/else", 2),
            ("t", "/repo", 1),
            ("s", "/repo", 3),
            ("s", "/repo", 4),
        ] {
            let mut e = event(EventKind::PreTool);
            e.seq = 77;
            e.session_id = session.into();
            e.workspace_root = root.into();
            assert_eq!(
                store
                    .record_event_and_intervention(ClientId::Claude, &e, None)
                    .unwrap()
                    .seq,
                expected
            );
        }
        let history = store.load_recent_history("s", "/repo", 2).unwrap();
        assert_eq!(history.iter().map(|e| e.seq).collect::<Vec<_>>(), [3, 4]);
        assert!(store
            .load_recent_history("s", "/repo", 0)
            .unwrap()
            .is_empty());
        let plan: String = store.conn.query_row(
            "EXPLAIN QUERY PLAN SELECT event_json FROM events WHERE session_id='s' AND workspace_root='/repo' ORDER BY seq DESC LIMIT 2",
            [], |r| r.get(3)).unwrap();
        assert!(plan.contains("events_history"), "{plan}");
    }

    #[test]
    fn only_enforced_pre_tool_denials_overwrite_the_observed_outcome() {
        let mut store = Store::open_in_memory().unwrap();
        let g = gate("audit");
        for (kind, observed) in [
            (EventKind::PreTool, Outcome::Unobserved),
            (EventKind::PostTool, Outcome::Ok),
            (EventKind::PostTool, Outcome::Fail),
            (EventKind::PostTool, Outcome::Unobserved),
            (EventKind::PostToolFailure, Outcome::Fail),
        ] {
            for decision in [Decision::Deny, Decision::Ask] {
                for shadow in [false, true] {
                    let mut e = event(kind);
                    e.outcome = observed;
                    let mut action = evaluation(&g);
                    action.decision = decision;
                    let input = InterventionInput {
                        gate: &g,
                        evaluation: &action,
                        playbook: None,
                        elapsed_us: 1,
                    };
                    let row = store
                        .record_hook(ClientId::Claude, &e, Some(input), shadow)
                        .unwrap();
                    let expected =
                        if kind == EventKind::PreTool && !shadow && decision == Decision::Deny {
                            Outcome::Blocked
                        } else {
                            observed
                        };
                    let (column,action):(String,String)=store.conn.query_row(
                        "SELECT outcome,decision FROM events JOIN interventions ON events.id=event_id WHERE events.id=?1",
                        [row.event_id], |r|Ok((r.get(0)?,r.get(1)?))).unwrap();
                    assert_eq!(column, tag(expected), "{kind:?}, {decision:?}, {shadow}");
                    assert_eq!(action, tag(decision));
                    assert_eq!(store.get_event(row.event_id).unwrap().outcome, expected);
                }
            }
        }
    }

    #[test]
    fn policy_history_window_preserves_lifecycle_pairs_and_counts_filtered_rows() {
        use scar_core::engine::evaluate_policy;
        use scar_core::schema::ClientCapabilities;
        use serde_json::json;
        let mut store = Store::open_in_memory().unwrap();
        let caps = ClientCapabilities {
            client: ClientId::Claude,
            pre_ask: true,
            post_outcome: true,
            post_exit_code: false,
            post_stderr: true,
            post_tool_failure: true,
        };
        for (kind, tool, id, raw, outcome) in [
            (
                EventKind::PostTool,
                "shell",
                "fail",
                "pytest",
                Outcome::Fail,
            ),
            (
                EventKind::PreTool,
                "shell",
                "t1",
                "pytest",
                Outcome::Unobserved,
            ),
            (EventKind::PreTool, "edit", "e1", "", Outcome::Unobserved),
            (EventKind::PostToolFailure, "edit", "e1", "", Outcome::Fail),
            (EventKind::PostTool, "shell", "t1", "pytest", Outcome::Ok),
        ] {
            let mut e = event(kind);
            e.tool = Some(tool.into());
            e.invocation_id = Some(id.into());
            e.raw_command = (!raw.is_empty()).then(|| raw.into());
            if tool == "edit" {
                e.write_targets.push("src/lib.py".into());
            }
            e.outcome = outcome;
            store
                .record_event_and_intervention(ClientId::Claude, &e, None)
                .unwrap();
        }
        let check =
            json!({"kind":"post_tool","tool":"shell","outcome":"ok","command_regex":"^pytest"});
        let write = json!({"kind":"pre_tool","effect":"workspace_write"});
        let edit = json!({"kind":"pre_tool","tool":"edit"});
        let history = store.load_recent_history("s", "/repo", 500).unwrap();
        let current = event(EventKind::PreTool);
        for condition in [
            json!({"type":"require_latest","event":check,"invalidate_on":edit}),
            json!({"type":"require_prior","event":check,"invalidate_on":write}),
            json!({"type":"forbid_until","arm_event":edit,"release_event":check}),
            json!({"type":"count","event":{"kind":"post_tool","tool":"shell","outcome":"fail"},
                "threshold":1,"reset_event":write}),
        ] {
            let mut g = gate("release");
            g.condition = serde_json::from_value(condition.clone()).unwrap();
            let policy = Policy {
                gates: vec![g],
                playbooks: vec![],
            };
            let window = store
                .load_policy_history_window("s", "/repo", 5, &policy)
                .unwrap();
            assert!(!window.history_truncated);
            let full = evaluate_policy(&policy, &caps, &current, &history, None);
            assert_eq!(full.decision, Decision::Deny, "{condition}");
            assert_eq!(
                evaluate_policy(&policy, &caps, &current, &window.events, None),
                full,
                "{condition}"
            );
        }
        let mut g = gate("release");
        g.condition = serde_json::from_value(
            json!({"type":"require_latest","event":check,"invalidate_on":write}),
        )
        .unwrap();
        let policy = Policy {
            gates: vec![g],
            playbooks: vec![],
        };
        for _ in 5..500 {
            store
                .record_event_and_intervention(ClientId::Claude, &event(EventKind::Stop), None)
                .unwrap();
        }
        let window = store
            .load_policy_history_window("s", "/repo", 500, &policy)
            .unwrap();
        assert!(!window.history_truncated);
        assert_eq!(window.events.first().unwrap().seq, 1);
        store
            .record_event_and_intervention(ClientId::Claude, &event(EventKind::Stop), None)
            .unwrap();
        let window = store
            .load_policy_history_window("s", "/repo", 500, &policy)
            .unwrap();
        assert!(window.history_truncated);
        assert_eq!(window.events.first().unwrap().seq, 2);
        let empty = store
            .load_policy_history_window("s", "/repo", 1, &policy)
            .unwrap();
        assert!(empty.history_truncated && empty.events.is_empty());
    }

    #[test]
    fn sql_history_includes_every_matching_post_result_and_keeps_transport_kinds() {
        use scar_core::matcher::matches_event_spec;
        use scar_core::schema::{EventSpec, TriState};
        use serde_json::json;
        let mut store = Store::open_in_memory().unwrap();
        for (kind, outcome, raw) in [
            (EventKind::PostToolFailure, Outcome::Fail, "pytest"),
            (EventKind::PostTool, Outcome::Fail, "pytest | tail -5"),
            (EventKind::PostTool, Outcome::Ok, "pytest"),
            (EventKind::PostTool, Outcome::Unobserved, "pytest"),
        ] {
            let mut row = event(kind);
            row.outcome = outcome;
            row.raw_command = Some(raw.into());
            store
                .record_event_and_intervention(ClientId::Claude, &row, None)
                .unwrap();
        }
        let all = store.load_recent_history("s", "/repo", 500).unwrap();
        assert_eq!(all[0].kind, EventKind::PostToolFailure);
        assert_eq!(all[1].kind, EventKind::PostTool);
        let kinds: String = store
            .conn
            .query_row(
                "SELECT group_concat(kind, ',' ORDER BY seq) FROM events",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(kinds, "post_tool_failure,post_tool,post_tool,post_tool");
        for (raw, expected) in [
            (
                json!({"kind":"post_tool","tool":"Bash","command_regex":"^pytest","outcome":"fail"}),
                vec![1, 2],
            ),
            (
                json!({"kind":"post_tool","tool":"shell","outcome":"ok"}),
                vec![3],
            ),
            (json!({"kind":"post_tool"}), vec![1, 2, 3, 4]),
            (json!({"kind":"post_tool_failure"}), vec![1]),
        ] {
            let spec: EventSpec = serde_json::from_value(raw.clone()).unwrap();
            let mut g = gate("retry");
            g.condition =
                serde_json::from_value(json!({"type":"count", "event":raw, "threshold":1}))
                    .unwrap();
            let policy = Policy {
                gates: vec![g],
                playbooks: vec![],
            };
            let filtered = store
                .load_policy_history("s", "/repo", 500, &policy)
                .unwrap();
            let matches = |rows: &[RuntimeEvent]| {
                rows.iter()
                    .filter(|row| matches_event_spec(&spec, row, None) == TriState::Matched)
                    .map(|row| row.seq)
                    .collect::<Vec<_>>()
            };
            assert_eq!(matches(&filtered), expected, "{raw}");
            assert_eq!(matches(&filtered), matches(&all));
        }
    }

    #[test]
    fn sql_history_preserves_stateful_decisions_and_the_original_window() {
        use scar_core::engine::evaluate_policy;
        use scar_core::schema::ClientCapabilities;
        use serde_json::json;
        let caps = ClientCapabilities {
            client: ClientId::Claude,
            pre_ask: true,
            post_outcome: true,
            post_exit_code: false,
            post_stderr: true,
            post_tool_failure: true,
        };
        let mut store = Store::open_in_memory().unwrap();
        let success = json!({"kind":"post_tool","tool":"Bash","outcome":"ok"});
        let failure = json!({"kind":"post_tool","tool":"Bash","outcome":"fail"});
        let edit = json!({"kind":"pre_tool","tool":"edit"});
        let reset = json!({"kind":"user_prompt_submit"});
        let current = event(EventKind::PreTool);
        for (kind, outcome, tool, mixed) in [
            (EventKind::PostTool, Outcome::Ok, "Bash", false),
            (EventKind::PreTool, Outcome::Unobserved, "read", false),
            (EventKind::PreTool, Outcome::Blocked, "edit", false),
            (EventKind::PostToolFailure, Outcome::Fail, "shell", false),
            (EventKind::PostTool, Outcome::Fail, "Bash", false),
            (EventKind::PreTool, Outcome::Unobserved, "shell", true),
            (
                EventKind::UserPromptSubmit,
                Outcome::Unobserved,
                "other",
                false,
            ),
            (EventKind::PostTool, Outcome::Ok, "shell", false),
        ] {
            let mut row = event(kind);
            row.tool = Some(tool.into());
            row.outcome = outcome;
            if mixed {
                row.additional_tools.push("edit".into());
            }
            store
                .record_event_and_intervention(ClientId::Codex, &row, None)
                .unwrap();
            for condition in [
                json!({"type":"require_latest","event":success,"invalidate_on":edit}),
                json!({"type":"require_prior","event":success,"invalidate_on":edit}),
                json!({"type":"count","event":edit,"threshold":1,"reset_event":reset}),
                json!({"type":"forbid_until","arm_event":edit,"release_event":success}),
                json!({"type":"sequence","events":[success,edit]}),
                json!({"type":"count","event":failure,"threshold":2}),
                json!({"type":"count","event":edit,"threshold":1,"reset_event":failure}),
                json!({"type":"require_prior","event":success,"invalidate_on":failure}),
                json!({"type":"forbid_until","arm_event":failure,"release_event":edit}),
                json!({"type":"forbid_until","arm_event":edit,"release_event":failure}),
                json!({"type":"sequence","events":[failure,failure]}),
            ] {
                let mut rule = gate("push");
                rule.condition = serde_json::from_value(condition.clone()).unwrap();
                let policy = Policy {
                    gates: vec![rule],
                    playbooks: vec![],
                };
                policy.validate().unwrap();
                for limit in [2, 500] {
                    let full = store.load_recent_history("s", "/repo", limit).unwrap();
                    let filtered = store
                        .load_policy_history("s", "/repo", limit, &policy)
                        .unwrap();
                    let mut plan = policy.prepare_hook(&current, None);
                    let staged = store
                        .load_hook_history("s", "/repo", limit, &policy, plan.history, || {})
                        .unwrap();
                    assert_eq!(
                        staged.history_truncated,
                        store
                            .load_policy_history_window("s", "/repo", limit, &policy)
                            .unwrap()
                            .history_truncated
                    );
                    assert_eq!(
                        plan.evaluate(&caps, &current, &staged.events, None),
                        evaluate_policy(&policy, &caps, &current, &full, None),
                        "staged history changed decision for {condition} at limit {limit}"
                    );
                    let evaluate = |events: &[RuntimeEvent]| {
                        evaluate_policy(&policy, &caps, &current, events, None)
                    };
                    assert_eq!(
                        evaluate(&full),
                        evaluate(&filtered),
                        "{condition}, limit {limit}, {kind:?}"
                    );
                    assert!(filtered
                        .iter()
                        .all(|e| e.outcome != Outcome::Blocked && full.contains(e)));
                }
            }
        }
    }

    #[test]
    fn redaction_preserves_shell_dialect_and_cannot_restore_masked_status() {
        let mut e = event(EventKind::PostTool);
        let cmd = "& 'pytest' 'don''t' --token=private";
        e.dialect = scar_core::shell::ShellDialect::PowerShell;
        e.raw_command = Some(cmd.into());
        let mut parsed = parse_shell_with_dialect(cmd, e.dialect);
        // A mixed code-mode call has no separate result for its shell command.
        parsed.has_compound_or_semi = true;
        parsed.segments[0].status_attributable = false;
        e.parsed_shell = Some(parsed);
        let clean = sanitized_event(&e);
        assert!(!clean.raw_command.unwrap().contains("private"));
        let shell = clean.parsed_shell.unwrap();
        assert_eq!(shell.segments[0].args[0], "don't");
        assert!(!shell.segments[0].status_attributable);
    }

    #[test]
    fn intervention_evidence_is_available_to_offline_call_audits() {
        let mut store = Store::open_in_memory().unwrap();
        let g = gate("release");
        let mut action = evaluation(&g);
        action.reason = Some(scar_core::engine::EvidenceFailure::UncertainMutation { seq: 4 });
        let receipt = store
            .record_event_and_intervention(
                ClientId::Claude,
                &event(EventKind::PreTool),
                Some(InterventionInput {
                    gate: &g,
                    evaluation: &action,
                    playbook: None,
                    elapsed_us: 1,
                }),
            )
            .unwrap();
        let raw: String = store
            .conn
            .query_row("SELECT event_json FROM events", [], |r| r.get(0))
            .unwrap();
        let json: serde_json::Value = serde_json::from_str(&raw).unwrap();
        assert_eq!(
            json["evidence_failure"],
            serde_json::json!({"kind":"uncertain_mutation","seq":4})
        );
        assert_eq!(
            store.get_event(receipt.event_id).unwrap().outcome,
            Outcome::Blocked
        );
        assert_eq!(
            store
                .get_intervention(receipt.intervention_id.unwrap())
                .unwrap()
                .unwrap()
                .gate_sha256,
            g.snapshot_sha256()
        );
    }

    #[test]
    fn parse_errors_never_persist_a_supplied_playbook() {
        let mut store = Store::open_in_memory().unwrap();
        let gate = gate("guard");
        let mut action = evaluation(&gate);
        action.outcome = GateOutcome::ParseError {
            policy: scar_core::schema::OnParseError::Deny,
            reason: "unclosed shell quote".into(),
        };
        let row = store
            .record_event_and_intervention(
                ClientId::Claude,
                &event(EventKind::PreTool),
                Some(InterventionInput {
                    gate: &gate,
                    evaluation: &action,
                    playbook: Some(&book("unrelated")),
                    elapsed_us: 1,
                }),
            )
            .unwrap();
        let audit = store
            .get_intervention(row.intervention_id.unwrap())
            .unwrap()
            .unwrap();
        assert_eq!(audit.outcome_kind, "parse_error");
        assert_eq!(audit.gate_sha256, gate.snapshot_sha256());
        assert!(
            audit.playbook_id.is_none()
                && audit.playbook_sha256.is_none()
                && audit.playbook_snapshot_json.is_none()
        );
    }

    #[test]
    fn stored_text_tokens_snapshots_and_feedback_do_not_leak_secrets() {
        let mut store = Store::open_in_memory().unwrap();
        let mut e = event(EventKind::PreTool);
        let cmd = "TOKEN='fake secret' curl -H 'Bearer fakeSecret123+/='";
        e.raw_command = Some(cmd.into());
        e.parsed_shell = Some(scar_core::shell::parse_shell(cmd));
        e.output_text = Some("PASSWORD='fake secret'".into());
        let mut g = gate("guard");
        g.message = "SECRET=fakeSecret123".into();
        g.trigger.command_regex = Some("TOKEN=fakeSecret123".into());
        let mut p = book("fix");
        p.steps.push("API_KEY='fake secret'".into());
        let mut action = evaluation(&g);
        action.decision = Decision::Ask;
        let input = InterventionInput {
            gate: &g,
            evaluation: &action,
            playbook: Some(&p),
            elapsed_us: 8,
        };
        let id = store
            .record_event_and_intervention(ClientId::Claude, &e, Some(input))
            .unwrap()
            .intervention_id
            .unwrap();
        let row = store.get_intervention(id).unwrap().unwrap();
        assert_eq!(
            store.list_interventions(1).unwrap(),
            std::slice::from_ref(&row)
        );
        assert_eq!(row.gate_sha256, g.snapshot_sha256());
        assert_eq!(row.playbook_sha256, Some(p.snapshot_sha256()));
        assert_eq!(row.outcome_kind, "triggered");
        assert_eq!(row.decision, "ask");
        store
            .record_feedback(id, FeedbackLabel::TruePositive, Some(cmd))
            .unwrap();
        let text: String = store.conn.query_row(
            "SELECT event_json || gate_snapshot_json || playbook_snapshot_json || note
             FROM events JOIN interventions ON events.id=event_id JOIN feedback ON interventions.id=intervention_id",
            [], |r| r.get(0)).unwrap();
        assert!(text.contains("[REDACTED]"));
        assert!(!text.contains("fake"), "{text}");
        assert_eq!(
            store.load_recent_history("s", "/repo", 1).unwrap()[0].outcome,
            Outcome::Unobserved
        );
        assert_eq!(e.raw_command.as_deref(), Some(cmd));
        e.raw_command = None;
        e.parsed_shell = Some(scar_core::shell::parse_shell("echo Bearer fakeSecret123"));
        store
            .record_event_and_intervention(ClientId::Codex, &e, None)
            .unwrap();
        let shell = store
            .load_recent_history("s", "/repo", 1)
            .unwrap()
            .pop()
            .unwrap();
        assert!(!serde_json::to_string(&shell).unwrap().contains("fake"));
    }

    #[test]
    fn get_audited_event_round_trips_every_evidence_failure_and_legacy_rows() {
        use scar_core::engine::EvidenceFailure::*;

        let mut store = Store::open_in_memory().unwrap();
        let g = gate("release");
        let variants = [
            MissingPrerequisite,
            FailedCheck { seq: 1 },
            UnobservedResult { seq: 2 },
            MaskedStatus { seq: 3 },
            UnparsedCheck { seq: 4 },
            WorkspaceChanged { seq: 5 },
            WorkspaceWitnessChanged { check_seq: 6 },
            UncertainMutation { seq: 7 },
            RetryLimitReached {
                observed: 3,
                threshold: 3,
            },
            ArmedBy { seq: 8 },
            SequenceMatched,
        ];
        for reason in variants {
            let mut action = evaluation(&g);
            action.reason = Some(reason.clone());
            let receipt = store
                .record_event_and_intervention(
                    ClientId::Claude,
                    &event(EventKind::PreTool),
                    Some(InterventionInput {
                        gate: &g,
                        evaluation: &action,
                        playbook: None,
                        elapsed_us: 1,
                    }),
                )
                .unwrap();
            let audited = store.get_audited_event(receipt.event_id).unwrap();
            assert_eq!(audited.evidence_failure, Some(reason));
            assert_eq!(audited.event, store.get_event(receipt.event_id).unwrap());
        }
        // Legacy rows without evidence_failure or workspace_witness deserialize cleanly as None.
        let plain = store
            .record_event_and_intervention(ClientId::Claude, &event(EventKind::PreTool), None)
            .unwrap();
        let legacy = store.get_audited_event(plain.event_id).unwrap();
        assert_eq!(legacy.evidence_failure, None);
        assert_eq!(legacy.event.workspace_witness, None);
    }

    #[test]
    fn policy_history_without_invalidate_on_still_loads_pre_starts_for_start_checks() {
        use scar_core::engine::evaluate_policy;
        use scar_core::schema::ClientCapabilities;

        let rule: Gate = serde_json::from_value(serde_json::json!({
            "id": "release",
            "trigger": {"kind":"pre_tool","tool":"shell","command_regex":"^uv publish"},
            "condition": {
                "type":"require_latest",
                "event":{"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"}
            },
            "decision": "deny",
            "on_parse_error": "deny",
            "message": "Run tests."
        }))
        .unwrap();
        let policy = Policy {
            gates: vec![rule],
            playbooks: vec![],
        };
        let claude = ClientCapabilities {
            client: ClientId::Claude,
            pre_ask: true,
            post_outcome: true,
            post_exit_code: false,
            post_stderr: true,
            post_tool_failure: true,
        };
        let make_shell = |kind: EventKind, cmd: &str, id: &str, bg: bool, outcome: Outcome| {
            let mut e = event(kind);
            e.raw_command = Some(cmd.into());
            e.parsed_shell = Some(parse_shell_with_dialect(cmd, Default::default()));
            e.invocation_id = Some(id.into());
            e.is_background = bg;
            e.outcome = outcome;
            e
        };
        let publish = make_shell(
            EventKind::PreTool,
            "uv publish",
            "pub",
            false,
            Outcome::Unobserved,
        );

        // 1. Background Pre + plain Post
        let mut store = Store::open_in_memory().unwrap();
        let mut bg_pre = make_shell(
            EventKind::PreTool,
            "pytest",
            "t1",
            true,
            Outcome::Unobserved,
        );
        bg_pre.session_id = "bg".into();
        let mut plain_post = make_shell(EventKind::PostTool, "pytest", "t1", false, Outcome::Ok);
        plain_post.session_id = "bg".into();
        store
            .record_event_and_intervention(ClientId::Claude, &bg_pre, None)
            .unwrap();
        store
            .record_event_and_intervention(ClientId::Claude, &plain_post, None)
            .unwrap();
        let window = store
            .load_policy_history_window("bg", "/repo", 500, &policy)
            .unwrap();
        assert_eq!(window.events.len(), 2);
        let mut pub_bg = publish.clone();
        pub_bg.session_id = "bg".into();
        assert_eq!(
            evaluate_policy(&policy, &claude, &pub_bg, &window.events, None).decision,
            Decision::Deny
        );

        // 2. Conflicting tool Pre (edit) + Post (shell)
        let mut wrong_pre = event(EventKind::PreTool);
        wrong_pre.session_id = "tool".into();
        wrong_pre.tool = Some("edit".into());
        wrong_pre.invocation_id = Some("t2".into());
        let mut ok_post = make_shell(EventKind::PostTool, "pytest", "t2", false, Outcome::Ok);
        ok_post.session_id = "tool".into();
        store
            .record_event_and_intervention(ClientId::Claude, &wrong_pre, None)
            .unwrap();
        store
            .record_event_and_intervention(ClientId::Claude, &ok_post, None)
            .unwrap();
        let window = store
            .load_policy_history_window("tool", "/repo", 500, &policy)
            .unwrap();
        assert_eq!(window.events.len(), 2);
        let mut pub_tool = publish.clone();
        pub_tool.session_id = "tool".into();
        assert_eq!(
            evaluate_policy(&policy, &claude, &pub_tool, &window.events, None).decision,
            Decision::Deny
        );

        // 3. Duplicate Pre + Post
        let mut dup1 = make_shell(
            EventKind::PreTool,
            "pytest",
            "t3",
            false,
            Outcome::Unobserved,
        );
        dup1.session_id = "dup".into();
        let dup2 = dup1.clone();
        let mut dup_post = make_shell(EventKind::PostTool, "pytest", "t3", false, Outcome::Ok);
        dup_post.session_id = "dup".into();
        store
            .record_event_and_intervention(ClientId::Claude, &dup1, None)
            .unwrap();
        store
            .record_event_and_intervention(ClientId::Claude, &dup2, None)
            .unwrap();
        store
            .record_event_and_intervention(ClientId::Claude, &dup_post, None)
            .unwrap();
        let window = store
            .load_policy_history_window("dup", "/repo", 500, &policy)
            .unwrap();
        assert_eq!(window.events.len(), 3);
        let mut pub_dup = publish;
        pub_dup.session_id = "dup".into();
        assert_eq!(
            evaluate_policy(&policy, &claude, &pub_dup, &window.events, None).decision,
            Decision::Deny
        );
    }

    #[test]
    fn redaction_is_monotonically_conservative_for_operation_facts() {
        let mut store = Store::open_in_memory().unwrap();
        let raw = "pytest --collect-only -k ghp_1234567890abcdefghij1234567890abcd";
        let mut e = event(EventKind::PostTool);
        e.raw_command = Some(raw.into());
        e.parsed_shell = Some(parse_shell_with_dialect(raw, Default::default()));
        e.outcome = Outcome::Ok;
        e.analyze_operations(None);
        let orig_ops = e.operations.as_ref().unwrap();
        assert_eq!(
            orig_ops.operations[0].mode,
            scar_core::operation::ExecutionMode::Preview
        );

        let recorded = store
            .record_event_and_intervention(ClientId::Claude, &e, None)
            .unwrap();
        let stored = store.get_event(recorded.event_id).unwrap();
        assert!(!stored.raw_command.as_deref().unwrap().contains("ghp_"));
        let stored_ops = stored.operations.as_ref().unwrap();
        assert_ne!(
            stored_ops.operations[0].mode,
            scar_core::operation::ExecutionMode::Execute
        );

        // P1-11: Every string field in persisted `event_json` (including scope.relative,
        // target_scope.relative, effective_cwd, effective_program) must have ZERO residual token.
        let secret = "ghp_99998888777766665555444433332222abcd";
        let raw_dir = format!("cd packages/{secret} && pytest tests/{secret}/test_a.py");
        let mut e2 = event(EventKind::PostTool);
        e2.raw_command = Some(raw_dir.clone());
        e2.parsed_shell = Some(parse_shell_with_dialect(&raw_dir, Default::default()));
        e2.outcome = Outcome::Ok;
        e2.analyze_operations(None);
        let rec2 = store
            .record_event_and_intervention(ClientId::Claude, &e2, None)
            .unwrap();
        let raw_json: String = store
            .conn
            .query_row(
                "SELECT event_json FROM events WHERE id = ?1",
                params![rec2.event_id],
                |row| row.get(0),
            )
            .unwrap();
        assert!(
            !raw_json.contains(secret),
            "secret leaked into persisted event_json: {raw_json}"
        );

        // R2 P1-7: When redaction mutates `scope.relative` or `target_scope.relative`, degrade
        // authorization scopes to `Unknown` so the redacted token cannot collide with a literal
        // `packages/[REDACTED]` directory.
        let stored2 = store.get_event(rec2.event_id).unwrap();
        let stored2_ops = stored2.operations.as_ref().unwrap();
        assert_eq!(
            stored2_ops.operations[1].scope,
            scar_core::scope::ExecutionScope::Unknown
        );
        assert_eq!(
            stored2_ops.operations[1].target_scope,
            Some(scar_core::scope::ExecutionScope::Unknown)
        );
        assert_eq!(stored2_ops.operations[1].effective_cwd, None);
        assert!(stored2_ops.operations[1].shell_cwd_unknown);

        // R8 P1-3a: Real HOME-directory redaction during `record_event_and_intervention` MUST NOT
        // erase worktree-relative `effective_cwd` (`packages/a`) for a normal repo located under
        // the user's HOME directory, so historical `packages/a/**` path_globs still match!
        if let Some(home) = std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")) {
            let repo_root = std::path::PathBuf::from(home).join("scargate_r8_p13_repo");
            let root_str = repo_root.to_string_lossy().into_owned();
            let mut e_home = event(EventKind::PreTool);
            e_home.workspace_root = root_str.clone();
            e_home.cwd = root_str.clone();
            let cmd = "cd packages/a && echo x > out.txt";
            e_home.raw_command = Some(cmd.into());
            e_home.parsed_shell = Some(parse_shell_with_dialect(cmd, Default::default()));
            e_home.write_targets = vec!["out.txt".into()];
            e_home.analyze_operations(None);
            e_home.classify_targets(None);
            let rec_home = store
                .record_event_and_intervention(ClientId::Claude, &e_home, None)
                .unwrap();
            let loaded = store.get_event(rec_home.event_id).unwrap();
            let loaded_ops = loaded.operations.as_ref().unwrap();
            assert_eq!(
                loaded_ops.operations[1].effective_cwd.as_deref(),
                Some("packages/a"),
                "HOME redaction must not strip worktree-relative effective_cwd"
            );
            assert!(!loaded_ops.operations[1].shell_cwd_unknown);
            let pkg_a_spec: scar_core::schema::EventSpec =
                serde_json::from_value(serde_json::json!({
                    "kind": "pre_tool",
                    "path_globs": ["packages/a/**"]
                }))
                .unwrap();
            assert_eq!(
                scar_core::matcher::matches_event_spec(&pkg_a_spec, &loaded, None),
                scar_core::schema::TriState::Matched
            );
        }
    }

    #[test]
    fn post_probe_preserves_snapshot_across_a_concurrent_completion() {
        let dir = tempdir().unwrap();
        let db = dir.path().join("probe.db");
        let reader = Store::open(&db).unwrap();
        let mut writer = Store::open(&db).unwrap();
        let mut g = gate("release");
        g.condition = serde_json::from_value(serde_json::json!({
            "type":"require_latest", "event":{"kind":"post_tool","tool":"shell","outcome":"ok"}
        }))
        .unwrap();
        let policy = Policy {
            gates: vec![g],
            playbooks: vec![],
        };
        let mut row = event(EventKind::PostTool);
        row.outcome = Outcome::Ok;
        writer
            .record_hook(ClientId::Claude, &row, None, false)
            .unwrap();
        let old = reader
            .load_hook_history("s", "/repo", 1, &policy, HistoryNeed::PostResults, || {
                row.outcome = Outcome::Fail;
                writer
                    .record_hook(ClientId::Claude, &row, None, false)
                    .unwrap();
            })
            .unwrap();
        assert!(!old.history_truncated);
        assert_eq!(old.events[0].seq, 1);
        assert_eq!(old.events[0].outcome, Outcome::Ok);
        let next = reader
            .load_hook_history("s", "/repo", 1, &policy, HistoryNeed::PostResults, || {})
            .unwrap();
        assert!(next.history_truncated);
        assert_eq!(next.events[0].seq, 2);
        assert_eq!(next.events[0].outcome, Outcome::Fail);
    }

    #[test]
    fn empty_post_window_skips_bodies_but_preserves_truncation_and_witnesses() {
        let mut store = Store::open_in_memory().unwrap();
        let mut rule = gate("release");
        rule.condition = serde_json::from_value(serde_json::json!({
            "type":"require_latest", "event":{"kind":"post_tool","tool":"shell","outcome":"ok"},
            "invalidate_on":{"kind":"pre_tool","effect":"workspace_write"}
        }))
        .unwrap();
        let policy = Policy {
            gates: vec![rule],
            playbooks: vec![],
        };
        let current = event(EventKind::PreTool);
        let need = policy.prepare_hook(&current, None).history;
        assert_eq!(need, HistoryNeed::PostResults);
        let read = |store: &Store| store.load_hook_history("s", "/repo", 500, &policy, need, || {});
        let mut passed = event(EventKind::PostTool);
        passed.outcome = Outcome::Ok;
        store
            .record_hook(ClientId::Claude, &passed, None, false)
            .unwrap();
        for _ in 0..499 {
            store
                .record_hook(ClientId::Claude, &current, None, false)
                .unwrap();
        }
        let all = read(&store).unwrap();
        assert_eq!(all.events.len(), 500);
        assert!(!all.history_truncated);
        let mut blocked = current.clone();
        blocked.outcome = Outcome::Blocked;
        store
            .record_hook(ClientId::Claude, &blocked, None, false)
            .unwrap();
        let none = read(&store).unwrap();
        assert!(none.history_truncated && none.events.is_empty());
        assert_eq!(none.decoded_bytes, 0);
        let mut pre = current.clone();
        pre.workspace_witness = Some(scar_core::witness::WorkspaceWitness::Unavailable);
        store
            .record_hook(ClientId::Claude, &pre, None, false)
            .unwrap();
        assert!(read(&store)
            .unwrap()
            .events
            .last()
            .unwrap()
            .workspace_witness
            .is_some());
        store
            .conn
            .execute("UPDATE events SET event_json='bad' WHERE seq=502", [])
            .unwrap();
        assert!(read(&store).is_err());
    }
}
