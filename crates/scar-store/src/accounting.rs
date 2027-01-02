//! Historical accounting uses the snapshots that were active at intervention time.

use std::collections::{HashMap, HashSet};

use rusqlite::params;
use scar_core::engine::matches_recovery_in_history;
use scar_core::matcher::RuntimeEvent;
use scar_core::playbook::PlaybookStats;
use scar_core::schema::{EventSpec, Playbook};
use serde::{Deserialize, Serialize};

use crate::{Store, StoreError};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct GateAccounting {
    pub interventions: u64,
    pub false_positives: u64,
    pub true_positives: u64,
}

impl GateAccounting {
    pub fn false_positive_rate(self) -> Option<f64> {
        let labeled = self.false_positives + self.true_positives;
        if labeled == 0 {
            None
        } else {
            Some(self.false_positives as f64 / labeled as f64)
        }
    }
}

/// Only the latest label for each intervention in the current version's window counts.
pub fn gate_accounting(
    store: &Store,
    gate_id: &str,
    current_gate_sha256: &str,
    window_size: usize,
) -> Result<GateAccounting, StoreError> {
    Ok(store.conn.query_row(
        "WITH recent AS (
           SELECT id FROM interventions
           WHERE gate_id=?1 AND gate_sha256=?2 AND decision!='allow' AND outcome_kind='triggered'
           ORDER BY created_at_ms DESC, id DESC LIMIT ?3
         )
         SELECT COUNT(*), COUNT(*) FILTER(WHERE f.label='false_positive'),
                COUNT(*) FILTER(WHERE f.label='true_positive')
         FROM recent r LEFT JOIN feedback f ON f.id=(
           SELECT id FROM feedback WHERE intervention_id=r.id AND gate_id=?1 AND gate_sha256=?2
           ORDER BY id DESC LIMIT 1
         )",
        params![gate_id, current_gate_sha256, window_size],
        |row| {
            Ok(GateAccounting {
                interventions: row.get(0)?,
                false_positives: row.get(1)?,
                true_positives: row.get(2)?,
            })
        },
    )?)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RecoverySource {
    PlaybookGuided,
    Organic,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Recovery {
    pub intervention_id: i64,
    pub gate_id: String,
    pub gate_sha256: String,
    pub playbook_id: Option<String>,
    pub playbook_sha256: Option<String>,
    pub verified: bool,
    pub playbook_tainted: bool,
    pub recovery_source: RecoverySource,
}

impl Recovery {
    fn attribute(&mut self, tainted: bool) {
        self.playbook_tainted = tainted;
        self.recovery_source = if tainted {
            RecoverySource::PlaybookGuided
        } else {
            RecoverySource::Organic
        };
    }
}

struct Pending {
    spec: EventSpec,
    indices: Vec<usize>,
}

#[derive(Default)]
struct Turn {
    tainted: bool,
    // A repeat supersedes the earlier heuristic candidate for this gate.
    fallback: HashMap<String, usize>,
    // Group equal predicates so retries do not multiply scans of later events.
    checks: HashMap<String, Pending>,
    pre_history: Vec<RuntimeEvent>,
    blocks_before_last_action: usize,
}

impl Turn {
    fn block(
        &mut self,
        mut block: Recovery,
        predicate: Option<String>,
        results: &mut Vec<Recovery>,
    ) -> Result<(), StoreError> {
        self.tainted |= block.playbook_id.is_some();
        block.attribute(self.tainted);
        self.fallback.remove(&block.gate_id);
        let index = results.len();
        if let Some(json) = predicate {
            let pending = match self.checks.entry(json) {
                std::collections::hash_map::Entry::Occupied(entry) => entry.into_mut(),
                std::collections::hash_map::Entry::Vacant(entry) => {
                    let spec = serde_json::from_str(entry.key())?;
                    entry.insert(Pending {
                        spec,
                        indices: Vec::new(),
                    })
                }
            };
            pending.indices.push(index);
        } else {
            self.fallback.insert(block.gate_id.clone(), index);
        }
        results.push(block);
        Ok(())
    }

    fn check_evidence(&mut self, event: &RuntimeEvent, results: &mut [Recovery]) {
        let refs: Vec<&RuntimeEvent> = self.pre_history.iter().collect();
        self.checks.retain(|_, pending| {
            if !matches_recovery_in_history(&pending.spec, event, &refs) {
                return true;
            }
            for &i in &pending.indices {
                results[i].verified = true;
                results[i].attribute(self.tainted);
            }
            false
        });
    }

    fn finish(&self, results: &mut [Recovery]) {
        for &i in self.fallback.values() {
            if i < self.blocks_before_last_action {
                results[i].verified = true;
                results[i].attribute(self.tainted);
            }
        }
    }
}

pub fn evaluate_turn_recoveries(
    store: &Store,
    session_id: &str,
    workspace_root: &str,
) -> Result<Vec<Recovery>, StoreError> {
    let mut stmt = store.conn.prepare_cached(
        "SELECT e.kind, e.outcome, e.event_json, i.id, i.gate_id, i.gate_sha256, i.playbook_id, i.playbook_sha256,
                COALESCE(json_extract(i.playbook_snapshot_json,'$.resolved_by'),
                         json_extract(i.gate_snapshot_json,'$.resolved_by'))
         FROM events e LEFT JOIN interventions i ON i.event_id=e.id
            AND i.shadow=0 AND i.decision IN ('deny','ask') AND i.outcome_kind='triggered'
         WHERE e.session_id=?1 AND e.workspace_root=?2 ORDER BY e.seq",
    )?;
    let mut rows = stmt.query(params![session_id, workspace_root])?;
    let mut results = Vec::new();
    let mut turn = Turn::default();
    while let Some(row) = rows.next()? {
        let kind = row.get::<_, String>(0)?;
        let outcome = row.get::<_, String>(1)?;
        if kind == "user_prompt_submit" {
            turn = Turn::default();
        }
        if let Some(id) = row.get::<_, Option<i64>>(3)? {
            let block = Recovery {
                intervention_id: id,
                gate_id: row.get(4)?,
                gate_sha256: row.get(5)?,
                playbook_id: row.get(6)?,
                playbook_sha256: row.get(7)?,
                verified: false,
                playbook_tainted: false,
                recovery_source: RecoverySource::Organic,
            };
            turn.block(block, row.get(8)?, &mut results)?;
        } else if outcome != "blocked" {
            if matches!(
                kind.as_str(),
                "pre_tool" | "post_tool" | "post_tool_failure"
            ) {
                turn.blocks_before_last_action = results.len();
            }
            if kind == "pre_tool" {
                let event: RuntimeEvent = serde_json::from_str(&row.get::<_, String>(2)?)?;
                turn.pre_history.push(event);
            } else if matches!(outcome.as_str(), "ok" | "fail") && !turn.checks.is_empty() {
                let event = serde_json::from_str(&row.get::<_, String>(2)?)?;
                turn.check_evidence(&event, &mut results);
            }
        }
        if kind == "stop" {
            if !matches!(outcome.as_str(), "fail" | "blocked") {
                turn.finish(&mut results);
            }
            turn = Turn::default();
        }
    }
    Ok(results)
}

pub fn playbook_stats_map<'a>(
    store: &Store,
    current_playbooks: impl IntoIterator<Item = &'a Playbook>,
) -> Result<HashMap<String, PlaybookStats>, StoreError> {
    let mut sessions = HashSet::new();
    let mut versions = HashMap::new();
    let mut stats = HashMap::new();
    let mut stmt = store.conn.prepare_cached(
        "SELECT DISTINCT session_id,workspace_root FROM interventions
         WHERE playbook_id=?1 AND playbook_sha256=?2 AND shadow=0 AND decision IN ('ask','deny')
           AND outcome_kind='triggered'",
    )?;
    for book in current_playbooks {
        let digest = book.snapshot_sha256();
        let mut rows = stmt.query(params![book.id, digest])?;
        while let Some(row) = rows.next()? {
            sessions.insert((row.get::<_, String>(0)?, row.get::<_, String>(1)?));
        }
        versions.insert(book.id.as_str(), digest);
        stats.insert(book.id.clone(), PlaybookStats::default());
    }
    for (session, root) in sessions {
        for recovery in evaluate_turn_recoveries(store, &session, &root)? {
            let (Some(id), Some(sha)) = (recovery.playbook_id, recovery.playbook_sha256) else {
                continue;
            };
            if versions.get(id.as_str()) == Some(&sha) {
                let stat = stats.get_mut(&id).unwrap();
                stat.total += 1;
                stat.verified += u64::from(recovery.verified);
            }
        }
    }
    Ok(stats)
}

