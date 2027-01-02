//! Runtime events and three-valued matching for live hooks and replay.

use std::borrow::Cow;
use std::cell::OnceCell;
use std::collections::HashMap;
use std::fs;
use std::io;
use std::path::Path;
use std::rc::Rc;

use regex::Regex;
use regex_syntax::ast::{parse::Parser, Ast, RepetitionKind};
use serde::{Deserialize, Deserializer, Serialize};

use crate::operation::{
    analyze_shell_operations, ArgView, ExecutionMode, OperationAnalysis, OPERATION_ANALYSIS_VERSION,
};
use crate::path::{marker_key, CanonicalPath, PathError, PathMatcher, PathResolver, TargetClass};
use crate::schema::TriState::{Matched, NotMatched, Unknown};
use crate::schema::{AppliesWhen, Effect, EventKind, EventSpec, Outcome, TriState};
use crate::shell::{parse_shell_with_dialect, CommandSegment, ParsedShell, ShellDialect};
use crate::witness::WorkspaceWitness;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RuntimeEvent {
    pub seq: u64,
    pub session_id: String,
    pub workspace_root: String,
    pub cwd: String,
    pub kind: EventKind,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub invocation_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub outcome_source: Option<String>,
    #[serde(default)]
    pub stop_hook_active: bool,
    /// True when client metadata or shell syntax launched a background task.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub is_background: bool,
    #[serde(default, deserialize_with = "deserialize_tool")]
    pub tool: Option<String>,
    /// A single code-mode invocation can contain both commands and edits.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub additional_tools: Vec<String>,
    pub raw_command: Option<String>,
    #[serde(default)]
    pub dialect: ShellDialect,
    pub parsed_shell: Option<ParsedShell>,
    pub write_targets: Vec<String>,
    /// Aligned with write_targets. A null entry means path resolution failed.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub target_classes: Vec<Option<TargetClass>>,
    pub parse_ok: bool,
    pub parse_error: Option<String>,
    pub outcome: Outcome,
    pub exit_code: Option<i32>,
    pub signature: String,
    pub exact_fingerprint: String,
    pub output_text: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub workspace_witness: Option<WorkspaceWitness>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub operations: Option<OperationAnalysis>,
}

pub fn canonical_tool(name: &str) -> String {
    let name = name.to_ascii_lowercase();
    match name.strip_prefix("tools.").unwrap_or(&name) {
        "bash" | "sh" | "powershell" | "pwsh" | "cmd" | "shell" | "exec_command"
        | "shell_command" => "shell".into(),
        "apply_patch" | "multiedit" | "notebookedit" => "edit".into(),
        "read_file" => "read".into(),
        "write_file" => "write".into(),
        _ => name,
    }
}

fn deserialize_tool<'de, D: Deserializer<'de>>(d: D) -> Result<Option<String>, D::Error> {
    Ok(Option::<String>::deserialize(d)?
        .as_deref()
        .map(canonical_tool))
}

impl RuntimeEvent {
    pub fn analyze_operations(&mut self, resolver: Option<&PathResolver>) {
        if let Some(shell) = self.shell() {
            self.operations = Some(analyze_shell_operations(
                &shell,
                &self.workspace_root,
                &self.cwd,
                resolver,
            ));
        }
    }

    /// Return persisted operation facts if present, or derive them conservatively from the
    /// parsed shell without using today's filesystem state for historical rows (`seq != 0`).
    pub fn operation_analysis(
        &self,
        resolver: Option<&PathResolver>,
    ) -> Option<Cow<'_, OperationAnalysis>> {
        if let Some(ops) = &self.operations {
            if ops.version == OPERATION_ANALYSIS_VERSION {
                return Some(Cow::Borrowed(ops));
            }
        }
        let shell = self.shell()?;
        let live_resolver = (self.seq == 0).then_some(resolver).flatten();
        Some(Cow::Owned(analyze_shell_operations(
            &shell,
            &self.workspace_root,
            &self.cwd,
            live_resolver,
        )))
    }

    pub fn classify_targets(&mut self, resolver: Option<&PathResolver>) {
        if !self.write_targets.is_empty() {
            self.target_classes = self
                .resolved_targets(self.parsed_shell.as_ref(), resolver, false)
                .map(|(class, _)| class)
                .collect();
        }
    }

    fn resolved_targets<'a>(
        &'a self,
        shell: Option<&'a ParsedShell>,
        resolver: Option<&'a PathResolver>,
        use_recorded: bool,
    ) -> impl Iterator<Item = (Option<TargetClass>, Option<CanonicalPath>)> + 'a {
        use TargetClass::*;
        let ops = self.operation_analysis(resolver);
        let seg_cwds: Vec<Option<String>> = ops
            .as_deref()
            .map(|analysis| {
                analysis
                    .operations
                    .iter()
                    .map(|op| op.effective_cwd.clone())
                    .collect()
            })
            .unwrap_or_default();
        let mut target_meta: Vec<(&'a str, Option<TargetClass>, Option<String>, bool)> = Vec::new();
        if let Some(shell) = shell {
            for (seg_idx, segment) in shell.segments.iter().enumerate() {
                let cwd_override = seg_cwds.get(seg_idx).cloned().flatten();
                let scope_unknown = ops
                    .as_deref()
                    .and_then(|a| a.operations.get(seg_idx))
                    .is_some_and(|op| op.shell_cwd_unknown);
                for (i, path) in segment.write_targets.iter().enumerate() {
                    target_meta.push((
                        path.as_str(),
                        segment.target_hints.get(i).copied().flatten(),
                        cwd_override.clone(),
                        scope_unknown || segment.target_uses_wrapper_cwd(i),
                    ));
                }
            }
        }
        let mut meta_iter = target_meta.into_iter();
        let fallback = shell
            .into_iter()
            .filter(|_| self.write_targets.is_empty())
            .flat_map(|s| &s.segments)
            .flat_map(|s| &s.write_targets);
        self.write_targets
            .iter()
            .chain(fallback)
            .enumerate()
            .map(move |(i, target)| {
                let shell_target = meta_iter
                    .next()
                    .filter(|(path, _, _, _)| *path == target.as_str());
                // A link may have moved or disappeared since the original hook.
                if use_recorded && self.seq != 0 {
                    if let Some(class) = self.target_classes.get(i) {
                        return (*class, None);
                    }
                }
                // Distinguish the operand's own lexical hint (`$OUT`, `/dev/null`) from a
                // cached `TargetClass::Dynamic` caused solely by an unknown leading `cd`!
                // When `shell_target` is present, never let `self.target_classes` override the
                // operand hint and suppress the directory-independent `literal_probe` below.
                let (operand_hint, eff_cwd, scope_unknown) = match shell_target {
                    // Legacy heredocs omitted the raw command as well as lexical hints.
                    Some((_, None, cwd_ov, unk))
                        if self.seq != 0
                            && self.raw_command.is_none()
                            && self.target_classes.is_empty() =>
                    {
                        (
                            TargetClass::special(
                                target,
                                self.dialect,
                                target.contains(['$', '`', '*', '?', '[']),
                            ),
                            cwd_ov,
                            unk,
                        )
                    }
                    Some((_, hint, cwd_ov, unk)) => (hint, cwd_ov, unk),
                    None => (
                        TargetClass::special(target, self.dialect, false)
                            .or_else(|| self.target_classes.get(i).copied().flatten()),
                        None,
                        false,
                    ),
                };
                if matches!(operand_hint, Some(Sink | Dynamic)) {
                    return (operand_hint, None);
                }
                // Relative targets after an unresolved `cd` (e.g. `cd "$VAR" && echo x > .env`):
                // keep `TargetClass::Dynamic` for workspace-write uncertainty, while still
                // supplying a literal-operand lexical path so directory-independent protections
                // (`**/.env*`, `**/generated/**`) never silently drop when the target itself is
                // literal — even after `scar-adapters` pre-populated `self.target_classes`.
                let is_abs = crate::scope::is_absolute_path(&self.workspace_root, target);
                if scope_unknown && !is_abs {
                    let literal_probe = (!target.contains(['$', '`', '*', '?', '[']))
                        .then(|| {
                            CanonicalPath::lexical(
                                &self.workspace_root,
                                "__scargate_unknown_cwd__",
                                target,
                            )
                            .ok()
                        })
                        .flatten();
                    return (Some(Dynamic), literal_probe);
                }
                let base_cwd = eff_cwd.as_deref().unwrap_or(&self.cwd);
                let path = match resolver {
                    Some(r) => r.resolve_from(base_cwd, Path::new(target)),
                    None => CanonicalPath::lexical(&self.workspace_root, base_cwd, target),
                };
                match path {
                    Ok(path) => {
                        let class = if path.relative().is_some() {
                            Workspace
                        } else {
                            Outside
                        };
                        (Some(class), Some(path))
                    }
                    Err(_) => (None, None),
                }
            })
    }

    pub(crate) fn shell(&self) -> Option<Cow<'_, ParsedShell>> {
        if let Some(parsed) = &self.parsed_shell {
            return Some(Cow::Borrowed(parsed));
        }
        let raw = self.raw_command.as_deref()?;
        (canonical_tool(self.tool.as_deref()?) == "shell")
            .then(|| Cow::Owned(parse_shell_with_dialect(raw, self.dialect)))
    }
}

