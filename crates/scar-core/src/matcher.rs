//! Runtime events and three-valued matching for live hooks and replay.

use std::borrow::Cow;
use std::fs;
use std::io;
use std::path::Path;

use regex::Regex;
use serde::{Deserialize, Deserializer, Serialize};

use crate::path::{marker_key, CanonicalPath, PathError, PathMatcher, PathResolver};
use crate::schema::TriState::{Matched, NotMatched, Unknown};
use crate::schema::{AppliesWhen, EventKind, EventSpec, Outcome, TriState};
use crate::shell::{parse_shell, CommandSegment, ParsedShell};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RuntimeEvent {
    pub seq: u64,
    pub session_id: String,
    pub workspace_root: String,
    pub cwd: String,
    pub kind: EventKind,
    #[serde(default)]
    pub stop_hook_active: bool,
    #[serde(default, deserialize_with = "deserialize_tool")]
    pub tool: Option<String>,
    /// A single code-mode invocation can contain both commands and edits.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub additional_tools: Vec<String>,
    pub raw_command: Option<String>,
    pub parsed_shell: Option<ParsedShell>,
    pub write_targets: Vec<String>,
    pub parse_ok: bool,
    pub parse_error: Option<String>,
    pub outcome: Outcome,
    pub exit_code: Option<i32>,
    pub signature: String,
    pub exact_fingerprint: String,
    pub output_text: Option<String>,
}