#[cfg(test)]
mod tests {
    use scar_core::engine::GateOutcome;
    use scar_core::schema::{ClientId, Decision, EventKind, Gate, Outcome};
    use serde_json::{from_value, json};

    use super::*;
    use crate::db::{FeedbackLabel, InterventionInput};
    use crate::fixtures::*;

    fn record(store: &mut Store, event: &RuntimeEvent) {
        store
            .record_event_and_intervention(ClientId::Claude, event, None)
            .unwrap();
    }

    fn block(store: &mut Store, g: &Gate, p: Option<&Playbook>) -> i64 {
        let mut action = evaluation(g);
        action.decision = g.decision;
        let input = InterventionInput {
            gate: g,
            evaluation: &action,
            playbook: p,
            elapsed_us: 20,
        };
        store
            .record_event_and_intervention(
                ClientId::Claude,
                &event(EventKind::PreTool),
                Some(input),
            )
            .unwrap()
            .intervention_id
            .unwrap()
    }

    fn post(raw: &str, outcome: Outcome) -> RuntimeEvent {
        RuntimeEvent {
            raw_command: Some(raw.into()),
            outcome,
            ..event(EventKind::PostTool)
        }
    }

    fn recoveries(store: &Store) -> Vec<Recovery> {
        evaluate_turn_recoveries(store, "s", "/repo").unwrap()
    }