impl AppliesWhen {
    pub fn is_global(&self) -> bool {
        self.workspace_types.is_empty()
            && self.workspace_markers_any.is_empty()
            && self.workspace_markers_none.is_empty()
    }
}

fn type_markers(kind: &str) -> &'static [&'static str] {
    match kind.to_ascii_lowercase().as_str() {
        "rust" => &["Cargo.toml"],
        "python" => &[
            "pyproject.toml",
            "setup.py",
            "setup.cfg",
            "requirements.txt",
            "Pipfile",
        ],
        "node" | "js" => &["package.json"],
        "go" => &["go.mod", "go.work"],
        "git" => &[".git"],
        _ => &[],
    }
}

fn has_marker(dir: &Path, names: &[impl AsRef<Path>]) -> io::Result<bool> {
    for name in names {
        if dir.join(name).try_exists()? {
            return Ok(true);
        }
    }
    Ok(false)
}

pub fn matches_applies_when(scope: &AppliesWhen, cwd: &Path) -> Result<TriState, PathError> {
    if scope.is_global() {
        return Ok(Matched);
    }
    let markers = |names: &[String]| {
        names
            .iter()
            .map(|m| marker_key(m))
            .collect::<Result<Vec<_>, _>>()
    };
    let any = markers(&scope.workspace_markers_any)?;
    let none = markers(&scope.workspace_markers_none)?;
    let types: Vec<_> = scope
        .workspace_types
        .iter()
        .flat_map(|t| type_markers(t))
        .collect();

    let scan = || -> io::Result<TriState> {
        if cwd.as_os_str().is_empty() || !cwd.is_dir() {
            return Ok(Unknown);
        }
        let cwd = fs::canonicalize(cwd)?;
        let mut kind = scope.workspace_types.is_empty();
        let mut marker = any.is_empty();
        for dir in cwd.ancestors().take(17) {
            if has_marker(dir, &none)? {
                return Ok(NotMatched);
            }
            kind = kind || has_marker(dir, &types)?;
            marker = marker || has_marker(dir, &any)?;
            if kind && marker && none.is_empty() {
                return Ok(Matched);
            }
            if dir.join(".git").try_exists()? || dir.parent().is_none() {
                return Ok(if kind && marker { Matched } else { NotMatched });
            }
        }
        // We have not proved that an excluded marker is absent above this depth.
        Ok(Unknown)
    };
    Ok(scan().unwrap_or(Unknown))
}

/// Concrete segment/operation hit within a shell event.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct OperationMatch {
    pub segment: usize,
    pub operation: usize,
}

type CommandCell<'a> = Rc<OnceCell<CommandPattern<'a>>>;
type PathCell = Rc<OnceCell<Option<PathMatcher>>>;

/// Shared only for one hook. A pattern can be reused across gates and playbooks,
/// while whole-event, status, preview and path-resolution semantics stay local.
#[derive(Default)]
pub struct MatcherCache<'a> {
    commands: HashMap<&'a str, CommandCell<'a>>,
    paths: HashMap<(&'a [String], &'a [String]), PathCell>,
    tools: HashMap<&'a str, Rc<str>>,
}

impl<'a> MatcherCache<'a> {
    pub(crate) fn matcher(&mut self, spec: &'a EventSpec) -> EventMatcher<'a> {
        let command = self
            .commands
            .entry(spec.command_regex.as_deref().unwrap_or_default())
            .or_default()
            .clone();
        let paths = self
            .paths
            .entry((&spec.path_globs, &spec.exclude_globs))
            .or_default()
            .clone();
        let tool = spec.tool.as_deref().map(|tool| {
            self.tools
                .entry(tool)
                .or_insert_with(|| canonical_tool(tool).into())
                .clone()
        });
        EventMatcher {
            spec,
            tool,
            command,
            paths,
            whole_event: false,
        }
    }
}

pub(crate) struct EventMatcher<'a> {
    spec: &'a EventSpec,
    tool: Option<Rc<str>>,
    command: CommandCell<'a>,
    paths: PathCell,
    whole_event: bool,
}

impl<'a> EventMatcher<'a> {
    pub(crate) fn new(spec: &'a EventSpec) -> Self {
        Self {
            spec,
            whole_event: false,
            tool: spec.tool.as_deref().map(|name| canonical_tool(name).into()),
            command: Rc::default(),
            paths: Rc::default(),
        }
    }