pub fn canonical_tool(name: &str) -> String {
    let name = name.to_ascii_lowercase();
    match name.strip_prefix("tools.").unwrap_or(&name) {
        "bash" | "sh" | "powershell" | "pwsh" | "exec_command" | "shell_command" => "shell".into(),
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
    pub(crate) fn shell(&self) -> Option<Cow<'_, ParsedShell>> {
        if let Some(parsed) = &self.parsed_shell {
            return Some(Cow::Borrowed(parsed));
        }
        let raw = self.raw_command.as_deref()?;
        (canonical_tool(self.tool.as_deref()?) == "shell").then(|| Cow::Owned(parse_shell(raw)))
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

/// Compile once per history scan, not once per stored event.
pub(crate) struct EventMatcher<'a> {
    spec: &'a EventSpec,
    tool: Option<String>,
    command: Option<Regex>,
    paths: Option<PathMatcher>,
    whole_event: bool,
}

impl<'a> EventMatcher<'a> {
    pub(crate) fn new(spec: &'a EventSpec) -> Self {
        Self {
            spec,
            whole_event: false,
            tool: spec.tool.as_deref().map(canonical_tool),
            command: spec.command_regex.as_ref().and_then(|s| Regex::new(s).ok()),
            paths: if spec.path_globs.is_empty() {
                None
            } else {
                PathMatcher::new(&spec.path_globs, &spec.exclude_globs).ok()
            },
        }
    }

    /// One dangerous segment or path can trigger a gate. A narrow exception
    /// must cover the entire operation before it can exempt that gate.
    pub(crate) fn exception(spec: &'a EventSpec) -> Self {
        Self {
            whole_event: true,
            ..Self::new(spec)
        }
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
        if self.spec.kind != event.kind || self.spec.outcome.is_some_and(|o| o != event.outcome) {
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
        if self.spec.kind == event.kind
            || (self.spec.kind == EventKind::PostTool && event.kind == EventKind::PostToolFailure)
        {
            self.content(event, resolver)
        } else {
            NotMatched
        }
    }

    fn content(&self, event: &RuntimeEvent, resolver: Option<&PathResolver>) -> TriState {
        if self.whole_event
            && !event.additional_tools.is_empty()
            && (self.tool.is_some() || self.spec.command_regex.is_some())
        {
            return NotMatched;
        }
        if let Some(tool) = &self.tool {
            if !event
                .tool
                .iter()
                .chain(&event.additional_tools)
                .any(|name| name == tool || canonical_tool(name) == *tool)
            {
                return NotMatched;
            }
        }
        if self.spec.command_regex.is_none()
            && self.spec.path_globs.is_empty()
            && self.spec.exclude_globs.is_empty()
        {
            return Matched;
        }
        let shell = event.shell();
        let complete = event.parse_ok && shell.as_ref().is_none_or(|s| s.parse_ok);
        if self.whole_event && !complete {
            return Unknown;
        }
        if !self.spec.path_globs.is_empty() || !self.spec.exclude_globs.is_empty() {
            let Some(paths) = &self.paths else {
                return Unknown;
            };
            let mut path_result = NotMatched;
            let targets = event.write_targets.iter().chain(
                shell
                    .iter()
                    .filter(|_| event.write_targets.is_empty())
                    .flat_map(|s| &s.segments)
                    .flat_map(|s| &s.write_targets),
            );
            for target in targets {
                let resolved = match resolver {
                    Some(r) => r.resolve_from(&event.cwd, Path::new(target)),
                    None => CanonicalPath::lexical(&event.workspace_root, &event.cwd, target),
                };
                match resolved {
                    Ok(path) if paths.is_match(&path) => {
                        path_result = Matched;
                        if !self.whole_event {
                            break;
                        }
                    }
                    Ok(_) if self.whole_event => return NotMatched,
                    Ok(_) => {}
                    Err(_) if self.whole_event => return Unknown,
                    Err(_) => path_result = Unknown,
                }
            }
            // Exclusions apply to one path at a time. A known hit survives partial parsing.
            if path_result != Matched {
                return if complete { path_result } else { Unknown };
            }
        }
        if self.spec.command_regex.is_some() {
            if !complete && self.paths.is_none() {
                return Unknown;
            }
            let Some(pattern) = &self.command else {
                return Unknown;
            };
            if !command_matches(
                pattern,
                event.raw_command.as_deref(),
                shell.as_deref(),
                self.whole_event,
            ) {
                return if complete { NotMatched } else { Unknown };
            }
        }
        Matched
    }
}

fn command_matches(
    regex: &Regex,
    raw: Option<&str>,
    shell: Option<&ParsedShell>,
    whole: bool,
) -> bool {
    if let Some(raw) = raw {
        if whole {
            if shell.is_some_and(|s| s.segments.len() > 1) {
                return regex.find(raw).is_some_and(|m| m.range() == (0..raw.len()));
            }
            return regex.is_match(raw);
        }
        if regex.is_match(raw) {
            return true;
        }
    }
    shell.is_some_and(|s| {
        let matches = |segment: &CommandSegment| {
            let mut text = segment.program.clone();
            for arg in &segment.args {
                text.push(' ');
                text.push_str(arg);
            }
            regex.is_match(&text)
        };
        if whole {
            !s.segments.is_empty() && s.segments.iter().all(matches)
        } else {
            s.segments.iter().any(matches)
        }
    })
}

pub fn matches_event_spec(
    spec: &EventSpec,
    event: &RuntimeEvent,
    resolver: Option<&PathResolver>,
) -> TriState {
    if spec.kind != event.kind {
        return NotMatched;
    }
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
            stop_hook_active: false,
            tool: (!tool.is_empty()).then(|| canonical_tool(tool)),
            additional_tools: vec![],
            raw_command: None,
            parsed_shell: None,
            write_targets: Vec::new(),
            parse_ok: true,
            parse_error: None,
            outcome: Outcome::Unobserved,
            exit_code: None,
            signature: tool.into(),
            exact_fingerprint: tool.into(),
            output_text: None,
        }
    }

    pub fn shell(seq: u64, command: &str) -> RuntimeEvent {
        let parsed = parse_shell(command);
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
        fs::create_dir(tmp.path().join("src")).unwrap();
        let paths = PathResolver::new(tmp.path(), "src").unwrap();
        let mut e = event(1, EventKind::PreTool, "edit");
        e.workspace_root = tmp.path().to_str().unwrap().into();
        e.cwd = tmp.path().join("src").to_str().unwrap().into();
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
        assert_eq!(
            matches_event_spec(&command, &shell(1, "rm .env; echo 'bad"), None),
            Unknown
        );
    }
}
