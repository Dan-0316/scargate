//! Deterministic runner routing, structured operation classification, and Y9 option semantics.
//!
//! This module is pure and keeps raw `CommandSegment`s intact: runner routing never strips
//! original segments or clears conservative A3 unknown-side-effect flags.

use serde::{Deserialize, Serialize};

use crate::path::{PathResolver, TargetClass};
use crate::scope::{
    is_absolute_path, resolve_directory_scope_opt, resolve_file_parent_scope_opt,
    resolve_segment_scopes, ExecutionScope,
};
use crate::shell::{
    segment_has_inline_script, segment_has_unknown_side_effects, CommandSegment, ParsedShell,
};

mod cargo;
mod effects;
mod facts;
mod git;
mod npm;
mod options;
mod publish;
mod pytest;
mod redaction;
mod runner;
#[cfg(test)]
mod tests;

pub use facts::*;
pub use options::*;
pub use redaction::degrade_after_redaction;

use cargo::classify_cargo;
use effects::segment_effects;
use git::classify_git;
use npm::classify_npm;
use publish::{classify_gh, classify_publish, classify_twine};
use pytest::classify_pytest;
use runner::route_runners;

const MAX_RUNNER_DEPTH: usize = 8;
const MAX_FLAG_LEN: usize = 64;

/// Argument positions in shell metadata are absolute, classifiers see runner-local positions.
#[derive(Clone, Copy)]
pub(crate) struct ArgView<'a> {
    segment: &'a CommandSegment,
    offset: usize,
}

impl<'a> ArgView<'a> {
    pub(crate) fn new(segment: &'a CommandSegment, offset: usize) -> Self {
        Self { segment, offset }
    }

    pub(crate) fn args(self) -> &'a [String] {
        &self.segment.args[self.offset..]
    }

    fn is_dyn(self, i: usize) -> bool {
        self.segment.dynamic_args.contains(&(self.offset + i))
    }

    fn is_multi_word(self, i: usize) -> bool {
        self.segment.multi_word_args.contains(&(self.offset + i))
    }

    pub(crate) fn literal_glob(self, i: usize) -> bool {
        self.segment.literal_glob_args.contains(&(self.offset + i))
    }

    fn any_dynamic_from(self, start: usize) -> bool {
        let first = self.offset + start;
        self.segment
            .dynamic_args
            .iter()
            .chain(&self.segment.multi_word_args)
            .any(|&i| i >= first && i < self.segment.args.len())
    }
}

/// Tool directory changes never alter the shell directory used for output redirection.
struct ToolScope<'a> {
    root: &'a str,
    resolver: Option<&'a PathResolver>,
    cwd: Option<String>,
    poisoned: bool,
}

impl ToolScope<'_> {
    fn poison(&mut self) -> ExecutionScope {
        self.poisoned = true;
        self.cwd = None;
        ExecutionScope::Unknown
    }

    fn change_dir(&mut self, dir: &str) -> ExecutionScope {
        if self.poisoned {
            return ExecutionScope::Unknown;
        }
        let (scope, cwd) =
            resolve_directory_scope_opt(self.root, self.cwd.as_deref(), dir, self.resolver);
        self.cwd = cwd;
        self.poisoned = scope == ExecutionScope::Unknown;
        scope
    }

    fn manifest(&self, file: &str) -> ExecutionScope {
        if self.poisoned {
            return ExecutionScope::Unknown;
        }
        resolve_file_parent_scope_opt(self.root, self.cwd.as_deref(), file, self.resolver)
    }
}

struct TestMode {
    preview: bool,
    invalid: bool,
    unrecognized: bool,
}

impl TestMode {
    fn new(facts: &mut OperationFacts, seg: &CommandSegment) -> Self {
        let unproved = seg.wrapper_dynamic || seg.wrapper_unproved_exec;
        if unproved {
            facts.unknown_option_ambiguous = true;
            let flag = if seg.wrapper_unproved_exec {
                "<non-proving-wrapper>"
            } else {
                "<dynamic-wrapper>"
            };
            push_finding(&mut facts.findings, flag, FindingKind::Dynamic);
        }
        Self {
            preview: facts.mode == ExecutionMode::Preview,
            invalid: unproved || facts.mode == ExecutionMode::Invalid,
            unrecognized: facts.mode == ExecutionMode::Unrecognized,
        }
    }

    fn finish(self) -> ExecutionMode {
        if self.preview {
            ExecutionMode::Preview
        } else if self.invalid {
            ExecutionMode::Invalid
        } else if self.unrecognized {
            ExecutionMode::Unrecognized
        } else {
            ExecutionMode::Execute
        }
    }
}