    pub(crate) fn spec(&self) -> &'a EventSpec {
        self.spec
    }

    pub(crate) fn whole(mut self) -> Self {
        self.whole_event = true;
        self
    }

    pub(crate) fn matches(
        &self,
        event: &RuntimeEvent,
        resolver: Option<&PathResolver>,
    ) -> TriState {
        let status = self.status(event);
        if status == NotMatched {
            return NotMatched;
        }
        match self.content(event, resolver) {
            Matched => status,
            other => other,
        }
    }

    pub(crate) fn status(&self, event: &RuntimeEvent) -> TriState {
        if !self.spec.candidate_event_kinds().contains(&event.kind)
            || (self.spec.kind != event.kind && event.outcome != Outcome::Fail)
            || self.spec.outcome.is_some_and(|o| o != event.outcome)
        {
            return NotMatched;
        }
        match (self.spec.exit_code, event.exit_code) {
            (Some(_), None) => Unknown,
            (Some(expected), Some(code)) if expected != code => NotMatched,
            _ => Matched,
        }
    }

    /// Latest-check selection must see failures and unobserved attempts, even
    /// when the prerequisite explicitly requires success.
    pub(crate) fn attempt(
        &self,
        event: &RuntimeEvent,
        resolver: Option<&PathResolver>,
    ) -> TriState {
        if self.spec.candidate_event_kinds().contains(&event.kind) {
            self.content(event, resolver)
        } else {
            NotMatched
        }
    }

    /// Return every segment index matching this spec's `operations` and/or `command_regex`.
    /// When both are present, both must match the SAME segment.
    pub(crate) fn matching_segments(
        &self,
        shell: &ParsedShell,
        ops: Option<&OperationAnalysis>,
        include_test_previews: bool,
    ) -> Option<Vec<OperationMatch>> {
        let pattern = self
            .spec
            .command_regex
            .as_deref()
            .map(|src| self.command.get_or_init(|| CommandPattern::new(src)));
        let has_ops = !self.spec.operations.is_empty();
        if !has_ops && pattern.is_none() {
            return Some(Vec::new());
        }
        let mut hits = Vec::new();
        for (seg_idx, segment) in shell.segments.iter().enumerate() {
            let facts = ops.and_then(|a| a.operations.get(seg_idx));
            if has_ops {
                let Some(facts) = facts else {
                    continue;
                };
                let op_hit = self.spec.operations.iter().any(|wanted| {
                    facts.has_operation(*wanted)
                        && (include_test_previews && wanted.is_test()
                            || facts.mode != ExecutionMode::Preview)
                });
                if !op_hit {
                    continue;
                }
            }
            if let Some(pat) = pattern {
                let raw_hit = pat.matches_segment(segment)?;
                let routed_hit = if !raw_hit && !self.whole_event {
                    // Routed target view supplements legacy regexes (e.g. `uv run pytest`
                    // matching `^pytest`), never broadening `must_allow` exceptions.
                    facts
                        .and_then(|f| f.routed_args(segment))
                        .and_then(|(program, view)| pat.matches_args(program, view))
                        .unwrap_or(false)
                } else {
                    false
                };
                if !raw_hit && !routed_hit {
                    continue;
                }
            }
            hits.push(OperationMatch {
                segment: seg_idx,
                operation: seg_idx,
            });
        }
        Some(hits)
    }

    pub(crate) fn target_status_attributable(
        &self,
        shell: &ParsedShell,
        ops: Option<&OperationAnalysis>,
        outcome: Outcome,
    ) -> bool {
        // A canonical post result can report failure independently of the final
        // pipeline status (hiddenRunFailure). Keep legacy release criteria strict.
        if self.spec.kind == EventKind::PostTool && outcome == Outcome::Fail {
            return true;
        }
        let Some(hits) = self.matching_segments(shell, ops, true) else {
            return false;
        };
        hits.last()
            .and_then(|m| shell.segments.get(m.segment))
            .is_some_and(|s| s.status_attributable)
    }

    fn content(&self, event: &RuntimeEvent, resolver: Option<&PathResolver>) -> TriState {
        if self.whole_event
            && !event.additional_tools.is_empty()
            && (self.tool.is_some()
                || self.spec.command_regex.is_some()
                || !self.spec.operations.is_empty())
        {
            return NotMatched;
        }
        if let Some(tool) = self.tool.as_deref() {
            if !event
                .tool
                .iter()
                .chain(&event.additional_tools)
                .any(|name| name == tool || canonical_tool(name) == *tool)
            {
                return NotMatched;
            }
        }
        if !self.whole_event
            && self.spec.command_regex.is_none()
            && self.spec.operations.is_empty()
            && self.spec.effect.is_none()
            && self.spec.path_globs.is_empty()
            && self.spec.exclude_globs.is_empty()
        {
            return Matched;
        }
        let shell = event.shell();
        let coverage = shell.as_deref().map(ParsedShell::coverage);
        let commands_complete = event.parse_ok && coverage.is_none_or(|c| c.commands_complete);
        let writes_complete = event.parse_ok && coverage.is_none_or(|c| c.writes_complete);
        if self.whole_event && !(commands_complete && writes_complete) {
            return Unknown;
        }
        let writes = self.match_writes(event, shell.as_deref(), resolver, writes_complete);
        if writes == NotMatched {
            return NotMatched;
        }
        let has_cmd_filter = self.spec.command_regex.is_some() || !self.spec.operations.is_empty();
        if has_cmd_filter {
            let ops = event.operation_analysis(resolver);
            let include_test_previews = self.spec.kind == EventKind::PostTool
                || self.spec.kind == EventKind::PostToolFailure;
            let matched = match (shell.as_deref(), self.whole_event) {
                (Some(parsed), false) if !parsed.segments.is_empty() => {
                    let Some(hits) =
                        self.matching_segments(parsed, ops.as_deref(), include_test_previews)
                    else {
                        return Unknown;
                    };
                    !hits.is_empty()
                }
                (Some(parsed), true) if !parsed.segments.is_empty() => {
                    if !self.spec.operations.is_empty() {
                        let Some(hits) =
                            self.matching_segments(parsed, ops.as_deref(), include_test_previews)
                        else {
                            return Unknown;
                        };
                        hits.len() == parsed.segments.len()
                    } else if let Some(source) = &self.spec.command_regex {
                        let pattern = self.command.get_or_init(|| CommandPattern::new(source));
                        let Some(m) =
                            pattern.matches(event.raw_command.as_deref(), Some(parsed), true)
                        else {
                            return Unknown;
                        };
                        m
                    } else {
                        false
                    }
                }
                _ => {
                    if !self.spec.operations.is_empty() {
                        false
                    } else if let Some(source) = &self.spec.command_regex {
                        let pattern = self.command.get_or_init(|| CommandPattern::new(source));
                        let Some(m) = pattern.matches(
                            event.raw_command.as_deref(),
                            shell.as_deref(),
                            self.whole_event,
                        ) else {
                            return Unknown;
                        };
                        m
                    } else {
                        false
                    }
                }
            };
            if !matched {
                return if commands_complete {
                    NotMatched
                } else {
                    Unknown
                };
            }
        }
        writes
    }

    fn match_writes(
        &self,
        event: &RuntimeEvent,
        shell: Option<&ParsedShell>,
        resolver: Option<&PathResolver>,
        writes_complete: bool,
    ) -> TriState {
        let workspace = self.spec.effect == Some(Effect::WorkspaceWrite);
        let filtered = !self.spec.path_globs.is_empty() || !self.spec.exclude_globs.is_empty();
        if !workspace && !filtered {
            return Matched;
        }
        let mut hit = false;
        let unknown_tool = workspace
            && shell.is_none()
            && event.tool.as_deref().is_some_and(|tool| {
                !matches!(
                    tool,
                    "edit" | "shell" | "read" | "grep" | "glob" | "ls" | "websearch" | "webfetch"
                )
            });
        let mut uncertain = !writes_complete
            || unknown_tool
            || workspace
                && shell.is_some_and(|s| s.has_inline_script || s.has_unknown_side_effects);
        let has_write_targets = !event.write_targets.is_empty()
            || shell.is_some_and(|s| s.segments.iter().any(|seg| !seg.write_targets.is_empty()));
        if !has_write_targets {
            return if uncertain { Unknown } else { NotMatched };
        }
        // Older rows stored dequoted operands. Recover expansion hints from the
        // original command without replacing recorded status or parse evidence.
        let legacy = event
            .raw_command
            .as_deref()
            .filter(|_| {
                event.seq != 0
                    && event.target_classes.is_empty()
                    && event.parsed_shell.is_some()
                    && !event.write_targets.is_empty()
            })
            .map(|raw| parse_shell_with_dialect(raw, event.dialect));
        let targets = legacy.as_ref().or(shell);
        for (class, path) in event.resolved_targets(targets, resolver, !filtered) {
            match class {
                Some(TargetClass::Sink) => continue,
                Some(TargetClass::Dynamic) => {
                    if filtered && !workspace {
                        if let Some(p) = path {
                            let Some(paths) = self.paths.get_or_init(|| {
                                PathMatcher::new(&self.spec.path_globs, &self.spec.exclude_globs)
                                    .ok()
                            }) else {
                                return Unknown;
                            };
                            if paths.is_match(&p) {
                                if !self.whole_event {
                                    return Matched;
                                }
                                hit = true;
                                continue;
                            } else if self.whole_event {
                                return NotMatched;
                            }
                        }
                    }
                    uncertain |= workspace || self.spec.strict_dynamic_targets || self.whole_event;
                    continue;
                }
                None => {
                    uncertain = true;
                    continue;
                }
                _ => {}
            }
            let mut matches = !workspace || class == Some(TargetClass::Workspace);
            if filtered && matches {
                let Some(paths) = self.paths.get_or_init(|| {
                    PathMatcher::new(&self.spec.path_globs, &self.spec.exclude_globs).ok()
                }) else {
                    return Unknown;
                };
                matches = path.is_some_and(|p| paths.is_match(&p));
            }
            if matches {
                if !self.whole_event {
                    return Matched;
                }
                hit = true;
            } else if self.whole_event {
                return NotMatched;
            }
        }
        if uncertain {
            Unknown
        } else if hit {
            Matched
        } else {
            NotMatched
        }
    }
}

