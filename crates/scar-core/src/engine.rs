//! Evaluate one event without mutating policy or history.

use std::collections::{HashMap, HashSet};
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::matcher::{
    canonical_tool, matches_applies_when, EventMatcher, MatcherCache, RuntimeEvent,
};
use crate::operation::{ExecutionMode, FindingKind, OperationFacts, RunnerKind, TestSelection};
use crate::path::{PathResolver, TargetClass};
use crate::schema::TriState::{Matched, NotMatched, Unknown};
use crate::schema::{
    ClientCapabilities, Condition, CountBy, Decision, Effect, EventKind, EventSpec, Gate,
    MustAllow, OnParseError, Outcome, Policy, TriState,
};
use crate::scope::{scope_authorizes, ExecutionScope, ScopeVerdict};
use crate::shell::{Connector, ExecutionRelation, PARSED_SHELL_VERSION};
use crate::witness::{compare_witness, WitnessComparison};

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
    PreviewOnlyCheck { seq: u64, flags: Vec<String> },
    UnrecognizedCheckOptions { seq: u64, flags: Vec<String> },
    CheckScopeMismatch { check_seq: u64 },
    UnresolvedCheckScope { seq: u64 },
    MutationAfterCheck { seq: u64, segment: u32 },
    UnverifiedReleasePrefix { segment: u32 },
    WorkspaceChanged { seq: u64 },
    WorkspaceWitnessChanged { check_seq: u64 },
    UncertainMutation { seq: u64 },
    RetryLimitReached { observed: u32, threshold: u32 },
    ArmedBy { seq: u64 },
    SequenceMatched,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CheckQualification {
    Eligible {
        segment: Option<usize>,
        scope: ExecutionScope,
        selection: TestSelection,
        target_scope: Option<ExecutionScope>,
    },
    Preview {
        flags: Vec<String>,
    },
    UnrecognizedOptions {
        flags: Vec<String>,
    },
    InvalidInvocation {
        flags: Vec<String>,
    },
    Background,
    Unattributable,
    Unparsed,
    MutationAfterCheck {
        segment: u32,
    },
    UnresolvedScope,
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
                    invalidate_on,
                }
                | Condition::RequirePrior {
                    event,
                    invalidate_on,
                } => {
                    if event.kind == EventKind::PostTool {
                        filters.push((EventKind::PreTool, None));
                    }
                    if invalidate_on
                        .as_ref()
                        .is_some_and(|inv| inv.effect == Some(Effect::WorkspaceWrite))
                    {
                        filters.extend(EventSpec::POST_RESULTS.iter().map(|&kind| (kind, None)));
                    }
                }
                Condition::ForbidUntil {
                    arm_event,
                    release_event,
                } => {
                    if release_event.kind == EventKind::PostTool {
                        filters.push((EventKind::PreTool, None));
                    }
                    if arm_event.effect == Some(Effect::WorkspaceWrite) {
                        filters.extend(EventSpec::POST_RESULTS.iter().map(|&kind| (kind, None)));
                    }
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

    pub fn produces_workspace_witness(
        &self,
        event: &RuntimeEvent,
        resolver: Option<&PathResolver>,
    ) -> bool {
        self.produces_baseline(event, resolver, &mut MatcherCache::default())
    }

    fn produces_baseline<'a>(
        &'a self,
        event: &RuntimeEvent,
        resolver: Option<&PathResolver>,
        cache: &mut MatcherCache<'a>,
    ) -> bool {
        if event.kind != EventKind::PreTool
            && !(event.kind == EventKind::PostTool && event.outcome == Outcome::Ok)
        {
            return false;
        }
        self.gates
            .iter()
            .filter_map(|g| freshness_check(&g.condition))
            .any(|req| {
                if req.kind != event.kind {
                    return false;
                }
                let check = cache.matcher(req);
                check.matches(event, resolver) == Matched
                    && evidence_failure_for(event, Some(&check), resolver).is_none()
            })
    }

    pub fn needs_workspace_witness(
        &self,
        event: &RuntimeEvent,
        resolver: Option<&PathResolver>,
    ) -> bool {
        let plan = self.prepare_hook(event, resolver);
        plan.produces_witness || plan.consumes_witness
    }

    /// Match the current event once. Only its witness may change before evaluation.
    pub fn prepare_hook<'a>(
        &'a self,
        event: &RuntimeEvent,
        resolver: Option<&PathResolver>,
    ) -> HookPlan<'a> {
        let mut plan = HookPlan::default();
        if event.kind == EventKind::Stop && event.stop_hook_active {
            return plan;
        }
        plan.produces_witness = self.produces_baseline(event, resolver, &mut plan.matchers);
        for gate in &self.gates {
            let matcher = plan.matchers.matcher(&gate.trigger);
            let trigger = matcher.matches(event, resolver);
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
                .filter(|ex| {
                    plan.matchers
                        .matcher(&ex.event)
                        .whole()
                        .matches(event, resolver)
                        == Matched
                })
                .cloned()
                .collect();
            if exceptions.is_empty() && trigger == Matched {
                plan.consumes_witness |=
                    event.kind == EventKind::PreTool && freshness_check(&gate.condition).is_some();
                if scope == Matched {
                    plan.history = plan.history.max(match &gate.condition {
                        Condition::Match {} => HistoryNeed::None,
                        Condition::RequireLatest { event, .. }
                        | Condition::RequirePrior { event, .. }
                            if event.kind == EventKind::PostTool =>
                        {
                            HistoryNeed::PostResults
                        }
                        _ => HistoryNeed::Full,
                    });
                }
            }
            plan.gates.push(ActiveGate {
                gate,
                matcher,
                trigger,
                scope,
                exceptions,
            });
        }
        plan
    }
}

fn freshness_check(condition: &Condition) -> Option<&EventSpec> {
    match condition {
        Condition::RequireLatest {
            event,
            invalidate_on: Some(inv),
        }
        | Condition::RequirePrior {
            event,
            invalidate_on: Some(inv),
        }
        | Condition::ForbidUntil {
            release_event: event,
            arm_event: inv,
        } if inv.effect == Some(Effect::WorkspaceWrite) => Some(event),
        _ => None,
    }
}

/// Ordered by the evidence required by all active, non-exempt conditions.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Ord, PartialOrd)]
pub enum HistoryNeed {
    #[default]
    None,
    PostResults,
    Full,
}

struct ActiveGate<'a> {
    gate: &'a Gate,
    matcher: EventMatcher<'a>,
    trigger: TriState,
    scope: TriState,
    exceptions: Vec<MustAllow>,
}

#[derive(Default)]
pub struct HookPlan<'a> {
    gates: Vec<ActiveGate<'a>>,
    pub matchers: MatcherCache<'a>,
    pub history: HistoryNeed,
    pub produces_witness: bool,
    pub consumes_witness: bool,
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
    evidence_failure_for(event, None, None).is_none()
}

/// Check a declared recovery against the observed result, including its command attribution
/// and Y9 option qualification.
pub fn matches_recovery(spec: &EventSpec, event: &RuntimeEvent) -> bool {
    matches_recovery_in_history(spec, event, &[])
}

/// Check a declared recovery against the observed result WITH prior turn history so background
/// starts, duplicate invocation IDs, or conflicting tool starts cannot earn verified recovery.
pub fn matches_recovery_in_history(
    spec: &EventSpec,
    event: &RuntimeEvent,
    history_before: &[&RuntimeEvent],
) -> bool {
    let check = EventMatcher::new(spec);
    check.matches(event, None) == Matched
        && evidence_failure_for(event, Some(&check), None).is_none()
        && check_start_index(history_before, event).is_ok()
}

fn event_is_background(event: &RuntimeEvent) -> bool {
    event.is_background
        || event.shell().as_deref().is_some_and(|s| {
            s.has_background_job
                || s.segments
                    .iter()
                    .any(|seg| seg.connector_after == Some(Connector::Amp))
        })
}

fn tools_compatible(a: Option<&str>, b: Option<&str>) -> bool {
    match (a, b) {
        (Some(x), Some(y)) => x == y,
        _ => true,
    }
}

fn flags_of(facts: &OperationFacts, preview_only: bool) -> Vec<String> {
    let mut flags: Vec<String> = facts
        .findings
        .iter()
        .filter(|f| !preview_only || f.kind == FindingKind::Preview)
        .map(|f| f.flag.clone())
        .collect();
    if flags.is_empty() {
        flags.push("<option>".into());
    }
    flags
}

fn qualify_check(
    event: &RuntimeEvent,
    target: Option<&EventMatcher<'_>>,
    resolver: Option<&PathResolver>,
) -> CheckQualification {
    let shell = event.shell();
    if !event.parse_ok || shell.as_ref().is_some_and(|s| !s.parse_ok) {
        return CheckQualification::Unparsed;
    }
    if let Some(shell) = shell {
        if shell.has_background_job {
            return CheckQualification::Unattributable;
        }
        if event.is_background {
            return CheckQualification::Background;
        }
        let ops = event.operation_analysis(resolver);
        let allow_unrecognized = target.is_some_and(|t| t.spec().allow_unrecognized_test_options);
        let canonical_failure = target.is_some_and(|t| {
            t.spec().kind == EventKind::PostTool && event.outcome == Outcome::Fail
        });

        // Identify the concrete segment being credited as evidence.
        let hit_idx = if let Some(check) = target {
            if check.spec().command_regex.is_some() || !check.spec().operations.is_empty() {
                let hits = check.matching_segments(&shell, ops.as_deref(), true);
                let Some(hits) = hits.filter(|h| !h.is_empty()) else {
                    return CheckQualification::Unattributable;
                };
                Some(hits.last().unwrap().segment)
            } else if canonical_failure
                || (!shell.has_compound_or_semi
                    && shell.segments.iter().all(|s| s.status_attributable))
            {
                shell.segments.len().checked_sub(1)
            } else {
                return CheckQualification::Unattributable;
            }
        } else if !shell.has_compound_or_semi
            && shell.segments.iter().all(|s| s.status_attributable)
        {
            shell.segments.len().checked_sub(1)
        } else {
            return CheckQualification::Unattributable;
        };

        let Some(seg_idx) = hit_idx else {
            return CheckQualification::Eligible {
                segment: None,
                scope: ExecutionScope::WorktreeRoot,
                selection: TestSelection::NotApplicable,
                target_scope: None,
            };
        };

        let segment = &shell.segments[seg_idx];
        let facts = ops.as_deref().and_then(|a| a.operations.get(seg_idx));

        // 1. Y9 test option qualification applies uniformly to any recognized test operation,
        // whether matched via `operations` or legacy `command_regex`.
        if let Some(f) = facts.filter(|f| f.is_test()) {
            // Historical rows persisted before v0.2.11 (`schema_version < 2` and no persisted
            // `operations`) lacked `dynamic_args` and inline env tracking (`PYTEST_ADDOPTS`);
            // require a fresh check instead of issuing new credentials from degraded rows.
            if event.seq != 0
                && event.operations.is_none()
                && shell.schema_version < PARSED_SHELL_VERSION
            {
                return CheckQualification::InvalidInvocation {
                    flags: vec!["<legacy-check>".into()],
                };
            }
            match f.mode {
                ExecutionMode::Preview => {
                    return CheckQualification::Preview {
                        flags: flags_of(f, true),
                    };
                }
                ExecutionMode::Invalid => {
                    return CheckQualification::InvalidInvocation {
                        flags: flags_of(f, false),
                    };
                }
                ExecutionMode::Unrecognized => {
                    if !allow_unrecognized || f.unknown_option_ambiguous {
                        return CheckQualification::UnrecognizedOptions {
                            flags: flags_of(f, false),
                        };
                    }
                }
                ExecutionMode::Execute => {}
            }
        }

        // 2. Status attribution and ordering relation.
        let single_attributable =
            !shell.has_compound_or_semi && shell.segments.iter().all(|s| s.status_attributable);
        let status_ok = single_attributable
            || target.is_some_and(|check| {
                check.target_status_attributable(&shell, ops.as_deref(), event.outcome)
            });
        if !canonical_failure
            && (!status_ok
                || matches!(
                    segment.relation,
                    ExecutionRelation::Expansion | ExecutionRelation::Uncertain
                ))
        {
            return CheckQualification::Unattributable;
        }

        // 3. Reject post-check mutations inside the same shell invocation (e.g.
        // `pytest && echo build > src/stamp.py` or `pytest && python fix.py`).
        // The witness snapshot is captured only after the entire command completes,
        // so it cannot detect changes made after the check segment finished.
        if event.outcome != Outcome::Fail {
            for (after_idx, after_seg) in shell.segments.iter().enumerate().skip(seg_idx + 1) {
                let dirty = ops
                    .as_deref()
                    .and_then(|a| a.operations.get(after_idx))
                    .is_none_or(|f| {
                        f.effects.known_workspace_write || f.effects.possible_workspace_write
                    });
                if dirty || after_seg.relation == ExecutionRelation::Uncertain {
                    return CheckQualification::MutationAfterCheck {
                        segment: after_idx as u32,
                    };
                }
            }
        }

        let (scope, selection, target_scope) = match facts {
            Some(f) => (f.scope.clone(), f.selection, f.target_scope.clone()),
            None => (
                ExecutionScope::WorktreeRoot,
                TestSelection::NotApplicable,
                None,
            ),
        };
        if facts.is_some_and(|f| f.is_test()) && scope == ExecutionScope::Unknown {
            return CheckQualification::UnresolvedScope;
        }

        return CheckQualification::Eligible {
            segment: Some(seg_idx),
            scope,
            selection,
            target_scope,
        };
    }
    if event.is_background {
        return CheckQualification::Background;
    }
    CheckQualification::Eligible {
        segment: None,
        scope: ExecutionScope::WorktreeRoot,
        selection: TestSelection::NotApplicable,
        target_scope: None,
    }
}