/// Analyze every command segment in a `ParsedShell` without mutating or discarding raw segments.
pub fn analyze_shell_operations(
    shell: &ParsedShell,
    workspace_root: &str,
    initial_cwd: &str,
    resolver: Option<&PathResolver>,
) -> OperationAnalysis {
    let scopes = resolve_segment_scopes(shell, workspace_root, initial_cwd, resolver);
    let mut operations = Vec::with_capacity(shell.segments.len());
    let mut test_env_tainted = shell.has_test_env_override;
    for (idx, (seg, scope)) in shell.segments.iter().zip(scopes).enumerate() {
        if seg.env_overrides_test_options {
            test_env_tainted = true;
        }
        if matches!(
            seg.program.as_str(),
            "export" | "declare" | "typeset" | "local"
        ) && seg.args.iter().any(|arg| {
            let key = arg
                .split_once('=')
                .map_or(arg.as_str(), |(k, _)| k)
                .trim_end_matches('+');
            key.eq_ignore_ascii_case("PYTEST_ADDOPTS") || key.eq_ignore_ascii_case("PYTEST_PLUGINS")
        }) {
            test_env_tainted = true;
        }
        operations.push(analyze_segment(
            idx as u32,
            seg,
            scope,
            test_env_tainted,
            workspace_root,
            resolver,
        ));
    }
    OperationAnalysis {
        version: OPERATION_ANALYSIS_VERSION,
        operations,
    }
}

fn analyze_segment(
    index: u32,
    seg: &CommandSegment,
    scope: crate::scope::SegmentScope,
    test_env_tainted: bool,
    workspace_root: &str,
    resolver: Option<&PathResolver>,
) -> OperationFacts {
    let crate::scope::SegmentScope {
        scope: initial_scope,
        effective_cwd: shell_cwd,
        cwd_changed,
    } = scope;
    let shell_cwd_unknown = shell_cwd.is_none();
    let routed = route_runners(
        seg,
        initial_scope,
        shell_cwd.clone(),
        workspace_root,
        resolver,
    );
    let has_route = !routed.route.is_empty();
    // Shell redirections are opened by the shell using `shell_cwd`, BEFORE any inner
    // `--directory` or `git -C` takes effect. Never fall back to initial cwd when unknown.
    let effects = segment_effects(
        seg,
        workspace_root,
        shell_cwd.as_deref(),
        resolver,
        has_route,
    );
    let poisoned = routed.tool.poisoned;

    let mut facts = OperationFacts {
        segment: index,
        operations: Vec::new(),
        effective_program: has_route.then(|| routed.program.clone()),
        effective_arg_offset: if has_route { routed.arg_offset } else { 0 },
        mode: if routed.runner_preview {
            ExecutionMode::Preview
        } else if routed.runner_stopped_unproved {
            ExecutionMode::Invalid
        } else {
            ExecutionMode::Execute
        },
        selection: TestSelection::NotApplicable,
        scope: routed.scope,
        target_scope: None,
        effects,
        route: routed.route,
        findings: Vec::new(),
        unknown_option_ambiguous: false,
        effective_cwd: if cwd_changed { shell_cwd } else { None },
        shell_cwd_unknown,
    };

    if routed.runner_preview || routed.runner_stopped_unproved {
        return facts;
    }

    let view = ArgView::new(seg, routed.arg_offset);
    let unproved = routed.runner_unproved;
    match routed.program.as_str() {
        "pytest" | "py.test" => classify_pytest(&mut facts, view, test_env_tainted, &routed.tool),
        "cargo" if !routed.from_python_module => classify_cargo(&mut facts, view, routed.tool),
        "npm" if !routed.from_python_module => classify_npm(&mut facts, view, routed.tool),
        "uv" => {
            if let Some(start) = routed.uv_publish_start {
                facts.operations.push(OperationId::PublishUv);
                classify_publish(&mut facts, view, start, routed.tool, unproved);
            }
        }
        "twine" => classify_twine(&mut facts, view, unproved),
        "gh" if !routed.from_python_module => classify_gh(&mut facts, view, unproved),
        "git" if !routed.from_python_module => {
            classify_git(&mut facts, view, routed.tool, unproved)
        }
        _ => {}
    }

    // Monotonic degradation when runner routing passed through dynamic/unproved options:
    // - Test operations can NEVER earn credentials (preserve Preview > Invalid precedence).
    // - Poisoned project/directory scope NEVER recovers to a concrete scope.
    if poisoned {
        facts.scope = ExecutionScope::Unknown;
    }
    if routed.runner_unproved {
        if facts.is_test() {
            if facts.mode != ExecutionMode::Preview {
                facts.mode = ExecutionMode::Invalid;
            }
            facts.unknown_option_ambiguous = true;
            push_finding(
                &mut facts.findings,
                "<unproved-runner>",
                FindingKind::Dynamic,
            );
        } else if !facts.operations.is_empty() && facts.mode == ExecutionMode::Preview {
            facts.mode = ExecutionMode::Execute;
        }
    }

    facts
}