// Use the regex parser to distinguish top-level alternatives and quantified
// literals from mandatory prefixes. A missing proof simply disables the filter.
fn anchored_prefixes(source: &str) -> Option<Vec<String>> {
    fn sequence(ast: &Ast) -> &[Ast] {
        match ast {
            Ast::Concat(c) => &c.asts,
            _ => std::slice::from_ref(ast),
        }
    }
    fn literal(ast: &Ast) -> Option<String> {
        let mut prefix = String::new();
        for item in sequence(ast) {
            match item {
                Ast::Literal(l) if l.c.is_ascii() => prefix.push(l.c),
                Ast::Repetition(r) if !matches!(r.op.kind, RepetitionKind::OneOrMore) => {
                    return None
                }
                _ => break,
            }
        }
        (!prefix.is_empty()).then_some(prefix)
    }
    let rest = source
        .strip_prefix("(?i)")
        .unwrap_or(source)
        .strip_prefix('^')?;
    let rest = rest.strip_prefix("(?i)").unwrap_or(rest);
    if !rest.is_ascii() || rest.split("(?").skip(1).any(|s| !s.starts_with(':')) {
        return None;
    }
    let ast = Parser::new().parse(rest).ok()?;
    match sequence(&ast).first()? {
        Ast::Group(g) => match g.ast.as_ref() {
            Ast::Alternation(a) => a.asts.iter().map(literal).collect(),
            _ => None,
        },
        Ast::Literal(_) => Some(vec![literal(&ast)?]),
        _ => None,
    }
}

struct CommandPattern<'a> {
    source: &'a str,
    prefixes: Option<Vec<String>>,
    ascii: OnceCell<Option<regex::bytes::Regex>>,
    unicode: OnceCell<Option<Regex>>,
    ascii_safe: bool,
}

impl<'a> CommandPattern<'a> {
    fn new(source: &'a str) -> Self {
        let ascii_safe = source.is_ascii()
            && ![r"\p", r"\P", r"\u", r"\U", r"\x"]
                .iter()
                .any(|escape| source.contains(escape))
            && !source
                .split("(?")
                .skip(1)
                .any(|s| s.split([':', ')']).next().is_some_and(|f| f.contains('u')));
        Self {
            source,
            prefixes: anchored_prefixes(source),
            ascii_safe,
            ascii: OnceCell::new(),
            unicode: OnceCell::new(),
        }
    }

    fn test(&self, text: &str, exact: bool) -> Option<bool> {
        // Non-ASCII text can match ASCII letters under Unicode case folding.
        if text.is_ascii() {
            if let Some(prefixes) = &self.prefixes {
                if !prefixes.iter().any(|p| {
                    text.get(..p.len())
                        .is_some_and(|s| s.eq_ignore_ascii_case(p))
                }) {
                    return Some(false);
                }
            }
            if self.ascii_safe {
                if let Some(re) = self.ascii.get_or_init(|| {
                    regex::bytes::RegexBuilder::new(self.source)
                        .unicode(false)
                        .build()
                        .ok()
                }) {
                    return Some(if exact {
                        re.find(text.as_bytes())
                            .is_some_and(|m| m.range() == (0..text.len()))
                    } else {
                        re.is_match(text.as_bytes())
                    });
                }
            }
        }
        let re = self
            .unicode
            .get_or_init(|| Regex::new(self.source).ok())
            .as_ref()?;
        Some(if exact {
            re.find(text).is_some_and(|m| m.range() == (0..text.len()))
        } else {
            re.is_match(text)
        })
    }

    fn matches_segment(&self, segment: &CommandSegment) -> Option<bool> {
        self.matches_args(&segment.program, ArgView::new(segment, 0))
    }

