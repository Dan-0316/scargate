//! Static command analysis. The lexer never expands variables or executes a shell.

use serde::{Deserialize, Serialize};

use crate::path::TargetClass;

const MAX_CHARS: usize = 65_536;
const MAX_SHELL_DEPTH: usize = 4;
const MAX_GROUP_DEPTH: usize = 24;
pub const PARSED_SHELL_VERSION: u16 = 2;

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ShellDialect {
    Bash,
    PowerShell,
    Cmd,
    #[default]
    Unknown,
}

impl ShellDialect {
    pub fn from_program(program: &str) -> Self {
        match basename(program).as_str() {
            "bash" | "sh" => Self::Bash,
            "powershell" | "pwsh" => Self::PowerShell,
            "cmd" => Self::Cmd,
            _ => Self::Unknown,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Connector {
    And,
    Or,
    Semi,
    Pipe,
    Amp,
    Newline,
}

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ExecutionRelation {
    #[default]
    Sequential,
    NestedSequential,
    Subshell,
    Expansion,
    Pipeline,
    Uncertain,
}

impl ExecutionRelation {
    fn is_default(&self) -> bool {
        *self == Self::Sequential
    }

    fn combine(outer: Self, inner: Self) -> Self {
        use ExecutionRelation::*;
        match (outer, inner) {
            (Uncertain, _) | (_, Uncertain) => Uncertain,
            (Expansion, _) | (_, Expansion) => Expansion,
            (Subshell, _) | (_, Subshell) => Subshell,
            (Pipeline, _) | (_, Pipeline) => Pipeline,
            (NestedSequential, _) | (_, NestedSequential) => NestedSequential,
            (Sequential, Sequential) => Sequential,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Redirection {
    pub operator: String,
    pub target: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CommandSegment {
    pub program: String,
    pub args: Vec<String>,
    /// Original lexemes, including wrappers, quoting and redirections.
    pub raw_tokens: Vec<String>,
    pub connector_after: Option<Connector>,
    pub redirections: Vec<Redirection>,
    pub write_targets: Vec<String>,
    /// Sink and expansion hints by operand position, before quote removal loses provenance.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub target_hints: Vec<Option<TargetClass>>,
    /// Positions in `args` that contained glob characters literally (quoted/escaped).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub literal_glob_args: Vec<usize>,
    /// Positions in `args` that contained unquoted globs or shell expansions.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub dynamic_args: Vec<usize>,
    /// Positions in `args` whose shell expansion may split into multiple argv elements
    /// (unquoted expansions, brace expansions, or quoted `"$@"` / `"${arr[@]}"`).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub multi_word_args: Vec<usize>,
    /// True when the unwrapped program token included an explicit directory separator.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub has_explicit_path: bool,
    /// True when the unwrapped program token itself contained shell expansions or globs.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub program_dynamic: bool,
    /// True when an outer wrapper (e.g. `timeout "$T"`) had dynamic arguments.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub wrapper_dynamic: bool,
    /// True when an outer wrapper (e.g. `xargs`) cannot prove the inner command actually executed.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub wrapper_unproved_exec: bool,
    /// True when a wrapper changed directory or set directory-affecting env (`CDPATH`).
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub wrapper_changes_dir: bool,
    /// Only these output operands were opened outside a directory-changing wrapper.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub outer_redirects: Option<std::ops::Range<usize>>,
    /// True when inline env assignments overrode test runner option variables (`PYTEST_ADDOPTS`, `PYTEST_PLUGINS`).
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub env_overrides_test_options: bool,
    /// True when this command had a command substitution child with write or unknown side effects.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub has_unverified_expansion: bool,
    /// Identifier grouping segments expanded from the same nested shell invocation (`bash -c ...`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub nested_group: Option<u32>,
    /// True when a known writer had an unsupported or incomplete option form.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub targets_incomplete: bool,
    /// Execution ordering relationship relative to the top-level command list.
    #[serde(default, skip_serializing_if = "ExecutionRelation::is_default")]
    pub relation: ExecutionRelation,
    pub is_nested: bool,
    /// A successful shell result proves this command ran and succeeded.
    #[serde(default)]
    pub status_attributable: bool,
}

impl CommandSegment {
    pub(crate) fn target_uses_wrapper_cwd(&self, index: usize) -> bool {
        self.wrapper_changes_dir
            && !self
                .outer_redirects
                .as_ref()
                .is_some_and(|r| r.contains(&index))
    }
}

fn mask_status(segments: &mut [CommandSegment]) {
    for segment in segments {
        segment.status_attributable = false;
    }
}

/// True when a shell builtin at THIS execution level may halt or disable subsequent execution
/// (`exit`, `return`, or any `set` outside the tiny safe literal allowlist `-e`/`-u`/`-x`/
/// `-o pipefail`/`-euo pipefail`), so any following test segment in the same list can NEVER
/// prove it actually executed.
fn halts_current_shell(program: &str, args: &[String], dynamic_args: &[usize]) -> bool {
    if matches!(program, "exit" | "return") {
        return true;
    }
    if program == "set" {
        return !is_safe_set_invocation(args, dynamic_args);
    }
    false
}

/// Minimal conservative allowlist for `set` before a test command: only static `-e`, `-u`, `-x`,
/// `-o pipefail`, and combined forms like `-eu`, `-eo pipefail`, `-euo pipefail`. Any other `set`
/// form (including `set -n`, `set -o noexec`, `set +o -n`, dynamic `set -eo "$OPT"`, etc.)
/// conservatively prevents issuing test credentials.
fn is_safe_set_invocation(args: &[String], dynamic_args: &[usize]) -> bool {
    if args.is_empty() || !dynamic_args.is_empty() {
        return false;
    }
    let mut i = 0;
    while i < args.len() {
        let a = args[i].as_str();
        let Some(flags) = a.strip_prefix('-') else {
            return false;
        };
        if flags.is_empty() {
            return false;
        }
        if let Some(prefix) = flags.strip_suffix('o') {
            if !prefix.bytes().all(|b| matches!(b, b'e' | b'u' | b'x')) {
                return false;
            }
            if args.get(i + 1).map(String::as_str) != Some("pipefail") {
                return false;
            }
            i += 2;
        } else if flags.bytes().all(|b| matches!(b, b'e' | b'u' | b'x')) {
            i += 1;
        } else {
            return false;
        }
    }
    true
}

fn tag_relation(segments: &mut [CommandSegment], outer: ExecutionRelation) {
    for segment in segments {
        segment.relation = ExecutionRelation::combine(outer, segment.relation);
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(from = "ParsedShellWire")]
pub struct ParsedShell {
    #[serde(default)]
    pub schema_version: u16,
    #[serde(default)]
    pub dialect: ShellDialect,
    pub parse_ok: bool,
    pub parse_error: Option<String>,
    pub segments: Vec<CommandSegment>,
    pub has_compound_or_semi: bool,
    pub has_loop: bool,
    pub has_inline_script: bool,
    #[serde(default)]
    pub has_unknown_side_effects: bool,
    #[serde(default)]
    pub has_background_job: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub has_test_env_override: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub has_dir_env_override: bool,
    pub primary_signature: String,
}

#[derive(Deserialize)]
struct ParsedShellWire {
    #[serde(default)]
    schema_version: u16,
    #[serde(default)]
    dialect: ShellDialect,
    parse_ok: bool,
    parse_error: Option<String>,
    segments: Vec<CommandSegment>,
    has_compound_or_semi: bool,
    has_loop: bool,
    has_inline_script: bool,
    #[serde(default)]
    has_unknown_side_effects: Option<bool>,
    #[serde(default)]
    has_background_job: Option<bool>,
    #[serde(default)]
    has_test_env_override: bool,
    #[serde(default)]
    has_dir_env_override: bool,
    primary_signature: String,
}

impl From<ParsedShellWire> for ParsedShell {
    fn from(wire: ParsedShellWire) -> Self {
        let legacy_wire = wire.schema_version < PARSED_SHELL_VERSION;
        let has_unknown_side_effects = wire.has_unknown_side_effects.unwrap_or_else(|| {
            !wire.parse_ok || wire.segments.iter().any(legacy_unknown_side_effects)
        });
        let has_background_job = wire.has_background_job.unwrap_or_else(|| {
            wire.segments
                .iter()
                .any(|s| s.connector_after == Some(Connector::Amp))
        });
        let mut segments = wire.segments;
        if legacy_wire {
            for seg in &mut segments {
                if seg.is_nested && seg.relation == ExecutionRelation::Sequential {
                    seg.relation = ExecutionRelation::Uncertain;
                }
            }
        }
        Self {
            schema_version: wire.schema_version,
            dialect: wire.dialect,
            parse_ok: wire.parse_ok,
            parse_error: wire.parse_error,
            segments,
            has_compound_or_semi: wire.has_compound_or_semi,
            has_loop: wire.has_loop,
            has_inline_script: wire.has_inline_script,
            has_unknown_side_effects,
            has_background_job,
            has_test_env_override: wire.has_test_env_override,
            has_dir_env_override: wire.has_dir_env_override,
            primary_signature: wire.primary_signature,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct AnalysisCoverage {
    pub commands_complete: bool,
    pub writes_complete: bool,
}

impl ParsedShell {
    pub fn coverage(&self) -> AnalysisCoverage {
        // A syntax error can hide both commands and redirects. Known hits survive
        // either gap, and proof of success still belongs to individual segments.
        AnalysisCoverage {
            commands_complete: self.parse_ok,
            writes_complete: self.parse_ok,
        }
    }
}

pub fn parse_shell(raw: &str) -> ParsedShell {
    parse_shell_with_dialect(raw, ShellDialect::Unknown)
}

pub fn parse_shell_with_dialect(mut raw: &str, dialect: ShellDialect) -> ParsedShell {
    let mut parser = Parser {
        dialect,
        ..Parser::default()
    };
    let mut segments = if raw.chars().nth(MAX_CHARS).is_some() {
        parser.error = Some("shell input exceeds 65536 characters");
        Vec::new()
    } else if raw.contains('\0') {
        parser.error = Some("NUL in shell input");
        Vec::new()
    } else {
        parser.list(&mut raw, None, 0)
    };
    if parser.error.is_some() {
        mask_status(&mut segments);
    }
    let first = segments.iter().find(|s| !s.program.is_empty());
    ParsedShell {
        schema_version: PARSED_SHELL_VERSION,
        dialect,
        parse_ok: parser.error.is_none(),
        parse_error: parser.error.map(str::to_owned),
        has_compound_or_semi: parser.compound,
        has_loop: segments.iter().any(|s| {
            matches!(
                s.program.as_str(),
                "for" | "while" | "until" | "foreach-object" | "foreach" | "%"
            )
        }),
        has_inline_script: segments.iter().any(inline_script),
        has_unknown_side_effects: segments.iter().any(unknown_side_effects),
        has_background_job: parser.background,
        has_test_env_override: parser.test_env_override,
        has_dir_env_override: parser.dir_env_override,
        primary_signature: first.map(signature).unwrap_or_default(),
        segments,
    }
}

fn signature(cmd: &CommandSegment) -> String {
    let mut key = format!("shell:{}", cmd.program);
    if matches!(
        cmd.program.as_str(),
        "git" | "cargo" | "npm" | "pnpm" | "yarn" | "pip" | "go" | "docker"
    ) {
        if let Some(sub) = cmd.args.first().filter(|s| {
            s.starts_with(|c: char| c.is_ascii_alphabetic())
                && s.chars().all(|c| c.is_ascii_alphanumeric() || c == '-')
        }) {
            key.push(':');
            key.push_str(&sub.to_ascii_lowercase());
        }
    }
    key
}

fn inline_script(cmd: &CommandSegment) -> bool {
    let options = cmd.args.iter().take_while(|a| *a != "--");
    let short = |flag: &str| options.clone().any(|a| a.starts_with(flag));
    let stdin_script = |value_flags: &[&str]| {
        if !stdin_redirect(&cmd.redirections)
            .is_some_and(|i| cmd.redirections[i].operator.contains("<<"))
        {
            return false;
        }
        let mut iter = cmd.args.iter().map(String::as_str);
        while let Some(arg) = iter.next() {
            if arg == "--" {
                return iter.next().is_none_or(|a| a == "-");
            }
            if arg == "-" {
                return true;
            }
            if value_flags.contains(&arg) {
                iter.next();
                continue;
            }
            if !arg.starts_with('-') {
                return false;
            }
        }
        true
    };
    match cmd.program.as_str() {
        "iex" | "invoke-expression" => true,
        "pwsh" | "powershell" => options.clone().any(|a| {
            matches!(
                a.to_ascii_lowercase().as_str(),
                "-encodedcommand" | "-ec" | "-e" | "-enc"
            )
        }),
        "node" | "nodejs" => {
            short("-e")
                || short("--eval")
                || stdin_script(&["-r", "--require", "--import", "--loader"])
        }
        "perl" | "ruby" => short("-e") || short("--eval") || stdin_script(&["-I", "-r"]),
        "py" => short("-c") || stdin_script(&["-W", "-X"]),
        name => name.strip_prefix("python").is_some_and(|v| {
            v.chars().all(|c| c.is_ascii_digit() || c == '.')
                && (short("-c") || stdin_script(&["-W", "-X"]))
        }),
    }
}

pub(crate) fn segment_has_inline_script(cmd: &CommandSegment) -> bool {
    inline_script(cmd)
}

pub(crate) fn segment_has_unknown_side_effects(cmd: &CommandSegment) -> bool {
    unknown_side_effects(cmd)
}

/// A3 static classification: external commands have unknown side effects unless
/// they are a bounded write primitive (whose targets were completely extracted)
/// or a small conditional read-only query form used when witness sampling degrades.
fn unknown_side_effects(cmd: &CommandSegment) -> bool {
    if cmd.targets_incomplete || cmd.has_explicit_path || cmd.program_dynamic || cmd.wrapper_dynamic
    {
        return true;
    }
    match cmd.program.as_str() {
        "" => false,
        "echo" | "printf" | "true" | "false" | "pwd" | ":" | "cd" | "ls" | "cat" | "head"
        | "tail" | "wc" => false,
        "cp" | "mv" | "rm" | "unlink" | "tee" | "truncate" | "dd" => false,
        "copy-item" | "cpi" | "move-item" | "mi" | "rename-item" | "rni" | "remove-item" | "ri"
        | "del" | "set-content" | "sc" | "add-content" | "ac" | "out-file" | "new-item" | "ni"
        | "tee-object" | "clear-content" | "clc" => false,
        name if file_method(name) => false,
        "apply_patch" => cmd.write_targets.is_empty(),
        "git" => !is_readonly_git_query(&cmd.args),
        _ => true,
    }
}

/// Upgrade legacy v0.2.0 serialized segments that lacked `has_unknown_side_effects`,
/// `has_explicit_path`, and `targets_incomplete`.
fn legacy_unknown_side_effects(cmd: &CommandSegment) -> bool {
    if unknown_side_effects(cmd) {
        return true;
    }
    if cmd
        .raw_tokens
        .iter()
        .find(|t| !t.is_empty() && !t.contains('='))
        .is_some_and(|t| t.contains(['/', '\\']))
    {
        return true;
    }
    if matches!(cmd.program.as_str(), "cp" | "mv")
        && cmd
            .args
            .iter()
            .take_while(|a| a.as_str() != "--")
            .any(|a| a.starts_with('-') && !a.starts_with("--") && a.len() > 2 && a.contains('t'))
    {
        return true;
    }
    false
}

fn is_readonly_git_query(args: &[String]) -> bool {
    let mut iter = args.iter().map(String::as_str);
    let subcommand = loop {
        let Some(arg) = iter.next() else {
            return false;
        };
        match arg {
            "-C" | "--git-dir" | "--work-tree" => {
                if iter.next().is_none() {
                    return false;
                }
            }
            "--no-pager" | "-P" | "--no-optional-locks" => {}
            s if s.starts_with("--git-dir=") || s.starts_with("--work-tree=") => {}
            s if s.starts_with('-') => return false,
            sub => break sub,
        }
    };
    match subcommand {
        "status" => true,
        "diff" | "log" => {
            !iter.any(|a| a == "--output" || a.starts_with("--output=") || a == "--ext-diff")
        }
        _ => false,
    }
}

#[derive(Default)]
struct Parser {
    dialect: ShellDialect,
    error: Option<&'static str>,
    compound: bool,
    background: bool,
    test_env_override: bool,
    dir_env_override: bool,
    nested_group_counter: u32,
    shell_depth: usize,
    here_inputs: usize,
}

#[derive(Default)]
struct Word {
    text: String,
    expansions: Vec<std::ops::Range<usize>>,
    dynamic: bool,
    may_split: bool,
}

impl Word {
    fn target(&self) -> (String, bool) {
        (self.text.clone(), self.dynamic)
    }

    // Outer-shell substitutions already produced their own segments. Only their
    // unknown output reaches the nested interpreter, never their source text.
    fn script(mut self) -> String {
        for span in self.expansions.into_iter().rev() {
            self.text.replace_range(span, "${_}");
        }
        self.text
    }
}

enum HereInput {
    Document { quoted: bool },
    HereString(String),
}

#[derive(Default)]
struct Command {
    words: Vec<Word>,
    raw: Vec<String>,
    redirects: Vec<Redirection>,
    targets: Vec<(String, bool)>,
    // Kept only until the declaration line ends. Never serialize the input body.
    inputs: Vec<(usize, HereInput)>,
    children: Vec<CommandSegment>,
    file_call: bool,
    halts_current_shell: bool,
}

fn connector(s: &str) -> Option<(Connector, usize)> {
    use Connector::*;
    if s.starts_with("&&") {
        return Some((And, 2));
    }
    if s.starts_with("||") {
        return Some((Or, 2));
    }
    match s.as_bytes().first()? {
        b';' => Some((Semi, 1)),
        b'|' => Some((Pipe, 1)),
        b'&' if !s.starts_with("&>") => Some((Amp, 1)),
        b'\n' => Some((Newline, 1)),
        _ => None,
    }
}

fn redirection(s: &str) -> Option<&str> {
    let rest = s.trim_start_matches(|c: char| c.is_ascii_digit() || c == '*');
    let op = [
        "&>>", "&>", ">>", ">|", ">&", "<&", "<<<", "<<-", "<<", "<>", ">", "<",
    ]
    .into_iter()
    .find(|op| rest.starts_with(op))?;
    Some(&s[..s.len() - rest.len() + op.len()])
}

fn stdin_redirect(redirects: &[Redirection]) -> Option<usize> {
    redirects
        .iter()
        .rposition(|r| r.operator.trim_start_matches('0').starts_with('<'))
}

fn continuation(s: &str) -> Option<&str> {
    let rest = s.strip_prefix(['\\', '`'])?;
    rest.strip_prefix("\r\n")
        .or_else(|| rest.strip_prefix('\n'))
}

fn take_char(s: &mut &str) -> char {
    let c = s.chars().next().unwrap();
    *s = &s[c.len_utf8()..];
    c
}

// Octal and hex escapes supply bytes, which can form a single UTF-8 character together.
fn ansi_c_quote(s: &mut &str) -> Result<String, &'static str> {
    *s = &s[2..];
    let mut bytes = Vec::new();
    while let Some(i) = s.find(['\'', '\\']) {
        bytes.extend_from_slice(&s.as_bytes()[..i]);
        *s = &s[i..];
        if take_char(s) == '\'' {
            if bytes.contains(&0) {
                return Err("NUL in ANSI-C quote");
            }
            return String::from_utf8(bytes).map_err(|_| "invalid UTF-8 in ANSI-C quote");
        }
        if s.is_empty() {
            break;
        }
        let escape = take_char(s);
        let byte = match escape {
            '\'' | '"' | '\\' | '?' => escape as u8,
            'a' => 7,
            'b' => 8,
            'e' | 'E' => 27,
            'f' => 12,
            'n' => b'\n',
            'r' => b'\r',
            't' => b'\t',
            'v' => 11,
            '0'..='7' => {
                let mut n = escape as u8 - b'0';
                for _ in 0..2 {
                    if !matches!(s.as_bytes().first(), Some(b'0'..=b'7')) {
                        break;
                    }
                    n = (n << 3) | (take_char(s) as u8 - b'0');
                }
                n
            }
            'x' | 'u' | 'U' => {
                let width = match escape {
                    'x' => 2,
                    'u' => 4,
                    _ => 8,
                };
                let digits = s
                    .bytes()
                    .take(width)
                    .take_while(u8::is_ascii_hexdigit)
                    .count();
                if digits == 0 || (escape != 'x' && digits != width) {
                    return Err("incomplete hex or Unicode escape");
                }
                let n = u32::from_str_radix(&s[..digits], 16).unwrap();
                *s = &s[digits..];
                if escape != 'x' {
                    let c = char::from_u32(n).ok_or("invalid Unicode scalar in ANSI-C quote")?;
                    bytes.extend_from_slice(c.encode_utf8(&mut [0; 4]).as_bytes());
                    continue;
                }
                n as u8
            }
            // Git Bash can disagree on the quote boundary between -c and stdin.
            'c' if s.starts_with(['\\', '\'']) => {
                return Err("ambiguous control escape in ANSI-C quote");
            }
            'c' => {
                if s.is_empty() || !s.as_bytes()[0].is_ascii() {
                    return Err("invalid control escape in ANSI-C quote");
                }
                match take_char(s) {
                    '?' => 127,
                    c => c as u8 & 0x1f,
                }
            }
            other => {
                bytes.push(b'\\');
                bytes.extend_from_slice(other.encode_utf8(&mut [0; 4]).as_bytes());
                continue;
            }
        };
        bytes.push(byte);
    }
    *s = "";
    Err("unclosed ANSI-C quote")
}

fn windows_path(prefix: &str, rest: &str) -> bool {
    let path = if prefix.starts_with('-') {
        prefix.split_once(':').map_or(prefix, |(_, p)| p)
    } else {
        prefix
    };
    matches!(path, "." | "..")
        || path.is_empty() && rest.starts_with(r"\\")
        || matches!(path.as_bytes(), [drive, b':'] if drive.is_ascii_alphabetic())
}

impl Parser {
    fn list(&mut self, s: &mut &str, end: Option<char>, depth: usize) -> Vec<CommandSegment> {
        self.list_with_halt(s, end, depth).0
    }

    fn list_with_halt(
        &mut self,
        s: &mut &str,
        end: Option<char>,
        depth: usize,
    ) -> (Vec<CommandSegment>, bool) {
        use Connector::*;
        if depth > MAX_GROUP_DEPTH {
            self.error = Some("shell group nesting limit exceeded");
            *s = "";
            return (Vec::new(), false);
        }
        let mut segments = Vec::new();
        let mut cmd = Command::default();
        let mut pending = Vec::new();
        let mut previous = None;
        let mut masked_until = 0;
        let mut execution_halted = false;
        loop {
            *s = s.trim_start_matches([' ', '\t', '\r']);
            if let Some(rest) = continuation(s) {
                *s = rest;
                continue;
            }
            if s.starts_with('#') {
                *s = &s[s.find('\n').unwrap_or(s.len())..];
            }
            let closing = end.is_some_and(|c| s.starts_with(c)) && !cmd.file_call;
            let next = connector(s);
            if self.dialect == ShellDialect::PowerShell
                && next == Some((Amp, 1))
                && cmd.raw.is_empty()
                && cmd.children.is_empty()
            {
                cmd.raw.push("&".into());
                *s = &s[1..];
                continue;
            }
            if closing || s.is_empty() || next.is_some() {
                if cmd.file_call {
                    self.error.get_or_insert("unclosed file method call");
                }
                let defer = !pending.is_empty() || !cmd.inputs.is_empty();
                let current =
                    if !cmd.raw.is_empty() || !cmd.children.is_empty() || cmd.halts_current_shell {
                        Some((std::mem::take(&mut cmd), next.map(|(op, _)| op)))
                    } else {
                        if matches!(next, Some((And | Or | Pipe, _))) {
                            self.error.get_or_insert("missing command before connector");
                        }
                        None
                    };
                if let Some((op, length)) = next {
                    *s = &s[length..];
                    // A heredoc starts at the next unquoted newline, even across
                    // pipelines and other commands on the declaration line.
                    if defer && op != Newline {
                        pending.extend(current);
                        continue;
                    }
                }
                let mut empty = "";
                let bodies = if matches!(next, Some((Newline, _))) {
                    &mut *s
                } else {
                    &mut empty
                };
                for (mut command, after) in pending.drain(..).chain(current) {
                    let stdin = self.read_inputs(bodies, &mut command, depth);
                    let start = segments.len();
                    let halts_here = self.emit(command, stdin, after, depth, &mut segments);
                    let in_pipeline = matches!(previous, Some(Pipe)) || after == Some(Pipe);
                    if execution_halted {
                        mask_status(&mut segments[start..]);
                    }
                    // Non-final pipeline stages (`exec true | true && pytest`) always run in
                    // child subshells across bash/dash/zsh, so their halt does not stop the
                    // parent list. Keep the final pipeline stage conservative because zsh and
                    // bash `lastpipe` execute it in the current shell.
                    if halts_here && after != Some(Pipe) {
                        execution_halted = true;
                    }
                    if in_pipeline {
                        tag_relation(&mut segments[start..], ExecutionRelation::Pipeline);
                    }
                    // Success proves an && chain. A new command after a separator
                    // masks the preceding list, but trailing blank lines do not.
                    if after == Some(Amp) {
                        self.background = true;
                    }
                    if matches!(previous, Some(Or | Pipe)) || after == Some(Amp) {
                        self.compound = true;
                        masked_until = segments.len();
                    } else if matches!(previous, Some(Semi | Newline | Amp)) {
                        self.compound = true;
                        masked_until = start;
                    }
                    previous = after;
                }
                if next.is_some() {
                    continue;
                }
                if closing {
                    *s = &s[1..];
                } else if end.is_some() {
                    self.error.get_or_insert("unclosed command group");
                }
                if matches!(previous, Some(And | Or | Pipe)) {
                    self.error.get_or_insert("missing command after connector");
                }
                break;
            }

            let start = *s;
            let inputs_before = self.here_inputs;
            if s.starts_with('(') && cmd.words.last().is_some_and(|w| file_method(&w.text)) {
                cmd.file_call = true;
                *s = &s[1..];
            } else if cmd.file_call && s.starts_with([',', ')']) {
                cmd.file_call = !s.starts_with(')');
                *s = &s[1..];
            } else if s.starts_with('(')
                || (s.starts_with('{') && !s.starts_with("{}") && !is_brace_expansion(s))
            {
                let is_brace = s.starts_with('{');
                let close = if take_char(s) == '(' { ')' } else { '}' };
                let (mut children, child_halted) = self.list_with_halt(s, Some(close), depth + 1);
                // Brace groups `{ ...; }` run in the CURRENT shell (propagating `exec`/`exit`/
                // `set -n` halt to subsequent commands in the outer list), whereas `( ... )`
                // subshells remain isolated.
                if is_brace && child_halted {
                    cmd.halts_current_shell = true;
                }
                tag_relation(&mut children, ExecutionRelation::Subshell);
                cmd.children.extend(children);
                continue;
            } else if s.starts_with([')', '}']) {
                self.error.get_or_insert("unexpected closing delimiter");
                *s = &s[1..];
                continue;
            } else if s.starts_with("<(") || s.starts_with(">(") {
                self.error.get_or_insert("unsupported process substitution");
                *s = &s[2..];
                let mut children = self.list(s, Some(')'), depth + 1);
                mask_status(&mut children);
                tag_relation(&mut children, ExecutionRelation::Expansion);
                cmd.children.extend(children);
            } else if let Some(op) = redirection(s) {
                self.redirect(s, op, end, depth, &mut cmd);
                continue;
            } else {
                let word = self.word(s, end, depth, &mut cmd);
                cmd.words.push(word);
            }
            // Nested substitutions can contain an entire script or commit message.
            cmd.raw.push(if self.here_inputs == inputs_before {
                start[..start.len() - s.len()].to_owned()
            } else {
                "$(...)".into()
            });
        }
        mask_status(&mut segments[..masked_until]);
        (segments, execution_halted)
    }

    fn redirect(
        &mut self,
        s: &mut &str,
        op: &str,
        end: Option<char>,
        depth: usize,
        cmd: &mut Command,
    ) {
        let start = *s;
        *s = s[op.len()..].trim_start_matches([' ', '\t']);
        if s.starts_with("<(") || s.starts_with(">(") {
            // Leave the substitution for list() to inspect on its next iteration.
            self.error.get_or_insert("unsupported process substitution");
            return;
        }
        let before = *s;
        let inputs_before = self.here_inputs;
        let word = self.word(s, end, depth, cmd);
        let dynamic = word.dynamic;
        let token = &before[..before.len() - s.len()];
        let kind = op.trim_start_matches(|c: char| c.is_ascii_digit() || c == '*');
        let index = cmd.redirects.len();
        if token.is_empty() || (word.text.is_empty() && kind != "<<<") {
            self.error.get_or_insert("missing redirection target");
        }
        let target = match kind {
            "<<" | "<<-" | "<<<"
                if matches!(self.dialect, ShellDialect::PowerShell | ShellDialect::Cmd) =>
            {
                self.error
                    .get_or_insert("unsupported here input in this shell dialect");
                word.text
            }
            "<<<" => {
                cmd.inputs
                    .push((index, HereInput::HereString(word.script())));
                "[stdin]".to_owned()
            }
            "<<" | "<<-" => {
                if word.text.is_empty()
                    || !word
                        .text
                        .chars()
                        .all(|c| c.is_alphanumeric() || "_-./:+".contains(c))
                    || token.contains(['$', '`', '\n', '\r'])
                {
                    self.error
                        .get_or_insert("invalid or dynamic heredoc delimiter");
                } else {
                    let quoted = token.contains(['\'', '"', '\\']);
                    cmd.inputs.push((index, HereInput::Document { quoted }));
                }
                word.text
            }
            _ => word.text,
        };
        let raw = if kind == "<<<" || self.here_inputs != inputs_before {
            op
        } else {
            &start[..start.len() - s.len()]
        };
        cmd.raw.push(raw.into());
        if op.contains('>')
            && !target.is_empty()
            && !(op.ends_with(">&")
                && (target == "-" || target.bytes().all(|c| c.is_ascii_digit())))
        {
            cmd.targets.push((target.clone(), dynamic));
        }
        cmd.redirects.push(Redirection {
            operator: op.into(),
            target,
        });
        self.here_inputs += usize::from(kind.starts_with("<<"));
    }

    fn read_inputs(&mut self, s: &mut &str, cmd: &mut Command, depth: usize) -> Option<String> {
        let stdin = stdin_redirect(&cmd.redirects);
        let mut input = None;
        // All documents expand, but only the final redirection of fd 0 feeds the program.
        for (i, source) in std::mem::take(&mut cmd.inputs) {
            let body = match source {
                HereInput::HereString(text) => text,
                HereInput::Document { quoted } => {
                    let r = &cmd.redirects[i];
                    let body = self.heredoc(s, &r.target, r.operator.ends_with('-'), quoted);
                    if quoted {
                        body
                    } else {
                        self.expand_heredoc(&body, cmd, depth)
                    }
                }
            };
            if Some(i) == stdin {
                input = Some(body);
            }
        }
        input
    }

    fn heredoc(&mut self, s: &mut &str, delimiter: &str, strip_tabs: bool, quoted: bool) -> String {
        let mut body = String::new();
        let mut line_start = 0;
        while !s.is_empty() {
            let (line, rest) = s.split_once('\n').unwrap_or((s, ""));
            *s = rest;
            let line = line.strip_suffix('\r').unwrap_or(line);
            let line = if strip_tabs && body.len() == line_start {
                line.trim_start_matches('\t')
            } else {
                line
            };
            body.push_str(line);
            // Bash joins unquoted backslash-newline pairs before delimiter matching.
            if !quoted && line.bytes().rev().take_while(|&c| c == b'\\').count() % 2 == 1 {
                body.pop();
                continue;
            }
            if &body[line_start..] == delimiter {
                body.truncate(line_start);
                return body;
            }
            body.push('\n');
            line_start = body.len();
        }
        self.error.get_or_insert("unterminated heredoc");
        body
    }

    fn expand_heredoc(&mut self, mut body: &str, cmd: &mut Command, depth: usize) -> String {
        let mut text = String::new();
        while !body.is_empty() {
            if let Some(rest) = body.strip_prefix("$$") {
                text.push_str("$$");
                body = rest;
            } else if body.starts_with("$(") || body.starts_with('`') {
                self.expansion(&mut body, depth + 1, cmd);
                text.push_str("${_}");
            } else {
                if body.starts_with('\\') && body[1..].starts_with(['$', '`', '\\']) {
                    body = &body[1..];
                }
                text.push(take_char(&mut body));
            }
        }
        text
    }

    fn expansion(&mut self, s: &mut &str, depth: usize, cmd: &mut Command) {
        if s.starts_with("$((")
            && matches!(self.dialect, ShellDialect::Bash | ShellDialect::Unknown)
        {
            self.arithmetic(s, depth, cmd);
            return;
        }
        let mut children = if let Some(rest) = s.strip_prefix("$(") {
            *s = rest;
            self.list(s, Some(')'), depth)
        } else if let Some((mut script, rest)) = s[1..].split_once('`') {
            *s = rest;
            self.list(&mut script, None, depth)
        } else {
            self.error.get_or_insert("unclosed command substitution");
            *s = "";
            return;
        };
        // The consuming command can succeed even if its substitution failed.
        mask_status(&mut children);
        tag_relation(&mut children, ExecutionRelation::Expansion);
        cmd.children.extend(children);
    }

    fn arithmetic(&mut self, s: &mut &str, depth: usize, cmd: &mut Command) {
        if depth > MAX_GROUP_DEPTH {
            self.error
                .get_or_insert("arithmetic nesting limit exceeded");
            *s = "";
            return;
        }
        let subshell_start = &s[2..];
        let saved_children = cmd.children.len();
        *s = &s[3..];
        let mut parens = 0;
        let mut quote = None;
        while !s.is_empty() {
            if quote.is_none() && parens == 0 && s.starts_with("))") {
                *s = &s[2..];
                return;
            }
            // Bash performs substitutions even inside single quotes in arithmetic.
            if s.starts_with("$(") || s.starts_with('`') {
                self.expansion(s, depth + 1, cmd);
                continue;
            }
            match take_char(s) {
                '\\' if !s.is_empty() => {
                    take_char(s);
                }
                c if quote == Some(c) => quote = None,
                _ if quote.is_some() => {}
                c @ ('\'' | '"') => quote = Some(c),
                '(' => parens += 1,
                ')' if parens > 0 => parens -= 1,
                ')' => {
                    // A lone ')' closes a subshell inside $(...), not arithmetic.
                    cmd.children.truncate(saved_children);
                    *s = subshell_start;
                    let mut children = self.list(s, Some(')'), depth);
                    mask_status(&mut children);
                    tag_relation(&mut children, ExecutionRelation::Expansion);
                    cmd.children.extend(children);
                    return;
                }
                _ => {}
            }
        }
        self.error.get_or_insert("unclosed arithmetic expansion");
    }

    fn word(&mut self, s: &mut &str, end: Option<char>, depth: usize, cmd: &mut Command) -> Word {
        let mut value = String::new();
        let mut expansions = Vec::new();
        let mut dynamic = false;
        let mut may_split = false;
        let mut quote = None;
        let mut windows = false;
        let mut braces = 0usize;
        while let Some(c) = s.chars().next() {
            if quote.is_none() {
                if " \t\r\n;&|<>()".contains(c) || (cmd.file_call && c == ',') {
                    break;
                }
                if self.dialect == ShellDialect::PowerShell
                    && (s.starts_with("@'") || s.starts_with("@\""))
                {
                    self.error
                        .get_or_insert("unsupported PowerShell here-string");
                }
                if c == '$' && matches!(self.dialect, ShellDialect::Bash | ShellDialect::Unknown) {
                    // The second dollar in Bash's PID parameter cannot start a quote.
                    if let Some(rest) = s.strip_prefix("$$") {
                        dynamic = true;
                        may_split = true;
                        value.push_str("$$");
                        *s = rest;
                        continue;
                    }
                    if s.starts_with("$'") {
                        match ansi_c_quote(s) {
                            Ok(text) => value.push_str(&text),
                            Err(reason) => {
                                self.error.get_or_insert(reason);
                            }
                        }
                        continue;
                    }
                }
                // A compact PowerShell block can touch both the alias and its last argument.
                match c {
                    '{' if value == "%"
                        || value.eq_ignore_ascii_case("foreach-object")
                        || value.eq_ignore_ascii_case("foreach") =>
                    {
                        break
                    }
                    '{' => {
                        if !value.ends_with('$') && is_brace_expansion(s) {
                            dynamic = true;
                            may_split = true;
                        }
                        braces += 1;
                    }
                    '}' if end == Some('}') && braces == 0 => break,
                    '}' => braces = braces.saturating_sub(1),
                    _ => {}
                }
            }
            if quote == Some('\'')
                && self.dialect == ShellDialect::PowerShell
                && s.starts_with("''")
            {
                value.push('\'');
                *s = &s[2..];
            } else if quote == Some(c) {
                quote = None;
                *s = &s[1..];
            } else if quote.is_none() && matches!(c, '\'' | '"') {
                quote = Some(c);
                *s = &s[1..];
            } else if quote == Some('\'') {
                value.push(take_char(s));
            } else if let Some(rest) = continuation(s) {
                *s = rest;
            } else if s.starts_with("$(")
                || c == '`'
                    && (value.is_empty() || quote.is_some() || !cmd.words.is_empty())
                    && s[1..].contains('`')
            {
                let start = *s;
                let inputs_before = self.here_inputs;
                self.expansion(s, depth + 1, cmd);
                let offset = value.len();
                if self.here_inputs == inputs_before {
                    value.push_str(&start[..start.len() - s.len()]);
                } else {
                    value.push_str("$(...)");
                }
                expansions.push(offset..value.len());
                dynamic = true;
                if quote.is_none() {
                    may_split = true;
                }
            } else if matches!(c, '\\' | '`') {
                if c == '\\' {
                    if !windows {
                        windows = windows_path(&value, s);
                    }
                    if windows || quote.is_some() && !s[1..].starts_with(['$', '`', '"', '\\']) {
                        value.push(take_char(s));
                        continue;
                    }
                }
                *s = &s[1..];
                if s.is_empty() {
                    self.error.get_or_insert("dangling shell escape");
                    break;
                }
                value.push(take_char(s));
            } else {
                // Double quotes suppress globbing and IFS word-splitting for scalar variables,
                // EXCEPT `"$@"` / `"${@}"` / `"${arr[@]}"` which still expand into multiple argv
                // elements. Unquoted `$VAR` / `${VAR}` always perform word splitting.
                let unquoted_glob = quote.is_none() && matches!(c, '*' | '?' | '[');
                let param_exp = c == '$'
                    && s.as_bytes()
                        .get(1)
                        .is_some_and(|b| b.is_ascii_alphanumeric() || b"_{@*#?$!-".contains(b));
                dynamic |= unquoted_glob || param_exp;
                if param_exp
                    && (quote.is_none()
                        || (quote == Some('"') && (s.starts_with("$@") || quoted_brace_has_at(s))))
                {
                    may_split = true;
                }
                value.push(take_char(s));
            }
        }
        if quote.is_some() {
            self.error.get_or_insert("unclosed shell quote");
        }
        Word {
            text: value,
            expansions,
            dynamic,
            may_split,
        }
    }

    fn emit(
        &mut self,
        mut cmd: Command,
        stdin: Option<String>,
        after: Option<Connector>,
        depth: usize,
        out: &mut Vec<CommandSegment>,
    ) -> bool {
        let negated = cmd.words.first().is_some_and(|w| w.text == "!");
        let unwrapped = self.unwrap(cmd.words, depth);
        let program = unwrapped.program;
        let has_explicit_path = unwrapped.has_explicit_path;
        let program_dynamic = unwrapped.program_dynamic;
        let wrapper_dynamic = unwrapped.wrapper_dynamic;
        let wrapper_unproved_exec = unwrapped.wrapper_unproved_exec;
        let replaces_current_shell = unwrapped.replaces_current_shell;
        let wrapper_changes_dir = unwrapped.wrapper_changes_dir;
        let env_overrides_test_options = unwrapped.env_overrides_test_options;
        self.test_env_override |= env_overrides_test_options;
        let redirect_count = cmd.targets.len();
        let words = unwrapped.words;
        let targets_incomplete = !write_targets(&program, &words, &mut cmd.targets);
        let literal_glob_args: Vec<usize> = words
            .iter()
            .enumerate()
            .filter_map(|(i, w)| (!w.dynamic && w.text.contains(['*', '?', '['])).then_some(i))
            .collect();
        let dynamic_args: Vec<usize> = words
            .iter()
            .enumerate()
            .filter_map(|(i, w)| w.dynamic.then_some(i))
            .collect();
        let multi_word_args: Vec<usize> = words
            .iter()
            .enumerate()
            .filter_map(|(i, w)| w.may_split.then_some(i))
            .collect();
        let args: Vec<String> = match program.as_str() {
            "bash" | "sh" | "dash" | "zsh" | "pwsh" | "powershell" | "cmd" => {
                words.into_iter().map(Word::script).collect()
            }
            _ => words.into_iter().map(|w| w.text).collect(),
        };
        let halts_this_level = replaces_current_shell
            || cmd.halts_current_shell
            || halts_current_shell(&program, &args, &dynamic_args);
        if matches!(program.as_str(), "export" | "declare" | "typeset" | "local") {
            for arg in &args {
                let key = arg
                    .split_once('=')
                    .map_or(arg.as_str(), |(k, _)| k)
                    .trim_end_matches('+');
                if key.eq_ignore_ascii_case("PYTEST_ADDOPTS")
                    || key.eq_ignore_ascii_case("PYTEST_PLUGINS")
                {
                    self.test_env_override = true;
                }
                if key.eq_ignore_ascii_case("CDPATH") {
                    self.dir_env_override = true;
                }
            }
        } else if program.is_empty() {
            // Bare shell assignment segment (`PYTEST_ADDOPTS+=--collect-only; pytest -q`).
            if env_overrides_test_options {
                self.test_env_override = true;
            }
            if wrapper_changes_dir {
                self.dir_env_override = true;
            }
        }
        let has_unverified_expansion = cmd.children.iter().any(|child| {
            child.relation == ExecutionRelation::Expansion
                && (unknown_side_effects(child)
                    || inline_script(child)
                    || !child.write_targets.is_empty())
        });

        let start = out.len();
        if program == "apply_patch" {
            if let Some(body) = &stdin {
                let patch = crate::patch::parse_patch_body(body);
                cmd.targets
                    .extend(patch.paths.into_iter().map(|path| (path, false)));
                if !patch.parse_ok {
                    self.error.get_or_insert("invalid apply_patch body");
                }
            }
        }
        match shell_script(&program, &args, &dynamic_args, &multi_word_args, stdin) {
            Err(reason) => {
                self.error.get_or_insert(reason);
            }
            Ok(Some(_)) if self.shell_depth == MAX_SHELL_DEPTH => {
                self.error.get_or_insert("nested shell depth exceeds 4");
            }
            Ok(Some(ShellScript {
                script,
                unproved_exec,
                ambiguous_boundary,
            })) => {
                if ambiguous_boundary {
                    self.error.get_or_insert("uncertain shell script boundary");
                }
                let outer = self.dialect;
                self.dialect = ShellDialect::from_program(&program);
                self.shell_depth += 1;
                self.nested_group_counter += 1;
                let group_id = self.nested_group_counter;
                let mut nested = self.list(&mut script.as_str(), None, depth + 1);
                tag_relation(&mut nested, ExecutionRelation::NestedSequential);
                if unproved_exec {
                    mask_status(&mut nested);
                }
                for seg in &mut nested {
                    seg.nested_group.get_or_insert(group_id);
                    if wrapper_changes_dir {
                        seg.wrapper_changes_dir = true;
                        seg.outer_redirects = None;
                    }
                    if env_overrides_test_options {
                        seg.env_overrides_test_options = true;
                    }
                    if wrapper_dynamic || unproved_exec {
                        seg.wrapper_dynamic = true;
                    }
                    if wrapper_unproved_exec || unproved_exec {
                        seg.wrapper_unproved_exec = true;
                    }
                    if has_unverified_expansion {
                        seg.has_unverified_expansion = true;
                    }
                }
                out.extend(nested);
                self.shell_depth -= 1;
                self.dialect = outer;
            }
            Ok(None) => {}
        }
        if program.is_empty() {
            out.append(&mut cmd.children);
        }
        if start < out.len() {
            out[start].redirections.extend(cmd.redirects);
            if after.is_some() {
                out.last_mut().unwrap().connector_after = after;
            }
        } else if !program.is_empty() || !cmd.redirects.is_empty() {
            out.push(CommandSegment {
                program,
                args,
                raw_tokens: cmd.raw,
                connector_after: after,
                redirections: cmd.redirects,
                write_targets: Vec::new(),
                target_hints: Vec::new(),
                literal_glob_args,
                dynamic_args,
                multi_word_args,
                has_explicit_path,
                program_dynamic,
                wrapper_dynamic,
                wrapper_unproved_exec,
                wrapper_changes_dir,
                outer_redirects: None,
                env_overrides_test_options,
                has_unverified_expansion,
                nested_group: None,
                targets_incomplete,
                relation: ExecutionRelation::Sequential,
                is_nested: depth != 0,
                status_attributable: true,
            });
        }
        if let Some(segment) = out.get_mut(start) {
            if wrapper_changes_dir && redirect_count > 0 {
                let first = segment.write_targets.len();
                segment.outer_redirects = Some(first..first + redirect_count);
            }
            for (path, dynamic) in cmd.targets {
                if let Some(class) = TargetClass::special(&path, self.dialect, dynamic) {
                    segment
                        .target_hints
                        .resize(segment.write_targets.len(), None);
                    segment.target_hints.push(Some(class));
                }
                segment.write_targets.push(path);
            }
        }
        out.extend(cmd.children);
        if negated {
            mask_status(&mut out[start..]);
        }
        halts_this_level
    }

    fn unwrap(&mut self, words: Vec<Word>, depth: usize) -> UnwrappedCommand {
        let mut words = std::collections::VecDeque::from(words);
        let mut wrapper_changes_dir = false;
        let mut env_overrides_test_options = false;
        let mut wrapper_dynamic = false;
        let mut wrapper_unproved_exec = false;
        let mut replaces_current_shell = false;
        while let Some(word) = words.pop_front() {
            if let Some((raw_k, _)) = word.text.split_once('=') {
                let k = raw_k.trim_end_matches('+');
                if !k.is_empty() && k.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_') {
                    if k.eq_ignore_ascii_case("CDPATH") {
                        self.dir_env_override = true;
                        wrapper_changes_dir = true;
                    }
                    if k.eq_ignore_ascii_case("PYTEST_ADDOPTS")
                        || k.eq_ignore_ascii_case("PYTEST_PLUGINS")
                    {
                        env_overrides_test_options = true;
                    }
                    continue;
                }
            }
            let explicit_path = word.text.contains(['/', '\\']);
            let word_dynamic = word.dynamic;
            let name = basename(&word.text);
            if name == "timeout" && words.front().is_some_and(|a| a.text.starts_with('/')) {
                // Windows `timeout /t 5` waits rather than wrapping another command.
                return UnwrappedCommand {
                    program: name,
                    has_explicit_path: explicit_path,
                    program_dynamic: word_dynamic,
                    wrapper_dynamic,
                    wrapper_unproved_exec,
                    replaces_current_shell,
                    wrapper_changes_dir,
                    env_overrides_test_options,
                    words: words.into(),
                };
            }
            let (value_flags, short_value_chars): (&[&str], &[char]) = match name.as_str() {
                "sudo" => (
                    &[
                        "-u", "-g", "-p", "-C", "-h", "-D", "-T", "--user", "--group", "--prompt",
                        "--host", "--chdir",
                    ],
                    &[],
                ),
                "env" => (&["-u", "--unset", "-C", "--chdir"], &[]),
                "exec" => (&["-a"], &[]),
                "time" => (&["-f", "-o", "--format", "--output"], &[]),
                "xargs" => (
                    &[
                        "-n",
                        "-I",
                        "-L",
                        "-P",
                        "-s",
                        "-d",
                        "-E",
                        "-a",
                        "--max-args",
                        "--replace",
                        "--max-procs",
                    ],
                    &[],
                ),
                "timeout" => (&["-k", "--kill-after", "-s", "--signal"], &['k', 's']),
                "nice" => (&["-n", "--adjustment"], &['n']),
                "stdbuf" => (
                    &["-i", "--input", "-o", "--output", "-e", "--error"],
                    &['i', 'o', 'e'],
                ),
                "command" | "builtin" | "nohup" => (&[], &[]),
                "do" | "then" | "else" | "if" | "!" => continue,
                _ => {
                    return UnwrappedCommand {
                        program: name,
                        has_explicit_path: explicit_path,
                        program_dynamic: word_dynamic,
                        wrapper_dynamic,
                        wrapper_unproved_exec,
                        replaces_current_shell,
                        wrapper_changes_dir,
                        env_overrides_test_options,
                        words: words.into(),
                    };
                }
            };
            wrapper_dynamic |= word_dynamic;
            if name == "xargs" {
                // `xargs` can run 0 times (e.g. `-r` or empty stdin on BSD/macOS) or inject
                // stdin arguments into the target; still unwrap for dangerous-command detection,
                // but never allow it to prove a test executed.
                wrapper_unproved_exec = true;
            }
            let mut terminating_flag = None;
            let mut missing_value = false;
            while words.front().is_some_and(|a| a.text.starts_with('-')) {
                let flag_word = words.pop_front().unwrap();
                wrapper_dynamic |= flag_word.dynamic;
                let flag = flag_word.script();
                if flag == "--" {
                    break;
                }
                if matches!(flag.as_str(), "--help" | "--version")
                    || (name == "sudo" && flag == "-V")
                {
                    terminating_flag = Some(flag);
                    break;
                }
                // `command -v` / `command -V` (including bundled `-pv`/`-pV`) only query PATH
                // and NEVER execute the target command.
                if name == "command"
                    && !flag.starts_with("--")
                    && flag[1..].chars().any(|c| matches!(c, 'v' | 'V'))
                {
                    terminating_flag = Some(flag);
                    break;
                }
                if (name == "env"
                    && (matches!(flag.as_str(), "-C" | "--chdir")
                        || flag.starts_with("--chdir=")
                        || flag.starts_with("-C")))
                    || (name == "sudo"
                        && (matches!(flag.as_str(), "-D" | "--chdir")
                            || flag.starts_with("--chdir=")
                            || flag.starts_with("-D")))
                {
                    wrapper_changes_dir = true;
                }
                let split = flag
                    .strip_prefix("-S")
                    .or_else(|| flag.strip_prefix("--split-string="));
                if name == "env" && (split.is_some() || flag == "--split-string") {
                    // env -S splits its value into more argv entries, possibly including the program.
                    let split = match split {
                        Some(s) if !s.is_empty() => s.to_owned(),
                        _ => words.pop_front().unwrap_or_default().script(),
                    };
                    let mut rest = split.trim_start();
                    let mut extra = Command::default();
                    while !rest.is_empty() {
                        let before = rest.len();
                        let arg = self.word(&mut rest, None, depth, &mut extra);
                        if rest.len() == before || !extra.children.is_empty() {
                            self.error.get_or_insert("unsupported env split string");
                            break;
                        }
                        extra.words.push(arg);
                        rest = rest.trim_start();
                    }
                    for arg in extra.words.into_iter().rev() {
                        words.push_front(arg);
                    }
                } else if value_flags.contains(&flag.as_str()) {
                    let Some(val) = words.pop_front() else {
                        missing_value = true;
                        break;
                    };
                    wrapper_dynamic |= val.dynamic;
                } else if !short_value_chars.is_empty() && !flag.starts_with("--") && flag.len() > 2
                {
                    // Handle combined short flags like `timeout -vk 2s` or `timeout -vk2s`.
                    let mut chars = flag[1..].chars().peekable();
                    while let Some(c) = chars.next() {
                        if short_value_chars.contains(&c) {
                            if chars.peek().is_none() {
                                let Some(val) = words.pop_front() else {
                                    missing_value = true;
                                    break;
                                };
                                wrapper_dynamic |= val.dynamic;
                            }
                            break;
                        }
                    }
                    if missing_value {
                        break;
                    }
                }
            }
            if let Some(flag) = terminating_flag {
                // Wrapper exits after printing help/version or querying PATH (`command -v`);
                // do not fabricate inner execution.
                let mut rest_words = Vec::with_capacity(words.len() + 1);
                rest_words.push(Word {
                    text: flag,
                    ..Word::default()
                });
                if name == "command" {
                    rest_words.extend(words);
                }
                return UnwrappedCommand {
                    program: name,
                    has_explicit_path: explicit_path,
                    program_dynamic: word_dynamic,
                    wrapper_dynamic,
                    wrapper_unproved_exec,
                    replaces_current_shell,
                    wrapper_changes_dir,
                    env_overrides_test_options,
                    words: rest_words,
                };
            }
            if missing_value {
                return UnwrappedCommand {
                    program: name,
                    has_explicit_path: explicit_path,
                    program_dynamic: word_dynamic,
                    wrapper_dynamic,
                    wrapper_unproved_exec,
                    replaces_current_shell,
                    wrapper_changes_dir,
                    env_overrides_test_options,
                    words: Vec::new(),
                };
            }
            if name == "exec" && !words.is_empty() {
                // `exec <cmd>` replaces the current shell process even when preceded by
                // `FOO=1`, redirections (`2>/dev/null`), or wrapping `bash -c ...`, so no
                // subsequent command in this shell list can execute.
                replaces_current_shell = true;
            }
            if name == "timeout" {
                let Some(duration) = words.pop_front() else {
                    return UnwrappedCommand {
                        program: name,
                        has_explicit_path: explicit_path,
                        program_dynamic: word_dynamic,
                        wrapper_dynamic,
                        wrapper_unproved_exec,
                        replaces_current_shell,
                        wrapper_changes_dir,
                        env_overrides_test_options,
                        words: Vec::new(),
                    };
                };
                wrapper_dynamic |= duration.dynamic;
            }
            if matches!(name.as_str(), "timeout" | "nice" | "stdbuf") && words.is_empty() {
                return UnwrappedCommand {
                    program: name,
                    has_explicit_path: explicit_path,
                    program_dynamic: word_dynamic,
                    wrapper_dynamic,
                    wrapper_unproved_exec,
                    replaces_current_shell,
                    wrapper_changes_dir,
                    env_overrides_test_options,
                    words: Vec::new(),
                };
            }
        }
        UnwrappedCommand {
            program: String::new(),
            has_explicit_path: false,
            program_dynamic: false,
            wrapper_dynamic,
            wrapper_unproved_exec,
            replaces_current_shell,
            wrapper_changes_dir,
            env_overrides_test_options,
            words: Vec::new(),
        }
    }
}

struct UnwrappedCommand {
    program: String,
    has_explicit_path: bool,
    program_dynamic: bool,
    wrapper_dynamic: bool,
    wrapper_unproved_exec: bool,
    replaces_current_shell: bool,
    wrapper_changes_dir: bool,
    env_overrides_test_options: bool,
    words: Vec<Word>,
}

pub(crate) fn basename(word: &str) -> String {
    let mut name = word
        .rsplit(['/', '\\'])
        .next()
        .unwrap()
        .to_ascii_lowercase();
    if name.ends_with(".exe") || name.ends_with(".cmd") {
        name.truncate(name.len() - 4);
    }
    name
}

fn is_brace_expansion(s: &str) -> bool {
    let mut depth = 0usize;
    let mut quote = None;
    let mut has_comma_or_range = false;
    let bytes = s.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        let b = bytes[i];
        if quote.is_none() && b" \t\r\n;&|<>()".contains(&b) {
            return false;
        }
        if b == b'\\' && quote != Some(b'\'') {
            i += 2;
            continue;
        }
        if quote == Some(b) {
            quote = None;
            i += 1;
            continue;
        }
        if quote.is_none() && (b == b'\'' || b == b'"') {
            quote = Some(b);
            i += 1;
            continue;
        }
        if quote.is_none() {
            match b {
                b'{' => depth += 1,
                b'}' => {
                    if depth == 0 {
                        return false;
                    }
                    depth -= 1;
                    if depth == 0 {
                        return has_comma_or_range;
                    }
                }
                b',' if depth == 1 => has_comma_or_range = true,
                b'.' if depth == 1 && bytes.get(i + 1) == Some(&b'.') => {
                    has_comma_or_range = true;
                }
                _ => {}
            }
        }
        i += 1;
    }
    false
}

fn quoted_brace_has_at(s: &str) -> bool {
    let Some(rest) = s.strip_prefix("${") else {
        return false;
    };
    let mut depth = 1usize;
    let mut bytes = rest.bytes();
    while let Some(b) = bytes.next() {
        match b {
            b'\\' => {
                let _ = bytes.next();
            }
            b'{' => depth += 1,
            b'}' => {
                depth -= 1;
                if depth == 0 {
                    return false;
                }
            }
            b'@' => return true,
            _ => {}
        }
    }
    false
}

struct ShellScript {
    script: String,
    ambiguous_boundary: bool,
    /// True when outer shell execution options were dynamic or could split across argv
    /// boundaries (`bash -eo "$OPT" -c ...`, `bash --rcfile $RC -c ...`), so the inner script
    /// MUST still be parsed for dangerous operations (e.g. `uv publish`) while NEVER earning
    /// test credentials.
    unproved_exec: bool,
}

// Only -c's next argument is shell source. Later POSIX arguments are $0, $1, ...
fn shell_script(
    program: &str,
    args: &[String],
    dynamic_args: &[usize],
    multi_word_args: &[usize],
    stdin: Option<String>,
) -> Result<Option<ShellScript>, &'static str> {
    let missing = "missing shell command";
    if matches!(program, "bash" | "sh" | "zsh" | "dash") {
        let is_dyn = |idx: usize| dynamic_args.contains(&idx);
        let is_multi = |idx: usize| multi_word_args.contains(&idx);
        let mut saw_c = false;
        let mut read_stdin = false;
        let mut noexec = false;
        let mut unproved_exec = false;
        let mut ambiguous_boundary = false;
        let mut idx = 0;
        // Bash accepts options after -c. Only the first script operand is source,
        // and later words are positional arguments, even when dynamic.
        while let Some(arg) = args.get(idx).map(String::as_str) {
            if matches!(arg, "--" | "-") {
                idx += 1;
                break;
            }
            let dynamic = is_dyn(idx) || is_multi(idx);
            if dynamic {
                unproved_exec = true;
                if saw_c && !arg.starts_with(['-', '+']) {
                    // A leading expansion can supply another option before the script.
                    if !arg.starts_with(['$', '`', '*', '?', '[', '{'])
                        || idx + 1 == args.len()
                        || arg.contains([' ', ';', '&', '|', '\n'])
                    {
                        break;
                    }
                    // Preserve the next possible script for operation matching, but
                    // never claim the expansion could only have been an option.
                    ambiguous_boundary = true;
                }
                if let Some(short) = arg.strip_prefix('-').filter(|a| !a.starts_with('-')) {
                    let prefix = short.split(['$', '`', '*', '?', '[', '{']).next().unwrap();
                    saw_c |= prefix.contains('c');
                    read_stdin |= prefix.contains('s');
                }
                idx += 1;
                continue;
            }
            if matches!(arg, "--help" | "--version") {
                return Ok(None);
            }
            if arg == "--noexec" {
                noexec = true;
                idx += 1;
                continue;
            }
            if matches!(arg, "--rcfile" | "--init-file") {
                idx += 1;
                if idx < args.len() {
                    unproved_exec |= is_dyn(idx) || is_multi(idx);
                    idx += 1;
                }
                continue;
            }
            if arg.starts_with("--") {
                idx += 1;
                continue;
            }
            let enable = arg.starts_with('-');
            if !enable && (!arg.starts_with('+') || arg.starts_with("++") || arg == "+") {
                break;
            }
            idx += 1;
            for ch in arg[1..].chars() {
                match ch {
                    'c' if enable => saw_c = true,
                    's' if enable => read_stdin = true,
                    'n' => noexec = enable,
                    'o' | 'O' if idx < args.len() => {
                        if is_dyn(idx) || is_multi(idx) {
                            unproved_exec = true;
                        } else if args[idx].starts_with(['-', '+']) {
                            break;
                        } else if ch == 'o' && args[idx] == "noexec" {
                            noexec = enable;
                        }
                        idx += 1;
                    }
                    _ => {}
                }
            }
        }
        let script = if saw_c {
            unproved_exec |= is_dyn(idx) || is_multi(idx);
            Some(args.get(idx).ok_or(missing)?.clone())
        } else if read_stdin || idx == args.len() {
            stdin
        } else {
            None
        };
        if noexec && !unproved_exec {
            return Ok(None);
        }
        return Ok(script.map(|script| ShellScript {
            script,
            unproved_exec,
            ambiguous_boundary,
        }));
    }
    let mut args = args.iter().map(String::as_str);
    while let Some(arg) = args.next() {
        let first = match program {
            "pwsh" | "powershell" => {
                if !arg.eq_ignore_ascii_case("-c") && !arg.eq_ignore_ascii_case("-command") {
                    continue;
                }
                args.next().ok_or(missing)?
            }
            "cmd" => {
                let Some(attached) = arg.strip_prefix("/c").or_else(|| arg.strip_prefix("/C"))
                else {
                    continue;
                };
                if attached.is_empty() {
                    args.next().ok_or(missing)?
                } else {
                    attached
                }
            }
            _ => break,
        };
        let mut script = first.to_owned();
        for arg in args {
            script.push(' ');
            if arg.is_empty()
                || arg.contains([' ', '\t', '\n', '\'', '"', ';', '|', '&', '<', '>', '#'])
            {
                script.push('\'');
                script.push_str(&arg.replace('\'', "'\\''"));
                script.push('\'');
            } else {
                script.push_str(arg);
            }
        }
        return Ok(Some(ShellScript {
            script,
            unproved_exec: false,
            ambiguous_boundary: false,
        }));
    }
    Ok(None)
}

fn file_method(name: &str) -> bool {
    name.eq_ignore_ascii_case("[io.file]::writealltext")
        || name.eq_ignore_ascii_case("[system.io.file]::writealltext")
}

/// Returns true only when all write targets of a known write primitive were
/// completely understood without missing option values or unsupported flag forms.
fn write_targets(program: &str, args: &[Word], out: &mut Vec<(String, bool)>) -> bool {
    match program {
        "sed" => {
            sed_targets(args, out);
            true
        }
        "dd" => {
            let mut complete = true;
            for a in args {
                if let Some(path) = a.text.strip_prefix("of=") {
                    if path.is_empty() {
                        complete = false;
                    } else {
                        out.push((path.to_owned(), a.dynamic));
                    }
                } else if a.dynamic && !a.text.starts_with("if=") {
                    complete = false;
                }
            }
            complete
        }
        "cp" | "mv" | "rm" | "unlink" | "tee" | "truncate" => {
            let mut args = args.iter();
            let mut operands = Vec::new();
            let mut target_dir = None;
            let mut complete = true;
            while let Some(arg) = args.next() {
                if arg.text == "--" {
                    operands.extend(args);
                    break;
                }
                if matches!(program, "mv" | "cp") {
                    if matches!(arg.text.as_str(), "-t" | "--target-directory") {
                        match args.next() {
                            Some(dir) => target_dir = Some(dir.target()),
                            None => complete = false,
                        }
                        continue;
                    }
                    if let Some(dir) = arg
                        .text
                        .strip_prefix("-t")
                        .or_else(|| arg.text.strip_prefix("--target-directory="))
                    {
                        if dir.is_empty() {
                            complete = false;
                        } else {
                            target_dir = Some((dir.to_owned(), arg.dynamic));
                        }
                        continue;
                    }
                    if matches!(arg.text.as_str(), "-S" | "--suffix") {
                        if args.next().is_none() {
                            complete = false;
                        }
                        continue;
                    }
                    if arg.text.starts_with('-')
                        && !arg.text.starts_with("--")
                        && arg.text.len() > 2
                    {
                        // Handle combined short flags like `cp -rt src ...` or `cp -rtdest ...`.
                        let flags = &arg.text[1..];
                        let mut handled = false;
                        for (idx, ch) in flags.char_indices() {
                            match ch {
                                't' => {
                                    let rest = &flags[idx + ch.len_utf8()..];
                                    if rest.is_empty() {
                                        match args.next() {
                                            Some(dir) => target_dir = Some(dir.target()),
                                            None => complete = false,
                                        }
                                    } else {
                                        target_dir = Some((rest.to_owned(), arg.dynamic));
                                    }
                                    handled = true;
                                    break;
                                }
                                'S' => {
                                    let rest = &flags[idx + ch.len_utf8()..];
                                    if rest.is_empty() && args.next().is_none() {
                                        complete = false;
                                    }
                                    handled = true;
                                    break;
                                }
                                _ => {}
                            }
                        }
                        if handled {
                            continue;
                        }
                    }
                }
                if program == "truncate"
                    && matches!(arg.text.as_str(), "-s" | "--size" | "-r" | "--reference")
                {
                    if args.next().is_none() {
                        complete = false;
                    }
                } else if !arg.text.starts_with('-') || arg.text == "-" {
                    operands.push(arg);
                }
            }
            if program != "cp" {
                out.extend(operands.into_iter().map(Word::target));
            } else if target_dir.is_none() {
                if operands.len() < 2 {
                    complete = false;
                } else {
                    out.extend(operands.last().map(|word| word.target()));
                }
            }
            out.extend(target_dir);
            complete
        }
        name if file_method(name) => {
            if let Some(first) = args.first() {
                out.push(first.target());
                true
            } else {
                false
            }
        }
        _ => powershell_targets(program, args, out),
    }
}

fn sed_targets(args: &[Word], out: &mut Vec<(String, bool)>) {
    let mut inplace = false;
    let mut script = false;
    let mut operands = Vec::new();
    let mut iter = args.iter().peekable();
    while let Some(arg) = iter.next() {
        match arg.text.as_str() {
            "--" => {
                operands.extend(iter);
                break;
            }
            "-i" => {
                inplace = true;
                if iter
                    .peek()
                    .is_some_and(|a| a.text.is_empty() || a.text == ".bak")
                {
                    iter.next();
                }
            }
            "-e" | "-f" | "--expression" | "--file" => {
                script = true;
                iter.next();
            }
            s if s.starts_with("-e")
                || s.starts_with("-f")
                || s.starts_with("--expression=")
                || s.starts_with("--file=") =>
            {
                script = true
            }
            s if s.starts_with("--in-place")
                || s.starts_with("-i")
                || s.starts_with('-') && !s.starts_with("--") && s.ends_with('i') =>
            {
                inplace = true
            }
            s if !s.starts_with('-') => operands.push(arg),
            _ => {}
        }
    }
    if inplace {
        // Keep the sole operand in the abbreviated "sed -i path" form.
        let skip = usize::from(!script && operands.len() > 1);
        out.extend(operands.into_iter().skip(skip).map(Word::target));
    }
}

fn powershell_targets(program: &str, args: &[Word], out: &mut Vec<(String, bool)>) -> bool {
    let (copy, move_item, remove) = match program {
        "copy-item" | "cpi" => (true, false, false),
        "move-item" | "mi" | "rename-item" | "rni" => (false, true, false),
        "remove-item" | "ri" | "del" => (false, false, true),
        "set-content" | "sc" | "add-content" | "ac" | "out-file" | "new-item" | "ni"
        | "tee-object" | "clear-content" | "clc" => (false, false, false),
        _ => return true,
    };
    let mut paths = Vec::new();
    let mut dest = None;
    let mut positionals = Vec::new();
    let mut complete = true;
    let mut args = args.iter().map(|word| (word.text.as_str(), word.dynamic));
    while let Some((arg, dynamic)) = args.next() {
        if arg.starts_with('@') {
            complete = false;
            continue;
        }
        let Some(flag) = arg.strip_prefix('-') else {
            positionals.push((arg, dynamic));
            continue;
        };
        if dynamic {
            complete = false;
        }
        let (key, attached) = flag
            .split_once(':')
            .map_or((flag, None), |(k, v)| (k, Some(v)));
        let key = key.to_ascii_lowercase();
        let mut value = || attached.map(|v| (v, dynamic)).or_else(|| args.next());
        match key.as_str() {
            "path" | "pa" | "p" | "literalpath" | "lp" | "filepath" | "file" | "pspath" => {
                match value() {
                    Some(v) => paths.push(v),
                    None => complete = false,
                }
            }
            "destination" | "dest" | "d" | "newname" | "name" => match value() {
                Some(v) => dest = Some(v),
                None => complete = false,
            },
            "value" | "v" | "encoding" | "inputobject" | "itemtype" | "type" | "filter"
            | "erroraction" | "ea" | "variable" | "width" => {
                if value().is_none() {
                    complete = false;
                }
            }
            _ => {}
        }
    }
    let mut positionals = positionals.into_iter();
    if paths.is_empty() {
        paths.extend(positionals.next());
    }
    if remove {
        paths.extend(positionals);
    } else if copy || move_item {
        dest = dest.or_else(|| positionals.next());
    }
    let before = out.len();
    if !copy {
        out.extend(
            paths
                .into_iter()
                .map(|(path, dynamic)| (path.to_owned(), dynamic)),
        );
    }
    out.extend(dest.map(|(path, dynamic)| (path.to_owned(), dynamic)));
    complete && out.len() > before
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parsed(raw: &str) -> ParsedShell {
        let result = parse_shell(raw);
        assert!(result.parse_ok, "{raw}: {:?}", result.parse_error);
        result
    }

    fn check_targets(raw: &str, expected: &[&str]) {
        let result = parsed(raw);
        let targets: Vec<_> = result
            .segments
            .iter()
            .flat_map(|s| s.write_targets.iter().map(String::as_str))
            .collect();
        assert_eq!(targets, expected, "{raw}");
    }

    #[test]
    fn comments_escapes_and_basename_preserve_the_first_command() {
        for raw in [
            "# don't run this\n git push # don't",
            "g\\it push",
            "g`it push",
            "g\\\nit push",
            "g`\r\nit push",
            r#""C:\Program Files\git\GIT.EXE" push"#,
            "/bin/Git.CMD push",
        ] {
            let p = parsed(raw);
            assert_eq!(p.primary_signature, "shell:git:push", "{raw}");
            assert_eq!(p.segments[0].args, ["push"]);
        }
        assert!(parsed("# don't").segments.is_empty());
        assert_eq!(parsed("echo '# hi' a#b").segments[0].args, ["# hi", "a#b"]);
    }

    #[test]
    fn dialect_selects_quotes_and_the_powershell_call_operator() {
        use ShellDialect::*;
        for dialect in [Bash, Unknown] {
            let p = parse_shell_with_dialect(r"echo $'\x41' 'don''t'", dialect);
            assert_eq!(p.segments[0].args, ["A", "dont"]);
        }
        for dialect in [PowerShell, Cmd] {
            let p = parse_shell_with_dialect(r"echo $'\x41'", dialect);
            assert_eq!(p.segments[0].args, [r"$\x41"]);
        }
        let p = parse_shell_with_dialect("& 'pytest' 'don''t' && & 'echo' ok", PowerShell);
        assert!(p.parse_ok && !p.has_compound_or_semi);
        assert_eq!(p.segments.len(), 2);
        assert_eq!(p.segments[0].program, "pytest");
        assert_eq!(p.segments[0].args, ["don't"]);
        assert_eq!(p.segments[0].connector_after, Some(Connector::And));
        assert_eq!(p.segments[1].program, "echo");
        assert!(parse_shell_with_dialect("& pytest &", PowerShell).has_compound_or_semi);
        let p = parse_shell_with_dialect("echo $((Remove-Item .env))", PowerShell);
        assert!(p.parse_ok);
        assert_eq!(p.segments.last().unwrap().write_targets, [".env"]);
        check_targets(
            r#"pwsh -c "& 'rm' 'don''t'" && rm $'\x41'"#,
            &["don't", "A"],
        );
    }

    #[test]
    fn ansi_c_escapes_do_not_swallow_the_next_command() {
        for (raw, arg) in [
            (r"echo $'a\'b' && rm -rf . #'", "a'b"),
            (r"echo $'a\\' && rm -rf .", "a\\"),
            (r"echo $$'a\' && rm -rf . #'", r"$$a\"),
            (r"echo $$$'a\'b' && rm -rf . #'", "$$a'b"),
        ] {
            let p = parsed(raw);
            assert_eq!(p.segments.len(), 2, "{raw}");
            let echo = &p.segments[0];
            assert_eq!(echo.program, "echo");
            assert_eq!(echo.args, [arg]);
            assert_eq!(echo.connector_after, Some(Connector::And));
            let rm = &p.segments[1];
            assert_eq!(rm.program, "rm");
            assert_eq!(rm.args, ["-rf", "."]);
            assert_eq!(rm.write_targets, ["."]);
        }
    }

    #[test]
    fn ambiguous_ansi_c_control_escapes_fail_closed() {
        for raw in [
            r"echo $'\c\\'' && rm -rf . #'",
            r"echo $'\c\'' && rm -rf . #'",
            r"echo $'\c' && rm -rf . #'",
            r"echo $'\c\\' && rm -rf .",
            r"echo $'\c\'b' && rm -rf . #'",
        ] {
            let p = parse_shell(raw);
            assert!(!p.parse_ok, "{raw}");
            assert_eq!(
                p.parse_error.as_deref(),
                Some("ambiguous control escape in ANSI-C quote")
            );
        }
    }

    #[test]
    fn ansi_c_decodes_one_word_without_reinterpreting_its_contents() {
        for (raw, arg) in [
            (r"printf $'line1\nline2'", "line1\nline2"),
            (r"printf $'\cC\c?'", "\x03\x7f"),
            (r#"printf $'\'\"\\\?'"#, "'\"\\?"),
            (
                r"printf $'\a\b\e\E\f\n\r\t\v'",
                "\x07\x08\x1b\x1b\x0c\n\r\t\x0b",
            ),
            (
                r"printf pre$'\101\x42\u4e2d\U0001F600\cC'post",
                "preAB中😀\x03post",
            ),
            (r"printf $'\303\251\xc3\xa9'", "éé"),
            (r"printf $'\q;$(rm .env)'", r"\q;$(rm .env)"),
            (r#"printf "$'a\'b'""#, r"$'a\'b'"),
        ] {
            let p = parsed(raw);
            assert_eq!(p.segments.len(), 1, "{raw}");
            assert_eq!(p.segments[0].args, [arg], "{raw}");
            assert!(!p.has_compound_or_semi);
        }
        check_targets(r"$'\x72m' -f $'\056env'", &[".env"]);
    }

    #[test]
    fn invalid_ansi_c_strings_are_not_trusted() {
        for raw in [
            r"echo $'unfinished",
            r"echo $'escaped\'",
            r"echo $'\0'",
            r"echo $'\400'",
            r"echo $'\x00'",
            r"echo $'\u0000'",
            r"echo $'\c@'",
            r"echo $'\u12'",
            r"echo $'\u00gg'",
            r"echo $'\uD800'",
            r"echo $'\U00110000'",
            r"echo $'\Uffffffff'",
        ] {
            let p = parse_shell(raw);
            assert!(!p.parse_ok && p.parse_error.is_some(), "{raw}");
        }
    }

    #[test]
    fn lone_arithmetic_closer_reveals_a_subshell_in_command_substitution() {
        let p = parsed("echo $((rm -rf .); echo ok)");
        assert_eq!(p.segments.len(), 3);
        assert_eq!(p.segments[1].program, "rm");
        assert_eq!(p.segments[1].write_targets, ["."]);
        assert_eq!(p.segments[2].program, "echo");
        assert!(p.segments[1..]
            .iter()
            .all(|s| s.is_nested && !s.status_attributable));
        check_targets(
            "echo $(rm before) $((printf $(rm inside)); echo ok)",
            &["before", "inside"],
        );
    }

    #[test]
    fn arithmetic_operators_are_not_commands_or_redirects() {
        for raw in [
            "echo $((a > b))",
            "echo $((a > (b + (2 << 1)) && c))",
            r#"echo "x$((1 + $((a > b))))y""#,
        ] {
            let p = parsed(raw);
            assert_eq!(p.segments.len(), 1, "{raw}");
            assert_eq!(p.segments[0].program, "echo");
            assert!(p.segments[0].write_targets.is_empty());
            assert!(p.segments[0].redirections.is_empty());
            assert!(!p.has_compound_or_semi);
        }
        check_targets("echo $(( $(rm -rf .) ))", &["."]);
        check_targets("echo $(( '$(rm .env)' ))", &[".env"]);
        check_targets(r#"echo $(( 1 + "$(rm .env)" ))"#, &[".env"]);
        check_targets(
            "echo $((1 + $(echo $((3 > 2)); rm .env))) > out",
            &["out", ".env"],
        );
        check_targets("echo $((1 + \x60rm .env\x60))", &[".env"]);
        for raw in [
            "echo $((a > b)",
            "echo $(((a))",
            "echo $(( $(rm x)",
            &"$((".repeat(2000),
        ] {
            assert!(!parse_shell(raw).parse_ok, "{raw}");
        }
    }

    #[test]
    fn connectors_are_structural_and_flag_masked_failures() {
        use Connector::*;
        let p = parsed("a && b || c; d | e & f\ng");
        assert_eq!(
            p.segments
                .iter()
                .map(|s| s.connector_after)
                .collect::<Vec<_>>(),
            [
                Some(And),
                Some(Or),
                Some(Semi),
                Some(Pipe),
                Some(Amp),
                Some(Newline),
                None
            ]
        );
        for raw in [
            "pytest || true",
            "pytest; echo ok",
            "pytest\necho ok",
            "pytest\r\n# comment\r\n\r\necho ok",
            r"bash -c $'pytest\necho ok'",
            "pytest | tail -5",
            "pytest | tee out.log",
            "pytest &",
            "pytest & wait",
            "(pytest) || echo ok",
            "bash -c 'pytest; true'",
        ] {
            assert!(parsed(raw).has_compound_or_semi, "{raw}");
        }
        for raw in [
            "echo 'a; b || c'",
            "pytest # ; echo ok",
            "pytest && echo ok",
            "cd dir && pytest",
            "cd dir && pytest 2>&1",
            "pytest\n",
            "pytest\n# ok\n\n",
            "pytest \\\n -q",
            "echo \"a\nb\"",
            "printf $'a\nb'",
        ] {
            assert!(!parsed(raw).has_compound_or_semi, "{raw}");
        }
    }

    #[test]
    fn status_belongs_to_the_target_command_even_across_nested_lists() {
        for (raw, expected) in [
            ("cd dir && pytest", true),
            ("pytest && echo ok", true),
            ("pytest\n", true),
            ("pytest\n# comment\n", true),
            ("pytest \\\n -q", true),
            ("pytest\n\necho ok", false),
            ("pytest; echo ok", false),
            ("pytest || true", false),
            ("pytest | tail -5", false),
            ("pytest &", false),
            ("pytest & wait", false),
            ("(pytest) || echo ok", false),
            ("bash -c 'pytest; true'", false),
            (r"bash -c $'pytest\necho ok'", false),
            ("bash -c 'pytest &' && echo ok", false),
            ("echo $(pytest)", false),
            ("! pytest", false),
            ("! (pytest)", false),
            ("echo hello; (cd dir && pytest)", true),
            ("(cd dir && pytest)\n# comment\ntrue", false),
        ] {
            let p = parsed(raw);
            let test = p.segments.iter().find(|s| s.program == "pytest").unwrap();
            assert_eq!(test.status_attributable, expected, "{raw}");
        }
    }

    #[test]
    fn analysis_coverage_is_independent_of_status_attribution() {
        for raw in [
            "pytest | tail",
            "cat <<'EOF'\na > b\nEOF",
            "python -c 'print(1)'",
        ] {
            let coverage = parsed(raw).coverage();
            assert!(
                coverage.commands_complete && coverage.writes_complete,
                "{raw}"
            );
        }
        let partial = parse_shell("rm .env; echo 'bad").coverage();
        assert!(!partial.commands_complete && !partial.writes_complete);
    }

    #[test]
    fn padding_is_never_silently_truncated() {
        let p = parsed(&format!("{}git push", " ".repeat(9000)));
        assert_eq!(p.primary_signature, "shell:git:push");
        assert!(parsed(&"字".repeat(MAX_CHARS)).parse_ok);
        let long = parse_shell(&format!("{}git push", " ".repeat(MAX_CHARS)));
        assert!(!long.parse_ok);
        assert!(long.parse_error.unwrap().contains("65536"));
    }

    #[test]
    fn malformed_input_is_explicit_and_bounded() {
        for raw in [
            "echo 'oops",
            "echo \"oops",
            "(git push",
            "echo $(ls",
            "echo >",
            "x &&",
            "cmd /c",
            "sh -c",
            "a\0b",
            &"(".repeat(2000),
        ] {
            let p = parse_shell(raw);
            assert!(!p.parse_ok && p.parse_error.is_some(), "{raw}");
        }
        let p = parse_shell("rm .env; echo 'bad");
        assert_eq!(p.segments[0].write_targets, [".env"]);
        check_targets(r#"echo "C:\dir\" > .env"#, &[".env"]);
        check_targets(r#"Set-Content -Path "C:\dir\" -Value 'v'"#, &[r"C:\dir\"]);
    }

    #[test]
    fn groups_substitutions_and_quotes_do_not_leak_delimiters() {
        let p = parsed("(git push --force)");
        assert_eq!(p.primary_signature, "shell:git:push");
        assert!(p.segments[0].is_nested);
        for raw in [
            "{ cat x > .env; }",
            "echo $(cat x > .env)",
            "echo `cat x > .env`",
            r#"echo "$(cat "a b" > .env)""#,
            "echo $(echo $(rm .env))",
        ] {
            check_targets(raw, &[".env"]);
            assert!(parsed(raw).segments.last().unwrap().is_nested);
        }
        check_targets("echo '$(rm .env)'", &[]);
        check_targets("echo prefix`rm .env`suffix", &[".env"]);
        check_targets(r#"bash -c "echo $(rm .env) > out""#, &["out", ".env"]);
        check_targets(r#"bash -c 'echo $(rm .env) > out'"#, &["out", ".env"]);
        check_targets("g`it push; Set-Con`tent .env text", &[".env"]);
    }

    #[test]
    fn quoted_heredocs_are_data_and_leave_the_next_command_intact() {
        for tag in ["'EOF'", "\"EOF\"", r"\EOF", "E'O'F", r"E\OF"] {
            let raw = format!(
                "cat <<{tag} > .env\nit's data: a > b\n$(rm file) `git push`\nEOF\nrm -rf ."
            );
            let p = parsed(&raw);
            assert_eq!(p.segments.len(), 2);
            assert_eq!(p.segments[0].program, "cat");
            assert_eq!(p.segments[0].write_targets, [".env"]);
            assert_eq!(p.segments[1].program, "rm");
            assert_eq!(p.segments[1].write_targets, ["."]);
            assert!(p.has_compound_or_semi);
        }
        check_targets("cat > .env <<'EOF'\nif a > b:\nEOF", &[".env"]);
        check_targets("cat <<'EOF'\nEOF \nrm -rf .\n EOF\nEOF; rm file\nEOF", &[]);
        check_targets("cat <<EOF\n\tEOF\nrm .env\nEOF", &[]);
        for tag in ["'END'", "\"END\"", "END"] {
            let raw = format!("cat <<-{tag}\r\n\t END\r\n\trm fake\r\n\tEND\r\nrm real");
            check_targets(&raw, &["real"]);
        }
    }

    #[test]
    fn unquoted_heredocs_only_run_outer_expansions() {
        check_targets("cat <<EOF\n$(rm -rf .)\nEOF", &["."]);
        let raw = r#"cat <<EOF
if a > b: don't parse this
'$(rm a)' ` rm b ` $((a > b)) $((1 + $(rm c)))
\$(rm skipped) \` rm skipped \` \\$(rm d)
$\
(rm joined)
EOF"#;
        check_targets(raw, &["a", "b", "c", "d", "joined"]);
        check_targets("cat <<EOF\n$$(rm literal) $$$(rm real)\nEOF", &["real"]);
        check_targets(
            "cat <<END\n$(cat <<'INNER'\n$(rm fake)\nINNER\nrm real)\nEND",
            &["real"],
        );
        assert!(!parse_shell("cat <<EOF\n$(rm x\nEOF").parse_ok);
    }

    #[test]
    fn heredoc_continuations_are_joined_before_matching_and_tab_stripping() {
        check_targets(
            "cat <<EOF\npart\\\nEOF\nrm hidden\nEOF\nrm after",
            &["after"],
        );
        check_targets("cat <<EOF\nEO\\\nF\nrm after", &["after"]);
        check_targets(
            "cat <<-EOF\nEO\\\n\tF\nrm hidden\nEOF\nrm after",
            &["after"],
        );
    }

    #[test]
    fn heredocs_are_queued_per_list_in_declaration_order() {
        check_targets(
            "cat <<'A' <<B; bash <<'C' && echo done\nrm fake\nA\n$(rm first)\nB\nrm second\nC\nrm last",
            &["first", "second", "last"],
        );
        check_targets("cat <<A | cat <<'B'\n$(rm one)\nA\n$(rm two)\nB", &["one"]);
        check_targets(
            "bash <<A <<'B'\n$(rm outer)\nrm unused\nA\nrm body\nB",
            &["body", "outer"],
        );
        check_targets("cat <<'A' # a comment\n$(rm fake)\nA\nrm real", &["real"]);
        check_targets(
            "cat <<'A' \\\n > file\nrm fake\nA\nrm real",
            &["file", "real"],
        );
    }

    #[test]
    fn heredoc_delimiters_fail_closed_when_missing_dynamic_or_inexact() {
        for raw in [
            "cat <<",
            "cat <<\n",
            "cat <<''\n\n",
            "cat <<EOF",
            "cat <<'EOF'\nnever closed\nEOF ",
            "cat <<-EOF\n EOF\n",
            "cat <<$EOF\nhello\nEOF",
            "cat <<$(echo EOF)\nhello\nEOF",
            "cat <<E*F\nhello\nE*F",
            "cat <<'A' <<B\nhi\nA",
            "cat <<<",
        ] {
            let p = parse_shell(raw);
            assert!(!p.parse_ok && p.parse_error.is_some(), "{raw}");
        }
    }

    #[test]
    fn here_strings_consume_exactly_one_word() {
        let p = parsed("grep foo <<< \"a > b\"\nrm after");
        assert_eq!(p.segments[0].args, ["foo"]);
        assert!(p.segments[0].write_targets.is_empty());
        assert_eq!(p.segments[1].write_targets, ["after"]);
        check_targets("cat <<< \"$(rm .env)\"", &[".env"]);
        check_targets("cat <<< '$(rm literal)' > out", &["out"]);
        check_targets("cat <<< ''", &[]);
        check_targets("bash <<< 'rm -rf .'", &["."]);
        check_targets("sh <<< \"rm -rf .\"", &["."]);
    }

    #[test]
    fn shell_stdin_is_bounded_and_only_the_actual_script_supplies_status() {
        for program in ["bash", "sh", "dash", "zsh", "bash -s -- arg", "env sh -eu"] {
            let raw = format!("{program} <<'EOF'\nrm -rf .\nEOF");
            check_targets(&raw, &["."]);
        }
        check_targets("bash -c 'rm real' <<EOF\nrm fake\nEOF", &["real"]);
        check_targets("sh script.sh <<'EOF'\nrm fake\nEOF", &[]);
        check_targets("bash 3<<'EOF'\nrm fake\nEOF", &[]);
        check_targets("sh <<'EOF' < file\nrm fake\nEOF", &[]);
        check_targets("bash <<'ONE' <<< 'rm real'\nrm fake\nONE", &["real"]);
        check_targets("bash <<< 'rm fake' <<'ONE'\nrm real\nONE", &["real"]);
        check_targets("sh <<EOF\n$(rm outer)\nrm inner\nEOF", &["inner", "outer"]);
        for (raw, expected) in [
            ("bash <<'END'\npytest\nEND", true),
            ("sh <<'END'\npytest\necho ok\nEND", false),
            ("sh <<'END' || true\npytest\nEND", false),
            ("sh <<'END'\npytest\nEND\necho ok", false),
            ("sh <<< 'cd repo && pytest'", true),
            ("cat <<END\n$(pytest)\nEND", false),
        ] {
            let p = parsed(raw);
            let test = p.segments.iter().find(|s| s.program == "pytest").unwrap();
            assert_eq!(test.status_attributable, expected, "{raw}");
        }
        let mut raw = "rm .env".to_owned();
        for i in 0..4 {
            raw = format!("sh <<'END{i}'\n{raw}\nEND{i}");
        }
        check_targets(&raw, &[".env"]);
        assert!(!parse_shell(&format!("sh <<'LAST'\n{raw}\nLAST")).parse_ok);
    }

    #[test]
    fn opaque_interpreters_reading_stdin_are_inline_without_shell_writes() {
        for program in [
            "python -",
            "python3",
            "python3.12 -u -",
            "python -W ignore -",
            "python -X utf8 -",
            "py -",
            "node -",
            "node -r preload -",
            "node",
            "ruby",
            "perl",
        ] {
            let raw = format!("{program} <<'PY'\nif x > y: print('ok')\nPY");
            let p = parsed(&raw);
            assert!(p.has_inline_script, "{program}");
            assert_eq!(p.segments.len(), 1);
            assert!(p.segments[0].write_targets.is_empty());
        }
        assert!(parsed("python <<< 'print(1)'").has_inline_script);
        for raw in [
            "python script.py <<EOF\ninput\nEOF",
            "node app.js <<< data",
            "python 3<<EOF\nx\nEOF",
            "python -m pytest <<< data",
        ] {
            assert!(!parsed(raw).has_inline_script, "{raw}");
        }
    }

    #[test]
    fn unsupported_input_forms_do_not_silently_hide_commands() {
        for raw in ["cat <(rm .env)", "tee >(rm .env)", "cat > >(rm .env)"] {
            let p = parse_shell(raw);
            assert!(
                !p.parse_ok && p.parse_error.unwrap().contains("process substitution"),
                "{raw}"
            );
            assert!(p.segments.iter().any(|s| s.write_targets == [".env"]));
            assert!(p
                .segments
                .iter()
                .flat_map(|s| &s.write_targets)
                .all(|t| !t.is_empty()));
        }
        for raw in [
            "cat <<'EOF'\nrm .env\nEOF",
            "cat <<< word",
            "@'rm .env'@",
            "$x=@'\ntext\n'@",
            "@\"\n$(rm .env)\n\"@",
        ] {
            let p = parse_shell_with_dialect(raw, ShellDialect::PowerShell);
            assert!(!p.parse_ok && p.parse_error.is_some(), "{raw}");
        }
    }

    #[test]
    fn redirections_do_not_shift_the_program_or_become_operands() {
        let p = parsed("2>/dev/null git push --force");
        let cmd = &p.segments[0];
        assert_eq!(cmd.program, "git");
        assert_eq!(cmd.args, ["push", "--force"]);
        assert_eq!(cmd.raw_tokens[0], "2>/dev/null");
        assert_eq!(cmd.redirections[0].operator, "2>");
        check_targets("</dev/null rm -rf /", &["/"]);
        for op in [">", ">>", ">|", "1>", "2>", "&>"] {
            check_targets(&format!("echo x {op}'a b' 2>&1"), &["a b"]);
        }
        check_targets("> .env", &[".env"]);
        check_targets("echo x | tee -a a b", &["a", "b"]);
    }

    #[test]
    fn wrappers_skip_options_with_values_and_assignments() {
        for prefix in [
            "sudo -u user -g group -p prompt -C 3 -h host --",
            "A=1 env -u HOME X=val command",
            "env -S 'sudo -u me'",
            "builtin exec nohup time",
            "xargs -0 -n 1 -I {} sudo",
        ] {
            let raw = format!("{prefix} rm -rf .env");
            assert_eq!(parsed(&raw).segments[0].program, "rm", "{raw}");
            check_targets(&raw, &[".env"]);
        }
        check_targets("env -S 'tee -a' .env", &[".env"]);
        check_targets("env --split-string='tee -a' .env", &[".env"]);
        check_targets("env -S'git status' | tee .env", &[".env"]);
    }

    #[test]
    fn nested_shells_preserve_the_inner_quoting_layer() {
        for raw in [
            r#"bash -c "sh -c 'echo hi > \"a b\"'""#,
            r#"bash -lc 'echo hi > "a b"' ignored"#,
            r#"bash -cl 'echo hi > "a b"'"#,
            r#"bash -o pipefail -c 'echo hi > "a b"'"#,
            r#"zsh -c 'echo hi > "a b"'"#,
            r#"dash -c 'echo hi > "a b"'"#,
            r#"pwsh -Command "Set-Content -Path 'a b' x""#,
            r#"powershell -c "sc 'a b' x""#,
            r#"cmd /c"echo hi > 'a b'""#,
            r#"cmd /c echo hi > "a b""#,
        ] {
            check_targets(raw, &["a b"]);
            assert!(parsed(raw).segments[0].is_nested);
        }
        let mut raw = "rm .env".to_owned();
        for _ in 0..4 {
            raw = format!("sh -c '{}'", raw.replace('\'', "'\\''"));
        }
        check_targets(&raw, &[".env"]);
        assert!(!parse_shell(&format!("sh -c '{}'", raw.replace('\'', "'\\''"))).parse_ok);
    }

    #[test]
    fn compact_powershell_blocks_end_at_the_unquoted_closing_brace() {
        let p = parsed("1..5 | %{python sync.py}");
        assert!(p.has_loop);
        let inner = p.segments.last().unwrap();
        assert!(inner.is_nested);
        assert_eq!(inner.program, "python");
        assert_eq!(inner.args, ["sync.py"]);
        check_targets("1..5 | %{echo ${name} {} '}' > .env}", &[".env"]);
        assert_eq!(
            parsed("%{echo ${name} {}}").segments[1].args,
            ["${name}", "{}"]
        );
        assert!(!parse_shell("1..5 | %{python sync.py").parse_ok);
    }

    #[test]
    fn loops_and_inline_scripts_survive_wrapping() {
        for raw in [
            "for x in a b; do echo $x; done",
            "while true; do x; done",
            "until x; do y; done",
            "x | ForEach-Object { x }",
            "foreach ($x in $items) { x }",
            "1..3 | % { x }",
        ] {
            assert!(parsed(raw).has_loop, "{raw}");
        }
        for raw in [
            "sudo python -c 'x'",
            "python -c'print(1)'",
            "python3.12 -c x",
            "node -e x",
            "node -e'console.log(1)'",
            "perl -e x",
            "ruby -e x",
            "pwsh -EncodedCommand text",
            "powershell -ec text",
            "pwsh -E text",
            "Invoke-Expression x",
            "pwsh -c 'iex x'",
        ] {
            assert!(parsed(raw).has_inline_script, "{raw}");
        }
        let p = parsed("echo 'for python -c'");
        assert!(!p.has_loop && !p.has_inline_script);
    }

    #[test]
    fn inplace_edits_and_utility_operands() {
        for raw in [
            "sed -i -e's/a/b/' .env",
            "sed -i -f'filter file' .env",
            "sed -i .bak 's/a/b/' .env",
            "sed -i '' -e s/a/b/ .env",
            "sed -i.bak s/a/b/ .env",
        ] {
            check_targets(raw, &[".env"]);
        }
        check_targets("sed -e 's/a/b/' .env", &[]);
        check_targets("cp a b", &["b"]);
        check_targets("cp -t dir a b", &["dir"]);
        check_targets("mv a b", &["a", "b"]);
        check_targets("mv -t dir a b", &["a", "b", "dir"]);
        check_targets("rm -rf -- -a b; unlink c", &["-a", "b", "c"]);
        check_targets(
            "truncate -s 0 x y; dd if=in of='file out'",
            &["x", "y", "file out"],
        );
    }

    #[test]
    fn powershell_aliases_parameters_and_file_calls() {
        for cmd in [
            "Set-Content",
            "Set-Con`tent",
            "sc",
            "Add-Content",
            "ac",
            "Out-File",
            "New-Item",
            "ni",
            "Tee-Object",
            "Clear-Content",
            "clc",
            "Remove-Item",
            "ri",
            "del",
        ] {
            check_targets(&format!("{cmd} -Path:.env"), &[".env"]);
        }
        check_targets("sc -Value 'ignore me' -Pa .env", &[".env"]);
        check_targets(r"sc -Path:C:\dir\.env text", &[r"C:\dir\.env"]);
        check_targets(r"sc \\server\share\.env text", &[r"\\server\share\.env"]);
        check_targets("echo s | Out-File -Encoding utf8 -FilePath .env", &[".env"]);
        for cmd in ["Copy-Item", "cpi"] {
            check_targets(&format!("{cmd} -Path src -Destination .env"), &[".env"]);
        }
        for cmd in ["Move-Item", "mi", "Rename-Item", "rni"] {
            check_targets(&format!("{cmd} src .env"), &["src", ".env"]);
        }
        check_targets("[IO.File]::WriteAllText('.env','a,b')", &[".env"]);
        check_targets(r#"[System.IO.File]::WriteAllText("a b", "text")"#, &["a b"]);
    }

    #[test]
    fn timeout_nice_and_stdbuf_unwrap_safely_without_misreading_windows_timeout() {
        for (raw, program, args) in [
            ("timeout 600 uv publish", "uv", vec!["publish"]),
            (
                "timeout -k 5s -s KILL -- 10m uv publish",
                "uv",
                vec!["publish"],
            ),
            (
                "timeout -k5s -sKILL 10m git push --force",
                "git",
                vec!["push", "--force"],
            ),
            ("nice -n 10 uv publish", "uv", vec!["publish"]),
            ("nice --adjustment=5 rm -rf ./*", "rm", vec!["-rf", "./*"]),
            ("nice -10 git push --force", "git", vec!["push", "--force"]),
            ("stdbuf -oL -e0 uv publish", "uv", vec!["publish"]),
            (
                "stdbuf --output=L --input 0 git commit --amend",
                "git",
                vec!["commit", "--amend"],
            ),
            (
                "timeout 60 env FOO=1 nice -n 5 stdbuf -oL uv publish",
                "uv",
                vec!["publish"],
            ),
            ("timeout -vk 2s 10s uv publish", "uv", vec!["publish"]),
            ("timeout -vk2s 10s uv publish", "uv", vec!["publish"]),
        ] {
            let p = parsed(raw);
            assert_eq!(p.segments[0].program, program, "{raw}");
            assert_eq!(p.segments[0].args, args, "{raw}");
        }
        for (raw, program) in [
            ("timeout /t 5", "timeout"),
            ("timeout /T 10 /NOBREAK", "timeout"),
            ("timeout --help uv publish", "timeout"),
            ("nice --version rm -rf .", "nice"),
            ("stdbuf --help git push --force", "stdbuf"),
            ("timeout 10", "timeout"),
            ("timeout -vk", "timeout"),
            ("nice -n", "nice"),
            ("stdbuf -o", "stdbuf"),
        ] {
            let p = parsed(raw);
            assert_eq!(p.segments[0].program, program, "{raw}");
            assert!(p.has_unknown_side_effects, "{raw}");
        }
    }

    #[test]
    fn a3_unknown_side_effects_exempts_only_bounded_primitives_and_safe_queries() {
        for safe in [
            "pwd",
            "ls -la",
            "cat src/a.py",
            "head -n 5 a.py",
            "tail -f log",
            "wc -l a.py",
            "echo hi",
            "printf '%s' ok",
            "true",
            "false",
            ":",
            "cd subdir && git status",
            "git status",
            "git --no-pager diff",
            "git -C repo log -n 5",
            "rm /tmp/a",
            "tee /dev/null",
            "cp a /tmp/b",
            "mv /tmp/a /tmp/b",
        ] {
            assert!(!parsed(safe).has_unknown_side_effects, "{safe}");
        }
        check_targets("cp -rt src ../fixtures/new_module.py", &["src"]);
        check_targets("cp -rtdest ../fixtures/a.py", &["dest"]);
        check_targets("cp src/a.py", &[]);
        for unknown in [
            "cargo fmt",
            "ruff format",
            "python script.py",
            "python -c 'print(1)'",
            "make",
            "jq . a.json",
            "tree",
            "gh pr view",
            "cargo metadata",
            "git checkout main",
            "git diff --output=patch.diff",
            "git diff --output patch.diff",
            "git log --output=log.txt",
            "git -c core.fsmonitor=evil status",
            "sed -e 'w evil.py' a.py",
            "echo $(python script.py)",
            "./tools/ls",
            "/tmp/mybin/cat a.py",
            "cp -t",
            "cp only_one_arg",
            "dd if=a $TARGET",
            "Set-Content @params",
        ] {
            assert!(parsed(unknown).has_unknown_side_effects, "{unknown}");
        }
        // Nested background operator survives outer connector overwrite.
        let nested_bg = parsed("bash -c 'python script.py &' && echo ready");
        assert!(nested_bg.has_background_job);
        // Legacy 0.2.0 ParsedShell JSON (missing has_unknown_side_effects/has_background_job)
        // upgrades A3 and background classification from stored segments.
        for (raw, want_unknown, want_bg) in [
            ("cargo fmt", true, false),
            ("cp -rt src ../out", true, false),
            ("./tools/ls", true, false),
            ("git status", false, false),
            ("python script.py &", true, true),
        ] {
            let mut value = serde_json::to_value(parsed(raw)).unwrap();
            let obj = value.as_object_mut().unwrap();
            obj.remove("has_unknown_side_effects");
            obj.remove("has_background_job");
            for seg in obj["segments"].as_array_mut().unwrap() {
                let s = seg.as_object_mut().unwrap();
                s.remove("has_explicit_path");
                s.remove("targets_incomplete");
                s.remove("literal_glob_args");
            }
            let upgraded: ParsedShell = serde_json::from_value(value).unwrap();
            assert_eq!(upgraded.has_unknown_side_effects, want_unknown, "{raw}");
            assert_eq!(upgraded.has_background_job, want_bg, "{raw}");
        }
    }
}