    #[test]
    fn heuristic_recovery_does_not_decode_unneeded_event_payloads() {
        let mut store = Store::open_in_memory().unwrap();
        block(&mut store, &gate("a"), None);
        record(&mut store, &post("cargo test", Outcome::Ok));
        record(&mut store, &event(EventKind::Stop));
        store
            .conn
            .execute("UPDATE events SET event_json='{}'", [])
            .unwrap();
        assert!(recoveries(&store)[0].verified);
    }

    #[test]
    fn fp_window_is_version_scoped_bounded_and_uses_one_label_per_intervention() {
        let mut store = Store::open_in_memory().unwrap();
        let mut g = gate("check");
        let original = g.snapshot_sha256();
        let first = block(&mut store, &g, None);
        store
            .record_feedback(first, FeedbackLabel::FalsePositive, Some("wrong"))
            .unwrap();
        let second = block(&mut store, &g, None);
        store
            .record_feedback(second, FeedbackLabel::FalsePositive, None)
            .unwrap();
        store
            .record_feedback(second, FeedbackLabel::TruePositive, None)
            .unwrap();
        let accounting = gate_accounting(&store, "check", &original, 2).unwrap();
        assert_eq!(
            accounting,
            GateAccounting {
                interventions: 2,
                false_positives: 1,
                true_positives: 1
            }
        );
        assert_eq!(accounting.false_positive_rate(), Some(0.5));
        assert_eq!(
            gate_accounting(&store, "check", &original, 1)
                .unwrap()
                .false_positive_rate(),
            Some(0.0)
        );
        assert_eq!(
            gate_accounting(&store, "other", &original, 2)
                .unwrap()
                .interventions,
            0
        );
        g.message.push_str(" revised");
        let new_version = g.snapshot_sha256();
        assert_ne!(new_version, original);
        assert_eq!(
            gate_accounting(&store, "check", &new_version, 2)
                .unwrap()
                .interventions,
            0
        );
        block(&mut store, &g, None);
        let fresh = gate_accounting(&store, "check", &new_version, 2).unwrap();
        assert_eq!(fresh.interventions, 1);
        assert_eq!(fresh.false_positive_rate(), None);
        assert_eq!(
            gate_accounting(&store, "check", &original, 2).unwrap(),
            accounting
        );
    }

