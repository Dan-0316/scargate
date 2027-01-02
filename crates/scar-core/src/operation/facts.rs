use super::*;

pub const OPERATION_ANALYSIS_VERSION: u16 = 1;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum OperationId {
    #[serde(rename = "test.pytest")]
    TestPytest,
    #[serde(rename = "test.cargo")]
    TestCargo,
    #[serde(rename = "test.npm")]
    TestNpm,
    #[serde(rename = "publish.uv")]
    PublishUv,
    #[serde(rename = "publish.cargo")]
    PublishCargo,
    #[serde(rename = "publish.npm")]
    PublishNpm,
    #[serde(rename = "publish.twine")]
    PublishTwine,
    #[serde(rename = "release.github")]
    ReleaseGithub,
    #[serde(rename = "git.push_force")]
    GitPushForce,
    #[serde(rename = "git.reset_hard")]
    GitResetHard,
    #[serde(rename = "git.clean_force")]
    GitCleanForce,
    #[serde(rename = "git.commit_amend")]
    GitCommitAmend,
    #[serde(rename = "git.skip_checks")]
    GitSkipChecks,
}

impl OperationId {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::TestPytest => "test.pytest",
            Self::TestCargo => "test.cargo",
            Self::TestNpm => "test.npm",
            Self::PublishUv => "publish.uv",
            Self::PublishCargo => "publish.cargo",
            Self::PublishNpm => "publish.npm",
            Self::PublishTwine => "publish.twine",
            Self::ReleaseGithub => "release.github",
            Self::GitPushForce => "git.push_force",
            Self::GitResetHard => "git.reset_hard",
            Self::GitCleanForce => "git.clean_force",
            Self::GitCommitAmend => "git.commit_amend",
            Self::GitSkipChecks => "git.skip_checks",
        }
    }

    pub fn is_test(self) -> bool {
        matches!(self, Self::TestPytest | Self::TestCargo | Self::TestNpm)
    }

    pub fn is_release(self) -> bool {
        matches!(
            self,
            Self::PublishUv
                | Self::PublishCargo
                | Self::PublishNpm
                | Self::PublishTwine
                | Self::ReleaseGithub
        )
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RunnerKind {
    PythonModule,
    PyLauncher,
    UvRun,
    PoetryRun,
}

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ExecutionMode {
    #[default]
    Execute,
    Preview,
    Unrecognized,
    Invalid,
}

impl ExecutionMode {
    fn is_execute(&self) -> bool {
        *self == Self::Execute
    }
}

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TestSelection {
    Default,
    Restricted,
    Unknown,
    #[default]
    NotApplicable,
}

impl TestSelection {
    fn is_not_applicable(&self) -> bool {
        *self == Self::NotApplicable
    }
}

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct SegmentEffects {
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub known_workspace_write: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub possible_workspace_write: bool,
    /// True when a shell output redirection target was dynamic or failed resolution
    /// (e.g. `uv publish > "$OUT"`), separate from the program's own unknown side effects.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub possible_redirect_write: bool,
}

impl SegmentEffects {
    fn is_empty(&self) -> bool {
        !self.known_workspace_write
            && !self.possible_workspace_write
            && !self.possible_redirect_write
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FindingKind {
    Preview,
    Unrecognized,
    Unsupported,
    Invalid,
    Dynamic,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct OptionFinding {
    pub flag: String,
    pub kind: FindingKind,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct OperationFacts {
    #[serde(default, skip_serializing_if = "is_zero_u32")]
    pub segment: u32,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub operations: Vec<OperationId>,
    /// Effective target program after deterministic runner routing (if routed).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub effective_program: Option<String>,
    /// Starting index in `CommandSegment.args` for the effective target's arguments.
    #[serde(default, skip_serializing_if = "is_zero")]
    pub effective_arg_offset: usize,
    #[serde(default, skip_serializing_if = "ExecutionMode::is_execute")]
    pub mode: ExecutionMode,
    #[serde(default, skip_serializing_if = "TestSelection::is_not_applicable")]
    pub selection: TestSelection,
    #[serde(default, skip_serializing_if = "ExecutionScope::is_worktree_root")]
    pub scope: ExecutionScope,
    /// When a root-level test command explicitly narrows all positional test targets into one
    /// workspace subdirectory, record that directory without broadening across sibling packages.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub target_scope: Option<ExecutionScope>,
    #[serde(default, skip_serializing_if = "SegmentEffects::is_empty")]
    pub effects: SegmentEffects,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub route: Vec<RunnerKind>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub findings: Vec<OptionFinding>,
    /// True when an unrecognized/dynamic argument makes later option boundaries ambiguous,
    /// which `allow_unrecognized_test_options` must never override.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub unknown_option_ambiguous: bool,
    /// Effective shell working directory override ONLY when a literal leading `cd` changed
    /// directory away from the event's initial `cwd`. Uses worktree-relative paths inside the
    /// worktree (`.` / `packages/a`) so HOME redaction never strips directory identity, and
    /// omits (`None`) on ordinary commands to keep persisted JSON compact.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub effective_cwd: Option<String>,
    /// True ONLY when the shell working directory itself is untrusted/unknown (e.g. `cd "$VAR"`,
    /// `env -C "$D"`, non-leading `cd`, `pushd`, or an outside `effective_cwd` mutated by
    /// redaction). Decoupled from `scope == Unknown` so Cargo dynamic publish flags do not
    /// falsely mark a known shell redirection directory as unknown (P1-3).
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub shell_cwd_unknown: bool,
}

fn is_zero(v: &usize) -> bool {
    *v == 0
}

fn is_zero_u32(v: &u32) -> bool {
    *v == 0
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct OperationAnalysis {
    pub version: u16,
    pub operations: Vec<OperationFacts>,
}

impl OperationFacts {
    pub fn has_operation(&self, id: OperationId) -> bool {
        self.operations.contains(&id)
    }

    pub fn is_test(&self) -> bool {
        self.operations.iter().any(|op| op.is_test())
    }

    pub fn is_release(&self) -> bool {
        self.operations.iter().any(|op| op.is_release())
    }

    pub(crate) fn routed_args<'a>(
        &'a self,
        raw: &'a CommandSegment,
    ) -> Option<(&'a str, ArgView<'a>)> {
        let program = self.effective_program.as_deref()?;
        if self.route.is_empty() || self.effective_arg_offset > raw.args.len() {
            return None;
        }
        Some((program, ArgView::new(raw, self.effective_arg_offset)))
    }
}