    fn matches_args(&self, program: &str, view: ArgView<'_>) -> Option<bool> {
        let mut text = program.to_owned();
        for (idx, arg) in view.args().iter().enumerate() {
            text.push(' ');
            let quote =
                arg.is_empty() || arg.chars().any(char::is_whitespace) || view.literal_glob(idx);
            if !quote {
                text.push_str(arg);
            } else if !arg.contains('\'') {
                text.push('\'');
                text.push_str(arg);
                text.push('\'');
            } else if !arg.contains('"') {
                text.push('"');
                text.push_str(arg);
                text.push('"');
            } else {
                text.push('\'');
                text.push_str(&arg.replace('\'', "\\'"));
                text.push('\'');
            }
        }
        self.test(&text, false)
    }

    fn matches(&self, raw: Option<&str>, shell: Option<&ParsedShell>, whole: bool) -> Option<bool> {
        if whole {
            if let Some(raw) = raw {
                return self.test(raw, shell.is_some_and(|s| s.segments.len() > 1));
            }
        }
        let segments = shell.map_or(&[][..], |s| s.segments.as_slice());
        if !whole && segments.is_empty() {
            if let Some(raw) = raw {
                return self.test(raw, false);
            }
        }
        for segment in segments {
            let matched = self.matches_segment(segment)?;
            if matched != whole {
                return Some(matched);
            }
        }
        Some(whole && !segments.is_empty())
    }
}

pub fn matches_event_spec(
    spec: &EventSpec,
    event: &RuntimeEvent,
    resolver: Option<&PathResolver>,
) -> TriState {
    EventMatcher::new(spec).matches(event, resolver)
}

#[cfg(test)]
pub(crate) mod fixtures {
    use super::*;

    pub fn event(seq: u64, kind: EventKind, tool: &str) -> RuntimeEvent {
        RuntimeEvent {
            seq,
            session_id: "s1".into(),
            workspace_root: "/repo".into(),
            cwd: "/repo".into(),
            kind,
            invocation_id: None,
            outcome_source: None,
            stop_hook_active: false,
            is_background: false,
            tool: (!tool.is_empty()).then(|| canonical_tool(tool)),
            additional_tools: vec![],
            raw_command: None,
            dialect: ShellDialect::Unknown,
            parsed_shell: None,
            write_targets: Vec::new(),
            target_classes: Vec::new(),
            parse_ok: true,
            parse_error: None,
            outcome: Outcome::Unobserved,
            exit_code: None,
            signature: tool.into(),
            exact_fingerprint: tool.into(),
            output_text: None,
            workspace_witness: None,
            operations: None,
        }
    }