    #[test]
    fn explicit_failure_recovery_matches_both_transports_but_legacy_stays_exact() {
        for (kind, raw) in [
            (EventKind::PostToolFailure, "pytest"),
            (EventKind::PostTool, "pytest | tail"),
        ] {
            let mut store = Store::open_in_memory().unwrap();
            let mut g = gate("guard");
            let mut p = book("repair");
            g.resolved_by = Some(
                from_value(json!({"kind":"post_tool","outcome":"fail","command_regex":"^pytest"}))
                    .unwrap(),
            );
            p.resolved_by = Some(
                from_value(
                    json!({"kind":"post_tool_failure","outcome":"fail","command_regex":"^pytest"}),
                )
                .unwrap(),
            );
            block(&mut store, &g, None);
            block(&mut store, &g, Some(&p));
            record(&mut store, &post("pytest | tail", Outcome::Ok));
            assert!(recoveries(&store).iter().all(|r| !r.verified));
            let mut failure = post(raw, Outcome::Fail);
            failure.kind = kind;
            record(&mut store, &failure);
            let results = recoveries(&store);
            assert!(results[0].verified, "{kind:?}");
            assert_eq!(results[1].verified, kind == EventKind::PostToolFailure);
        }
    }

    #[test]
    fn declared_recovery_requires_a_real_success_in_the_same_turn_and_workspace() {
        let mut store = Store::open_in_memory().unwrap();
        let mut g = gate("check");
        let mut p = book("test");
        let resolved: EventSpec = from_value(json!({
            "kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"
        }))
        .unwrap();
        p.resolved_by = Some(resolved.clone());
        record(&mut store, &post("pytest", Outcome::Ok));
        block(&mut store, &g, Some(&p));
        let mut outside = post("pytest", Outcome::Ok);
        outside.workspace_root = "/other".into();
        record(&mut store, &outside);
        outside.workspace_root = "/repo".into();
        outside.session_id = "other".into();
        record(&mut store, &outside);
        record(&mut store, &post("pytest", Outcome::Fail));
        record(&mut store, &post("pytest", Outcome::Unobserved));
        record(&mut store, &post("pytest || true", Outcome::Ok));
        record(&mut store, &post("pytest; echo ok", Outcome::Ok));
        record(&mut store, &post("other", Outcome::Ok));
        record(&mut store, &event(EventKind::Stop));
        record(&mut store, &post("pytest", Outcome::Ok));
        assert!(!recoveries(&store)[0].verified);
        block(&mut store, &g, Some(&p));
        record(&mut store, &post("pytest -q", Outcome::Ok));
        assert!(recoveries(&store)[1].verified);
        record(&mut store, &event(EventKind::UserPromptSubmit));
        let old_hash = g.snapshot_sha256();
        g.resolved_by = Some(resolved);
        assert_ne!(old_hash, g.snapshot_sha256());
        block(&mut store, &g, None);
        record(&mut store, &post("cargo check", Outcome::Ok));
        assert!(!recoveries(&store)[2].verified);
        record(&mut store, &post("pytest unit", Outcome::Ok));
        let checked = recoveries(&store);
        assert!(checked[2].verified);
        assert_eq!(checked[2].recovery_source, RecoverySource::Organic);
    }

