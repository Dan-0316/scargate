//! Evaluate one event without mutating policy or history.

use std::cell::OnceCell;
use std::collections::HashSet;
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::matcher::{
    canonical_tool, matches_applies_when, matches_event_spec, EventMatcher, RuntimeEvent,
};
use crate::path::{PathResolver, TargetClass};
use crate::schema::TriState::{Matched, NotMatched, Unknown};
use crate::schema::{
    ClientCapabilities, Condition, CountBy, Decision, EventKind, EventSpec, Gate, MustAllow,
    OnParseError, Outcome, Policy,
};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct EvaluationReport {
    pub decision: Decision,
    pub winning_gate: Option<Gate>,
    pub gate_content_sha256: Option<String>,
    pub evaluations: Vec<GateEvaluation>,
    /// Count is per invocation. The parser can detect a loop, not its iteration count.
    pub has_loop: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct GateEvaluation {
    pub gate_id: String,
    pub decision: Decision,
    pub outcome: GateOutcome,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reason: Option<EvidenceFailure>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum EvidenceFailure {
    MissingPrerequisite,
    FailedCheck { seq: u64 },
    UnobservedResult { seq: u64 },
    MaskedStatus { seq: u64 },
    UnparsedCheck { seq: u64 },
    WorkspaceChanged { seq: u64 },
    UncertainMutation { seq: u64 },
    RetryLimitReached { observed: u32, threshold: u32 },
    ArmedBy { seq: u64 },
    SequenceMatched,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GateOutcome {
    Triggered,
    AllowedByException {
        exceptions: Vec<MustAllow>,
    },
    ParseError {
        policy: OnParseError,
        reason: String,
    },
}

impl Gate {
    pub fn snapshot_sha256(&self) -> String {
        crate::snapshot_sha256(self)
    }
}

fn priority(decision: Decision) -> u8 {
    match decision {
        Decision::Deny => 3,
        Decision::Ask => 2,
        Decision::Hint => 1,
        Decision::Allow => 0,
    }
}

impl Policy {
    /// Only kind and tool can rule out evidence before matching. Failed and
    /// unobserved attempts can supersede an older successful prerequisite.
    pub fn history_filter(&self) -> Vec<(EventKind, Option<String>)> {
        let mut filters = Vec::new();
        for gate in &self.gates {
            for spec in gate.condition.events() {
                for &kind in spec.candidate_event_kinds() {
                    filters.push((kind, spec.tool.as_deref().map(canonical_tool)));
                }
            }
            // Invocation IDs join callbacks, even when the post omits the tool or its inputs.
            match &gate.condition {
                Condition::RequireLatest {
                    event,
                    invalidate_on: Some(_),
                }
                | Condition::RequirePrior {
                    event,
                    invalidate_on: Some(_),
                }
                | Condition::ForbidUntil {
                    release_event: event,
                    ..
                } if event.kind == EventKind::PostTool => {
                    filters.push((EventKind::PreTool, None));
                }
                Condition::Count {
                    reset_event: Some(reset),
                    ..
                } if reset.kind == EventKind::PreTool => {
                    filters.extend(EventSpec::POST_RESULTS.iter().map(|&kind| (kind, None)));
                }
                _ => {}
            }
        }
        filters
    }
}

fn scoped_history<'a>(
    history: &'a [RuntimeEvent],
    current: &RuntimeEvent,
) -> Vec<&'a RuntimeEvent> {
    let mut events: Vec<_> = history
        .iter()
        .filter(|h| {
            h.session_id == current.session_id
                && h.workspace_root == current.workspace_root
                && h.outcome != Outcome::Blocked
                && (current.seq == 0 || h.seq < current.seq)
        })
        .collect();
    events.sort_by_key(|h| h.seq);
    events
}

/// Parsing and command structure must not obscure the result of a check.
/// Callers check the required outcome separately.
pub fn is_valid_evidence(event: &RuntimeEvent) -> bool {
    evidence_failure_for(event, None).is_none()
}

/// Check a declared recovery against the observed result, including its command attribution.
pub fn matches_recovery(spec: &EventSpec, event: &RuntimeEvent) -> bool {
    let check = EventMatcher::new(spec);
    check.matches(event, None) == Matched && evidence_failure_for(event, Some(&check)).is_none()
}

fn evidence_failure_for(
    event: &RuntimeEvent,
    target: Option<&EventMatcher<'_>>,
) -> Option<EvidenceFailure> {
    let seq = event.seq;
    let shell = event.shell();
    if !event.parse_ok || shell.as_ref().is_some_and(|s| !s.parse_ok) {
        return Some(EvidenceFailure::UnparsedCheck { seq });
    }
    let shell = shell?;
    if (!shell.has_compound_or_semi && shell.segments.iter().all(|s| s.status_attributable))
        || target.is_some_and(|check| check.target_status_attributable(&shell, event.outcome))
    {
        return None;
    }
    Some(EvidenceFailure::MaskedStatus { seq })
}

fn same_bucket(by: CountBy, current: &RuntimeEvent, past: &RuntimeEvent) -> bool {
    match by {
        CountBy::All => true,
        CountBy::SameSignature => current.signature == past.signature,
        CountBy::ExactCommand => current.exact_fingerprint == past.exact_fingerprint,
    }
}

fn mutation_reason(
    invalidate: &EventMatcher<'_>,
    event: &RuntimeEvent,
    resolver: Option<&PathResolver>,
) -> Option<EvidenceFailure> {
    let seq = event.seq;
    match invalidate.matches(event, resolver) {
        Matched => Some(EvidenceFailure::WorkspaceChanged { seq }),
        Unknown => Some(EvidenceFailure::UncertainMutation { seq }),
        NotMatched => None,
    }
}

// A result can arrive after a write even though the check ran against older files.
fn mutation_during_check(
    before: &[&RuntimeEvent],
    result: &RuntimeEvent,
    invalidate: &EventMatcher<'_>,
    resolver: Option<&PathResolver>,
) -> Option<EvidenceFailure> {
    if result.kind != EventKind::PostTool || result.outcome != Outcome::Ok {
        return None;
    }
    let id = result
        .invocation_id
        .as_deref()
        .filter(|id| !id.is_empty())?;
    let start = before
        .iter()
        .rposition(|e| e.kind == EventKind::PreTool && e.invocation_id.as_deref() == Some(id))?;
    before[start + 1..]
        .iter()
        .rev()
        .find_map(|e| mutation_reason(invalidate, e, resolver))
}

fn condition_reason(
    condition: &Condition,
    current: &RuntimeEvent,
    history: &[&RuntimeEvent],
    resolver: Option<&PathResolver>,
) -> Option<EvidenceFailure> {
    use EvidenceFailure::*;
    match condition {
        Condition::Match {} => None,
        Condition::RequirePrior {
            event,
            invalidate_on,
        }
        | Condition::RequireLatest {
            event,
            invalidate_on,
        } => {
            let latest = matches!(condition, Condition::RequireLatest { .. });
            let check = EventMatcher::new(event);
            let invalidate = invalidate_on.as_ref().map(EventMatcher::new);
            let mut newest_failure = None;
            let mut invalidated = None;
            for (index, &past) in history.iter().enumerate().rev() {
                let seq = past.seq;
                if let Some(invalidate) = invalidate.as_ref().filter(|_| invalidated.is_none()) {
                    invalidated = mutation_reason(invalidate, past, resolver);
                    if invalidated.is_some() && newest_failure.is_some() {
                        break;
                    }
                }
                // An edit explains why an older pass is stale only if a pass existed.
                // RequirePrior may search past failures, but cannot reuse a stale pass.
                let failure = match check.attempt(past, resolver) {
                    NotMatched => continue,
                    Unknown => Some(UnparsedCheck { seq }),
                    Matched if past.outcome == Outcome::Fail => Some(FailedCheck { seq }),
                    Matched
                        if past.kind == EventKind::PostTool
                            && past.outcome == Outcome::Unobserved =>
                    {
                        Some(UnobservedResult { seq })
                    }
                    Matched => match check.status(past) {
                        NotMatched => Some(FailedCheck { seq }),
                        Unknown => Some(UnobservedResult { seq }),
                        Matched => evidence_failure_for(past, Some(&check)),
                    },
                };
                let Some(failure) = failure else {
                    return invalidated.or_else(|| {
                        mutation_during_check(
                            &history[..index],
                            past,
                            invalidate.as_ref()?,
                            resolver,
                        )
                    });
                };
                if latest {
                    return invalidated.or(Some(failure));
                }
                newest_failure.get_or_insert(failure);
            }
            newest_failure.or(Some(MissingPrerequisite))
        }
        Condition::Count {
            event,
            threshold,
            by,
            reset_event,
        } => {
            let counted = EventMatcher::new(event);
            let reset = reset_event.as_ref().map(EventMatcher::new);
            let pair_resets = reset_event
                .as_ref()
                .is_some_and(|e| e.kind == EventKind::PreTool);
            let mut failed = HashSet::new();
            // Include the current attempt only if the counted event itself matches.
            let mut count = u32::from(
                current.outcome != Outcome::Blocked
                    && counted.matches(current, resolver) == Matched,
            );
            for &past in history.iter().rev() {
                if pair_resets
                    && past.outcome == Outcome::Fail
                    && EventSpec::POST_RESULTS.contains(&past.kind)
                {
                    if let Some(id) = past.invocation_id.as_deref() {
                        failed.insert(id);
                    }
                }
                if reset
                    .as_ref()
                    .is_some_and(|m| m.matches(past, resolver) == Matched)
                    && !past
                        .invocation_id
                        .as_deref()
                        .is_some_and(|id| failed.contains(id))
                {
                    break;
                }
                if same_bucket(*by, current, past) && counted.matches(past, resolver) == Matched {
                    count += 1;
                }
            }
            (count >= *threshold).then_some(RetryLimitReached {
                observed: count,
                threshold: *threshold,
            })
        }
        Condition::ForbidUntil {
            arm_event,
            release_event,
        } => {
            let arm = EventMatcher::new(arm_event);
            let release = EventMatcher::new(release_event);
            let mut stale = None;
            for (index, &past) in history.iter().enumerate().rev() {
                if arm.matches(past, resolver) == Matched {
                    return stale.or(Some(ArmedBy { seq: past.seq }));
                }
                if release.matches(past, resolver) == Matched
                    && evidence_failure_for(past, Some(&release)).is_none()
                {
                    // ForbidUntil has no separate invalidate_on. A successful release
                    // check must still cover writes made while it was running.
                    if let Some(reason) = mutation_during_check(
                        &history[..index],
                        past,
                        &EventMatcher::new(&EventSpec::WORKSPACE_WRITE),
                        resolver,
                    ) {
                        stale.get_or_insert(reason);
                        continue;
                    }
                    return None;
                }
            }
            None
        }
        Condition::Sequence { events } => {
            // Ordered subsequence. Each event can advance the sequence at most once.
            let mut stream = history
                .iter()
                .copied()
                .chain((current.outcome != Outcome::Blocked).then_some(current));
            events
                .iter()
                .all(|spec| {
                    let step = EventMatcher::new(spec);
                    stream.any(|e| step.matches(e, resolver) == Matched)
                })
                .then_some(SequenceMatched)
        }
    }
}

/// Severity wins first, then confirmed violations, then policy order.
/// A client unable to ask must deny even if its caller skipped Gate::validate_for.
pub fn evaluate_policy(
    policy: &Policy,
    caps: &ClientCapabilities,
    event: &RuntimeEvent,
    history: &[RuntimeEvent],
    resolver: Option<&PathResolver>,
) -> EvaluationReport {
    try_evaluate_policy(
        policy,
        caps,
        event,
        || Ok::<_, std::convert::Infallible>(history),
        resolver,
    )
    .unwrap()
}

/// Fetch history once, only if a matching, non-exempt gate needs evidence.
/// A failed read must propagate instead of looking like an empty session.
pub fn try_evaluate_policy<H: AsRef<[RuntimeEvent]>, E>(
    policy: &Policy,
    caps: &ClientCapabilities,
    event: &RuntimeEvent,
    load_history: impl FnOnce() -> Result<H, E>,
    resolver: Option<&PathResolver>,
) -> Result<EvaluationReport, E> {
    // A continuation requested by a Stop hook must not request another one.
    if event.kind == EventKind::Stop && event.stop_hook_active {
        return Ok(EvaluationReport {
            decision: Decision::Allow,
            winning_gate: None,
            gate_content_sha256: None,
            evaluations: Vec::new(),
            has_loop: false,
        });
    }
    let history = OnceCell::new();
    let mut load_history = Some(load_history);
    let mut scoped = Vec::new();
    let mut evaluations = Vec::new();
    let mut winner = None;
    let mut best_rank = None;
    let mut decision = Decision::Allow;
    for gate in &policy.gates {
        let trigger = matches_event_spec(&gate.trigger, event, resolver);
        if trigger == NotMatched {
            continue;
        }
        let scope = if gate.applies_when.is_global() {
            Matched
        } else if event.cwd.is_empty() {
            Unknown
        } else {
            let cwd = Path::new(&event.workspace_root).join(&event.cwd);
            matches_applies_when(&gate.applies_when, &cwd).unwrap_or(Unknown)
        };
        if scope == NotMatched {
            continue;
        }

        let exceptions: Vec<_> = gate
            .must_allow
            .iter()
            .filter(|ex| EventMatcher::exception(&ex.event).matches(event, resolver) == Matched)
            .cloned()
            .collect();
        if !exceptions.is_empty() {
            evaluations.push(GateEvaluation {
                gate_id: gate.id.clone(),
                decision: Decision::Allow,
                outcome: GateOutcome::AllowedByException { exceptions },
                reason: None,
            });
            continue;
        }

        let (requested, outcome, reason) = if trigger == Unknown || scope == Unknown {
            let requested = match gate.on_parse_error {
                OnParseError::Allow => Decision::Allow,
                OnParseError::Ask => Decision::Ask,
                OnParseError::Deny => Decision::Deny,
            };
            let reason = if scope == Unknown {
                "workspace scope is unresolved".to_owned()
            } else if event.parse_ok
                && gate.trigger.strict_dynamic_targets
                && event.target_classes.contains(&Some(TargetClass::Dynamic))
            {
                "a dynamic write target cannot be verified. Specify a literal path".to_owned()
            } else {
                event
                    .parse_error
                    .clone()
                    .or_else(|| event.shell()?.parse_error.clone())
                    .unwrap_or_else(|| "event matching is unresolved".to_owned())
            };
            (
                requested,
                GateOutcome::ParseError {
                    policy: gate.on_parse_error,
                    reason,
                },
                None,
            )
        } else if matches!(gate.condition, Condition::Match {}) {
            (gate.decision, GateOutcome::Triggered, None)
        } else {
            if let Some(load) = load_history.take() {
                let events = load()?;
                scoped = scoped_history(history.get_or_init(|| events).as_ref(), event);
            }
            let Some(reason) = condition_reason(&gate.condition, event, &scoped, resolver) else {
                continue;
            };
            (gate.decision, GateOutcome::Triggered, Some(reason))
        };
        let effective =
            if requested == Decision::Ask && (!caps.pre_ask || event.kind != EventKind::PreTool) {
                Decision::Deny
            } else {
                requested
            };
        let rank = (
            priority(effective),
            matches!(outcome, GateOutcome::Triggered),
        );
        evaluations.push(GateEvaluation {
            gate_id: gate.id.clone(),
            decision: effective,
            outcome,
            reason,
        });
        if best_rank.is_none_or(|best| rank > best) {
            best_rank = Some(rank);
            decision = effective;
            winner = Some(gate);
        }
    }
    Ok(EvaluationReport {
        decision,
        winning_gate: winner.cloned(),
        gate_content_sha256: winner.map(Gate::snapshot_sha256),
        evaluations,
        has_loop: event.shell().is_some_and(|s| s.has_loop),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::matcher::fixtures::{event, shell};
    use crate::schema::ClientId;
    use serde_json::{from_value, json, Value};

    const CLAUDE: ClientCapabilities = ClientCapabilities {
        client: ClientId::Claude,
        pre_ask: true,
        post_outcome: true,
        post_exit_code: false,
        post_stderr: true,
        post_tool_failure: true,
    };
    const CODEX: ClientCapabilities = ClientCapabilities {
        client: ClientId::Codex,
        pre_ask: false,
        post_outcome: false,
        post_exit_code: false,
        post_stderr: false,
        post_tool_failure: false,
    };

    fn gate(condition: Value) -> Gate {
        from_value(json!({
            "id":"push", "trigger":{"kind":"pre_tool","tool":"shell","command_regex":"^git push"},
            "condition":condition, "decision":"deny", "message":"run checks","on_parse_error":"allow"
        })).unwrap()
    }

    fn post(seq: u64, cmd: &str, outcome: Outcome) -> RuntimeEvent {
        let mut h = shell(seq, cmd);
        h.kind = EventKind::PostTool;
        h.outcome = outcome;
        h.exit_code = match outcome {
            Outcome::Ok => Some(0),
            Outcome::Fail => Some(1),
            _ => None,
        };
        h
    }

    fn edit(seq: u64, file: &str) -> RuntimeEvent {
        let mut h = event(seq, EventKind::PreTool, "edit");
        h.write_targets.push(file.into());
        h
    }

    fn evaluate(gate: &Gate, current: &RuntimeEvent, history: &[RuntimeEvent]) -> EvaluationReport {
        gate.validate().unwrap();
        let policy = Policy {
            gates: vec![gate.clone()],
            playbooks: vec![],
        };
        evaluate_policy(&policy, &CLAUDE, current, history, None)
    }

    fn push(gate: &Gate, history: &[RuntimeEvent]) -> Decision {
        evaluate(gate, &shell(10, "git push"), history).decision
    }

    #[test]
    fn passing_check_must_start_after_the_last_mutation() {
        let check =
            json!({"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"});
        let mutation = json!({"kind":"pre_tool","effect":"workspace_write"});
        let mut start = shell(2, "pytest");
        let mut end = post(4, "pytest", Outcome::Ok);
        start.invocation_id = Some("t1".into());
        end.invocation_id = start.invocation_id.clone();
        let armed = edit(1, "first");
        for condition in [
            json!({"type":"require_latest","event":check,"invalidate_on":mutation}),
            json!({"type":"require_prior","event":check,"invalidate_on":mutation}),
            json!({"type":"forbid_until","arm_event":mutation,"release_event":check}),
        ] {
            let rule = gate(condition);
            for (change, reason) in [
                (
                    edit(3, "src/a.py"),
                    EvidenceFailure::WorkspaceChanged { seq: 3 },
                ),
                (
                    shell(3, "rm $BUILD/*.tmp"),
                    EvidenceFailure::UncertainMutation { seq: 3 },
                ),
                (
                    shell(3, "python -c 'print(1)'"),
                    EvidenceFailure::UncertainMutation { seq: 3 },
                ),
            ] {
                let mut history = vec![armed.clone(), start.clone(), change, end.clone()];
                let report = evaluate(&rule, &shell(10, "git push"), &history);
                assert_eq!(report.decision, Decision::Deny, "{:?}", rule.condition);
                assert_eq!(report.evaluations[0].reason, Some(reason));
                history.push(post(5, "pytest", Outcome::Ok));
                assert_eq!(push(&rule, &history), Decision::Allow);
                history.pop();
                history[1].invocation_id = Some("other".into());
                assert_eq!(push(&rule, &history), Decision::Allow);
                history[1] = start.clone();
                history[1].session_id = "outside".into();
                assert_eq!(push(&rule, &history), Decision::Allow);
                history[1] = start.clone();
                history[1].workspace_root = "/elsewhere".into();
                assert_eq!(push(&rule, &history), Decision::Allow);
            }
            let mut blocked = edit(3, "src/a.py");
            blocked.outcome = Outcome::Blocked;
            for harmless in [
                blocked,
                shell(3, "echo x > /tmp/a"),
                shell(3, "echo x 2>/dev/null"),
            ] {
                assert_eq!(
                    push(
                        &rule,
                        &[armed.clone(), start.clone(), harmless, end.clone()]
                    ),
                    Decision::Allow
                );
            }
        }
    }

    #[test]
    fn retry_reset_requires_a_confirmed_write_without_a_correlated_failure() {
        let rule = gate(json!({"type":"count","threshold":1,
            "event":{"kind":"post_tool","command_regex":"^pytest","outcome":"fail"},
            "reset_event":{"kind":"pre_tool","effect":"workspace_write"}}));
        let failed = post(1, "pytest", Outcome::Fail);
        for mut write in [edit(2, "lib.py"), shell(2, "echo x > lib.py")] {
            write.invocation_id = Some("e1".into());
            assert_eq!(
                push(&rule, &[failed.clone(), write.clone()]),
                Decision::Allow
            );
            for kind in [EventKind::PostTool, EventKind::PostToolFailure] {
                let mut end = write.clone();
                end.seq = 3;
                end.kind = kind;
                end.outcome = Outcome::Fail;
                let mut history = [failed.clone(), write.clone(), end];
                assert_eq!(push(&rule, &history), Decision::Deny);
                history[2].invocation_id = Some("different".into());
                assert_eq!(push(&rule, &history), Decision::Allow);
                history[2].invocation_id = write.invocation_id.clone();
                history[2].kind = EventKind::PostTool;
                history[2].outcome = Outcome::Ok;
                assert_eq!(push(&rule, &history), Decision::Allow);
            }
            write.outcome = Outcome::Blocked;
            assert_eq!(push(&rule, &[failed.clone(), write]), Decision::Deny);
        }
        for cmd in [
            "echo x > /tmp/out",
            "echo x > /dev/null",
            "echo x > $LOG",
            "node -e x",
            "echo 'bad",
        ] {
            assert_eq!(
                push(&rule, &[failed.clone(), shell(2, cmd)]),
                Decision::Deny,
                "{cmd}"
            );
        }
    }

    #[test]
    fn history_reads_are_lazy_and_errors_propagate_only_when_evidence_is_needed() {
        let rule = gate(json!({"type":"require_latest",
            "event":{"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"}}));
        let policy = Policy {
            gates: vec![rule],
            playbooks: vec![],
        };
        let unavailable = || Err::<Vec<RuntimeEvent>, _>("read failed");
        let status =
            try_evaluate_policy(&policy, &CLAUDE, &shell(1, "git status"), unavailable, None);
        assert_eq!(status.unwrap().decision, Decision::Allow);
        let push = try_evaluate_policy(&policy, &CLAUDE, &shell(1, "git push"), unavailable, None);
        assert_eq!(push.unwrap_err(), "read failed");
    }

    #[test]
    fn exceptions_are_gate_local_and_require_complete_input() {
        let mut rule = gate(json!({"type":"match"}));
        rule.must_allow = vec![from_value(json!({
            "event":{"kind":"pre_tool","tool":"shell","command_regex":"^git push --dry-run$"},
            "reason":"no changes"
        }))
        .unwrap()];
        for decision in [Decision::Ask, Decision::Deny, Decision::Hint] {
            rule.decision = decision;
            let report = evaluate(&rule, &shell(1, "git push --dry-run"), &[]);
            assert_eq!(report.decision, Decision::Allow);
            assert_eq!(
                report.evaluations[0].outcome,
                GateOutcome::AllowedByException {
                    exceptions: rule.must_allow.clone()
                }
            );
            assert_eq!(push(&rule, &[]), decision);
        }
        let other = gate(json!({"type":"match"}));
        rule.id = "dry-run".into();
        let policy = Policy {
            gates: vec![rule.clone(), other],
            playbooks: vec![],
        };
        let report = evaluate_policy(&policy, &CLAUDE, &shell(1, "git push --dry-run"), &[], None);
        assert_eq!(report.winning_gate.unwrap().id, "push");
        assert_eq!(report.evaluations.len(), 2);

        rule.on_parse_error = OnParseError::Deny;
        rule.must_allow[0].event.command_regex = None;
        let report = evaluate(&rule, &shell(1, "echo 'bad"), &[]);
        assert_eq!(report.decision, Decision::Deny);
        assert!(matches!(
            report.evaluations[0].outcome,
            GateOutcome::ParseError { .. }
        ));
    }

    #[test]
    fn a_dry_run_exception_cannot_authorize_a_second_command() {
        let mut rule = gate(json!({"type":"match"}));
        rule.must_allow = vec![from_value(json!({
            "event":{"kind":"pre_tool","tool":"shell","command_regex":"^git push --dry-run$"},
            "reason":"dry run"
        }))
        .unwrap()];
        for raw in [
            "git push --dry-run; git push --force",
            "git push --force && git push --dry-run",
        ] {
            assert_eq!(
                evaluate(&rule, &shell(1, raw), &[]).decision,
                Decision::Deny,
                "{raw}"
            );
        }
    }

    #[test]
    fn a_path_exception_does_not_exempt_other_or_unparsed_targets() {
        let mut rule = gate(json!({"type":"match"}));
        rule.trigger = from_value(json!({"kind":"pre_tool","path_globs":["**/.env*"]})).unwrap();
        rule.must_allow = vec![from_value(json!({
            "event":{"kind":"pre_tool","path_globs":["**/.env.example"]},
            "reason":"example credentials"
        }))
        .unwrap()];
        let mut current = edit(1, ".env.example");
        assert_eq!(evaluate(&rule, &current, &[]).decision, Decision::Allow);
        current.write_targets.push(".env".into());
        assert_eq!(evaluate(&rule, &current, &[]).decision, Decision::Deny);
        current.write_targets.pop();
        current.parse_ok = false;
        assert_eq!(evaluate(&rule, &current, &[]).decision, Decision::Deny);
    }

    #[test]
    fn a_historical_edit_uses_its_own_working_directory() {
        let tmp = tempfile::tempdir().unwrap();
        let src = tmp.path().join("src");
        std::fs::create_dir(&src).unwrap();
        let resolver = PathResolver::new(tmp.path(), ".").unwrap();
        let rule = gate(json!({
            "type":"require_latest", "event":{"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"},
            "invalidate_on":{"kind":"pre_tool","tool":"edit","path_globs":["src/*.rs"]}
        }));
        let policy = Policy {
            gates: vec![rule],
            playbooks: vec![],
        };
        let mut current = shell(3, "git push");
        let mut history = [post(1, "pytest", Outcome::Ok), edit(2, "lib.rs")];
        for e in history.iter_mut().chain([&mut current]) {
            e.workspace_root = tmp.path().to_str().unwrap().into();
            e.cwd = e.workspace_root.clone();
        }
        history[1].cwd = src.to_str().unwrap().into();
        for resolver in [None, Some(&resolver)] {
            assert_eq!(
                evaluate_policy(&policy, &CLAUDE, &current, &history, resolver).decision,
                Decision::Deny
            );
        }
    }

    #[test]
    fn parse_error_actions_are_recorded_and_unsupported_asks_deny() {
        let mut rule = gate(json!({"type":"match"}));
        let mut raw_only = shell(1, "echo 'bad");
        raw_only.parsed_shell = None;
        raw_only.parse_error = None;
        let report = evaluate(&rule, &raw_only, &[]);
        assert!(matches!(&report.evaluations[0].outcome,
            GateOutcome::ParseError { reason, .. } if reason == "unclosed shell quote"));
        for (policy, expected) in [
            (OnParseError::Allow, Decision::Allow),
            (OnParseError::Ask, Decision::Ask),
            (OnParseError::Deny, Decision::Deny),
        ] {
            rule.on_parse_error = policy;
            for raw in ["echo 'bad", &"x".repeat(65_537)] {
                let e = shell(1, raw);
                let report = evaluate(&rule, &e, &[]);
                assert_eq!(report.decision, expected);
                assert_eq!(
                    report.evaluations[0].outcome,
                    GateOutcome::ParseError {
                        policy,
                        reason: e.parse_error.unwrap()
                    }
                );
            }
        }
        rule.on_parse_error = OnParseError::Ask;
        assert!(rule.validate_for(&CODEX).is_err());
        let policy = Policy {
            gates: vec![rule],
            playbooks: vec![],
        };
        let report = evaluate_policy(&policy, &CODEX, &shell(1, "echo 'bad"), &[], None);
        assert_eq!(report.decision, Decision::Deny);
        assert!(matches!(
            report.evaluations[0].outcome,
            GateOutcome::ParseError {
                policy: OnParseError::Ask,
                ..
            }
        ));
    }

    #[test]
    fn dynamic_code_mode_and_damaged_patches_keep_known_denials() {
        let mut rule = gate(json!({"type":"match"}));
        rule.trigger = from_value(json!({"kind":"pre_tool","path_globs":["**/.env*"],
            "exclude_globs":["**/.env.example"]}))
        .unwrap();
        rule.on_parse_error = OnParseError::Ask;
        for (name, input, expected) in [
            ("exec", "tools.exec_command({cmd: dynamic})", Decision::Ask),
            (
                "exec",
                "tools.exec_command({cmd:'rm .env'}); tools.apply_patch(x)",
                Decision::Deny,
            ),
            (
                "apply_patch",
                "*** Begin Patch\n*** Update File: .env.example\n*** End Patch",
                Decision::Ask,
            ),
            (
                "apply_patch",
                "*** Begin Patch\n*** Delete File: .env\nbad",
                Decision::Deny,
            ),
        ] {
            let targets = crate::patch::extract_edit_targets(name, &json!(input));
            let mut e = event(1, EventKind::PreTool, name);
            e.write_targets = targets.paths;
            e.parse_ok = targets.parse_ok;
            e.parse_error = targets.parse_error;
            assert_eq!(evaluate(&rule, &e, &[]).decision, expected, "{input}");
        }
        assert_eq!(
            evaluate(&rule, &shell(1, "rm .env; echo 'bad"), &[]).decision,
            Decision::Deny
        );
    }

    #[test]
    fn relative_tool_directories_are_scoped_to_the_event_workspace() {
        let root = tempfile::tempdir().unwrap();
        std::fs::create_dir(root.path().join("tests")).unwrap();
        std::fs::create_dir(root.path().join(".git")).unwrap();
        std::fs::write(root.path().join("Cargo.toml"), "").unwrap();
        let mut rule = gate(json!({"type":"match"}));
        rule.applies_when.workspace_types.push("rust".into());
        rule.applies_when
            .workspace_markers_none
            .push("disabled".into());
        let mut e = shell(1, "git push");
        e.workspace_root = root.path().to_str().unwrap().into();
        e.cwd = "tests".into();
        assert_eq!(evaluate(&rule, &e, &[]).decision, Decision::Deny);
        std::fs::write(root.path().join("disabled"), "").unwrap();
        assert_eq!(evaluate(&rule, &e, &[]).decision, Decision::Allow);
    }

    #[test]
    fn missing_scope_information_uses_the_gates_explicit_error_policy() {
        let mut rule = gate(json!({"type":"match"}));
        rule.applies_when
            .workspace_markers_none
            .push("disabled".into());
        rule.on_parse_error = OnParseError::Ask;
        let mut e = shell(1, "git push");
        e.cwd.clear();
        let report = evaluate(&rule, &e, &[]);
        assert_eq!(report.decision, Decision::Ask);
        assert!(matches!(
            report.evaluations[0].outcome,
            GateOutcome::ParseError { .. }
        ));
    }

    #[test]
    fn prerequisites_never_convert_masked_or_malformed_checks_into_parse_error_allows() {
        for kind in ["require_prior", "require_latest"] {
            let rule = gate(json!({"type":kind, "event":{
                "kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"
            }}));
            assert_eq!(push(&rule, &[]), Decision::Deny);
            for raw in [
                "pytest || true",
                "pytest; echo ok",
                "pytest\necho ok",
                "pytest | tail -5",
                "pytest &",
                "pytest & wait",
                "(pytest) || echo ok",
                "bash -c 'pytest; true'",
                r"bash -c $'pytest\necho ok'",
                "echo $(pytest)",
                "echo $(( $(pytest) ))",
                "true || pytest",
                "! pytest",
                "pytest 'bad",
                "echo hi # don't",
                "echo 'bad",
            ] {
                let h = post(1, raw, Outcome::Ok);
                let report = evaluate(&rule, &shell(2, "git push"), &[h]);
                assert_eq!(report.decision, Decision::Deny, "{kind}: {raw}");
                assert_eq!(report.evaluations[0].outcome, GateOutcome::Triggered);
            }
            for raw in ["pytest || true", "pytest\necho ok"] {
                let mut unparsed = post(1, raw, Outcome::Ok);
                unparsed.parsed_shell = None;
                assert_eq!(push(&rule, &[unparsed]), Decision::Deny);
            }
            for raw in [
                "pytest # don't",
                "cd dir && pytest",
                "pytest && echo ok",
                "pytest\n",
                "pytest\n# comment\n",
                "pytest \\\n -q",
                "bash -lc 'cd dir && pytest'",
                "echo setup\npytest",
            ] {
                assert_eq!(
                    push(&rule, &[post(1, raw, Outcome::Ok)]),
                    Decision::Allow,
                    "{kind}: {raw}"
                );
            }
            for outcome in [Outcome::Fail, Outcome::Unobserved, Outcome::Blocked] {
                assert_eq!(push(&rule, &[post(1, "pytest", outcome)]), Decision::Deny);
            }
        }
    }

    #[test]
    fn only_the_matching_command_can_prove_a_prerequisite() {
        let rule = gate(json!({"type":"require_latest", "event":{
            "kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"
        }}));
        for raw in [
            "pytest\necho ok",
            "pytest && echo ok\ntrue",
            "echo $(pytest)",
        ] {
            let event = post(2, raw, Outcome::Ok);
            assert!(!is_valid_evidence(&event), "{raw}");
            assert_eq!(
                push(&rule, &[post(1, "pytest", Outcome::Ok), event]),
                Decision::Deny,
                "{raw}"
            );
        }
        for raw in ["cd dir && pytest", "pytest && echo ok", "pytest\n# ok\n"] {
            assert!(is_valid_evidence(&post(1, raw, Outcome::Ok)), "{raw}");
        }
    }

    #[test]
    fn edits_invalidate_both_requirements_but_blocked_and_foreign_events_do_not() {
        for kind in ["require_prior", "require_latest"] {
            let rule = gate(json!({"type":kind,
                "event":{"kind":"post_tool","tool":"shell","command_regex":"^pytest","exit_code":0},
                "invalidate_on":{"kind":"pre_tool","tool":"edit","path_globs":["**/*.py"]}
            }));
            let pass = post(2, "pytest", Outcome::Ok);
            let mut change = edit(3, "app.py");
            assert_eq!(push(&rule, &[change.clone(), pass.clone()]), Decision::Deny);
            change.outcome = Outcome::Blocked;
            assert_eq!(
                push(&rule, &[pass.clone(), change.clone()]),
                Decision::Allow
            );
            change.outcome = Outcome::Unobserved;
            change.workspace_root = "/other".into();
            assert_eq!(push(&rule, &[pass.clone(), change]), Decision::Allow);
            assert_eq!(
                push(&rule, &[pass.clone(), edit(1, "app.py")]),
                Decision::Allow
            );
            let mut foreign = pass.clone();
            foreign.workspace_root = "/other".into();
            let mut session = pass;
            session.session_id = "s2".into();
            assert_eq!(
                push(&rule, &[foreign, session, post(11, "pytest", Outcome::Ok)]),
                Decision::Deny
            );
        }
    }

    #[test]
    fn latest_uses_the_attempt_identity_before_its_status_filters() {
        let rule = gate(json!({"type":"require_latest","event":{
            "kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok","exit_code":0
        }}));
        let pass = post(1, "pytest", Outcome::Ok);
        let mut failure = post(2, "pytest", Outcome::Fail);
        failure.kind = EventKind::PostToolFailure;
        for newer in [
            failure,
            post(2, "pytest -q", Outcome::Fail),
            post(2, "pytest", Outcome::Unobserved),
            post(2, "pytest || true", Outcome::Ok),
            post(2, "pytest\necho ok", Outcome::Ok),
            post(2, "pytest 'bad", Outcome::Ok),
        ] {
            assert_eq!(push(&rule, &[pass.clone(), newer]), Decision::Deny);
        }
        assert_eq!(
            push(&rule, &[pass.clone(), post(2, "pytest", Outcome::Blocked)]),
            Decision::Allow
        );
        assert_eq!(
            push(&rule, &[pass, post(2, "other", Outcome::Fail)]),
            Decision::Allow
        );
    }

    #[test]
    fn mixed_failure_callbacks_share_conditions_without_turning_pipes_into_passes() {
        let fail =
            json!({"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"fail"});
        let ok =
            json!({"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"});
        let pass = post(1, "pytest", Outcome::Ok);
        let mut direct = post(2, "pytest", Outcome::Fail);
        direct.kind = EventKind::PostToolFailure;
        direct.exit_code = None;
        let mut piped = post(3, "pytest | tail -5", Outcome::Fail);
        piped.exit_code = None;
        let masked = post(4, "pytest | tail -5", Outcome::Ok);
        let failures = [direct.clone(), piped.clone()];
        let count = gate(json!({"type":"count","event":fail,"threshold":2}));
        assert_eq!(push(&count, &failures), Decision::Deny);
        assert_eq!(
            push(&count, &[direct.clone(), masked.clone()]),
            Decision::Allow
        );
        let sequence = gate(json!({"type":"sequence","events":[fail,fail]}));
        assert_eq!(push(&sequence, &failures), Decision::Deny);
        let latest = gate(json!({"type":"require_latest","event":ok}));
        let prior = gate(json!({"type":"require_prior","event":ok}));
        let invalidate = gate(json!({"type":"require_prior","event":ok,"invalidate_on":fail}));
        let arm = gate(json!({"type":"forbid_until","arm_event":fail,"release_event":ok}));
        assert_eq!(
            push(&latest, &[pass.clone(), masked.clone()]),
            Decision::Deny
        );
        for failure in failures {
            let history = [pass.clone(), failure.clone()];
            assert_eq!(push(&latest, &history), Decision::Deny);
            assert_eq!(push(&prior, &history), Decision::Allow);
            assert_eq!(push(&invalidate, &history), Decision::Deny);
            assert_eq!(
                push(&arm, &[failure.clone(), masked.clone()]),
                Decision::Deny
            );
            assert_eq!(
                push(&arm, &[failure, post(5, "pytest", Outcome::Ok)]),
                Decision::Allow
            );
        }
        let mixed = [pass, direct, piped];
        assert_eq!(push(&latest, &mixed), Decision::Deny);
        assert_eq!(push(&arm, &mixed), Decision::Deny);
    }

    #[test]
    fn legacy_failure_selectors_remain_transport_specific_in_permissive_positions() {
        let change = edit(1, "lib.py");
        let mut direct = post(2, "pytest", Outcome::Fail);
        direct.kind = EventKind::PostToolFailure;
        let hidden = post(2, "pytest | tail", Outcome::Fail);
        let edit_spec = json!({"kind":"pre_tool","tool":"edit"});
        let mut masked_direct = hidden.clone();
        masked_direct.kind = EventKind::PostToolFailure;
        let legacy_release = gate(json!({"type":"forbid_until","arm_event":edit_spec,
            "release_event":{"kind":"post_tool_failure","tool":"shell","outcome":"fail"}}));
        assert_eq!(
            push(&legacy_release, &[change.clone(), masked_direct]),
            Decision::Deny
        );
        for (kind, expected) in [
            ("post_tool_failure", Decision::Deny),
            ("post_tool", Decision::Allow),
        ] {
            let failure = json!({"kind":kind,"outcome":"fail","tool":"shell"});
            for condition in [
                json!({"type":"count","event":edit_spec,"threshold":1,"reset_event":failure}),
                json!({"type":"forbid_until","arm_event":edit_spec,"release_event":failure}),
            ] {
                let rule = gate(condition);
                assert_eq!(
                    push(&rule, &[change.clone(), direct.clone()]),
                    Decision::Allow
                );
                assert_eq!(
                    push(&rule, &[change.clone(), hidden.clone()]),
                    expected,
                    "{kind}: {:?}",
                    rule.condition
                );
            }
        }
        let mut rule = gate(json!({"type":"match"}));
        rule.trigger = from_value(json!({"kind":"post_tool_failure","tool":"shell"})).unwrap();
        rule.must_allow.push(
            from_value(json!({
                "event":{"kind":"post_tool_failure","tool":"shell","command_regex":"^pytest"},
                "reason":"direct callback only"
            }))
            .unwrap(),
        );
        assert!(evaluate(&rule, &hidden, &[]).evaluations.is_empty());
        assert!(matches!(
            evaluate(&rule, &direct, &[]).evaluations[0].outcome,
            GateOutcome::AllowedByException { .. }
        ));
    }

    #[test]
    fn resets_precede_both_retry_bucket_filters() {
        for by in ["same_signature", "exact_command"] {
            let mut rule = gate(json!({"type":"count","threshold":2,"by":by,
                "event":{"kind":"post_tool","tool":"shell","outcome":"fail"},
                "reset_event":{"kind":"pre_tool","tool":"edit","path_globs":["**/*.py","**/*.rs"]}
            }));
            rule.trigger.command_regex = Some("^pytest".into());
            let current = shell(10, "pytest -q");
            let earlier = post(1, "pytest -q", Outcome::Fail);
            let later = post(3, "pytest -q", Outcome::Fail);
            let outcome = |middle: RuntimeEvent| {
                evaluate(&rule, &current, &[earlier.clone(), middle, later.clone()]).decision
            };
            for file in ["src/main.rs", "tests/test_app.py"] {
                assert_eq!(outcome(edit(2, file)), Decision::Allow, "{by}");
            }
            assert_eq!(outcome(edit(2, "README.md")), Decision::Deny);
            let mut blocked = edit(2, "app.py");
            blocked.outcome = Outcome::Blocked;
            assert_eq!(outcome(blocked), Decision::Deny);
            let mut other = edit(2, "app.py");
            other.workspace_root = "/elsewhere".into();
            assert_eq!(outcome(other), Decision::Deny);
            let mut foreign = earlier.clone();
            foreign.workspace_root = "/elsewhere".into();
            assert_eq!(
                evaluate(&rule, &current, &[foreign, later.clone()]).decision,
                Decision::Allow
            );
            let changed = post(1, "pytest -v", Outcome::Fail);
            let expected = if by == "same_signature" {
                Decision::Deny
            } else {
                Decision::Allow
            };
            assert_eq!(
                evaluate(&rule, &current, &[changed, later.clone()]).decision,
                expected
            );

            if let Condition::Count { reset_event, .. } = &mut rule.condition {
                *reset_event = Some(from_value(json!({"kind":"user_prompt_submit"})).unwrap());
            }
            let prompt = event(2, EventKind::UserPromptSubmit, "");
            assert_eq!(
                evaluate(&rule, &current, &[earlier, prompt, later]).decision,
                Decision::Allow
            );
        }
    }

    #[test]
    fn count_includes_a_matching_current_attempt_and_exposes_loops() {
        let mut rule = gate(json!({"type":"count","threshold":2,
            "event":{"kind":"pre_tool","tool":"shell","command_regex":"^python sync"}}));
        rule.trigger.command_regex = Some("^python sync".into());
        let current = shell(2, "1..5 | %{python sync.py}");
        let first = evaluate(&rule, &current, &[]);
        assert!(first.has_loop);
        assert_eq!(first.decision, Decision::Allow);
        let second = evaluate(&rule, &current, &[shell(1, "python sync.py")]);
        assert!(second.has_loop);
        assert_eq!(second.decision, Decision::Deny);
    }

    #[test]
    fn forbid_until_only_releases_on_a_real_in_scope_event() {
        let rule = gate(json!({"type":"forbid_until",
            "arm_event":{"kind":"pre_tool","tool":"edit"},
            "release_event":{"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"}
        }));
        let arm = edit(1, "src/lib.rs");
        let release = post(2, "pytest", Outcome::Ok);
        let mut blocked = arm.clone();
        blocked.outcome = Outcome::Blocked;
        let mut other = arm.clone();
        other.workspace_root = "/elsewhere".into();
        assert_eq!(push(&rule, &[blocked, other]), Decision::Allow);
        let mut foreign = release.clone();
        foreign.workspace_root = "/elsewhere".into();
        for h in [
            foreign,
            post(2, "pytest", Outcome::Blocked),
            post(2, "pytest || true", Outcome::Ok),
            post(2, "pytest\necho ok", Outcome::Ok),
            post(2, "echo hi # don't", Outcome::Ok),
            post(2, "echo 'bad", Outcome::Ok),
            post(2, "pytest 'bad", Outcome::Ok),
        ] {
            assert_eq!(push(&rule, &[arm.clone(), h]), Decision::Deny);
        }
        assert_eq!(
            push(&rule, &[arm.clone(), release.clone()]),
            Decision::Allow
        );
        assert_eq!(
            push(
                &rule,
                &[arm.clone(), post(2, "echo setup\npytest", Outcome::Ok)]
            ),
            Decision::Allow
        );
        assert_eq!(
            push(&rule, &[arm, release, edit(3, "x.rs")]),
            Decision::Deny
        );
    }

    #[test]
    fn sequence_requires_order_distinct_events_and_the_same_workspace() {
        let rule = gate(json!({"type":"sequence","events":[
            {"kind":"pre_tool","tool":"edit"}, {"kind":"post_tool","tool":"shell","outcome":"fail"}
        ]}));
        let failed = post(2, "pytest", Outcome::Fail);
        assert_eq!(
            push(&rule, &[failed.clone(), shell(1, "ls"), edit(1, "a")]),
            Decision::Deny
        );
        assert_eq!(
            push(&rule, &[failed.clone(), edit(3, "a")]),
            Decision::Allow
        );
        let mut blocked = edit(1, "a");
        blocked.outcome = Outcome::Blocked;
        let mut foreign = edit(1, "a");
        foreign.workspace_root = "/elsewhere".into();
        assert_eq!(push(&rule, &[blocked, foreign, failed]), Decision::Allow);
        let repeated = gate(json!({"type":"sequence","events":[
            {"kind":"pre_tool","tool":"shell"}, {"kind":"pre_tool","tool":"shell"}
        ]}));
        assert_eq!(push(&repeated, &[]), Decision::Allow);
        assert_eq!(push(&repeated, &[shell(1, "ls")]), Decision::Deny);
    }

    #[test]
    fn confirmed_hits_win_parse_error_ties_in_either_order_but_not_over_higher_severity() {
        let mut uncertain = gate(json!({"type":"match"}));
        uncertain.id = "test-before-release".into();
        uncertain.trigger.command_regex = Some("^uv publish".into());
        uncertain.on_parse_error = OnParseError::Deny;
        for (raw, id, trigger) in [
            (
                "git push --force; echo 'bad",
                "git-history",
                json!({"kind":"pre_tool","command_regex":"^git push --force"}),
            ),
            (
                "rm .env; echo 'bad",
                "private-env",
                json!({"kind":"pre_tool","path_globs":["**/.env"]}),
            ),
        ] {
            let mut hit = gate(json!({"type":"match"}));
            hit.id = id.into();
            hit.trigger = from_value(trigger).unwrap();
            let event = shell(1, raw);
            for gates in [
                vec![uncertain.clone(), hit.clone()],
                vec![hit.clone(), uncertain.clone()],
            ] {
                let policy = Policy {
                    gates,
                    playbooks: vec![],
                };
                let report = evaluate_policy(&policy, &CLAUDE, &event, &[], None);
                assert_eq!(report.winning_gate.as_ref(), Some(&hit), "{raw}");
                assert_eq!(report.gate_content_sha256, Some(hit.snapshot_sha256()));
                assert_eq!(report.evaluations.len(), 2);
                for entry in report.evaluations {
                    assert_eq!(entry.decision, Decision::Deny);
                    assert_eq!(entry.outcome == GateOutcome::Triggered, entry.gate_id == id);
                }
            }
            hit.decision = Decision::Ask;
            let policy = Policy {
                gates: vec![hit, uncertain.clone()],
                playbooks: vec![],
            };
            let report = evaluate_policy(&policy, &CLAUDE, &event, &[], None);
            assert_eq!(report.winning_gate.as_ref(), Some(&uncertain));
        }
    }

    #[test]
    fn prerequisite_reasons_distinguish_unknown_attempts_and_workspace_changes() {
        let current = shell(9, "git push");
        let pass = post(1, "pytest", Outcome::Ok);
        let mut uncertain = edit(2, "readme.txt");
        uncertain.parse_ok = false;
        let mut failure = post(2, "pytest", Outcome::Fail);
        failure.kind = EventKind::PostToolFailure;
        for kind in ["require_prior", "require_latest"] {
            let rule = gate(json!({"type":kind,
                "event":{"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"},
                "invalidate_on":{"kind":"pre_tool","tool":"edit","path_globs":["**/*.py"]}
            }));
            for (history, expected) in [
                (vec![], json!({"kind":"missing_prerequisite"})),
                (
                    vec![edit(1, "file.py")],
                    json!({"kind":"missing_prerequisite"}),
                ),
                (
                    vec![failure.clone()],
                    json!({"kind":"failed_check","seq":2}),
                ),
                (
                    vec![post(2, "pytest", Outcome::Fail)],
                    json!({"kind":"failed_check","seq":2}),
                ),
                (
                    vec![post(3, "pytest", Outcome::Unobserved)],
                    json!({"kind":"unobserved_result","seq":3}),
                ),
                (
                    vec![post(4, "pytest | tail -5", Outcome::Ok)],
                    json!({"kind":"masked_status","seq":4}),
                ),
                (
                    vec![post(5, "echo 'bad", Outcome::Ok)],
                    json!({"kind":"unparsed_check","seq":5}),
                ),
                (
                    vec![post(6, "pytest 'bad", Outcome::Ok)],
                    json!({"kind":"unparsed_check","seq":6}),
                ),
                (
                    vec![pass.clone(), edit(7, "lib.py")],
                    json!({"kind":"workspace_changed","seq":7}),
                ),
                (
                    vec![pass.clone(), failure.clone(), edit(7, "lib.py")],
                    json!({"kind":"workspace_changed","seq":7}),
                ),
                (
                    vec![pass.clone(), uncertain.clone()],
                    json!({"kind":"uncertain_mutation","seq":2}),
                ),
            ] {
                let report = evaluate(&rule, &current, &history);
                assert_eq!(report.decision, Decision::Deny);
                let entry = &report.evaluations[0];
                assert_eq!(entry.outcome, GateOutcome::Triggered);
                assert_eq!(json!(entry)["reason"], expected, "{kind}");
            }
            assert_eq!(
                push(&rule, &[pass.clone(), failure.clone()]),
                if kind == "require_prior" {
                    Decision::Allow
                } else {
                    Decision::Deny
                }
            );
        }
    }

    #[test]
    fn latest_ignores_literal_heredoc_data_but_not_an_unknown_command() {
        let rule = gate(json!({"type":"require_latest","event":{
            "kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"
        }}));
        let history = [
            post(1, "pytest", Outcome::Ok),
            post(2, "cat <<'EOF'\npytest || true\nEOF", Outcome::Ok),
        ];
        assert_eq!(push(&rule, &history), Decision::Allow);
        let report = evaluate(
            &rule,
            &shell(4, "git push"),
            &[history[0].clone(), post(3, "echo 'bad", Outcome::Ok)],
        );
        assert_eq!(report.decision, Decision::Deny);
        assert_eq!(
            json!(report.evaluations[0])["reason"],
            json!({"kind":"unparsed_check","seq":3})
        );
    }

    #[test]
    fn stateful_reasons_report_actual_counts_arming_events_and_sequences() {
        let current = shell(8, "git push");
        let history = [
            edit(1, "a.py"),
            post(2, "pytest", Outcome::Fail),
            post(3, "pytest", Outcome::Fail),
            post(4, "pytest", Outcome::Fail),
        ];
        for (condition, expected) in [
            (
                json!({"type":"count","threshold":2,"event":{"kind":"post_tool","outcome":"fail"},"reset_event":{"kind":"pre_tool","tool":"edit"}}),
                json!({"kind":"retry_limit_reached","observed":3,"threshold":2}),
            ),
            (
                json!({"type":"forbid_until","arm_event":{"kind":"pre_tool","tool":"edit"},"release_event":{"kind":"post_tool","outcome":"ok"}}),
                json!({"kind":"armed_by","seq":1}),
            ),
            (
                json!({"type":"sequence","events":[{"kind":"pre_tool","tool":"edit"},{"kind":"post_tool","outcome":"fail"}]}),
                json!({"kind":"sequence_matched"}),
            ),
        ] {
            let report = evaluate(&gate(condition), &current, &history);
            assert_eq!(report.decision, Decision::Deny);
            assert_eq!(json!(report.evaluations[0])["reason"], expected);
        }
        let old = json!({"gate_id":"push","decision":"deny","outcome":"triggered"});
        let saved: GateEvaluation = from_value(old.clone()).unwrap();
        assert_eq!(json!(saved), old);
        let stateless = evaluate(&gate(json!({"type":"match"})), &current, &[]);
        assert_eq!(stateless.evaluations, [saved]);
    }

    #[test]
    fn multi_gate_priority_is_stable_and_snapshots_are_independent_of_later_edits() {
        let mut policy = Policy {
            gates: vec![],
            playbooks: vec![],
        };
        let e = shell(1, "git push");
        for decision in [
            Decision::Allow,
            Decision::Hint,
            Decision::Ask,
            Decision::Deny,
        ] {
            let mut rule = gate(json!({"type":"match"}));
            rule.decision = decision;
            if decision != Decision::Deny {
                rule.id = format!("{decision:?}");
            }
            policy.gates.push(rule);
            let report = evaluate_policy(&policy, &CLAUDE, &e, &[], None);
            assert_eq!(report.decision, decision);
            assert_eq!(report.winning_gate.as_ref(), policy.gates.last());
        }
        let mut tie = gate(json!({"type":"match"}));
        tie.id = "another".into();
        policy.gates.push(tie);
        let report = evaluate_policy(&policy, &CLAUDE, &e, &[], None);
        assert_eq!(report.winning_gate.as_ref().unwrap().id, "push");
        let digest = report.gate_content_sha256.unwrap();
        assert_eq!(
            digest,
            "b7223b7ee1c0d8c5e052c1a9169ca0d4bc7decc4075af964216e533989531abd"
        );
        policy.gates[3].message.push('!');
        assert_ne!(digest, policy.gates[3].snapshot_sha256());
        assert_eq!(digest, report.winning_gate.unwrap().snapshot_sha256());
    }
}