fn qualification_to_failure(seq: u64, q: CheckQualification) -> Option<EvidenceFailure> {
    match q {
        CheckQualification::Eligible { .. } => None,
        CheckQualification::Unparsed => Some(EvidenceFailure::UnparsedCheck { seq }),
        CheckQualification::Background => Some(EvidenceFailure::UnobservedResult { seq }),
        CheckQualification::Unattributable => Some(EvidenceFailure::MaskedStatus { seq }),
        CheckQualification::Preview { flags } => {
            Some(EvidenceFailure::PreviewOnlyCheck { seq, flags })
        }
        CheckQualification::UnrecognizedOptions { flags }
        | CheckQualification::InvalidInvocation { flags } => {
            Some(EvidenceFailure::UnrecognizedCheckOptions { seq, flags })
        }
        CheckQualification::MutationAfterCheck { segment } => {
            Some(EvidenceFailure::MutationAfterCheck { seq, segment })
        }
        CheckQualification::UnresolvedScope => Some(EvidenceFailure::UnresolvedCheckScope { seq }),
    }
}

fn evidence_failure_for(
    event: &RuntimeEvent,
    target: Option<&EventMatcher<'_>>,
    resolver: Option<&PathResolver>,
) -> Option<EvidenceFailure> {
    qualification_to_failure(event.seq, qualify_check(event, target, resolver))
}

/// Inspect the current release command before reusing any historical credential:
/// 1. Every triggered segment must have a clean prefix (no prior write/unknown segment).
/// 2. Triggered release segments must not carry workspace output redirections or mutating runners.
/// 3. Return the execution scopes of all triggered segments for scope authorization.
fn inspect_release_command(
    matcher: &EventMatcher<'_>,
    current: &RuntimeEvent,
    resolver: Option<&PathResolver>,
) -> Result<Vec<ExecutionScope>, EvidenceFailure> {
    let Some(shell) = current.shell() else {
        return Ok(Vec::new());
    };
    let ops = current.operation_analysis(resolver);
    let Some(hits) = matcher.matching_segments(&shell, ops.as_deref(), false) else {
        return Ok(Vec::new());
    };
    let mut release_scopes = Vec::with_capacity(hits.len());
    for hit in hits {
        let seg_idx = hit.segment;
        for before_idx in 0..seg_idx {
            let dirty = ops
                .as_deref()
                .and_then(|a| a.operations.get(before_idx))
                .is_none_or(|f| {
                    f.effects.known_workspace_write || f.effects.possible_workspace_write
                });
            if dirty {
                return Err(EvidenceFailure::UnverifiedReleasePrefix {
                    segment: before_idx as u32,
                });
            }
        }
        if let Some(facts) = ops.as_deref().and_then(|a| a.operations.get(seg_idx)) {
            let seg = &shell.segments[seg_idx];
            if facts.effects.known_workspace_write
                || facts.effects.possible_redirect_write
                || seg.has_unverified_expansion
                || (facts.is_release()
                    && facts
                        .route
                        .iter()
                        .any(|r| matches!(r, RunnerKind::UvRun | RunnerKind::PoetryRun)))
            {
                return Err(EvidenceFailure::UnverifiedReleasePrefix {
                    segment: seg_idx as u32,
                });
            }
            release_scopes.push(facts.scope.clone());
        }
    }
    Ok(release_scopes)
}

fn check_authorizes_releases(
    check_seq: u64,
    check_scope: &ExecutionScope,
    check_selection: TestSelection,
    check_target_scope: Option<&ExecutionScope>,
    release_scopes: &[ExecutionScope],
) -> Option<EvidenceFailure> {
    for release_scope in release_scopes {
        match scope_authorizes(
            check_scope,
            check_selection,
            check_target_scope,
            release_scope,
        ) {
            ScopeVerdict::Allowed => {}
            ScopeVerdict::Unresolved => {
                return Some(EvidenceFailure::UnresolvedCheckScope { seq: check_seq });
            }
            ScopeVerdict::Mismatch => {
                return Some(EvidenceFailure::CheckScopeMismatch { check_seq });
            }
        }
    }
    None
}

/// True when a `Count` (retry circuit breaker) trigger is strictly a non-executing or
/// unrecognized test invocation (e.g. `pytest --help`, `pytest --fixtures`, `pytest --unknown-plugin`)
/// so investigation commands are never blocked even after reaching the retry limit.
fn is_exempt_test_investigation(
    trigger: &EventMatcher<'_>,
    counted_spec: &EventSpec,
    current: &RuntimeEvent,
    resolver: Option<&PathResolver>,
) -> bool {
    if current.kind != EventKind::PreTool {
        return false;
    }
    let Some(shell) = current.shell() else {
        return false;
    };
    let ops = current.operation_analysis(resolver);
    let Some(hits) = trigger.matching_segments(&shell, ops.as_deref(), true) else {
        return false;
    };
    if hits.is_empty() {
        return false;
    }
    hits.iter().all(|hit| {
        ops.as_deref()
            .and_then(|a| a.operations.get(hit.segment))
            .is_some_and(|f| {
                f.is_test()
                    && match f.mode {
                        ExecutionMode::Preview | ExecutionMode::Invalid => true,
                        ExecutionMode::Unrecognized => {
                            !counted_spec.allow_unrecognized_test_options
                                || f.unknown_option_ambiguous
                        }
                        ExecutionMode::Execute => false,
                    }
            })
    })
}