    #[test]
    fn heuristic_needs_a_follow_up_no_repeat_and_a_clean_stop() {
        let mut store = Store::open_in_memory().unwrap();
        let g = gate("guard");
        block(&mut store, &g, None);
        record(&mut store, &event(EventKind::Stop));
        block(&mut store, &g, None);
        record(&mut store, &post("different command", Outcome::Ok));
        assert!(!recoveries(&store)[1].verified);
        block(&mut store, &g, None);
        record(
            &mut store,
            &post("a different follow-up", Outcome::Unobserved),
        );
        record(&mut store, &event(EventKind::Stop));
        block(&mut store, &g, None);
        record(&mut store, &post("blocked", Outcome::Blocked));
        record(&mut store, &event(EventKind::Stop));
        block(&mut store, &g, None);
        record(&mut store, &post("repair", Outcome::Ok));
        record(&mut store, &event(EventKind::UserPromptSubmit));
        record(&mut store, &event(EventKind::Stop));
        block(&mut store, &g, None);
        record(&mut store, &post("repair", Outcome::Ok));
        let mut failure = event(EventKind::Stop);
        failure.outcome = Outcome::Fail;
        record(&mut store, &failure);
        let records = recoveries(&store);
        assert_eq!(
            records.iter().map(|r| r.verified).collect::<Vec<_>>(),
            [false, false, true, false, false, false]
        );
    }

    #[test]
    fn earlier_playbooks_taint_later_asks_until_the_turn_ends() {
        let mut store = Store::open_in_memory().unwrap();
        let mut ask = gate("ask");
        ask.decision = Decision::Ask;
        let p = book("repair");
        record(&mut store, &event(EventKind::UserPromptSubmit));
        block(&mut store, &gate("deny"), Some(&p));
        record(&mut store, &post("step one", Outcome::Ok));
        let asked = block(&mut store, &ask, None);
        block(&mut store, &gate("third"), None);
        record(&mut store, &post("step two", Outcome::Ok));
        record(&mut store, &event(EventKind::Stop));
        block(&mut store, &ask, None);
        record(&mut store, &post("step three", Outcome::Ok));
        record(&mut store, &event(EventKind::Stop));
        let results = recoveries(&store);
        assert_eq!(results.len(), 4);
        assert_eq!(results[1].intervention_id, asked);
        assert!(results.iter().all(|r| r.verified));
        assert!(results[..3]
            .iter()
            .all(|r| r.playbook_tainted && r.recovery_source == RecoverySource::PlaybookGuided));
        assert!(!results[3].playbook_tainted);
        assert_eq!(results[3].recovery_source, RecoverySource::Organic);
    }

    #[test]
    fn edited_playbooks_do_not_inherit_earlier_recovery_stats() {
        let mut store = Store::open_in_memory().unwrap();
        let g = gate("guard");
        let mut p = book("repair");
        let stats = |s: &Store, p: &Playbook| {
            playbook_stats_map(s, std::slice::from_ref(p)).unwrap()["repair"]
        };
        block(&mut store, &g, Some(&p));
        record(&mut store, &post("other tool", Outcome::Ok));
        record(&mut store, &event(EventKind::Stop));
        block(&mut store, &g, Some(&p));
        record(&mut store, &event(EventKind::Stop));
        assert_eq!(
            stats(&store, &p),
            PlaybookStats {
                verified: 1,
                total: 2
            }
        );
        p.steps.push("rerun".into());
        assert_eq!(stats(&store, &p), PlaybookStats::default());
        block(&mut store, &g, Some(&p));
        record(&mut store, &post("test again", Outcome::Ok));
        record(&mut store, &event(EventKind::Stop));
        assert_eq!(
            stats(&store, &p),
            PlaybookStats {
                verified: 1,
                total: 1
            }
        );
    }

    #[test]
    fn historical_parse_errors_stay_auditable_but_never_count_as_business_recovery() {
        let mut store = Store::open_in_memory().unwrap();
        let g = gate("guard");
        let p = book("repair");
        // Older hooks could attach a business playbook to a parse error.
        let id = block(&mut store, &g, Some(&p));
        store
            .conn
            .execute(
                "UPDATE interventions SET outcome_kind='parse_error' WHERE id=?1",
                [id],
            )
            .unwrap();
        assert_eq!(
            store.get_intervention(id).unwrap().unwrap().outcome_kind,
            "parse_error"
        );
        assert!(recoveries(&store).is_empty());
        assert_eq!(
            gate_accounting(&store, &g.id, &g.snapshot_sha256(), 10)
                .unwrap()
                .interventions,
            0
        );
        block(&mut store, &g, None);
        block(&mut store, &g, Some(&p));
        let results = recoveries(&store);
        assert_eq!(results.len(), 2);
        assert_eq!(results[0].recovery_source, RecoverySource::Organic);
        assert_eq!(playbook_stats_map(&store, &[p]).unwrap()["repair"].total, 1);
    }

