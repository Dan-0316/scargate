use std::collections::HashSet;

use regex::Regex;
use serde::{Deserialize, Serialize};
use thiserror::Error;

use crate::operation::OperationId;
use crate::path::{marker_key, PathError, PathMatcher};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Outcome {
    Ok,
    Fail,
    Blocked,
    Unobserved,
}

impl Outcome {
    pub fn from_exit_code(code: Option<i32>) -> Self {
        match code {
            Some(0) => Self::Ok,
            Some(_) => Self::Fail,
            None => Self::Unobserved,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TriState {
    Matched,
    NotMatched,
    Unknown,
}

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OnParseError {
    Allow,
    #[default]
    Ask,
    Deny,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ClientId {
    Claude,
    Codex,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ClientCapabilities {
    pub client: ClientId,
    pub pre_ask: bool,
    #[serde(default)]
    pub post_outcome: bool,
    pub post_exit_code: bool,
    pub post_stderr: bool,
    pub post_tool_failure: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EventKind {
    PreTool,
    PostTool,
    PostToolFailure,
    UserPromptSubmit,
    Stop,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Effect {
    WorkspaceWrite,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EventSpec {
    pub kind: EventKind,
    pub tool: Option<String>,
    pub command_regex: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub operations: Vec<OperationId>,
    #[serde(default)]
    pub path_globs: Vec<String>,
    #[serde(default)]
    pub exclude_globs: Vec<String>,
    pub outcome: Option<Outcome>,
    pub exit_code: Option<i32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub effect: Option<Effect>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub strict_dynamic_targets: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub allow_unrecognized_test_options: bool,
}

#[derive(Debug, Default, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct AppliesWhen {
    pub workspace_types: Vec<String>,
    pub workspace_markers_any: Vec<String>,
    pub workspace_markers_none: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MustAllow {
    pub event: EventSpec,
    pub reason: String,
}

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CountBy {
    #[default]
    All,
    SameSignature,
    ExactCommand,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
pub enum Condition {
    Match {},
    Sequence {
        events: Vec<EventSpec>,
    },
    RequirePrior {
        event: EventSpec,
        invalidate_on: Option<EventSpec>,
    },
    RequireLatest {
        event: EventSpec,
        invalidate_on: Option<EventSpec>,
    },
    Count {
        event: EventSpec,
        threshold: u32,
        #[serde(default)]
        by: CountBy,
        reset_event: Option<EventSpec>,
    },
    ForbidUntil {
        arm_event: EventSpec,
        release_event: EventSpec,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Decision {
    Allow,
    Ask,
    Deny,
    Hint,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Gate {
    pub id: String,
    pub trigger: EventSpec,
    pub condition: Condition,
    pub decision: Decision,
    pub message: String,
    #[serde(default)]
    pub on_parse_error: OnParseError,
    #[serde(default)]
    pub applies_when: AppliesWhen,
    #[serde(default)]
    pub must_allow: Vec<MustAllow>,
    // Preserve existing snapshot hashes for gates without a recovery predicate.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub resolved_by: Option<EventSpec>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Playbook {
    pub id: String,
    pub trigger: EventSpec,
    pub steps: Vec<String>,
    #[serde(default)]
    pub applies_when: AppliesWhen,
    pub resolved_by: Option<EventSpec>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Policy {
    pub gates: Vec<Gate>,
    #[serde(default)]
    pub playbooks: Vec<Playbook>,
}

#[derive(Debug, Error)]
pub enum ValidationError {
    #[error("{0} must not be empty")]
    Empty(&'static str),
    #[error("duplicate {field}: {value:?}")]
    Duplicate { field: &'static str, value: String },
    #[error("workspace marker is both required and excluded: {0:?}")]
    ConflictingMarker(String),
    #[error("invalid command_regex: {0}")]
    Regex(#[from] regex::Error),
    #[error("invalid path: {0}")]
    Path(#[from] PathError),
    #[error("{field} cannot apply to {kind:?}")]
    InvalidField {
        field: &'static str,
        kind: EventKind,
    },
    #[error("exit_code and outcome disagree")]
    ConflictingOutcome,
    #[error("must_allow needs a distinct, filtered event of the trigger kind")]
    InvalidException,
    #[error("a sequence requires at least two events")]
    ShortSequence,
    #[error("a prerequisite cannot be blocked or failed and post_tool requires explicit success")]
    InvalidPrerequisite,
    #[error("a count threshold must be positive")]
    ZeroThreshold,
    #[error("arm_event and release_event must differ")]
    IdenticalEvents,
    #[error("ask is only available at pre_tool")]
    InvalidAsk,
    #[error("{client:?} lacks capability {capability}{hint}", hint =
        if *client == ClientId::Claude && *capability == "post_exit_code" {
            r#". Use outcome = "ok" for success or outcome = "fail" for failure."#
        } else {
            ""
        }
    )]
    Unsupported {
        client: ClientId,
        capability: &'static str,
    },
}

fn nonempty(field: &'static str, value: &str) -> Result<(), ValidationError> {
    if value.trim().is_empty() {
        return Err(ValidationError::Empty(field));
    }
    Ok(())
}

fn distinct<'a>(
    field: &'static str,
    values: impl IntoIterator<Item = &'a String>,
) -> Result<(), ValidationError> {
    let mut seen = HashSet::new();
    for value in values {
        nonempty(field, value)?;
        if !seen.insert(value) {
            return Err(ValidationError::Duplicate {
                field,
                value: value.clone(),
            });
        }
    }
    Ok(())
}

impl AppliesWhen {
    pub fn validate(&self) -> Result<(), ValidationError> {
        distinct("workspace_types", &self.workspace_types)?;
        let keys = |markers: &[String]| {
            markers
                .iter()
                .map(|m| marker_key(m))
                .collect::<Result<Vec<_>, _>>()
        };
        let any = keys(&self.workspace_markers_any)?;
        let none = keys(&self.workspace_markers_none)?;
        distinct("workspace_markers_any", &any)?;
        distinct("workspace_markers_none", &none)?;
        for marker in any {
            if none.contains(&marker) {
                return Err(ValidationError::ConflictingMarker(marker));
            }
        }
        Ok(())
    }
}

impl EventSpec {
    pub(crate) const POST_RESULTS: &[EventKind] =
        &[EventKind::PostTool, EventKind::PostToolFailure];

    pub(crate) const WORKSPACE_WRITE: Self = Self {
        kind: EventKind::PreTool,
        effect: Some(Effect::WorkspaceWrite),
        tool: None,
        command_regex: None,
        operations: Vec::new(),
        path_globs: Vec::new(),
        exclude_globs: Vec::new(),
        outcome: None,
        exit_code: None,
        strict_dynamic_targets: false,
        allow_unrecognized_test_options: false,
    };

    /// Candidate transports include failed attempts even for a success prerequisite.
    /// The legacy failure selector remains specific to its original callback.
    pub fn candidate_event_kinds(&self) -> &[EventKind] {
        if self.kind == EventKind::PostTool {
            Self::POST_RESULTS
        } else {
            std::slice::from_ref(&self.kind)
        }
    }

    fn has_tool_filter(&self) -> bool {
        self.tool.is_some()
            || self.command_regex.is_some()
            || !self.operations.is_empty()
            || !self.path_globs.is_empty()
            || self.effect.is_some()
    }

    pub fn validate(&self) -> Result<(), ValidationError> {
        use EventKind::*;

        let invalid = |field| ValidationError::InvalidField {
            field,
            kind: self.kind,
        };
        if let Some(tool) = &self.tool {
            nonempty("tool", tool)?;
        }
        if let Some(pattern) = &self.command_regex {
            nonempty("command_regex", pattern)?;
            Regex::new(pattern)?;
        }
        if !self.operations.is_empty() {
            let mut seen = HashSet::new();
            for &op in &self.operations {
                if !seen.insert(op) {
                    return Err(ValidationError::Duplicate {
                        field: "operations",
                        value: op.as_str().to_owned(),
                    });
                }
            }
        }
        if self.allow_unrecognized_test_options && self.kind != PostTool {
            return Err(invalid("allow_unrecognized_test_options"));
        }
        if !self.path_globs.is_empty() || !self.exclude_globs.is_empty() {
            PathMatcher::new(&self.path_globs, &self.exclude_globs)?;
        }
        if matches!(self.kind, UserPromptSubmit | Stop) && self.has_tool_filter() {
            return Err(invalid("tool filter"));
        }
        if let Some(outcome) = self.outcome {
            match self.kind {
                PostTool if outcome != Outcome::Blocked => {}
                PostToolFailure if outcome == Outcome::Fail => {}
                PreTool if outcome == Outcome::Blocked => {}
                _ => return Err(invalid("outcome")),
            }
        }
        if let Some(code) = self.exit_code {
            if !matches!(self.kind, PostTool | PostToolFailure) {
                return Err(invalid("exit_code"));
            }
            let observed = Outcome::from_exit_code(Some(code));
            if self.outcome.is_some_and(|expected| expected != observed)
                || (self.kind == PostToolFailure && code == 0)
            {
                return Err(ValidationError::ConflictingOutcome);
            }
        }
        Ok(())
    }

    fn check_capabilities(&self, caps: &ClientCapabilities) -> Result<(), ValidationError> {
        if self.kind == EventKind::PostToolFailure && !caps.post_tool_failure {
            return Err(ValidationError::Unsupported {
                client: caps.client,
                capability: "post_tool_failure",
            });
        }
        if self.exit_code.is_some() && !caps.post_exit_code {
            return Err(ValidationError::Unsupported {
                client: caps.client,
                capability: "post_exit_code",
            });
        }
        if self.kind == EventKind::PostTool
            && matches!(self.outcome, Some(Outcome::Ok | Outcome::Fail))
            && !caps.post_outcome
        {
            return Err(ValidationError::Unsupported {
                client: caps.client,
                capability: "post_outcome",
            });
        }
        Ok(())
    }
}

impl Condition {
    pub(crate) fn events(&self) -> impl Iterator<Item = &EventSpec> {
        let (events, extra): (&[EventSpec], _) = match self {
            Self::Match {} => (&[], None),
            Self::Sequence { events } => (events, None),
            Self::RequirePrior {
                event,
                invalidate_on,
            }
            | Self::RequireLatest {
                event,
                invalidate_on,
            } => (std::slice::from_ref(event), invalidate_on.as_ref()),
            Self::Count {
                event, reset_event, ..
            } => (std::slice::from_ref(event), reset_event.as_ref()),
            Self::ForbidUntil {
                arm_event,
                release_event,
            } => (std::slice::from_ref(arm_event), Some(release_event)),
        };
        events.iter().chain(extra)
    }

    pub fn validate(&self) -> Result<(), ValidationError> {
        match self {
            Self::Sequence { events } if events.len() < 2 => Err(ValidationError::ShortSequence),
            Self::RequirePrior { event, .. } | Self::RequireLatest { event, .. }
                if event.kind == EventKind::PostToolFailure
                    || event.outcome == Some(Outcome::Blocked)
                    || (event.kind == EventKind::PostTool
                        && event.outcome != Some(Outcome::Ok)
                        && event.exit_code != Some(0)) =>
            {
                Err(ValidationError::InvalidPrerequisite)
            }
            Self::Count { threshold: 0, .. } => Err(ValidationError::ZeroThreshold),
            Self::ForbidUntil {
                arm_event,
                release_event,
            } if arm_event == release_event => Err(ValidationError::IdenticalEvents),
            _ => self.events().try_for_each(EventSpec::validate),
        }
    }
}

impl MustAllow {
    pub fn validate(&self, trigger: &EventSpec) -> Result<(), ValidationError> {
        nonempty("must_allow.reason", &self.reason)?;
        self.event.validate()?;
        if self.event.kind != trigger.kind
            || &self.event == trigger
            || (!self.event.has_tool_filter()
                && self.event.outcome.is_none()
                && self.event.exit_code.is_none())
        {
            return Err(ValidationError::InvalidException);
        }
        Ok(())
    }
}

impl Gate {
    fn live_events(&self) -> impl Iterator<Item = &EventSpec> {
        std::iter::once(&self.trigger)
            .chain(self.condition.events())
            .chain(self.must_allow.iter().map(|exception| &exception.event))
    }

    pub fn validate(&self) -> Result<(), ValidationError> {
        nonempty("gate.id", &self.id)?;
        nonempty("gate.message", &self.message)?;
        self.applies_when.validate()?;
        self.trigger.validate()?;
        self.condition.validate()?;
        if self.decision == Decision::Ask && self.trigger.kind != EventKind::PreTool {
            return Err(ValidationError::InvalidAsk);
        }
        for exception in &self.must_allow {
            exception.validate(&self.trigger)?;
        }
        if let Some(event) = &self.resolved_by {
            event.validate()?;
        }
        Ok(())
    }

    pub fn validate_for(&self, caps: &ClientCapabilities) -> Result<(), ValidationError> {
        self.validate()?;
        self.live_events()
            .try_for_each(|event| event.check_capabilities(caps))?;
        if self.trigger.kind == EventKind::PreTool
            && !caps.pre_ask
            && (self.decision == Decision::Ask || self.on_parse_error == OnParseError::Ask)
        {
            return Err(ValidationError::Unsupported {
                client: caps.client,
                capability: "pre_ask",
            });
        }
        Ok(())
    }
}

impl Playbook {
    pub fn validate(&self) -> Result<(), ValidationError> {
        nonempty("playbook.id", &self.id)?;
        self.applies_when.validate()?;
        self.trigger.validate()?;
        if self.steps.is_empty() {
            return Err(ValidationError::Empty("steps"));
        }
        for step in &self.steps {
            nonempty("step", step)?;
        }
        if let Some(event) = &self.resolved_by {
            event.validate()?;
        }
        Ok(())
    }

    pub fn validate_for(&self, caps: &ClientCapabilities) -> Result<(), ValidationError> {
        self.validate()?;
        // resolved_by is offline accounting metadata, not a live hook requirement.
        self.trigger.check_capabilities(caps)
    }
}

impl Policy {
    /// All selectors, including offline recovery predicates.
    pub fn event_specs(&self) -> impl Iterator<Item = &EventSpec> {
        self.gates
            .iter()
            .flat_map(|gate| gate.live_events().chain(&gate.resolved_by))
            .chain(
                self.playbooks
                    .iter()
                    .flat_map(|book| std::iter::once(&book.trigger).chain(&book.resolved_by)),
            )
    }

    /// Combining two validated policies only introduces new ID collisions.
    pub fn validate_ids(&self) -> Result<(), ValidationError> {
        distinct("gate.id", self.gates.iter().map(|gate| &gate.id))?;
        distinct("playbook.id", self.playbooks.iter().map(|book| &book.id))
    }

    pub fn validate(&self) -> Result<(), ValidationError> {
        self.validate_ids()?;
        self.gates.iter().try_for_each(Gate::validate)?;
        self.playbooks.iter().try_for_each(Playbook::validate)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{from_value, json};

    const CODEX: ClientCapabilities = ClientCapabilities {
        client: ClientId::Codex,
        pre_ask: false,
        post_outcome: false,
        post_exit_code: false,
        post_stderr: false,
        post_tool_failure: false,
    };

    fn gate() -> Gate {
        toml::from_str(
            r#"
            id = "protect-env"
            decision = "deny"
            message = "Use the example file."
            [trigger]
            kind = "pre_tool"
            path_globs = ["**/.env*"]
            exclude_globs = ["**/.env.example"]
            [condition]
            type = "match"
            "#,
        )
        .unwrap()
    }

    #[test]
    fn missing_status_is_never_success() {
        assert_eq!(Outcome::from_exit_code(None), Outcome::Unobserved);
        assert_eq!(Outcome::from_exit_code(Some(0)), Outcome::Ok);
        assert_eq!(Outcome::from_exit_code(Some(-1)), Outcome::Fail);
        assert_eq!(Outcome::from_exit_code(Some(2)), Outcome::Fail);
    }

    #[test]
    fn toml_and_json_round_trip_with_explicit_parse_policy() {
        let rule = gate();
        assert_eq!(rule.on_parse_error, OnParseError::Ask);
        rule.validate().unwrap();
        let value = serde_json::to_value(&rule).unwrap();
        assert_eq!(value["on_parse_error"], "ask");
        assert_eq!(from_value::<Gate>(value).unwrap(), rule);
        let text = toml::to_string(&rule).unwrap();
        assert_eq!(toml::from_str::<Gate>(&text).unwrap(), rule);
    }

    #[test]
    fn unknown_fields_are_rejected_at_each_level() {
        let rule = serde_json::to_value(gate()).unwrap();
        for key in ["trigger", "condition", "applies_when"] {
            let mut bad = rule.clone();
            bad[key]["typo"] = json!(1);
            assert!(from_value::<Gate>(bad).is_err(), "{key}");
        }
        let mut bad = rule;
        bad["on_parse_eror"] = json!("allow");
        assert!(from_value::<Gate>(bad).is_err());
        assert!(from_value::<MustAllow>(json!({
            "event": {"kind":"pre_tool","tool":"Read"}, "reason":"safe", "typo":true
        }))
        .is_err());
        assert!(from_value::<Playbook>(json!({
            "id":"p", "steps":["retry"], "trigger":{"kind":"stop"}, "typo":true
        }))
        .is_err());
        assert!(from_value::<Condition>(json!({
            "type":"count", "event":{"kind":"stop"}, "threshold":2, "threshhold":3
        }))
        .is_err());
    }

    #[test]
    fn invalid_filters_return_specific_errors() {
        let mut spec = gate().trigger;
        spec.command_regex = Some("(".into());
        assert!(matches!(spec.validate(), Err(ValidationError::Regex(_))));
        spec.command_regex = None;
        spec.exclude_globs = vec!["[".into()];
        assert!(matches!(spec.validate(), Err(ValidationError::Path(_))));
        spec.exclude_globs.clear();
        spec.kind = EventKind::Stop;
        assert!(matches!(
            spec.validate(),
            Err(ValidationError::InvalidField { .. })
        ));
        spec.kind = EventKind::PostTool;
        spec.outcome = Some(Outcome::Unobserved);
        spec.exit_code = Some(0);
        assert!(matches!(
            spec.validate(),
            Err(ValidationError::ConflictingOutcome)
        ));
    }

    #[test]
    fn validation_reaches_reset_release_and_invalidation_events() {
        let event = json!({"kind":"post_tool", "outcome":"ok"});
        let bad = json!({"kind":"pre_tool", "command_regex":"["});
        for condition in [
            json!({"type":"count", "event":event, "threshold":2,
                   "by":"same_signature", "reset_event":bad}),
            json!({"type":"sequence", "events":[event, bad]}),
            json!({"type":"forbid_until", "arm_event":event, "release_event":bad}),
            json!({"type":"require_latest", "event":event, "invalidate_on":bad}),
            json!({"type":"require_prior", "event":event, "invalidate_on":bad}),
        ] {
            let condition: Condition = from_value(condition).unwrap();
            assert!(matches!(
                condition.validate(),
                Err(ValidationError::Regex(_))
            ));
        }
    }

    #[test]
    fn invalid_history_shapes_are_rejected() {
        let event = json!({"kind":"post_tool"});
        for condition in [
            json!({"type":"count", "event":event, "threshold":0}),
            json!({"type":"sequence", "events":[event]}),
            json!({"type":"forbid_until", "arm_event":event, "release_event":event}),
            json!({"type":"require_prior", "event":event}),
            json!({"type":"require_latest", "event":{"kind":"post_tool","outcome":"unobserved"}}),
        ] {
            assert!(from_value::<Condition>(condition)
                .unwrap()
                .validate()
                .is_err());
        }
    }

    #[test]
    fn workspace_write_filters_only_tool_events_and_defaults_preserve_snapshots() {
        let old = gate();
        let snapshot = serde_json::to_value(&old).unwrap();
        for name in ["effect", "strict_dynamic_targets"] {
            assert!(snapshot["trigger"].get(name).is_none());
        }
        for kind in [
            "pre_tool",
            "post_tool",
            "post_tool_failure",
            "stop",
            "user_prompt_submit",
        ] {
            let spec: EventSpec = from_value(json!({
                "kind":kind, "effect":"workspace_write", "strict_dynamic_targets":true
            }))
            .unwrap();
            assert_eq!(spec.validate().is_ok(), kind.contains("tool"), "{kind}");
            if kind == "pre_tool" {
                MustAllow {
                    event: spec,
                    reason: "workspace".into(),
                }
                .validate(&old.trigger)
                .unwrap();
            }
        }
        assert!(from_value::<EventSpec>(json!({"kind":"pre_tool","effect":"read"})).is_err());
    }

    #[test]
    fn client_validation_distinguishes_asking_from_observing_status() {
        let mut rule = gate();
        assert!(matches!(
            rule.validate_for(&CODEX),
            Err(ValidationError::Unsupported {
                capability: "pre_ask",
                ..
            })
        ));
        rule.on_parse_error = OnParseError::Deny;
        rule.validate_for(&CODEX).unwrap();
        let claude = ClientCapabilities {
            client: ClientId::Claude,
            pre_ask: true,
            post_outcome: true,
            post_exit_code: false,
            post_stderr: true,
            post_tool_failure: true,
        };
        for outcome in ["ok", "fail"] {
            rule.condition = from_value(json!({
                "type":"count", "threshold":1, "event":{"kind":"post_tool","outcome":outcome}
            }))
            .unwrap();
            rule.validate_for(&claude).unwrap();
            assert!(matches!(
                rule.validate_for(&CODEX),
                Err(ValidationError::Unsupported {
                    capability: "post_outcome",
                    ..
                })
            ));
        }
        rule.condition = from_value(json!({
            "type":"require_latest", "event":{"kind":"post_tool","exit_code":0}
        }))
        .unwrap();
        let error = rule.validate_for(&claude).unwrap_err().to_string();
        assert!(error.contains("post_exit_code") && error.contains(r#"outcome = "ok""#));
        rule.validate_for(&ClientCapabilities {
            post_exit_code: true,
            ..CODEX
        })
        .unwrap();
        rule.condition = from_value(json!({
            "type":"count", "threshold":1, "event":{"kind":"post_tool_failure"}
        }))
        .unwrap();
        rule.validate_for(&claude).unwrap();
        assert!(matches!(
            rule.validate_for(&CODEX),
            Err(ValidationError::Unsupported {
                capability: "post_tool_failure",
                ..
            })
        ));
    }

    #[test]
    fn blanket_exceptions_and_contradictory_markers_are_rejected() {
        let mut rule = gate();
        rule.must_allow.push(
            from_value(json!({
                "event":{"kind":"pre_tool"}, "reason":"test"
            }))
            .unwrap(),
        );
        assert!(matches!(
            rule.validate(),
            Err(ValidationError::InvalidException)
        ));
        rule.must_allow[0].event.tool = Some("Read".into());
        rule.validate().unwrap();
        rule.applies_when
            .workspace_markers_any
            .push("Cargo.toml".into());
        rule.applies_when
            .workspace_markers_none
            .push(r".\Cargo.toml".into());
        assert!(matches!(
            rule.validate(),
            Err(ValidationError::ConflictingMarker(_))
        ));
    }

    #[test]
    fn markers_are_workspace_relative() {
        for marker in [
            "../.git",
            "/.git",
            r"D:\other\Cargo.toml",
            r"\\host\share",
            ".",
        ] {
            let scope = AppliesWhen {
                workspace_markers_any: vec![marker.into()],
                ..AppliesWhen::default()
            };
            assert!(scope.validate().is_err(), "{marker}");
        }
    }

    #[test]
    fn recovery_metadata_is_structural_and_ids_are_unique() {
        let mut book: Playbook = from_value(json!({
            "id":"repair", "trigger":{"kind":"post_tool","outcome":"unobserved"},
            "steps":["Inspect the transcript."],
            "resolved_by":{"kind":"post_tool","exit_code":0}
        }))
        .unwrap();
        book.validate_for(&CODEX).unwrap();
        book.steps[0].clear();
        assert!(matches!(
            book.validate(),
            Err(ValidationError::Empty("step"))
        ));
        let policy = Policy {
            gates: vec![gate(), gate()],
            playbooks: vec![],
        };
        assert!(matches!(
            policy.validate(),
            Err(ValidationError::Duplicate { .. })
        ));
    }
}