    pub fn shell(seq: u64, command: &str) -> RuntimeEvent {
        let parsed = crate::shell::parse_shell(command);
        RuntimeEvent {
            raw_command: Some(command.into()),
            write_targets: parsed
                .segments
                .iter()
                .flat_map(|s| s.write_targets.clone())
                .collect(),
            parse_ok: parsed.parse_ok,
            parse_error: parsed.parse_error.clone(),
            signature: parsed.primary_signature.clone(),
            exact_fingerprint: crate::snapshot_sha256(&command),
            parsed_shell: Some(parsed),
            ..event(seq, EventKind::PreTool, "shell")
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use fixtures::{event, shell};
    use serde_json::{from_value, json, to_value};
    use tempfile::tempdir;

    #[test]
    fn prefix_proof_rejects_optional_or_unanchored_alternatives() {
        for pattern in [
            r"(?m)^git",
            r"^git|rm",
            r"^(?:git)?\s+push",
            "^g?it",
            "^git*",
            "^git{0,3}",
            "^(?:git|rm)*",
            "^(?:git|)",
            "^(?:git|.m)",
            "(?im)^git",
            "git",
            "^git(?m)$",
            r"^git|^rm",
        ] {
            assert_eq!(anchored_prefixes(pattern), None, "{pattern}");
        }
        for (pattern, prefixes) in [
            (r"(?i)^git\s+push", vec!["git"]),
            (r"^pytest", vec!["pytest"]),
            (
                r"^(?:npm publish|cargo publish|gh release create)(?:\s|$)",
                vec!["npm publish", "cargo publish", "gh release create"],
            ),
        ] {
            assert_eq!(anchored_prefixes(pattern).unwrap(), prefixes);
        }
        let spec: EventSpec = from_value(
            json!({"kind":"pre_tool","tool":"shell","command_regex":r"(?i)^git\s+push"}),
        )
        .unwrap();
        let matcher = EventMatcher::new(&spec);
        assert_eq!(matcher.matches(&shell(1, "npm publish"), None), NotMatched);
        let cmd = matcher.command.get().unwrap();
        assert!(cmd.ascii.get().is_none() && cmd.unicode.get().is_none());
        assert_eq!(
            matcher.matches(&shell(2, r"echo ok; sudo g\it PUSH"), None),
            Matched
        );
        assert!(cmd.ascii.get().is_some() && cmd.unicode.get().is_none());
        assert_eq!(matcher.matches(&shell(3, "git push café"), None), Matched);
        assert!(cmd.unicode.get().is_some());
    }

    #[test]
    fn cheap_filters_skip_globs_and_commands() {
        let spec: EventSpec = from_value(json!({
            "kind":"pre_tool", "tool":"shell", "command_regex":"^git", "path_globs":["**/.env*"]
        }))
        .unwrap();
        let matcher = EventMatcher::new(&spec);
        assert_eq!(matcher.matches(&shell(1, "git status"), None), NotMatched);
        assert_eq!(
            matcher.matches(&event(2, EventKind::PreTool, "edit"), None),
            NotMatched
        );
        assert!(matcher.paths.get().is_none() && matcher.command.get().is_none());
        assert_eq!(
            matcher.matches(&shell(3, "git status > .env"), None),
            Matched
        );
        assert!(matcher.paths.get().is_some() && matcher.command.get().is_some());
    }

    #[test]
    fn command_fast_paths_match_unicode_regex_for_policy_and_edge_cases() {
        let policy: crate::schema::Policy = toml::from_str(concat!(
            include_str!("../../../eval/policies/gates.toml"),
            "\n",
            include_str!("../../../eval/policies/claude_release.toml"),
            "\n",
            include_str!("../../../eval/policies/playbooks.toml")
        ))
        .unwrap();
        let samples = policy
            .event_specs()
            .filter_map(|s| s.command_regex.as_deref());
        for source in samples.chain([
            r"(?i)^git\s+\S+",
            r"(?m)^git",
            "^git|rm",
            "^(?:git)? push",
            "^g?it",
            r"(?i)^sk",
            r"(?i)^café",
            r"\bcaf\w*\b",
            r"^\pL+$",
            r"^\P{L}+",
            r"(?u)^\w+$",
            r"^(?i:\x61)",
            r"\u{0063}",
            r"(?i)^\s*\S+\b",
            r"^(?:git|rm)+",
            r"^git{0,1}",
        ]) {
            let pattern = CommandPattern::new(source);
            let reference = Regex::new(source).unwrap();
            for text in [
                "",
                "git",
                "git status",
                "GIT PUSH --FORCE",
                "git push --force-with-lease",
                "git push café",
                "git\u{2003}push",
                "git\tpush",
                "git commit --no-verify",
                "rm -rf .",
                "npm publish",
                "cargo publish -p lib",
                "gh release create",
                "pytest",
                "python -m pytest",
                "echo x\ngit push",
                "rm",
                "it",
                " push",
                "gi",
                "ſK",
                "café",
                "CAFÉ",
                "a",
                "中文",
            ] {
                assert_eq!(
                    pattern.test(text, false),
                    Some(reference.is_match(text)),
                    "{source} {text:?}"
                );
                assert_eq!(
                    pattern.test(text, true),
                    Some(
                        reference
                            .find(text)
                            .is_some_and(|m| m.range() == (0..text.len()))
                    ),
                    "{source} {text:?}"
                );
            }
        }
    }

    #[test]
    fn replay_preserves_dialect_and_accepts_legacy_shell_rows() {
        let mut legacy = to_value(shell(5, "pytest\necho ok")).unwrap();
        legacy.as_object_mut().unwrap().remove("dialect");
        let parsed = &mut legacy["parsed_shell"];
        parsed.as_object_mut().unwrap().remove("dialect");
        parsed["has_compound_or_semi"] = false.into();
        for segment in parsed["segments"].as_array_mut().unwrap() {
            segment
                .as_object_mut()
                .unwrap()
                .remove("status_attributable");
        }
        let old: RuntimeEvent = from_value(legacy.clone()).unwrap();
        assert!(!crate::engine::is_valid_evidence(&old));
        let roundtrip = to_value(&old).unwrap();
        assert_eq!(roundtrip["dialect"], "unknown");
        assert_eq!(roundtrip["parsed_shell"]["dialect"], "unknown");

        legacy["dialect"] = "power_shell".into();
        legacy["parsed_shell"] = json!(null);
        legacy["raw_command"] = "& 'rm' 'don''t.txt'".into();
        let event: RuntimeEvent = from_value(legacy).unwrap();
        assert_eq!(
            event.shell().unwrap().segments[0].write_targets,
            ["don't.txt"]
        );
    }

    #[test]
    fn runtime_events_round_trip_the_complete_shell_and_normalize_tool_names() {
        let original = shell(5, "sudo git push && echo x > .env");
        let mut json = to_value(&original).unwrap();
        for name in ["Bash", "PoWeRsHeLL", "tools.exec_command"] {
            json["tool"] = name.into();
            assert_eq!(from_value::<RuntimeEvent>(json.clone()).unwrap(), original);
        }
        assert_eq!(canonical_tool("MultiEdit"), "edit");
        assert_eq!(canonical_tool("NotebookEdit"), "edit");
        assert_eq!(canonical_tool("MyCUSTOMTool"), "mycustomtool");
    }

    #[test]
    fn workspace_filters_walk_up_to_git_but_not_past_a_nested_repo() {
        let tmp = tempdir().unwrap();
        let root = tmp.path();
        let cwd = root.join("src/nested");
        fs::create_dir_all(&cwd).unwrap();
        fs::create_dir(root.join(".git")).unwrap();
        fs::write(root.join("Cargo.toml"), "").unwrap();
        fs::write(root.join("src/enabled"), "").unwrap();
        let scope: AppliesWhen = from_value(json!({
            "workspace_types":["rust"], "workspace_markers_any":["enabled","other"],
            "workspace_markers_none":["config/disabled"]
        }))
        .unwrap();
        assert_eq!(matches_applies_when(&scope, &cwd).unwrap(), Matched);
        fs::create_dir(root.join("config")).unwrap();
        fs::write(root.join("config/disabled"), "").unwrap();
        assert_eq!(matches_applies_when(&scope, &cwd).unwrap(), NotMatched);
        fs::write(root.join("src/.git"), "gitdir: worktree").unwrap();
        assert_eq!(matches_applies_when(&scope, &cwd).unwrap(), NotMatched);
        let git_scope = AppliesWhen {
            workspace_types: vec!["git".into()],
            ..scope
        };
        assert_eq!(matches_applies_when(&git_scope, &cwd).unwrap(), Matched);
    }

    #[test]
    fn project_types_and_marker_paths_work_from_tests() {
        let root = tempdir().unwrap();
        let cwd = root.path().join("tests");
        fs::create_dir(&cwd).unwrap();
        fs::create_dir(root.path().join(".git")).unwrap();
        for (kind, name) in [
            ("rust", "Cargo.toml"),
            ("python", "pyproject.toml"),
            ("node", "package.json"),
            ("js", "package.json"),
            ("go", "go.mod"),
        ] {
            fs::write(root.path().join(name), "").unwrap();
            let scope = AppliesWhen {
                workspace_types: vec![kind.into()],
                workspace_markers_any: vec![format!(r".\{name}")],
                ..Default::default()
            };
            assert_eq!(
                matches_applies_when(&scope, &cwd).unwrap(),
                Matched,
                "{kind}"
            );
        }
    }

    #[test]
    fn negative_markers_require_a_complete_workspace_scan() {
        let tmp = tempdir().unwrap();
        let scope = AppliesWhen {
            workspace_markers_none: vec!["forbidden".into()],
            ..Default::default()
        };
        let missing = tmp.path().join("missing");
        assert_eq!(matches_applies_when(&scope, &missing).unwrap(), Unknown);
        assert_eq!(
            matches_applies_when(&scope, Path::new("")).unwrap(),
            Unknown
        );
        assert_eq!(
            matches_applies_when(&AppliesWhen::default(), &missing).unwrap(),
            Matched
        );
        fs::write(&missing, "").unwrap();
        assert_eq!(matches_applies_when(&scope, &missing).unwrap(), Unknown);
        let deep = tmp.path().join("d/".repeat(19));
        fs::create_dir_all(&deep).unwrap();
        assert_eq!(matches_applies_when(&scope, &deep).unwrap(), Unknown);
    }

    #[test]
    fn legacy_shell_targets_recover_quote_context_from_the_recorded_command() {
        let mut heredoc = to_value(shell(3, "cat <<'EOF' > /dev/null\nhi\nEOF")).unwrap();
        heredoc["raw_command"] = json!(null);
        heredoc["parsed_shell"]["segments"][0]
            .as_object_mut()
            .unwrap()
            .remove("target_hints");
        let old: RuntimeEvent = from_value(heredoc).unwrap();
        let all: EventSpec = from_value(json!({"kind":"pre_tool","path_globs":["**"]})).unwrap();
        assert_eq!(matches_event_spec(&all, &old, None), NotMatched);
        let mut live_heredoc = shell(0, "cat > 'a*b' <<'EOF'\nhi\nEOF");
        live_heredoc.raw_command = None;
        assert!(live_heredoc.target_classes.is_empty());
        assert_eq!(
            matches_event_spec(&EventSpec::WORKSPACE_WRITE, &live_heredoc, None),
            Matched
        );
        let mut legacy_heredoc = live_heredoc.clone();
        legacy_heredoc.seq = 3;
        assert_eq!(
            matches_event_spec(&EventSpec::WORKSPACE_WRITE, &legacy_heredoc, None),
            Unknown
        );
        for (cmd, expected) in [
            (r#"echo hi > "$LOG""#, Unknown),
            ("echo hi > '$LOG'", Matched),
        ] {
            let mut json = to_value(shell(3, cmd)).unwrap();
            json["parsed_shell"]["segments"][0]
                .as_object_mut()
                .unwrap()
                .remove("target_hints");
            let old: RuntimeEvent = from_value(json).unwrap();
            assert!(old.target_classes.is_empty());
            assert!(old.invocation_id.is_none() && old.outcome_source.is_none());
            assert_eq!(
                matches_event_spec(&EventSpec::WORKSPACE_WRITE, &old, None),
                expected,
                "{cmd}"
            );
        }
    }

    #[test]
    fn workspace_effect_distinguishes_literals_expansions_and_uncertainty() {
        let effect: EventSpec =
            from_value(json!({"kind":"pre_tool","effect":"workspace_write"})).unwrap();
        let protected: EventSpec =
            from_value(json!({"kind":"pre_tool","path_globs":["**/.env*"]})).unwrap();
        let strict: EventSpec = from_value(
            json!({"kind":"pre_tool","path_globs":["**/.env*"],"strict_dynamic_targets":true}),
        )
        .unwrap();
        for cmd in [
            r#"echo ok > "$LOG_FILE""#,
            "rm $BUILD/*.tmp",
            "rm \"${BUILD}\"/*.tmp",
            "tee $null",
            "rm a?b",
            "cp a [ab].out",
            "mv *.a *.b",
            "sed -i s/a/b/ $file",
            "echo ok > $(echo dest)",
            "rm `echo hi`",
            "dd of=${_}",
            "Set-Content -Path:$OUT x",
        ] {
            let e = shell(1, cmd);
            assert!(e.parse_ok, "{cmd}");
            for (spec, want) in [
                (&effect, Unknown),
                (&protected, NotMatched),
                (&strict, Unknown),
            ] {
                assert_eq!(matches_event_spec(spec, &e, None), want, "{cmd}, {spec:?}");
            }
        }
        for cmd in [
            "echo x > file",
            "cat >> src/a.py <<'EOF'\nhi\nEOF",
            "sed -i s/a/b/ src/a.py",
            "sed -i src/a.py",
            "rm 'a*b'",
            "tee \"a?b\"",
            "rm 'file[1]'",
            "rm '$file'",
            r"echo x > \$escaped",
            r"rm a\*b",
            "rm $X '$X'",
            "cp a dir/b",
            "mv here /tmp/out",
            "Set-Content src/a.py 'ok'",
            "echo x > file; echo 'bad",
            "python -c code > src/out",
        ] {
            assert_eq!(
                matches_event_spec(&effect, &shell(1, cmd), None),
                Matched,
                "{cmd}"
            );
        }
        for cmd in [
            "python -c 'print(1)'",
            "python - <<'PY'\npass\nPY",
            "node -e x > /tmp/out",
            "echo 'bad",
        ] {
            assert_eq!(
                matches_event_spec(&effect, &shell(1, cmd), None),
                Unknown,
                "{cmd}"
            );
        }
        for cmd in [
            "cat <<'EOF'\nhi\nEOF",
            "echo ok 2>/dev/null",
            "echo ok > /tmp/probe.py",
            "pwd",
        ] {
            assert_eq!(
                matches_event_spec(&effect, &shell(1, cmd), None),
                NotMatched,
                "{cmd}"
            );
        }
        for cmd in ["rm $BUILD/*.tmp .env", "rm .env $BUILD/*.tmp"] {
            assert_eq!(
                matches_event_spec(&strict, &shell(1, cmd), None),
                Matched,
                "{cmd}"
            );
        }
        let mut edit = event(1, EventKind::PreTool, "edit");
        edit.write_targets = vec!["$file".into(), "a*b".into()];
        assert_eq!(matches_event_spec(&effect, &edit, None), Matched);
        assert_eq!(matches_event_spec(&strict, &edit, None), NotMatched);
    }

    #[test]
    fn nested_sink_rules_belong_to_the_shell_opening_the_target() {
        let all: EventSpec = from_value(json!({"kind":"pre_tool","path_globs":["**"]})).unwrap();
        for (cmd, expected) in [
            ("pwsh -c 'echo x > $null'", NotMatched),
            ("bash -c 'echo x > /dev/null'", NotMatched),
            (
                "pwsh -c 'echo x > /dev/null'",
                if cfg!(windows) { Matched } else { NotMatched },
            ),
        ] {
            assert_eq!(
                matches_event_spec(&all, &shell(1, cmd), None),
                expected,
                "{cmd}"
            );
        }
    }

    #[test]
    fn null_sinks_bypass_resolution_and_respect_dialect_and_platform() {
        use ShellDialect::{Bash, Cmd, PowerShell};
        let effect: EventSpec =
            from_value(json!({"kind":"pre_tool","effect":"workspace_write"})).unwrap();
        let all: EventSpec = from_value(json!({"kind":"pre_tool","path_globs":["**"]})).unwrap();
        let missing = PathResolver::lazy("nonexistent-root", "missing");
        for (dialect, target, sink) in [
            (Bash, "/dev/null", true),
            (ShellDialect::Unknown, "/dev/null", true),
            (Cmd, "/dev/null", !cfg!(windows)),
            (PowerShell, "/dev/null", !cfg!(windows)),
            (Bash, "/dev/NULL", false),
            (Bash, "NUL", cfg!(windows)),
            (Cmd, "nUl", true),
            (PowerShell, r"\\.\NuL", true),
            (PowerShell, "$NuLl", true),
            (Bash, r"\\.\nul", cfg!(windows)),
            (Bash, "$null", false),
        ] {
            let mut e = event(1, EventKind::PreTool, "shell");
            e.dialect = dialect;
            e.raw_command = Some(format!("echo ok > {target}"));
            if sink {
                for spec in [&effect, &all] {
                    assert_eq!(
                        matches_event_spec(spec, &e, Some(&missing)),
                        NotMatched,
                        "{dialect:?} {target}"
                    );
                }
            } else if target == "NUL" {
                assert_eq!(matches_event_spec(&effect, &e, None), Matched);
            } else if target == "$null" {
                assert_eq!(matches_event_spec(&effect, &e, None), Unknown);
            } else {
                assert_eq!(
                    matches_event_spec(&all, &e, None),
                    Matched,
                    "{dialect:?} {target}"
                );
            }
        }
    }

    #[test]
    fn post_result_matching_is_directional_and_never_invents_success() {
        use EventKind::{PostTool, PostToolFailure};
        use Outcome::{Fail, Ok, Unobserved};
        for (raw, results) in [
            (
                json!({"kind":"post_tool"}),
                [Matched, Matched, Matched, Matched, NotMatched],
            ),
            (
                json!({"kind":"post_tool","outcome":"fail"}),
                [Matched, Matched, NotMatched, NotMatched, NotMatched],
            ),
            (
                json!({"kind":"post_tool","outcome":"ok"}),
                [NotMatched, NotMatched, Matched, NotMatched, NotMatched],
            ),
            (
                json!({"kind":"post_tool_failure"}),
                [NotMatched, Matched, NotMatched, NotMatched, Matched],
            ),
            (
                json!({"kind":"post_tool_failure","outcome":"fail"}),
                [NotMatched, Matched, NotMatched, NotMatched, NotMatched],
            ),
        ] {
            let spec: EventSpec = from_value(raw.clone()).unwrap();
            let matcher = EventMatcher::new(&spec);
            for ((kind, outcome), want) in [
                (PostTool, Fail),
                (PostToolFailure, Fail),
                (PostTool, Ok),
                (PostTool, Unobserved),
                (PostToolFailure, Ok),
            ]
            .into_iter()
            .zip(results)
            {
                let mut e = event(1, kind, "shell");
                e.outcome = outcome;
                assert_eq!(
                    matches_event_spec(&spec, &e, None),
                    want,
                    "{raw}: {kind:?} {outcome:?}"
                );
                assert_eq!(matcher.matches(&e, None), want);
                if kind == PostToolFailure && spec.kind == PostTool {
                    assert_eq!(matcher.attempt(&e, None), Matched);
                }
            }
        }
    }

    #[test]
    fn command_and_status_filters_are_conjunctive() {
        let spec: EventSpec = from_value(json!({
            "kind":"post_tool", "tool":"shell", "command_regex":"^git push", "outcome":"ok", "exit_code":0
        })).unwrap();
        for cmd in [
            "# don't\ngit push",
            "g\\it push",
            "2>/dev/null sudo git push",
            "bash -c 'git push --force'",
        ] {
            let mut e = shell(1, cmd);
            assert_eq!(matches_event_spec(&spec, &e, None), NotMatched);
            e.kind = EventKind::PostTool;
            e.outcome = Outcome::Ok;
            assert_eq!(matches_event_spec(&spec, &e, None), Unknown);
            e.exit_code = Some(0);
            assert_eq!(matches_event_spec(&spec, &e, None), Matched, "{cmd}");
            e.outcome = Outcome::Unobserved;
            assert_eq!(matches_event_spec(&spec, &e, None), NotMatched);
            e.outcome = Outcome::Ok;
            e.tool = Some("edit".into());
            assert_eq!(matches_event_spec(&spec, &e, None), NotMatched);
        }
    }

    #[test]
    fn real_and_lexical_resolution_match_absolute_and_relative_exclusions() {
        let tmp = tempdir().unwrap();
        let root = fs::canonicalize(tmp.path()).unwrap();
        fs::create_dir(root.join("src")).unwrap();
        let paths = PathResolver::new(&root, "src").unwrap();
        let mut e = event(1, EventKind::PreTool, "edit");
        e.workspace_root = root.to_str().unwrap().into();
        e.cwd = root.join("src").to_str().unwrap().into();
        let excluded = paths.resolve("../.env.example").unwrap();
        let spec = from_value(json!({"kind":"pre_tool","path_globs":[".env*"],
            "exclude_globs":[globset::escape(excluded.absolute())]}))
        .unwrap();
        for resolver in [Some(&paths), None] {
            e.write_targets = vec![r"..\.env.example".into()];
            assert_eq!(matches_event_spec(&spec, &e, resolver), NotMatched);
            e.write_targets.push(r"../out/../.env".into());
            assert_eq!(matches_event_spec(&spec, &e, resolver), Matched);
            e.write_targets = vec!["\0".into()];
            assert_eq!(matches_event_spec(&spec, &e, resolver), Unknown);
        }
    }

    #[test]
    fn partial_paths_outweigh_exclusions_but_unproven_paths_are_unknown() {
        let spec = from_value(json!({"kind":"pre_tool","path_globs":["**/.env*"],
            "exclude_globs":["**/.env.example"]}))
        .unwrap();
        for (raw, expected) in [
            ("rm .env.example .env; echo 'bad", Matched),
            ("rm .env.example; echo 'bad", Unknown),
            ("echo 'bad", Unknown),
            ("rm .env.example", NotMatched),
        ] {
            assert_eq!(matches_event_spec(&spec, &shell(1, raw), None), expected);
        }
        let patch = crate::patch::parse_apply_patch("*** Begin Patch\n*** Update File: .env.example\n+x\n*** Move to: .env\nbad\n*** End Patch");
        assert!(!patch.parse_ok);
        let mut e = event(1, EventKind::PreTool, "apply_patch");
        e.parse_ok = patch.parse_ok;
        e.write_targets = patch.paths;
        assert_eq!(matches_event_spec(&spec, &e, None), Matched);
        let command = from_value(json!({"kind":"pre_tool","command_regex":"rm"})).unwrap();
        let partial = shell(1, "rm .env; echo 'bad");
        assert_eq!(matches_event_spec(&command, &partial, None), Matched);
        assert_eq!(
            EventMatcher::new(&command).whole().matches(&partial, None),
            Unknown
        );
        assert_eq!(
            matches_event_spec(&command, &shell(1, "echo 'bad"), None),
            Unknown
        );
        let push =
            from_value(json!({"kind":"pre_tool","command_regex":"^git push --force"})).unwrap();
        assert_eq!(
            matches_event_spec(
                &push,
                &shell(1, "cd dir && git push --force; echo 'bad"),
                None
            ),
            Matched
        );
    }

    #[test]
    fn hook_cache_shares_patterns_but_not_results_or_exception_semantics() {
        let spec: EventSpec = from_value(json!({
            "kind":"pre_tool", "tool":"bash", "command_regex":"^pytest",
            "path_globs":["**/out.txt"]
        }))
        .unwrap();
        let alias = spec.clone();
        let mut cache = MatcherCache::default();
        let trigger = cache.matcher(&spec);
        let exception = cache.matcher(&alias).whole();
        let routed = shell(0, "uv run pytest > out.txt");
        assert_eq!(trigger.matches(&routed, None), Matched);
        assert!(Rc::ptr_eq(&trigger.command, &exception.command));
        assert!(Rc::ptr_eq(&trigger.paths, &exception.paths));
        assert_eq!(exception.matches(&routed, None), NotMatched);
        assert_eq!(
            trigger.matches(&shell(0, "pytest > different.txt"), None),
            NotMatched
        );
        assert_eq!(
            trigger.matches(&shell(0, "pytest > out.txt"), None),
            Matched
        );
    }
}