    #[test]
    fn exceptions_are_explainable_but_are_not_violations() {
        let mut store = Store::open_in_memory().unwrap();
        let g = gate("guard");
        let mut action = evaluation(&g);
        action.decision = Decision::Allow;
        action.outcome = GateOutcome::AllowedByException { exceptions: vec![] };
        let intervention = InterventionInput {
            gate: &g,
            evaluation: &action,
            playbook: None,
            elapsed_us: 5,
        };
        store
            .record_event_and_intervention(
                ClientId::Codex,
                &event(EventKind::PreTool),
                Some(intervention),
            )
            .unwrap();
        assert_eq!(
            store.list_interventions(1).unwrap()[0].outcome_kind,
            "allowed_by_exception"
        );
        assert!(recoveries(&store).is_empty());
        assert_eq!(
            gate_accounting(&store, &g.id, &g.snapshot_sha256(), 10)
                .unwrap()
                .interventions,
            0
        );
    }

    #[test]
    fn background_pre_and_preview_checks_never_earn_verified_recovery() {
        let mut store = Store::open_in_memory().unwrap();
        let mut g = gate("release");
        g.resolved_by = Some(
            from_value(json!({
                "kind": "post_tool",
                "tool": "shell",
                "command_regex": "^pytest",
                "outcome": "ok"
            }))
            .unwrap(),
        );
        block(&mut store, &g, None);

        // Background PreTool + plain PostTool OK must NOT verify declared recovery.
        let mut bg_pre = event(EventKind::PreTool);
        bg_pre.raw_command = Some("pytest -q".into());
        bg_pre.invocation_id = Some("bg1".into());
        bg_pre.is_background = true;
        record(&mut store, &bg_pre);
        let mut plain_post = post("pytest -q", Outcome::Ok);
        plain_post.invocation_id = Some("bg1".into());
        record(&mut store, &plain_post);

        // Preview check (`pytest --collect-only`) must NOT verify declared recovery.
        let mut preview_post = post("pytest --collect-only", Outcome::Ok);
        preview_post.invocation_id = Some("pv1".into());
        record(&mut store, &preview_post);

        assert!(
            !recoveries(&store)[0].verified,
            "background or preview check must never earn verified recovery"
        );

        // A real foreground `pytest -q` DOES verify declared recovery.
        let mut fg_pre = event(EventKind::PreTool);
        fg_pre.raw_command = Some("pytest -q".into());
        fg_pre.invocation_id = Some("fg1".into());
        record(&mut store, &fg_pre);
        let mut fg_post = post("pytest -q", Outcome::Ok);
        fg_post.invocation_id = Some("fg1".into());
        record(&mut store, &fg_post);
        assert!(recoveries(&store)[0].verified);

        // R2 P1-6: Background PreTool recorded BEFORE the gate block must ALSO reject verified
        // recovery when its plain PostTool arrives after the block.
        let mut store_before = Store::open_in_memory().unwrap();
        let mut early_bg_pre = event(EventKind::PreTool);
        early_bg_pre.raw_command = Some("pytest -q".into());
        early_bg_pre.invocation_id = Some("bg-before".into());
        early_bg_pre.is_background = true;
        record(&mut store_before, &early_bg_pre);

        block(&mut store_before, &g, None);

        let mut late_plain_post = post("pytest -q", Outcome::Ok);
        late_plain_post.invocation_id = Some("bg-before".into());
        record(&mut store_before, &late_plain_post);

        assert!(
            !recoveries(&store_before)[0].verified,
            "background pre started before block must never earn verified recovery"
        );
    }
}