/// True when a historical failed test event is eligible for retry counting.
/// Preview/invalid/background/unrecognized test invocations and compound commands whose
/// failure cannot be attributed to the test segment (e.g. `false && pytest -q`,
/// `pytest -q && false`) do not count as real test retries.
fn counts_as_retry(
    event: &RuntimeEvent,
    counted: &EventMatcher<'_>,
    resolver: Option<&PathResolver>,
) -> bool {
    if event_is_background(event) {
        return false;
    }
    let Some(shell) = event.shell() else {
        return true;
    };
    let ops = event.operation_analysis(resolver);
    let Some(hits) = counted.matching_segments(&shell, ops.as_deref(), true) else {
        return true;
    };
    let Some(hit) = hits.last() else {
        return true;
    };
    let Some(facts) = ops.as_deref().and_then(|a| a.operations.get(hit.segment)) else {
        return true;
    };
    if !facts.is_test() {
        return true;
    }
    // Verify that the observed failure is actually attributable to this test segment:
    // - explicit host-reported hidden test failure (`hidden_run_failure`) on a standalone or piped
    //   test segment, OR
    // - standalone single-segment test failure (no leading `cd` that could fail before pytest
    //   runs, and no trailing command/pipe segment like `| tail --invalid-option` that could fail
    //   independently).
    let hidden_failure = event.outcome_source.as_deref() == Some("hidden_run_failure");
    if shell.segments.len() > 1 {
        let test_seg = &shell.segments[hit.segment];
        let attributed_hidden_pipe =
            hidden_failure && test_seg.connector_after == Some(Connector::Pipe);
        if !attributed_hidden_pipe {
            return false;
        }
    }
    match facts.mode {
        ExecutionMode::Execute => true,
        ExecutionMode::Preview | ExecutionMode::Invalid => false,
        ExecutionMode::Unrecognized => {
            counted.spec().allow_unrecognized_test_options && !facts.unknown_option_ambiguous
        }
    }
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

/// Validate the unique PreTool start (if present in `before`) for a completed check.
/// Duplicate starts, conflicting tool names, or a background PreTool refuse credential reuse.
fn check_start_index(
    before: &[&RuntimeEvent],
    result: &RuntimeEvent,
) -> Result<Option<usize>, EvidenceFailure> {
    if result.kind != EventKind::PostTool || result.outcome != Outcome::Ok {
        return Ok(None);
    }
    let Some(id) = result.invocation_id.as_deref().filter(|id| !id.is_empty()) else {
        return Ok(None);
    };
    let mut matches = before
        .iter()
        .enumerate()
        .filter(|(_, e)| e.kind == EventKind::PreTool && e.invocation_id.as_deref() == Some(id));
    let Some((start, pre)) = matches.next() else {
        return Ok(None);
    };
    if matches.next().is_some()
        || !tools_compatible(pre.tool.as_deref(), result.tool.as_deref())
        || event_is_background(pre)
    {
        return Err(EvidenceFailure::UnobservedResult { seq: result.seq });
    }
    Ok(Some(start))
}

// A result can arrive after a write even though the check ran against older files.
fn mutation_during_check(
    before: &[&RuntimeEvent],
    result: &RuntimeEvent,
    invalidate: &EventMatcher<'_>,
    resolver: Option<&PathResolver>,
) -> Option<EvidenceFailure> {
    let start = match check_start_index(before, result) {
        Ok(Some(start)) => start,
        Ok(None) => return None,
        Err(reason) => return Some(reason),
    };
    before[start + 1..]
        .iter()
        .rev()
        .find_map(|e| mutation_reason(invalidate, e, resolver))
}

fn witness_reconcilable(
    event: &RuntimeEvent,
    post_completions: &HashMap<&str, Vec<&RuntimeEvent>>,
    pre_id_counts: &HashMap<&str, usize>,
) -> bool {
    if !event.parse_ok || event_is_background(event) {
        return false;
    }
    if event.shell().as_deref().is_some_and(|s| !s.parse_ok) {
        return false;
    }
    match event.kind {
        EventKind::PreTool => {
            let Some(id) = event.invocation_id.as_deref().filter(|id| !id.is_empty()) else {
                return false;
            };
            if pre_id_counts.get(id) != Some(&1) {
                return false;
            }
            let Some(posts) = post_completions.get(id) else {
                return false;
            };
            let mut matched_completion = false;
            for &post in posts {
                if post.seq <= event.seq {
                    continue;
                }
                if !tools_compatible(event.tool.as_deref(), post.tool.as_deref()) {
                    continue;
                }
                if event_is_background(post) {
                    return false;
                }
                matched_completion = true;
            }
            matched_completion
        }
        kind if EventSpec::POST_RESULTS.contains(&kind) => true,
        _ => false,
    }
}

/// Evaluate the entire interval between a qualifying check and the current
/// release so a newer completed Unknown never hides an earlier confirmed write.
fn invalidation_for_check(
    full_history: &[&RuntimeEvent],
    check_index: usize,
    current: &RuntimeEvent,
    invalidate_spec: &EventSpec,
    invalidate: &EventMatcher<'_>,
    during_invalidate: &EventMatcher<'_>,
    resolver: Option<&PathResolver>,
) -> Option<EvidenceFailure> {
    let check = full_history[check_index];
    let before = &full_history[..check_index];
    let after = &full_history[check_index + 1..];
    let use_witness = invalidate_spec.effect == Some(Effect::WorkspaceWrite);
    if !use_witness {
        return after
            .iter()
            .rev()
            .find_map(|e| mutation_reason(invalidate, e, resolver))
            .or_else(|| mutation_during_check(before, check, during_invalidate, resolver));
    }

    // Detect duplicate PreTool invocation IDs across the whole visible window.
    let mut pre_id_counts: HashMap<&str, usize> = HashMap::new();
    for &e in full_history {
        if e.kind == EventKind::PreTool {
            if let Some(id) = e.invocation_id.as_deref().filter(|id| !id.is_empty()) {
                *pre_id_counts.entry(id).or_insert(0) += 1;
            }
        }
    }
    let mut post_completions: HashMap<&str, Vec<&RuntimeEvent>> = HashMap::new();
    for &e in after {
        if EventSpec::POST_RESULTS.contains(&e.kind) {
            if let Some(id) = e.invocation_id.as_deref().filter(|id| !id.is_empty()) {
                post_completions.entry(id).or_default().push(e);
            }
        }
    }

    let mut confirmed = None;
    let mut unresolved = None;
    let mut completed_uncertain = None;
    for &e in after.iter().rev() {
        match invalidate.matches(e, resolver) {
            NotMatched => {}
            Matched => {
                confirmed.get_or_insert(EvidenceFailure::WorkspaceChanged { seq: e.seq });
            }
            Unknown => {
                let reason = EvidenceFailure::UncertainMutation { seq: e.seq };
                if witness_reconcilable(e, &post_completions, &pre_id_counts) {
                    completed_uncertain.get_or_insert(reason);
                } else {
                    unresolved.get_or_insert(reason);
                }
            }
        }
    }

    if let Some(reason) = confirmed.or(unresolved) {
        return Some(reason);
    }
    if let Some(during) = mutation_during_check(before, check, during_invalidate, resolver) {
        return Some(during);
    }
    match compare_witness(
        check.workspace_witness.as_ref(),
        current.workspace_witness.as_ref(),
    ) {
        WitnessComparison::Changed => Some(EvidenceFailure::WorkspaceWitnessChanged {
            check_seq: check.seq,
        }),
        WitnessComparison::UnchangedNonEmpty => None,
        WitnessComparison::UnchangedEmpty | WitnessComparison::Unavailable => completed_uncertain,
    }
}

fn condition_reason<'a>(
    trigger: &EventMatcher<'a>,
    condition: &'a Condition,
    cache: &mut MatcherCache<'a>,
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
            let release_scopes = match inspect_release_command(trigger, current, resolver) {
                Ok(scopes) => scopes,
                Err(prefix_failure) => return Some(prefix_failure),
            };
            let latest = matches!(condition, Condition::RequireLatest { .. });
            let check = cache.matcher(event);
            let invalidate = invalidate_on.as_ref().map(|spec| cache.matcher(spec));
            let mut newest_failure: Option<EvidenceFailure> = None;
            let mut newest_non_qualifying: Option<EvidenceFailure> = None;
            for (index, &past) in history.iter().enumerate().rev() {
                let seq = past.seq;
                let attempt = check.attempt(past, resolver);
                if attempt == NotMatched {
                    continue;
                }
                if attempt == Unknown {
                    let failure = UnparsedCheck { seq };
                    if latest {
                        return Some(failure);
                    }
                    newest_failure.get_or_insert(failure);
                    continue;
                }

                // Check Y9 option qualification BEFORE treating a preview/unrecognized
                // invocation as a normal failing or superseding real test run.
                let qual = qualify_check(past, Some(&check), resolver);
                if matches!(
                    qual,
                    CheckQualification::Preview { .. }
                        | CheckQualification::UnrecognizedOptions { .. }
                        | CheckQualification::InvalidInvocation { .. }
                ) {
                    if let Some(reason) = qualification_to_failure(seq, qual) {
                        newest_non_qualifying.get_or_insert(reason);
                    }
                    continue;
                }

                let qualified_info = match qual {
                    CheckQualification::Eligible {
                        scope,
                        selection,
                        target_scope,
                        ..
                    } => Ok((scope, selection, target_scope)),
                    other => Err(qualification_to_failure(seq, other).unwrap()),
                };

                let failure = if past.outcome == Outcome::Fail {
                    Some(FailedCheck { seq })
                } else if past.kind == EventKind::PostTool && past.outcome == Outcome::Unobserved {
                    Some(UnobservedResult { seq })
                } else {
                    match check.status(past) {
                        NotMatched => Some(FailedCheck { seq }),
                        Unknown => Some(UnobservedResult { seq }),
                        Matched => qualified_info
                            .as_ref()
                            .err()
                            .cloned()
                            .or_else(|| check_start_index(&history[..index], past).err()),
                    }
                };

                let Some(failure) = failure else {
                    let (check_scope, check_selection, check_target_scope) =
                        qualified_info.unwrap();
                    if let Some(scope_err) = check_authorizes_releases(
                        seq,
                        &check_scope,
                        check_selection,
                        check_target_scope.as_ref(),
                        &release_scopes,
                    ) {
                        newest_non_qualifying.get_or_insert(scope_err);
                        continue;
                    }
                    let inv = invalidate_on.as_ref().zip(invalidate.as_ref()).and_then(
                        |(spec, matcher)| {
                            invalidation_for_check(
                                history, index, current, spec, matcher, matcher, resolver,
                            )
                        },
                    );
                    inv.as_ref()?;
                    // If a newer preview/unrecognized check occurred after the last valid check
                    // was invalidated (e.g. edit -> pytest --collect-only -> publish), surface
                    // the specific non-qualifying flag diagnostic to the user.
                    return newest_non_qualifying.or(inv);
                };
                if latest {
                    let confirmed_after = invalidate.as_ref().and_then(|matcher| {
                        history[index + 1..].iter().rev().find_map(|e| {
                            (matcher.matches(e, resolver) == Matched)
                                .then_some(WorkspaceChanged { seq: e.seq })
                        })
                    });
                    return confirmed_after.or(newest_non_qualifying).or(Some(failure));
                }
                newest_failure.get_or_insert(failure);
            }
            newest_non_qualifying
                .or(newest_failure)
                .or(Some(MissingPrerequisite))
        }
        Condition::Count {
            event,
            threshold,
            by,
            reset_event,
        } => {
            if is_exempt_test_investigation(trigger, event, current, resolver) {
                return None;
            }
            let counted = cache.matcher(event);
            let reset = reset_event.as_ref().map(|spec| cache.matcher(spec));
            let pair_resets = reset_event
                .as_ref()
                .is_some_and(|e| e.kind == EventKind::PreTool);
            let mut failed = HashSet::new();
            // Include the current attempt only if the counted event itself matches and counts.
            let mut count = u32::from(
                current.outcome != Outcome::Blocked
                    && counted.matches(current, resolver) == Matched
                    && counts_as_retry(current, &counted, resolver),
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
                if same_bucket(*by, current, past)
                    && counted.matches(past, resolver) == Matched
                    && counts_as_retry(past, &counted, resolver)
                {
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
            let arm = cache.matcher(arm_event);
            // Check whether the condition is actually armed before rejecting release prefixes
            // (preserves existing unarmed allow semantics).
            let armed = history
                .iter()
                .any(|past| arm.matches(past, resolver) == Matched);
            if !armed {
                return None;
            }
            let release_scopes = match inspect_release_command(trigger, current, resolver) {
                Ok(scopes) => scopes,
                Err(prefix_failure) => return Some(prefix_failure),
            };
            let release = cache.matcher(release_event);
            let mut stale = None;
            for (index, &past) in history.iter().enumerate().rev() {
                if arm.matches(past, resolver) == Matched {
                    return stale.or(Some(ArmedBy { seq: past.seq }));
                }
                if release.matches(past, resolver) == Matched {
                    let qual = qualify_check(past, Some(&release), resolver);
                    let (check_scope, check_selection, check_target_scope) = match qual {
                        CheckQualification::Eligible {
                            scope,
                            selection,
                            target_scope,
                            ..
                        } => (scope, selection, target_scope),
                        other => {
                            if let Some(reason) = qualification_to_failure(past.seq, other) {
                                stale.get_or_insert(reason);
                            }
                            continue;
                        }
                    };
                    if let Some(scope_err) = check_authorizes_releases(
                        past.seq,
                        &check_scope,
                        check_selection,
                        check_target_scope.as_ref(),
                        &release_scopes,
                    ) {
                        stale.get_or_insert(scope_err);
                        continue;
                    }
                    let workspace_write = EventSpec::WORKSPACE_WRITE;
                    let during_write = EventMatcher::new(&workspace_write);
                    if arm_event.effect == Some(Effect::WorkspaceWrite) {
                        if let Some(reason) = invalidation_for_check(
                            history,
                            index,
                            current,
                            arm_event,
                            &arm,
                            &during_write,
                            resolver,
                        ) {
                            stale.get_or_insert(reason);
                            continue;
                        }
                        return None;
                    }
                    // ForbidUntil without a workspace_write arm still requires the
                    // release check to cover writes made while it was running.
                    if let Some(reason) =
                        mutation_during_check(&history[..index], past, &during_write, resolver)
                    {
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
                    let step = cache.matcher(spec);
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
    let mut plan = policy.prepare_hook(event, resolver);
    if plan.history == HistoryNeed::None {
        return Ok(plan.evaluate(caps, event, &[], resolver));
    }
    let history = load_history()?;
    Ok(plan.evaluate(caps, event, history.as_ref(), resolver))
}

impl HookPlan<'_> {
    pub fn evaluate(
        &mut self,
        caps: &ClientCapabilities,
        event: &RuntimeEvent,
        history: &[RuntimeEvent],
        resolver: Option<&PathResolver>,
    ) -> EvaluationReport {
        let scoped = scoped_history(history, event);
        let mut evaluations = Vec::new();
        let mut winner = None;
        let mut best_rank = None;
        let mut decision = Decision::Allow;
        for active in &self.gates {
            let gate = active.gate;
            let trigger = active.trigger;
            let scope = active.scope;
            let exceptions = &active.exceptions;
            if !exceptions.is_empty() {
                evaluations.push(GateEvaluation {
                    gate_id: gate.id.clone(),
                    decision: Decision::Allow,
                    outcome: GateOutcome::AllowedByException {
                        exceptions: exceptions.clone(),
                    },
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
                let Some(reason) = condition_reason(
                    &active.matcher,
                    &gate.condition,
                    &mut self.matchers,
                    event,
                    &scoped,
                    resolver,
                ) else {
                    continue;
                };
                (gate.decision, GateOutcome::Triggered, Some(reason))
            };
            let effective = if requested == Decision::Ask
                && (!caps.pre_ask || event.kind != EventKind::PreTool)
            {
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
        EvaluationReport {
            decision,
            winning_gate: winner.cloned(),
            gate_content_sha256: winner.map(Gate::snapshot_sha256),
            evaluations,
            has_loop: !(event.kind == EventKind::Stop && event.stop_hook_active)
                && event.shell().is_some_and(|s| s.has_loop),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::matcher::fixtures::{event, shell};
    use crate::matcher::matches_event_spec;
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
                "cd /repo && pytest",
                "pytest && echo ok",
                "pytest\n",
                "pytest\n# comment\n",
                "pytest \\\n -q",
                "bash -lc 'cd /repo && pytest'",
                "echo setup\npytest",
            ] {
                assert_eq!(
                    push(&rule, &[post(1, raw, Outcome::Ok)]),
                    Decision::Allow,
                    "{kind}: {raw}"
                );
            }
            // Subdirectory leading `cd` keeps attributable status for same-directory releases
            // while refusing to escalate to root-level releases.
            for raw in ["cd dir && pytest", "bash -lc 'cd dir && pytest'"] {
                let check = post(1, raw, Outcome::Ok);
                assert_eq!(
                    evaluate(
                        &rule,
                        &shell(2, "cd dir && git push"),
                        std::slice::from_ref(&check)
                    )
                    .decision,
                    Decision::Allow,
                    "{kind}: same-dir {raw}"
                );
                assert_eq!(
                    push(&rule, &[check]),
                    Decision::Deny,
                    "{kind}: root escalation must deny {raw}"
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
        piped.outcome_source = Some("hidden_run_failure".to_owned());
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

    #[test]
    fn witness_reconciles_completed_unknowns_and_never_masks_confirmed_or_inflight_writes() {
        use crate::witness::{WorkspaceWitness, WITNESS_VERSION};

        let witness = |digest: &str, file_count: u32| {
            Some(WorkspaceWitness::Complete {
                version: WITNESS_VERSION,
                digest: digest.into(),
                file_count,
            })
        };
        let rule = gate(json!({
            "type":"require_latest",
            "event":{"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"},
            "invalidate_on":{"kind":"pre_tool","effect":"workspace_write"}
        }));
        let policy = Policy {
            gates: vec![rule.clone()],
            playbooks: vec![],
        };
        // Trap 2: release-only policy must still request PostTool/PostToolFailure in history_filter.
        let filter = policy.history_filter();
        assert!(filter.contains(&(EventKind::PostTool, None)));
        assert!(filter.contains(&(EventKind::PostToolFailure, None)));

        // Sampling points: Read/Grep/Edit/failed check never sample; passing check and release do.
        assert!(!policy.needs_workspace_witness(&event(1, EventKind::PreTool, "read"), None));
        assert!(!policy.needs_workspace_witness(&event(1, EventKind::PostTool, "edit"), None));
        assert!(!policy.needs_workspace_witness(&post(1, "pytest", Outcome::Fail), None));
        assert!(policy.needs_workspace_witness(&post(1, "pytest", Outcome::Ok), None));
        assert!(policy.needs_workspace_witness(&shell(1, "git push"), None));
        assert!(!policy.needs_workspace_witness(&shell(1, "git status"), None));

        let mut pass = post(2, "pytest", Outcome::Ok);
        pass.invocation_id = Some("t1".into());
        pass.workspace_witness = witness("h1", 5);

        let mut publish = shell(10, "git push");
        publish.workspace_witness = witness("h1", 5);

        // Completed read-only inline script, unknown program, and dynamic target allow with matching witness.
        for cmd in [
            "python -c 'print(1)'",
            "jq . pyproject.toml",
            "cargo fmt",
            r#"echo ok > "$LOG""#,
        ] {
            let mut pre = shell(4, cmd);
            pre.invocation_id = Some("u1".into());
            let mut done = post(5, cmd, Outcome::Ok);
            done.invocation_id = Some("u1".into());
            assert_eq!(
                evaluate(&rule, &publish, &[pass.clone(), pre.clone(), done.clone()]).decision,
                Decision::Allow,
                "{cmd}"
            );
            // Missing Post (in-flight / unpaired) still denies even with matching witness.
            let inflight = evaluate(&rule, &publish, &[pass.clone(), pre.clone()]);
            assert_eq!(inflight.decision, Decision::Deny, "{cmd}");
            assert_eq!(
                inflight.evaluations[0].reason,
                Some(EvidenceFailure::UncertainMutation { seq: 4 })
            );
        }

        // Background `&` unknown command cannot be reconciled even after PostTool arrives.
        let mut bg_pre = shell(4, "python script.py &");
        bg_pre.invocation_id = Some("bg1".into());
        let mut bg_post = post(5, "python script.py &", Outcome::Ok);
        bg_post.invocation_id = Some("bg1".into());
        let bg = evaluate(&rule, &publish, &[pass.clone(), bg_pre, bg_post]);
        assert_eq!(bg.decision, Decision::Deny);
        assert_eq!(
            bg.evaluations[0].reason,
            Some(EvidenceFailure::UncertainMutation { seq: 4 })
        );

        // Trap 1: confirmed write (#3) followed by completed Unknown (#4/#5) MUST still deny with #3.
        let mut py_pre = shell(4, "python -c 'print(1)'");
        py_pre.invocation_id = Some("u1".into());
        let mut py_post = post(5, "python -c 'print(1)'", Outcome::Ok);
        py_post.invocation_id = Some("u1".into());
        let trap1 = evaluate(
            &rule,
            &publish,
            &[
                pass.clone(),
                edit(3, "src/a.py"),
                py_pre.clone(),
                py_post.clone(),
            ],
        );
        assert_eq!(trap1.decision, Decision::Deny);
        assert_eq!(
            trap1.evaluations[0].reason,
            Some(EvidenceFailure::WorkspaceChanged { seq: 3 })
        );

        // Witness mismatch with no write event (e.g., IDE edit) denies with WorkspaceWitnessChanged.
        let mut changed_publish = publish.clone();
        changed_publish.workspace_witness = witness("h2", 5);
        let ide = evaluate(&rule, &changed_publish, &[pass.clone()]);
        assert_eq!(ide.decision, Decision::Deny);
        assert_eq!(
            ide.evaluations[0].reason,
            Some(EvidenceFailure::WorkspaceWitnessChanged { check_seq: 2 })
        );

        // Empty directory: Complete(0)->Complete(0) cannot clear Unknown; Complete(0)->Complete(1) denies.
        let mut empty_pass = pass.clone();
        empty_pass.workspace_witness = witness("empty", 0);
        let mut empty_pub = publish.clone();
        empty_pub.workspace_witness = witness("empty", 0);
        let empty_unknown = evaluate(
            &rule,
            &empty_pub,
            &[empty_pass.clone(), py_pre.clone(), py_post.clone()],
        );
        assert_eq!(empty_unknown.decision, Decision::Deny);
        assert_eq!(
            empty_unknown.evaluations[0].reason,
            Some(EvidenceFailure::UncertainMutation { seq: 4 })
        );
        let mut one_file_pub = publish.clone();
        one_file_pub.workspace_witness = witness("one", 1);
        let empty_to_one = evaluate(&rule, &one_file_pub, &[empty_pass]);
        assert_eq!(empty_to_one.decision, Decision::Deny);
        assert_eq!(
            empty_to_one.evaluations[0].reason,
            Some(EvidenceFailure::WorkspaceWitnessChanged { check_seq: 2 })
        );

        // Truncated witness degrades cleanly: git status allows, cargo fmt denies conservatively.
        let mut trunc_pass = pass.clone();
        trunc_pass.workspace_witness = Some(WorkspaceWitness::Truncated {
            version: WITNESS_VERSION,
        });
        let mut trunc_pub = publish.clone();
        trunc_pub.workspace_witness = Some(WorkspaceWitness::Truncated {
            version: WITNESS_VERSION,
        });
        let mut status_pre = shell(4, "git status");
        status_pre.invocation_id = Some("g1".into());
        let mut status_post = post(5, "git status", Outcome::Ok);
        status_post.invocation_id = Some("g1".into());
        assert_eq!(
            evaluate(
                &rule,
                &trunc_pub,
                &[trunc_pass.clone(), status_pre, status_post]
            )
            .decision,
            Decision::Allow
        );
        let mut fmt_pre = shell(4, "cargo fmt");
        fmt_pre.invocation_id = Some("f1".into());
        let mut fmt_post = post(5, "cargo fmt", Outcome::Ok);
        fmt_post.invocation_id = Some("f1".into());
        let fmt_trunc = evaluate(&rule, &trunc_pub, &[trunc_pass, fmt_pre, fmt_post]);
        assert_eq!(fmt_trunc.decision, Decision::Deny);
        assert_eq!(
            fmt_trunc.evaluations[0].reason,
            Some(EvidenceFailure::UncertainMutation { seq: 4 })
        );

        // Mutation during check is never cleared by a post-check witness.
        let mut test_start = shell(1, "pytest");
        test_start.invocation_id = Some("t1".into());
        let mut mid_pre = shell(2, "python -c 'x'");
        mid_pre.invocation_id = Some("m1".into());
        let mut mid_post = post(3, "python -c 'x'", Outcome::Ok);
        mid_post.invocation_id = Some("m1".into());
        let mut test_end = post(4, "pytest", Outcome::Ok);
        test_end.invocation_id = Some("t1".into());
        test_end.workspace_witness = witness("h1", 5);
        let during = evaluate(&rule, &publish, &[test_start, mid_pre, mid_post, test_end]);
        assert_eq!(during.decision, Decision::Deny);
        assert_eq!(
            during.evaluations[0].reason,
            Some(EvidenceFailure::UncertainMutation { seq: 2 })
        );

        // Nested background job & client is_background cannot reconcile via witness or pass checks.
        let mut nested_bg_pre = shell(4, "bash -c 'python script.py &' && echo ready");
        nested_bg_pre.invocation_id = Some("nbg1".into());
        let mut nested_bg_post = post(5, "bash -c 'python script.py &' && echo ready", Outcome::Ok);
        nested_bg_post.invocation_id = Some("nbg1".into());
        assert_eq!(
            evaluate(
                &rule,
                &publish,
                &[pass.clone(), nested_bg_pre, nested_bg_post]
            )
            .decision,
            Decision::Deny
        );
        let mut client_bg_pre = shell(4, "python script.py");
        client_bg_pre.invocation_id = Some("cbg1".into());
        client_bg_pre.is_background = true;
        let mut client_bg_post = post(5, "python script.py", Outcome::Ok);
        client_bg_post.invocation_id = Some("cbg1".into());
        assert_eq!(
            evaluate(
                &rule,
                &publish,
                &[pass.clone(), client_bg_pre, client_bg_post]
            )
            .decision,
            Decision::Deny
        );
        let mut bg_post_only = post(5, "python script.py", Outcome::Ok);
        bg_post_only.invocation_id = Some("cbg2".into());
        bg_post_only.is_background = true;
        let mut normal_pre = shell(4, "python script.py");
        normal_pre.invocation_id = Some("cbg2".into());
        assert_eq!(
            evaluate(&rule, &publish, &[pass.clone(), normal_pre, bg_post_only]).decision,
            Decision::Deny
        );
        let mut bg_check = post(2, "pytest", Outcome::Ok);
        bg_check.is_background = true;
        bg_check.workspace_witness = witness("h1", 5);
        assert_eq!(
            evaluate(&rule, &publish, &[bg_check]).decision,
            Decision::Deny
        );

        // Duplicate invocation_id for the check start itself refuses credential reuse.
        let mut dup_t1 = shell(1, "pytest");
        dup_t1.invocation_id = Some("t1".into());
        let mut dup_t2 = shell(3, "pytest");
        dup_t2.invocation_id = Some("t1".into());
        let mut dup_end = post(4, "pytest", Outcome::Ok);
        dup_end.invocation_id = Some("t1".into());
        dup_end.workspace_witness = witness("h1", 5);
        let dup_check = evaluate(
            &rule,
            &publish,
            &[dup_t1, edit(2, "src/app.py"), dup_t2, dup_end],
        );
        assert_eq!(dup_check.decision, Decision::Deny);
        assert_eq!(
            dup_check.evaluations[0].reason,
            Some(EvidenceFailure::UnobservedResult { seq: 4 })
        );

        // Duplicate invocation_id across the whole window or mismatched tool refuses reconciliation.
        let mut earlier_pre = shell(1, "echo hi");
        earlier_pre.invocation_id = Some("u1".into());
        assert_eq!(
            evaluate(
                &rule,
                &publish,
                &[earlier_pre, pass.clone(), py_pre.clone(), py_post.clone()]
            )
            .decision,
            Decision::Deny
        );
        let mut wrong_tool_post = event(5, EventKind::PostTool, "edit");
        wrong_tool_post.invocation_id = Some("u1".into());
        assert_eq!(
            evaluate(
                &rule,
                &publish,
                &[pass.clone(), py_pre.clone(), wrong_tool_post]
            )
            .decision,
            Decision::Deny
        );
        let mut omitted_tool_post = event(5, EventKind::PostTool, "");
        omitted_tool_post.invocation_id = Some("u1".into());
        assert_eq!(
            evaluate(
                &rule,
                &publish,
                &[pass.clone(), py_pre.clone(), omitted_tool_post]
            )
            .decision,
            Decision::Allow
        );

        // ForbidUntil with workspace_write arm shares full 5-level invalidation semantics.
        let forbid = gate(json!({
            "type":"forbid_until",
            "arm_event":{"kind":"pre_tool","effect":"workspace_write"},
            "release_event":{"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"}
        }));
        let mut unfin = shell(4, "python script.py");
        unfin.invocation_id = Some("unfin".into());
        let forbid_unfin = evaluate(
            &forbid,
            &publish,
            &[edit(1, "src/a.py"), pass.clone(), unfin],
        );
        assert_eq!(forbid_unfin.decision, Decision::Deny);
        assert_eq!(
            forbid_unfin.evaluations[0].reason,
            Some(EvidenceFailure::UncertainMutation { seq: 4 })
        );
        let mut fmt_p = shell(4, "cargo fmt");
        fmt_p.invocation_id = Some("fmt1".into());
        let mut fmt_d = post(5, "cargo fmt", Outcome::Ok);
        fmt_d.invocation_id = Some("fmt1".into());
        assert_eq!(
            evaluate(
                &forbid,
                &publish,
                &[
                    edit(1, "src/a.py"),
                    pass.clone(),
                    fmt_p.clone(),
                    fmt_d.clone()
                ]
            )
            .decision,
            Decision::Allow
        );
        let mut forbid_trunc_pass = pass.clone();
        forbid_trunc_pass.workspace_witness = Some(WorkspaceWitness::Truncated {
            version: WITNESS_VERSION,
        });
        let forbid_trunc = evaluate(
            &forbid,
            &publish,
            &[edit(1, "src/a.py"), forbid_trunc_pass, fmt_p, fmt_d],
        );
        assert_eq!(forbid_trunc.decision, Decision::Deny);
        assert_eq!(
            forbid_trunc.evaluations[0].reason,
            Some(EvidenceFailure::UncertainMutation { seq: 4 })
        );
        // Never armed -> still Allow.
        assert_eq!(evaluate(&forbid, &publish, &[]).decision, Decision::Allow);

        // Background PreTool check + plain PostTool (without background flag) refuses reuse.
        let mut bg_pre_check = shell(1, "pytest");
        bg_pre_check.invocation_id = Some("bgchk".into());
        bg_pre_check.is_background = true;
        let mut plain_post_check = post(2, "pytest", Outcome::Ok);
        plain_post_check.invocation_id = Some("bgchk".into());
        plain_post_check.workspace_witness = witness("h1", 5);
        let bg_pre_res = evaluate(&rule, &publish, &[bg_pre_check, plain_post_check.clone()]);
        assert_eq!(bg_pre_res.decision, Decision::Deny);
        assert_eq!(
            bg_pre_res.evaluations[0].reason,
            Some(EvidenceFailure::UnobservedResult { seq: 2 })
        );

        // PreTool tool mismatch with check PostTool refuses reuse (instead of ignoring PreTool).
        let mut wrong_pre_check = event(1, EventKind::PreTool, "edit");
        wrong_pre_check.invocation_id = Some("bgchk".into());
        let tool_mismatch_res = evaluate(&rule, &publish, &[wrong_pre_check, plain_post_check]);
        assert_eq!(tool_mismatch_res.decision, Decision::Deny);
        assert_eq!(
            tool_mismatch_res.evaluations[0].reason,
            Some(EvidenceFailure::UnobservedResult { seq: 2 })
        );

        // ForbidUntil with narrowed arm_event (tool="edit", effect="workspace_write") must still
        // catch a Bash redirect during the release check via unfiltered WORKSPACE_WRITE.
        let edit_forbid = gate(json!({
            "type":"forbid_until",
            "arm_event":{"kind":"pre_tool","tool":"edit","effect":"workspace_write"},
            "release_event":{"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"}
        }));
        let mut t_start = shell(2, "pytest");
        t_start.invocation_id = Some("ef1".into());
        let mut t_end = post(4, "pytest", Outcome::Ok);
        t_end.invocation_id = Some("ef1".into());
        t_end.workspace_witness = witness("h1", 5);
        let bash_during = evaluate(
            &edit_forbid,
            &publish,
            &[
                edit(1, "src/a.py"),
                t_start,
                shell(3, "echo x > src/b.py"),
                t_end,
            ],
        );
        assert_eq!(bash_during.decision, Decision::Deny);
        assert_eq!(
            bash_during.evaluations[0].reason,
            Some(EvidenceFailure::WorkspaceChanged { seq: 3 })
        );

        // RequirePrior falls back to an earlier valid pass when a newer attempt had a background Pre;
        // RequireLatest (without invalidate_on) still requests PreTool in history_filter and denies.
        let prior_only = gate(json!({
            "type":"require_prior",
            "event":{"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"}
        }));
        let latest_only = gate(json!({
            "type":"require_latest",
            "event":{"kind":"post_tool","tool":"shell","command_regex":"^pytest","outcome":"ok"}
        }));
        for r in [&prior_only, &latest_only] {
            let p = Policy {
                gates: vec![r.clone()],
                playbooks: vec![],
            };
            assert!(p.history_filter().contains(&(EventKind::PreTool, None)));
        }
        let valid_pass = post(1, "pytest", Outcome::Ok);
        let mut bg_pre2 = shell(2, "pytest");
        bg_pre2.invocation_id = Some("b2".into());
        bg_pre2.is_background = true;
        let mut bg_post2 = post(3, "pytest", Outcome::Ok);
        bg_post2.invocation_id = Some("b2".into());
        let h_mixed = [valid_pass, bg_pre2, bg_post2];
        assert_eq!(
            evaluate(&prior_only, &publish, &h_mixed).decision,
            Decision::Allow
        );
        assert_eq!(
            evaluate(&latest_only, &publish, &h_mixed).decision,
            Decision::Deny
        );
    }

    #[test]
    fn v0211_symmetric_compound_dirty_segments_y9_and_scope_authorization() {
        let release_gate: Gate = from_value(json!({
            "id": "test-before-release",
            "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["publish.uv", "publish.cargo"]},
            "condition": {
                "type": "require_latest",
                "event": {"kind": "post_tool", "tool": "shell", "operations": ["test.pytest", "test.cargo"], "outcome": "ok"},
                "invalidate_on": {"kind": "pre_tool", "effect": "workspace_write"}
            },
            "decision": "deny",
            "message": "Run tests before publishing."
        }))
        .unwrap();
        release_gate.validate().unwrap();
        let publish = shell(10, "uv publish");

        // 1. Symmetric `&&` post-check mutations are rejected; pure read-only suffixes are allowed.
        for dirty_check in [
            "pytest && echo build > src/stamp.py",
            "pytest && python fix.py",
            "pytest && jq . package.json",
            "pytest && cargo fmt",
        ] {
            let check = post(1, dirty_check, Outcome::Ok);
            let res = evaluate(&release_gate, &publish, &[check]);
            assert_eq!(res.decision, Decision::Deny, "{dirty_check}");
            assert!(
                matches!(
                    res.evaluations[0].reason,
                    Some(EvidenceFailure::MutationAfterCheck { seq: 1, .. })
                ),
                "{dirty_check}: {:?}",
                res.evaluations[0].reason
            );
        }
        for clean_check in [
            "pytest && echo ok",
            "pytest && git status",
            "python generate.py && pytest",
            "pytest && cargo test",
            "uv run pytest -q",
            "poetry run python -m pytest -q",
        ] {
            let check = post(1, clean_check, Outcome::Ok);
            assert_eq!(
                evaluate(&release_gate, &publish, &[check]).decision,
                Decision::Allow,
                "{clean_check}"
            );
        }

        // `pytest && cargo test` cannot satisfy a pytest-only prerequisite.
        let pytest_only: Gate = from_value(json!({
            "id": "pytest-only",
            "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["publish.uv"]},
            "condition": {
                "type": "require_latest",
                "event": {"kind": "post_tool", "tool": "shell", "operations": ["test.pytest"], "outcome": "ok"},
                "invalidate_on": {"kind": "pre_tool", "effect": "workspace_write"}
            },
            "decision": "deny",
            "message": "Run pytest."
        }))
        .unwrap();
        let both = post(1, "pytest && cargo test", Outcome::Ok);
        assert_eq!(
            evaluate(&pytest_only, &publish, &[both]).decision,
            Decision::Deny
        );

        // 2. Release-prefix dirty segments are rejected even with a fresh passing check.
        let fresh = post(1, "pytest -q", Outcome::Ok);
        for dirty_rel in [
            "echo x > src/a.py && uv publish",
            "python patch.py && uv publish",
            "pytest && uv publish",
            "uv publish > src/out.txt",
            "uv run uv publish",
        ] {
            let res = evaluate(
                &release_gate,
                &shell(2, dirty_rel),
                std::slice::from_ref(&fresh),
            );
            assert_eq!(res.decision, Decision::Deny, "{dirty_rel}");
            assert!(
                matches!(
                    res.evaluations[0].reason,
                    Some(EvidenceFailure::UnverifiedReleasePrefix { .. })
                ),
                "{dirty_rel}: {:?}",
                res.evaluations[0].reason
            );
        }
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "git status && uv publish"),
                std::slice::from_ref(&fresh)
            )
            .decision,
            Decision::Allow
        );
        // `uv publish --help` does not trigger structured `publish.uv`.
        assert_eq!(
            evaluate(&release_gate, &shell(2, "uv publish --help"), &[]).decision,
            Decision::Allow
        );

        // 3. Y9 separation: preview never qualifies (even with opt-in toggle); unrecognized
        // options fail by default and succeed only when toggle is enabled and unambiguous.
        let mut opt_in_gate = release_gate.clone();
        if let Condition::RequireLatest { event, .. } = &mut opt_in_gate.condition {
            event.allow_unrecognized_test_options = true;
        }
        for preview in [
            "pytest --collect-only",
            "pytest --collectonly",
            "pytest -qh",
            "pytest --fixtures",
            "pytest --funcargs",
            "pytest --setup-only",
            "pytest --setupplan",
            "pytest --cache-show",
            "pytest --lf --lfnf=none",
            "cargo test --no-run",
            "cargo test -- --list",
        ] {
            let p = post(1, preview, Outcome::Ok);
            let pol = Policy {
                gates: vec![release_gate.clone()],
                playbooks: vec![],
            };
            assert!(
                !pol.needs_workspace_witness(&p, None),
                "no witness on preview: {preview}"
            );
            if let Condition::RequireLatest { event, .. } = &release_gate.condition {
                assert!(
                    !matches_recovery(event, &p),
                    "no recovery credit on preview: {preview}"
                );
            }
            let r_default = evaluate(&release_gate, &publish, std::slice::from_ref(&p));
            assert_eq!(r_default.decision, Decision::Deny, "{preview}");
            assert!(
                matches!(
                    r_default.evaluations[0].reason,
                    Some(EvidenceFailure::PreviewOnlyCheck { seq: 1, .. })
                ),
                "{preview}: {:?}",
                r_default.evaluations[0].reason
            );
            let r_opt = evaluate(&opt_in_gate, &publish, std::slice::from_ref(&p));
            assert_eq!(
                r_opt.decision,
                Decision::Deny,
                "toggle must not override preview: {preview}"
            );
        }

        let unknown_flag = post(1, "pytest --my-custom-plugin", Outcome::Ok);
        let r_unk = evaluate(&release_gate, &publish, std::slice::from_ref(&unknown_flag));
        assert_eq!(r_unk.decision, Decision::Deny);
        assert_eq!(
            r_unk.evaluations[0].reason,
            Some(EvidenceFailure::UnrecognizedCheckOptions {
                seq: 1,
                flags: vec!["--my-custom-plugin".into()]
            })
        );
        assert_eq!(
            evaluate(&opt_in_gate, &publish, std::slice::from_ref(&unknown_flag)).decision,
            Decision::Allow
        );
        // Dynamic flags remain blocked even with the opt-in toggle enabled.
        let dyn_flag = post(1, r#"pytest "$FLAGS""#, Outcome::Ok);
        assert_eq!(
            evaluate(&opt_in_gate, &publish, &[dyn_flag]).decision,
            Decision::Deny
        );

        // 4. Retry circuit breaker exempts preview/unrecognized investigation commands even at limit 3.
        let retry_gate: Gate = from_value(json!({
            "id": "retry-circuit-breaker",
            "trigger": {"kind": "pre_tool", "tool": "shell", "command_regex": "^(?:(?:python(?:3)? -m )?pytest|cargo test)(?:\\s|$)"},
            "condition": {
                "type": "count",
                "event": {"kind": "post_tool", "tool": "shell", "command_regex": "^(?:(?:python(?:3)? -m )?pytest|cargo test)(?:\\s|$)", "outcome": "fail"},
                "threshold": 3,
                "by": "all",
                "reset_event": {"kind": "pre_tool", "effect": "workspace_write"}
            },
            "decision": "deny",
            "message": "Inspect before retrying."
        }))
        .unwrap();
        let fails = [
            post(1, "pytest -q", Outcome::Fail),
            post(2, "pytest -q", Outcome::Fail),
            post(3, "pytest -q", Outcome::Fail),
        ];
        assert_eq!(
            evaluate(&retry_gate, &shell(4, "pytest -q"), &fails).decision,
            Decision::Deny
        );
        for probe in [
            "pytest --help",
            "pytest --fixtures",
            "pytest --unknown-plugin",
        ] {
            assert_eq!(
                evaluate(&retry_gate, &shell(4, probe), &fails).decision,
                Decision::Allow,
                "retry limit must allow investigation: {probe}"
            );
        }

        // 5. Monorepo scope authorization + worktree-wide invalidation.
        let pkg_a_pass = post(1, "cd packages/a && pytest -q", Outcome::Ok);
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cd packages/a && uv publish"),
                std::slice::from_ref(&pkg_a_pass)
            )
            .decision,
            Decision::Allow
        );
        let cross_pkg = evaluate(
            &release_gate,
            &shell(2, "cd packages/b && uv publish"),
            std::slice::from_ref(&pkg_a_pass),
        );
        assert_eq!(cross_pkg.decision, Decision::Deny);
        assert_eq!(
            cross_pkg.evaluations[0].reason,
            Some(EvidenceFailure::CheckScopeMismatch { check_seq: 1 })
        );
        // Shared library edit invalidates packages/a check (worktree-wide freshness).
        let shared_edit = edit(2, "libs/common/util.py");
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(3, "cd packages/a && uv publish"),
                &[pkg_a_pass, shared_edit]
            )
            .decision,
            Decision::Deny
        );
        // Root-level restricted test for packages/a must not escalate to packages/b,
        // while root-level full `pytest` authorizes packages/b.
        let root_a_only = post(1, "pytest packages/a/tests/test_a.py", Outcome::Ok);
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cd packages/b && uv publish"),
                std::slice::from_ref(&root_a_only)
            )
            .decision,
            Decision::Deny
        );
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cd packages/a && uv publish"),
                std::slice::from_ref(&root_a_only)
            )
            .decision,
            Decision::Allow
        );
        let root_full = post(1, "pytest -q", Outcome::Ok);
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cd packages/b && uv publish"),
                &[root_full]
            )
            .decision,
            Decision::Allow
        );
        // Dynamic `cd` check never authorizes release.
        let dyn_cd = post(1, r#"cd "$PKG" && pytest -q"#, Outcome::Ok);
        let dyn_res = evaluate(&release_gate, &publish, &[dyn_cd]);
        assert_eq!(dyn_res.decision, Decision::Deny);
        assert_eq!(
            dyn_res.evaluations[0].reason,
            Some(EvidenceFailure::UnresolvedCheckScope { seq: 1 })
        );
    }

    #[test]
    fn leading_cd_governs_write_target_resolution() {
        let env_gate: Gate = from_value(json!({
            "id": "private-env",
            "trigger": {"kind": "pre_tool", "path_globs": ["**/.env*"]},
            "condition": {"type": "match"},
            "decision": "deny",
            "on_parse_error": "deny",
            "message": "Keep env intact."
        }))
        .unwrap();
        assert_eq!(
            evaluate(
                &env_gate,
                &shell(1, "cd packages/a && echo X=1 > .env"),
                &[]
            )
            .decision,
            Decision::Deny
        );

        let release_gate: Gate = from_value(json!({
            "id": "test-before-release",
            "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["publish.uv"]},
            "condition": {
                "type": "require_latest",
                "event": {"kind": "post_tool", "tool": "shell", "operations": ["test.pytest"], "outcome": "ok"},
                "invalidate_on": {"kind": "pre_tool", "effect": "workspace_write"}
            },
            "decision": "deny",
            "message": "Run tests."
        }))
        .unwrap();
        // Writing to `/tmp` after `cd /tmp` is outside the workspace and does not invalidate.
        let pass = post(1, "pytest -q", Outcome::Ok);
        let outside = shell(2, "cd /tmp && echo note > scratch.txt");
        assert_eq!(
            evaluate(&release_gate, &shell(3, "uv publish"), &[pass, outside]).decision,
            Decision::Allow
        );
    }

    #[test]
    fn v0211_codex_r1_adversarial_regressions_fix_a_and_fix_b() {
        let release_gate: Gate = from_value(json!({
            "id": "test-before-release",
            "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["publish.uv", "publish.cargo", "publish.npm"]},
            "condition": {
                "type": "require_latest",
                "event": {"kind": "post_tool", "tool": "shell", "operations": ["test.pytest", "test.cargo", "test.npm"], "outcome": "ok"},
                "invalidate_on": {"kind": "pre_tool", "effect": "workspace_write"}
            },
            "decision": "deny",
            "on_parse_error": "deny",
            "message": "Run tests before publishing."
        }))
        .unwrap();
        let mut opt_in_gate = release_gate.clone();
        if let Condition::RequireLatest { event, .. } = &mut opt_in_gate.condition {
            event.allow_unrecognized_test_options = true;
        }
        let git_gate: Gate = from_value(json!({
            "id": "git-history",
            "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["git.push_force", "git.commit_amend", "git.skip_checks"]},
            "condition": {"type": "match"},
            "decision": "deny",
            "message": "Preserve git history and checks."
        }))
        .unwrap();
        let publish = shell(20, "uv publish");

        // P0-2: Root full check must NEVER authorize Unknown release scope (`cd "$PKG" && uv publish`).
        let root_pass = post(1, "pytest -q", Outcome::Ok);
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, r#"cd "$PKG" && uv publish"#),
                std::slice::from_ref(&root_pass)
            )
            .decision,
            Decision::Deny
        );

        // P0-3: Dynamic wrappers / directory flags never make explicit release or git verbs vanish.
        for cmd in [
            r#"timeout "$LIMIT" uv publish"#,
            r#"uv --directory "$PKG" publish"#,
            r#"cargo -C "$DIR" publish"#,
            r#"npm --prefix "$DIR" publish"#,
        ] {
            assert_eq!(
                evaluate(&release_gate, &shell(2, cmd), &[]).decision,
                Decision::Deny,
                "release vanished: {cmd}"
            );
        }
        assert_eq!(
            evaluate(&git_gate, &shell(2, r#"git -C "$DIR" push --force"#), &[]).decision,
            Decision::Deny
        );

        // P1-1: `command -v pytest` / `-V` / `-pv` only query PATH and NEVER earn test credentials.
        for cmd in [
            "command -v pytest",
            "command -V pytest",
            "command -pv pytest",
        ] {
            assert_eq!(
                evaluate(&release_gate, &publish, &[post(1, cmd, Outcome::Ok)]).decision,
                Decision::Deny,
                "PATH query must not issue credential: {cmd}"
            );
        }

        // P1-2: `uv run --script pytest` stops routing; `--no-extra dev` consumes value; `--package` degrades scope.
        assert_eq!(
            evaluate(
                &release_gate,
                &publish,
                &[post(1, "uv run --script pytest", Outcome::Ok)]
            )
            .decision,
            Decision::Deny
        );
        assert_eq!(
            evaluate(
                &release_gate,
                &publish,
                &[post(1, "uv run --no-extra dev pytest -q", Outcome::Ok)]
            )
            .decision,
            Decision::Allow
        );
        assert_eq!(
            evaluate(
                &release_gate,
                &publish,
                &[post(1, "uv run --package pkg_a pytest -q", Outcome::Ok)]
            )
            .decision,
            Decision::Deny
        );
        // `npm run test --if-present` never earns a credential.
        assert_eq!(
            evaluate(
                &release_gate,
                &publish,
                &[post(1, "npm run test --if-present", Outcome::Ok)]
            )
            .decision,
            Decision::Deny
        );

        // P1-3: Dynamic flag values (`pytest -k $FILTER`, `--ignore $VAL`, `cargo test -p $P`)
        // cannot be bypassed even when `allow_unrecognized_test_options = true`.
        for cmd in [
            "pytest -k $FILTER",
            "pytest --ignore $VALUE",
            "cargo test -p $PKG",
            "cargo test --exclude $PKG",
        ] {
            assert_eq!(
                evaluate(&opt_in_gate, &publish, &[post(1, cmd, Outcome::Ok)]).decision,
                Decision::Deny,
                "dynamic value bypassed opt-in: {cmd}"
            );
        }

        // P1-4: Cross-segment `export PYTEST_ADDOPTS=--collect-only && pytest -q` never earns credential.
        assert_eq!(
            evaluate(
                &opt_in_gate,
                &publish,
                &[post(
                    1,
                    "export PYTEST_ADDOPTS=--collect-only && pytest -q",
                    Outcome::Ok
                )]
            )
            .decision,
            Decision::Deny
        );

        // P1-5: Unknown long option followed by positional token is ambiguous even with opt-in toggle.
        assert_eq!(
            evaluate(
                &opt_in_gate,
                &shell(2, "cd packages/a && uv publish"),
                &[post(1, "pytest --my-plugin packages/a/tests", Outcome::Ok)]
            )
            .decision,
            Decision::Deny
        );
        // Unambiguous `--my-plugin=1` or trailing `--my-plugin` succeeds with opt-in toggle.
        assert_eq!(
            evaluate(
                &opt_in_gate,
                &publish,
                &[post(1, "pytest --my-plugin=1 -q", Outcome::Ok)]
            )
            .decision,
            Decision::Allow
        );

        // P1-6A/B/C: Cross-package escalation blocked in all three forms.
        // A: `cd packages/a && pytest ../b/tests` must NOT authorize `packages/a`.
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cd packages/a && uv publish"),
                &[post(1, "cd packages/a && pytest ../b/tests", Outcome::Ok)]
            )
            .decision,
            Decision::Deny
        );
        // B: `pytest packages/a/tests/test_a.py` must NOT authorize root `uv publish`.
        assert_eq!(
            evaluate(
                &release_gate,
                &publish,
                &[post(1, "pytest packages/a/tests/test_a.py", Outcome::Ok)]
            )
            .decision,
            Decision::Deny
        );
        // Single-package root `pytest tests/test_basic.py` still authorizes root `uv publish`.
        assert_eq!(
            evaluate(
                &release_gate,
                &publish,
                &[post(1, "pytest tests/test_basic.py", Outcome::Ok)]
            )
            .decision,
            Decision::Allow
        );
        // C: `--rootdir` never rewrites cwd to cross-authorize another package.
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cd packages/b && uv publish"),
                &[post(
                    1,
                    "cd packages/a && pytest --rootdir ../b",
                    Outcome::Ok
                )]
            )
            .decision,
            Decision::Deny
        );

        // P1-7: Dynamic `cd "$VAR"` does NOT disable literal `.env` protection or `.env.example` exception.
        let env_gate: Gate = from_value(json!({
            "id": "private-env",
            "trigger": {"kind": "pre_tool", "path_globs": ["**/.env*"]},
            "condition": {"type": "match"},
            "decision": "deny",
            "on_parse_error": "deny",
            "message": "Keep env intact.",
            "must_allow": [{"event": {"kind": "pre_tool", "path_globs": ["**/.env.example"]}, "reason": "template"}]
        }))
        .unwrap();
        assert_eq!(
            evaluate(&env_gate, &shell(1, r#"cd "$VAR" && echo X=1 > .env"#), &[]).decision,
            Decision::Deny
        );
        assert_eq!(
            evaluate(
                &env_gate,
                &shell(1, r#"cd "$VAR" && echo X=1 > .env.example"#),
                &[]
            )
            .decision,
            Decision::Allow
        );
        assert_eq!(
            evaluate(
                &env_gate,
                &shell(1, r#"cd "$VAR" && echo X=1 > readme.txt"#),
                &[]
            )
            .decision,
            Decision::Allow
        );

        // P1-8A/B: Dynamic redirect `uv publish > "$OUT"` and command substitution `uv publish "$(python build.py)"`.
        for dirty in [
            r#"uv publish > "$OUT""#,
            r#"uv publish "$(python build.py)""#,
        ] {
            assert_eq!(
                evaluate(
                    &release_gate,
                    &shell(2, dirty),
                    std::slice::from_ref(&root_pass)
                )
                .decision,
                Decision::Deny,
                "release prefix/expansion missed: {dirty}"
            );
        }

        // P1-9: Compound failures not attributable to pytest (`false && pytest`, `pytest && false`)
        // do NOT trip the retry circuit breaker.
        let retry_gate: Gate = from_value(json!({
            "id": "retry-circuit-breaker",
            "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["test.pytest"]},
            "condition": {
                "type": "count",
                "event": {"kind": "post_tool", "tool": "shell", "operations": ["test.pytest"], "outcome": "fail"},
                "threshold": 3,
                "by": "all",
                "reset_event": {"kind": "pre_tool", "effect": "workspace_write"}
            },
            "decision": "deny",
            "message": "Inspect before retrying."
        }))
        .unwrap();
        let non_test_fails = [
            post(1, "false && pytest -q", Outcome::Fail),
            post(2, "pytest -q && false", Outcome::Fail),
            post(3, "false && pytest -q", Outcome::Fail),
        ];
        assert_eq!(
            evaluate(&retry_gate, &shell(4, "pytest -q"), &non_test_fails).decision,
            Decision::Allow
        );

        // P2-2: `git commit -mnotes` does NOT match skip_checks; `git commit -S --amend` catches amend.
        assert_eq!(
            evaluate(&git_gate, &shell(1, "git commit -mnotes"), &[]).decision,
            Decision::Allow
        );
        assert_eq!(
            evaluate(&git_gate, &shell(1, "git commit -S --amend -m hi"), &[]).decision,
            Decision::Deny
        );

        // P2-3: `cargo test --timings filter` keeps `filter` as a positional selection (Restricted).
        let cargo_timings = post(1, "cargo test --timings unit_only", Outcome::Ok);
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cd crates/b && cargo publish"),
                &[cargo_timings]
            )
            .decision,
            Decision::Deny
        );

        // P2-5: Two separate `bash -c` invocations never share leading `cd` scope.
        let two_shells = post(
            1,
            "bash -c 'cd packages/a && echo 1' && bash -c 'pytest -q'",
            Outcome::Ok,
        );
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cd packages/a && uv publish"),
                &[two_shells]
            )
            .decision,
            Decision::Deny
        );

        // P2-7: Unarmed ForbidUntil still allows release without falsely triggering prefix checks.
        let unarmed_forbid: Gate = from_value(json!({
            "id": "forbid-after-edit",
            "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["publish.uv"]},
            "condition": {
                "type": "forbid_until",
                "arm_event": {"kind": "pre_tool", "tool": "edit"},
                "release_event": {"kind": "post_tool", "tool": "shell", "operations": ["test.pytest"], "outcome": "ok"}
            },
            "decision": "deny",
            "message": "Retest after edit."
        }))
        .unwrap();
        assert_eq!(
            evaluate(
                &unarmed_forbid,
                &shell(1, "echo x > a.py && uv publish"),
                &[]
            )
            .decision,
            Decision::Allow
        );

        // P1-12: Legacy v0.2.10 row (`schema_version = 0`, `operations = None`) cannot issue new credentials.
        let mut legacy = post(1, "pytest -q", Outcome::Ok);
        legacy.operations = None;
        if let Some(p) = &mut legacy.parsed_shell {
            p.schema_version = 0;
        }
        assert_eq!(
            evaluate(&release_gate, &publish, &[legacy]).decision,
            Decision::Deny
        );
    }

    #[test]
    fn v0211_codex_r2_adversarial_regressions_fix_e_and_fix_f() {
        let release_gate: Gate = from_value(json!({
            "id": "test-before-release",
            "trigger": {
                "kind": "pre_tool",
                "tool": "shell",
                "operations": ["publish.uv", "publish.cargo", "publish.npm", "publish.twine"]
            },
            "condition": {
                "type": "require_latest",
                "event": {
                    "kind": "post_tool",
                    "tool": "shell",
                    "operations": ["test.pytest", "test.cargo", "test.npm"],
                    "outcome": "ok"
                },
                "invalidate_on": {"kind": "pre_tool", "effect": "workspace_write"}
            },
            "decision": "deny",
            "on_parse_error": "deny",
            "message": "Run tests before publishing."
        }))
        .unwrap();
        let publish_uv = shell(10, "uv publish");
        let publish_cargo = shell(10, "cargo publish");
        let publish_npm = shell(10, "npm publish");

        // R2 P0-2: Unknown base cwd can NEVER recover to WorktreeRoot via relative `--directory .`
        // or `--prefix .`, and `--project` poisoning cannot be cleared by `--directory .`.
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, r#"cd "$PKG" && uv publish --directory ."#),
                &[post(1, "pytest -q", Outcome::Ok)]
            )
            .decision,
            Decision::Deny
        );
        for bad_check in [
            r#"cd "$PKG" && uv run --directory . pytest -q"#,
            r#"uv run --project other --directory . pytest -q"#,
            r#"cd "$PKG" && npm --prefix . test"#,
        ] {
            assert_eq!(
                evaluate(
                    &release_gate,
                    &publish_uv,
                    &[post(1, bad_check, Outcome::Ok)]
                )
                .decision,
                Decision::Deny,
                "unknown base cwd recovered via relative dir: {bad_check}"
            );
        }

        // R2 P0-3: Nested runners with known-arity dynamic options MUST retain explicit publish verbs.
        for nested_pub in [
            r#"uv run --directory "$PKG" uv publish"#,
            r#"poetry -C "$PKG" run uv publish"#,
            r#"python -W "$WARNINGS" -m uv publish"#,
            r#"python -W "$WARNINGS" -m twine upload dist/*"#,
            r#"uv --directory "$PKG" run uv publish"#,
        ] {
            assert_eq!(
                evaluate(&release_gate, &shell(1, nested_pub), &[]).decision,
                Decision::Deny,
                "nested publish slipped past gate: {nested_pub}"
            );
        }
        // Unproved Python `-W "$WARNINGS" -m pytest -q` never earns a test credential.
        assert_eq!(
            evaluate(
                &release_gate,
                &publish_uv,
                &[post(
                    1,
                    r#"python -W "$WARNINGS" -m pytest -q"#,
                    Outcome::Ok
                )]
            )
            .decision,
            Decision::Deny
        );

        // R2 P1-2: Non-executing wrappers, append-assignment env vars, and monotonic Cargo Invalid.
        for fake_test in [
            "bash -nc 'pytest -q'",
            "bash -n -c 'pytest -q'",
            "bash -o noexec -c 'pytest -q'",
            "env --help pytest",
            "xargs -r pytest < /dev/null",
            "export PYTEST_ADDOPTS+=--collect-only && pytest -q",
            "PYTEST_ADDOPTS+=--collect-only && pytest -q",
            r#"timeout "$LIMIT" cargo test"#,
        ] {
            assert_eq!(
                evaluate(
                    &release_gate,
                    &publish_cargo,
                    &[post(1, fake_test, Outcome::Ok)]
                )
                .decision,
                Decision::Deny,
                "non-executing or invalid wrapper earned credential: {fake_test}"
            );
        }

        // R2 P1-3: Multi-target pytest, dynamic `-- "$TARGET"`, and Cargo `-p` never cross-authorize.
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cd packages/a && uv publish"),
                &[post(
                    1,
                    "cd packages/a && pytest ../b/tests ../c/tests",
                    Outcome::Ok
                )]
            )
            .decision,
            Decision::Deny
        );
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cd packages/a && uv publish"),
                &[post(
                    1,
                    r#"cd packages/a && pytest -- "$TARGET""#,
                    Outcome::Ok
                )]
            )
            .decision,
            Decision::Deny
        );
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cargo publish -p b"),
                &[post(1, "cargo test -p a", Outcome::Ok)]
            )
            .decision,
            Decision::Deny
        );
        // R3 P1-1: Bare `cargo test` may only test workspace `default-members` (NOT `-p b`),
        // so it must NOT authorize `cargo publish -p b`! Only explicit `cargo test --workspace`
        // (or `cargo test -p b`) authorizes `cargo publish -p b`, while bare `cargo test` keeps
        // authorizing plain same-scope `cargo publish`.
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cargo publish -p b"),
                &[post(1, "cargo test", Outcome::Ok)]
            )
            .decision,
            Decision::Deny
        );
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cargo publish -p b"),
                &[post(1, "cargo test --workspace", Outcome::Ok)]
            )
            .decision,
            Decision::Allow
        );
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cargo publish -p b"),
                &[post(1, "cargo test -p b", Outcome::Ok)]
            )
            .decision,
            Decision::Allow
        );
        assert_eq!(
            evaluate(
                &release_gate,
                &publish_cargo,
                &[post(1, "cargo test", Outcome::Ok)]
            )
            .decision,
            Decision::Allow
        );

        // R3 P0-1: Attached `=` / short-glued dynamic forms MUST match separated dynamic forms!
        for attached_pub in [
            r#"uv run --directory="$PKG" uv publish"#,
            r#"poetry --directory="$PKG" run uv publish"#,
            r#"poetry -C="$PKG" run uv publish"#,
            r#"poetry -C"$PKG" run uv publish"#,
            r#"python -W"$WARNINGS" -m uv publish"#,
            r#"python -X"$OPT" -m twine upload dist/*"#,
            r#"uv --directory="$PKG" run uv publish"#,
        ] {
            assert_eq!(
                evaluate(&release_gate, &shell(1, attached_pub), &[]).decision,
                Decision::Deny,
                "attached dynamic runner form dropped publish verb: {attached_pub}"
            );
        }
        // R3 P0-1 Counterexample B: `cd packages/a && uv publish --directory="$DEST"` and
        // `cargo publish --manifest-path="$MANIFEST"` must NOT inherit `packages/a` scope!
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, r#"cd packages/a && uv publish --directory="$DEST""#),
                &[post(1, "cd packages/a && pytest -q", Outcome::Ok)]
            )
            .decision,
            Decision::Deny
        );
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(
                    2,
                    r#"cd packages/a && cargo publish --manifest-path="$MANIFEST""#
                ),
                &[post(1, "cd packages/a && cargo test", Outcome::Ok)]
            )
            .decision,
            Decision::Deny
        );
        // Benign positional glob `uv publish dist/*.whl` keeps its known cwd scope.
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "uv publish dist/*.whl"),
                &[post(1, "pytest -q", Outcome::Ok)]
            )
            .decision,
            Decision::Allow
        );

        // R3 P0-2: Shell internal execution halting (`set -n && pytest`, `exit 0 && pytest`,
        // `set -o noexec && pytest`, `exec true && pytest`, `bash -c -n`) NEVER earns credentials,
        // while `bash -c -- 'uv publish'` IS properly expanded and blocked!
        for halted in [
            "bash -c 'set -n && pytest -q'",
            "bash -c 'set -o noexec && pytest -q'",
            "bash -c 'exit 0 && pytest -q'",
            "bash -c 'exec true && pytest -q'",
            "bash -c -n 'pytest -q'",
            "set -n && pytest -q",
        ] {
            assert_eq!(
                evaluate(&release_gate, &publish_uv, &[post(1, halted, Outcome::Ok)]).decision,
                Decision::Deny,
                "halted/non-executing shell earned credential: {halted}"
            );
        }
        assert_eq!(
            evaluate(&release_gate, &shell(1, "bash -c -- 'uv publish'"), &[]).decision,
            Decision::Deny
        );
        // Benign `set -e && pytest -q` still earns a credential cleanly.
        assert_eq!(
            evaluate(
                &release_gate,
                &publish_uv,
                &[post(1, "bash -c 'set -e && pytest -q'", Outcome::Ok)]
            )
            .decision,
            Decision::Allow
        );

        // --- Codex R4 Fix M & Fix N adversarial regressions ---
        // R4 P0-1: 1-byte, empty, and multibyte UTF-8 cargo publish arguments NEVER panic
        // (including preview `--dry-run`).
        for no_panic_cmd in [
            "cargo publish --jobs 1",
            "cargo publish --registry a",
            "cargo publish --dry-run --jobs 1",
            r#"cargo publish """#,
            "cargo publish --registry 中",
        ] {
            let ev = shell(1, no_panic_cmd);
            let res = evaluate(&release_gate, &ev, &[]);
            if no_panic_cmd.contains("--dry-run") {
                assert_eq!(res.decision, Decision::Allow, "{no_panic_cmd}");
            } else {
                assert_eq!(res.decision, Decision::Deny, "{no_panic_cmd}");
            }
        }

        // R4 P0-2: Cargo project location vs package/workspace requirement (order-independent!).
        let cargo_test_a = post(1, "cargo test -p a", Outcome::Ok);
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, r#"cd "$PKG" && cargo publish -p a"#),
                std::slice::from_ref(&cargo_test_a)
            )
            .decision,
            Decision::Deny
        );
        // Outside manifest + `-p a` must be denied regardless of argument order!
        for outside_pub in [
            "cargo publish --manifest-path ../outside/Cargo.toml -p a",
            "cargo publish -p a --manifest-path ../outside/Cargo.toml",
        ] {
            assert_eq!(
                evaluate(
                    &release_gate,
                    &shell(2, outside_pub),
                    std::slice::from_ref(&cargo_test_a)
                )
                .decision,
                Decision::Deny,
                "{outside_pub}"
            );
        }
        // `cargo test --manifest-path Cargo.toml` still only covers default-members, NOT `-p b`.
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cargo publish -p b"),
                &[post(
                    1,
                    "cargo test --manifest-path Cargo.toml",
                    Outcome::Ok
                )]
            )
            .decision,
            Decision::Deny
        );
        // Bare `cargo test` must NOT authorize `cargo publish --workspace`; `cargo test --workspace` DOES.
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cargo publish --workspace"),
                &[post(1, "cargo test", Outcome::Ok)]
            )
            .decision,
            Decision::Deny
        );
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cargo publish --workspace"),
                &[post(1, "cargo test --workspace", Outcome::Ok)]
            )
            .decision,
            Decision::Allow
        );
        // Cross-project `-p a` (subdir project vs root project) must NOT collide.
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cargo publish -p a"),
                &[post(1, "cd crates/sub && cargo test -p a", Outcome::Ok)]
            )
            .decision,
            Decision::Deny
        );
        // Same concrete Cargo project `-p a` authorizes `-p a`.
        assert_eq!(
            evaluate(
                &release_gate,
                &shell(2, "cd crates/sub && cargo publish -p a"),
                &[post(1, "cd crates/sub && cargo test -p a", Outcome::Ok)]
            )
            .decision,
            Decision::Allow
        );

        // R4 P0-3: `exec` preceded by env/redirect or wrapping `bash -c` halts current shell,
        // while `bash -c 'exit 0' && pytest -q` DOES run outer pytest cleanly!
        for exec_halted in [
            "FOO=1 exec true && pytest -q",
            "2>/dev/null exec true && pytest -q",
            "exec bash -c 'true' && pytest -q",
        ] {
            assert_eq!(
                evaluate(
                    &release_gate,
                    &publish_uv,
                    &[post(1, exec_halted, Outcome::Ok)]
                )
                .decision,
                Decision::Deny,
                "exec-halted shell earned credential: {exec_halted}"
            );
        }
        assert_eq!(
            evaluate(
                &release_gate,
                &publish_uv,
                &[post(1, "bash -c 'exit 0' && pytest -q", Outcome::Ok)]
            )
            .decision,
            Decision::Allow
        );

        // R4 P1-2: Static and dynamic short-attached runner flags follow the EXACT same grammar.
        for short_attached_pub in [
            "poetry -Cpackages/a run uv publish",
            r#"poetry -C"$PKG" run uv publish"#,
            "uv run -Ckey=val uv publish",
            r#"uv run -Ckey="$VALUE" uv publish"#,
        ] {
            assert_eq!(
                evaluate(&release_gate, &shell(1, short_attached_pub), &[]).decision,
                Decision::Deny,
                "short-attached runner form dropped publish verb: {short_attached_pub}"
            );
        }

        // --- Codex R5 P0-1 & P0-2 regressions ---
        // R5 P0-1: Root `cargo test --workspace` is bound to root Cargo project (project = ""),
        // so it must NEVER authorize an unrelated/excluded workspace in `tools/other`!
        let root_ws_test = post(1, "cargo test --workspace", Outcome::Ok);
        for other_ws_pub in [
            "cd tools/other && cargo publish -p a",
            "cd tools/other && cargo publish --workspace",
            "cargo publish -qm tools/other/Cargo.toml",
            "cargo publish -qm\"$MANIFEST\"",
        ] {
            assert_eq!(
                evaluate(
                    &release_gate,
                    &shell(2, other_ws_pub),
                    std::slice::from_ref(&root_ws_test)
                )
                .decision,
                Decision::Deny,
                "root --workspace test authorized separate workspace: {other_ws_pub}"
            );
        }
        // Combined short flags on `cargo publish` (`-qp b`, `-vp b`, `-qpb`) must not lose `-p`!
        for bundled_pkg_pub in [
            "cargo publish -qp b",
            "cargo publish -vp b",
            "cargo publish -qpb",
            "cargo publish -qvp=b",
        ] {
            assert_eq!(
                evaluate(
                    &release_gate,
                    &shell(2, bundled_pkg_pub),
                    &[post(1, "cargo test", Outcome::Ok)]
                )
                .decision,
                Decision::Deny,
                "bundled short -p lost package requirement: {bundled_pkg_pub}"
            );
            assert_eq!(
                evaluate(
                    &release_gate,
                    &shell(2, bundled_pkg_pub),
                    std::slice::from_ref(&root_ws_test)
                )
                .decision,
                Decision::Allow,
                "root --workspace test should authorize: {bundled_pkg_pub}"
            );
        }
        // R6 P0-1 & R7 P0-1 (simple conservative rule): ANY dynamic or multi-word argument on
        // `cargo publish` conservatively taints publish scope to `Unknown` (Deny), eliminating
        // per-flag exemption fragility across `-q"$SEL"`, `--"$KEY"`, `-j$JOBS`, `-j"$@"`,
        // `-j"$JOBS"`, `--token="$TOK"`, and `--{locked,workspace}`.
        for dynamic_cargo_pub in [
            "cargo publish -q\"$SEL\"",
            "cargo publish -\"$SEL\"",
            "cargo publish --\"$KEY\"",
            "cargo publish --pack\"$REST\"",
            "cargo publish --\"$KEY\"=b",
            "cargo publish -j$JOBS",
            "cargo publish --jobs=$JOBS",
            "cargo publish -j\"$@\"",
            "cargo publish -j\"${ARR[@]}\"",
            "cargo publish --token=\"$@\"",
            "cargo publish --{locked,workspace}",
            "cargo publish -j\"$JOBS\"",
            "cargo publish -qj\"$JOBS\"",
            "cargo publish --jobs=\"$JOBS\"",
            "cargo publish --token=\"$TOK\"",
        ] {
            assert_eq!(
                evaluate(
                    &release_gate,
                    &shell(2, dynamic_cargo_pub),
                    &[post(1, "cargo test", Outcome::Ok)]
                )
                .decision,
                Decision::Deny,
                "dynamic/multi-word cargo publish arg was not conservatively denied: {dynamic_cargo_pub}"
            );
        }

        // R5 P0-2, R6 P0-2 & R7 P0-2 (simple conservative rule): Brace groups and ANY `set`
        // outside the explicit safe literal allowlist (`-e`/`-u`/`-x`/`-o pipefail`/`-euo pipefail`)
        // conservatively withhold test credentials, while isolated subshells, non-final pipelines,
        // and safe `set` allowlist forms still allow real execution.
        for brace_halted in [
            "{ exec true; } && pytest -q",
            "{ exit 0; } && pytest -q",
            "{ set -n; } && pytest -q",
            "{ { exec true; }; } && pytest -q",
            "true | exec true && pytest -q",
            "set -eo noexec && pytest -q",
            "set -oe noexec && pytest -q",
            "set -oo pipefail noexec && pytest -q",
            "{ set -eo noexec; } && pytest -q",
            "set +o -n && pytest -q",
            "set -o -n && pytest -q",
            "set -eo -n && pytest -q",
            "set +o +e -n && pytest -q",
            "{ set +o -n; } && pytest -q",
            "set -eo \"$OPT\" && pytest -q",
            "set +o \"$OPT\" && pytest -q",
            "set +o pipefail && pytest -q",
            "set +eo noexec && pytest -q",
            "set -- \"$@\" && pytest -q",
            "set foo -n && pytest -q",
            "bash -eo noexec -c 'pytest -q'",
            "bash -eo \"$OPT\" -c 'pytest -q'",
        ] {
            assert_eq!(
                evaluate(
                    &release_gate,
                    &publish_uv,
                    &[post(1, brace_halted, Outcome::Ok)]
                )
                .decision,
                Decision::Deny,
                "brace/non-allowlisted-set shell earned credential: {brace_halted}"
            );
        }
        for isolated_ok in [
            "(exec true) && pytest -q",
            "(exit 0) && pytest -q",
            "{ (exec true); } && pytest -q",
            "exec true | true && pytest -q",
            "{ exec true; } | true && pytest -q",
            "set -e && pytest -q",
            "set -u && pytest -q",
            "set -x && pytest -q",
            "set -eu && pytest -q",
            "set -o pipefail && pytest -q",
            "set -eo pipefail && pytest -q",
            "set -euo pipefail && pytest -q",
            "{ set -euo pipefail; } && pytest -q",
            "bash -eo pipefail -c 'pytest -q'",
        ] {
            assert_eq!(
                evaluate(
                    &release_gate,
                    &publish_uv,
                    &[post(1, isolated_ok, Outcome::Ok)]
                )
                .decision,
                Decision::Allow,
                "isolated subshell/pipeline/safe-set wrongly blocked real pytest: {isolated_ok}"
            );
        }

        // R2 P1-4: `npm --if-present=true` (before or after subcommand) and `-w`/`--workspace`.
        for bad_npm in [
            "npm run test --if-present=true",
            "npm --if-present=true run test",
            "npm test -w pkg-a",
            "npm test --workspace=pkg-a",
        ] {
            assert_eq!(
                evaluate(
                    &release_gate,
                    &publish_npm,
                    &[post(1, bad_npm, Outcome::Ok)]
                )
                .decision,
                Decision::Deny,
                "bad npm check earned credential: {bad_npm}"
            );
        }
        assert_eq!(
            evaluate(
                &release_gate,
                &publish_npm,
                &[post(1, "npm run test --if-present=false", Outcome::Ok)]
            )
            .decision,
            Decision::Allow
        );

        // R2 P1-5: Non-test compound failures (`cd missing-dir && pytest`, `pytest | tail --invalid-option`)
        // must NOT trip the retry circuit breaker.
        let retry_gate: Gate = from_value(json!({
            "id": "retry-circuit-breaker",
            "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["test.pytest"]},
            "condition": {
                "type": "count",
                "event": {"kind": "post_tool", "tool": "shell", "operations": ["test.pytest"], "outcome": "fail"},
                "threshold": 3,
                "by": "all",
                "reset_event": {"kind": "pre_tool", "effect": "workspace_write"}
            },
            "decision": "deny",
            "message": "Inspect before retrying."
        }))
        .unwrap();
        let cd_fails = [
            post(1, "cd missing-dir && pytest -q", Outcome::Fail),
            post(2, "cd missing-dir && pytest -q", Outcome::Fail),
            post(3, "cd missing-dir && pytest -q", Outcome::Fail),
        ];
        assert_eq!(
            evaluate(&retry_gate, &shell(4, "pytest -q"), &cd_fails).decision,
            Decision::Allow
        );
        let bad_tail_fails = [
            post(1, "pytest -q | tail --invalid-option", Outcome::Fail),
            post(2, "pytest -q | tail --invalid-option", Outcome::Fail),
            post(3, "pytest -q | tail --invalid-option", Outcome::Fail),
        ];
        assert_eq!(
            evaluate(&retry_gate, &shell(4, "pytest -q"), &bad_tail_fails).decision,
            Decision::Allow
        );
    }

    #[test]
    fn persisted_operation_facts_stay_compact_without_breaking_cd_outside_or_manifest_redirects() {
        let round_trip = |mut ev: crate::matcher::RuntimeEvent| -> crate::matcher::RuntimeEvent {
            ev.analyze_operations(None);
            ev.classify_targets(None);
            let json = serde_json::to_string(&ev).unwrap();
            let mut restored: crate::matcher::RuntimeEvent = serde_json::from_str(&json).unwrap();
            restored.seq = 1;
            restored
        };

        // 1. Ordinary command without `cd` omits `effective_cwd` and all default fields (compact JSON).
        let mut status_ev = shell(0, "git status");
        status_ev.analyze_operations(None);
        let ops_json = serde_json::to_string(status_ev.operations.as_ref().unwrap()).unwrap();
        assert_eq!(ops_json, r#"{"version":1,"operations":[{}]}"#);
        assert!(ops_json.len() <= 34, "unexpected bloat: {ops_json}");

        // 2. Historical `cd /tmp && echo x > .env` (scope == Outside) keeps `effective_cwd = /tmp`
        //    across JSON round-trip: it does NOT fall back to worktree root (so worktree-relative
        //    `path_globs: [".env"]` and `effect: "workspace_write"` do NOT invalidate tests), while
        //    absolute/global `**/.env*` still sees `/tmp/.env`.
        let tmp_write = round_trip(shell(0, "cd /tmp && echo x > .env"));
        assert_eq!(
            tmp_write.operations.as_ref().unwrap().operations[1]
                .effective_cwd
                .as_deref(),
            Some("/tmp")
        );
        let root_env_inv_gate: Gate = from_value(json!({
            "id": "root-env-invalidation",
            "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["publish.uv"]},
            "condition": {
                "type": "require_latest",
                "event": {"kind": "post_tool", "tool": "shell", "operations": ["test.pytest"], "outcome": "ok"},
                "invalidate_on": {"kind": "pre_tool", "path_globs": [".env"]}
            },
            "decision": "deny",
            "message": "rerun tests after root .env change"
        }))
        .unwrap();
        let ws_write_inv_gate: Gate = from_value(json!({
            "id": "ws-write-invalidation",
            "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["publish.uv"]},
            "condition": {
                "type": "require_latest",
                "event": {"kind": "post_tool", "tool": "shell", "operations": ["test.pytest"], "outcome": "ok"},
                "invalidate_on": {"kind": "pre_tool", "effect": "workspace_write"}
            },
            "decision": "deny",
            "message": "rerun tests after workspace write"
        }))
        .unwrap();
        let pass = post(1, "pytest -q", Outcome::Ok);
        let mut tmp_write_seq2 = tmp_write;
        tmp_write_seq2.seq = 2;
        assert_eq!(
            evaluate(
                &root_env_inv_gate,
                &shell(3, "uv publish"),
                &[pass.clone(), tmp_write_seq2.clone()]
            )
            .decision,
            Decision::Allow,
            "persisted `cd /tmp && echo x > .env` wrongly fell back to worktree root `.env`"
        );
        assert_eq!(
            evaluate(
                &ws_write_inv_gate,
                &shell(3, "uv publish"),
                &[pass.clone(), tmp_write_seq2]
            )
            .decision,
            Decision::Allow,
            "persisted `cd /tmp && echo x > .env` wrongly counted as workspace_write"
        );

        // 3. Historical `cargo publish --manifest-path packages/b/Cargo.toml > out.txt` keeps
        //    `effective_cwd = None` (shell redirect stays at root `out.txt`, NEVER `packages/b/out.txt`,
        //    preserving R1 P2-6).
        let manifest_redir = round_trip(shell(
            0,
            "cargo publish --manifest-path packages/b/Cargo.toml > out.txt",
        ));
        assert_eq!(
            manifest_redir.operations.as_ref().unwrap().operations[0].effective_cwd,
            None
        );
        let pkg_b_inv_gate: Gate = from_value(json!({
            "id": "pkg-b-invalidation",
            "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["publish.uv"]},
            "condition": {
                "type": "require_latest",
                "event": {"kind": "post_tool", "tool": "shell", "operations": ["test.pytest"], "outcome": "ok"},
                "invalidate_on": {"kind": "pre_tool", "path_globs": ["packages/b/**"]}
            },
            "decision": "deny",
            "message": "rerun tests after packages/b change"
        }))
        .unwrap();
        let root_out_inv_gate: Gate = from_value(json!({
            "id": "root-out-invalidation",
            "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["publish.uv"]},
            "condition": {
                "type": "require_latest",
                "event": {"kind": "post_tool", "tool": "shell", "operations": ["test.pytest"], "outcome": "ok"},
                "invalidate_on": {"kind": "pre_tool", "path_globs": ["out.txt"]}
            },
            "decision": "deny",
            "message": "rerun tests after out.txt change"
        }))
        .unwrap();
        let mut manifest_redir_seq2 = manifest_redir;
        manifest_redir_seq2.seq = 2;
        assert_eq!(
            evaluate(
                &pkg_b_inv_gate,
                &shell(3, "uv publish"),
                &[pass.clone(), manifest_redir_seq2.clone()]
            )
            .decision,
            Decision::Allow,
            "persisted `--manifest-path packages/b/Cargo.toml > out.txt` wrongly resolved redirect under packages/b/"
        );
        assert_eq!(
            evaluate(
                &root_out_inv_gate,
                &shell(3, "uv publish"),
                &[pass, manifest_redir_seq2]
            )
            .decision,
            Decision::Deny,
            "persisted `--manifest-path packages/b/Cargo.toml > out.txt` should match root out.txt"
        );
    }

    #[test]
    fn r8_p0_and_p1_regressions_cargo_brace_bash_unproved_redirect_and_pretool_witness() {
        let release_gate: Gate = from_value(json!({
            "id": "test-before-release",
            "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["publish.uv", "publish.cargo"]},
            "condition": {
                "type": "require_latest",
                "event": {"kind": "post_tool", "tool": "shell", "operations": ["test.pytest", "test.cargo"], "outcome": "ok"},
                "invalidate_on": {"kind": "pre_tool", "effect": "workspace_write"}
            },
            "decision": "deny",
            "message": "Run tests before releasing."
        }))
        .unwrap();
        let publish_uv = shell(2, "uv publish");

        // R8 P0-1: Bundled short value options (`-qj $JOBS`, `-qF "$FEATS"`, `-n -qj $JOBS`)
        // MUST NOT skip the upfront Cargo dynamic-argument taint check.
        for cargo_dyn in [
            "cargo publish -qj $JOBS",
            "cargo publish -qF \"$FEATS\"",
            "cargo publish -n -qj $JOBS",
            "cargo publish {--locked,--workspace}",
        ] {
            assert_eq!(
                evaluate(
                    &release_gate,
                    &shell(2, cargo_dyn),
                    &[post(1, "cargo test", Outcome::Ok)]
                )
                .decision,
                Decision::Deny,
                "R8 P0-1/P0-2 cargo publish arg bypassed conservative Unknown taint: {cargo_dyn}"
            );
        }

        // R8 P0-2: Leading brace expansions (`{-n,-e}`, `set -e {-n,-u}`) and bare `set`
        // MUST NOT slip past `is_safe_set_invocation` as command groups.
        for bad_set in [
            "set -e {-n,-u} && pytest -q",
            "set {-n,-e} && pytest -q",
            "set && pytest -q",
            "bash --rcfile $RC -c 'pytest -q'",
            "bash -eo \"$OPT\" -c 'pytest -q'",
        ] {
            assert_eq!(
                evaluate(&release_gate, &publish_uv, &[post(1, bad_set, Outcome::Ok)]).decision,
                Decision::Deny,
                "R8 P0-2/P0-3 shell earned false test credential: {bad_set}"
            );
        }

        // R8 P0-3A: Dynamic outer Bash options MUST NOT hide real dangerous inner operations
        // (`uv publish`) from release gates!
        for hidden_pub in [
            "bash -eo \"$OPT\" -c 'uv publish'",
            "bash \"$OPT\" -c 'uv publish'",
            "bash --rcfile $RC -c 'uv publish'",
        ] {
            assert_eq!(
                evaluate(&release_gate, &shell(1, hidden_pub), &[]).decision,
                Decision::Deny,
                "R8 P0-3A dynamic outer bash hid inner uv publish: {hidden_pub}"
            );
        }

        // R8 P1-3b: Cargo dynamic publish flag sets `op.scope == Unknown`, but shell cwd is still
        // known root (`shell_cwd_unknown == false`), so root-specific `.env` protection still matches.
        let root_env_gate: Gate = from_value(json!({
            "id": "root-env-only",
            "trigger": {"kind": "pre_tool", "path_globs": [".env"]},
            "condition": {"type": "match"},
            "decision": "deny",
            "message": "Do not overwrite root .env"
        }))
        .unwrap();
        assert_eq!(
            evaluate(
                &root_env_gate,
                &shell(1, "cargo publish -q\"$SEL\" > .env"),
                &[]
            )
            .decision,
            Decision::Deny,
            "R8 P1-3b dynamic cargo flag wrongly poisoned known shell redirect cwd"
        );

        // R8 P1-4: A custom policy whose workspace-freshness prerequisite is a `PreTool` event
        // MUST report `produces_workspace_witness == true` and `needs_workspace_witness == true`.
        let pre_req_policy: Policy = from_value(json!({
            "gates": [{
                "id": "pre-check-before-release",
                "trigger": {"kind": "pre_tool", "tool": "shell", "operations": ["publish.uv"]},
                "condition": {
                    "type": "require_latest",
                    "event": {"kind": "pre_tool", "tool": "shell", "command_regex": "^check-ready$"},
                    "invalidate_on": {"kind": "pre_tool", "effect": "workspace_write"}
                },
                "decision": "deny",
                "message": "Run check-ready first."
            }]
        }))
        .unwrap();
        let pre_check = shell(1, "check-ready");
        assert!(pre_req_policy.produces_workspace_witness(&pre_check, None));
        assert!(pre_req_policy.needs_workspace_witness(&pre_check, None));
        assert!(!pre_req_policy.produces_workspace_witness(&publish_uv, None));
    }

    #[test]
    fn bash_script_boundary_and_execution_must_be_proved_separately() {
        let gate: Gate = from_value(json!({
            "id": "release",
            "trigger": {"kind": "pre_tool", "operations": ["publish.uv"]},
            "condition": {"type": "require_latest", "event": {
                "kind":"post_tool", "operations":["test.pytest"], "outcome":"ok"
            }},
            "decision": "deny", "message": "Run the checks."
        }))
        .unwrap();
        for prefix in [
            "bash -n +n -c",
            "bash -o noexec +o noexec -c",
            "bash -n +o noexec -c",
            "bash -c\"$OPT\"",
            "bash -c \"$MODE\"",
        ] {
            let release = shell(1, &format!("{prefix} 'uv publish'"));
            assert_eq!(
                evaluate(&gate, &release, &[]).decision,
                Decision::Deny,
                "{prefix}"
            );
        }
        let ambiguous = shell(0, r#"bash -c "$MODE" 'uv publish'"#);
        assert!(!ambiguous.parse_ok);
        assert!(ambiguous
            .operation_analysis(None)
            .unwrap()
            .operations
            .iter()
            .any(|facts| facts.has_operation(crate::operation::OperationId::PublishUv)));
        let publish = shell(2, "uv publish");
        for cmd in [
            r#"bash -c "$P && pytest""#,
            r#"bash -c -- "$P && pytest""#,
            r#"bash -c"$OPT" 'pytest'"#,
            r#"bash -c "$MODE" 'pytest'"#,
        ] {
            assert_eq!(
                evaluate(&gate, &publish, &[post(1, cmd, Outcome::Ok)]).decision,
                Decision::Deny
            );
        }
        for cmd in ["bash -n +n -c 'pytest'", "bash -c 'pytest' \"$ARG\""] {
            assert_eq!(
                evaluate(&gate, &publish, &[post(1, cmd, Outcome::Ok)]).decision,
                Decision::Allow
            );
        }
        assert_eq!(
            evaluate(&gate, &shell(1, "bash +n -n -c 'uv publish'"), &[]).decision,
            Decision::Allow
        );
    }

    #[test]
    fn wrapper_directory_does_not_move_outer_redirects_or_poison_siblings() {
        let spec: EventSpec =
            from_value(json!({"kind":"pre_tool","path_globs":["out.txt"]})).unwrap();
        for cmd in [
            "env -C . printf x > out.txt",
            "sudo -D pkg printf x > out.txt",
            "env -C pkg bash -c 'printf x > child.txt' > out.txt",
            "env -C pkg true && printf x > out.txt",
        ] {
            let mut ev = shell(0, cmd);
            ev.analyze_operations(None);
            ev.classify_targets(None);
            assert_eq!(matches_event_spec(&spec, &ev, None), Matched, "{cmd}");
            let mut old: RuntimeEvent =
                serde_json::from_value(serde_json::to_value(ev).unwrap()).unwrap();
            old.seq = 1;
            assert_eq!(matches_event_spec(&spec, &old, None), Matched, "{cmd}");
        }
        for cmd in [
            "env -C pkg tee out.txt",
            "env -C pkg bash -c 'echo x > out.txt'",
            "cd pkg && env -C . echo x > out.txt",
        ] {
            assert_ne!(matches_event_spec(&spec, &shell(0, cmd), None), Matched);
        }
    }

    #[test]
    fn history_plan_accounts_for_all_active_conditions_and_exceptions() {
        let check = gate(json!({
            "type":"require_latest","event":{"kind":"post_tool","tool":"shell","outcome":"ok"}
        }));
        let mut retry = gate(json!({
            "type":"count","event":{"kind":"pre_tool","tool":"shell"},"threshold":3
        }));
        retry.id = "retry".into();
        let current = shell(0, "git push");
        let mut policy = Policy {
            gates: vec![check, retry],
            playbooks: vec![],
        };
        assert_eq!(
            policy.prepare_hook(&current, None).history,
            HistoryNeed::Full
        );
        policy.gates.reverse();
        assert_eq!(
            policy.prepare_hook(&current, None).history,
            HistoryNeed::Full
        );
        policy.gates[0].must_allow.push(
            from_value(json!({
                "event":{"kind":"pre_tool","tool":"shell","command_regex":"^git push$"},
                "reason":"allowed"
            }))
            .unwrap(),
        );
        assert_eq!(
            policy.prepare_hook(&current, None).history,
            HistoryNeed::PostResults
        );
        assert_eq!(
            policy.prepare_hook(&shell(0, "git status"), None).history,
            HistoryNeed::None
        );
    }
}
