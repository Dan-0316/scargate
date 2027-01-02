//! Extract known paths even when the complete edit cannot be verified.

use serde_json::Value;

use crate::shell::{parse_shell, parse_shell_with_dialect, ParsedShell, ShellDialect};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExtractedTargets {
    pub paths: Vec<String>,
    pub parse_ok: bool,
    pub parse_error: Option<String>,
}

pub type ParsedPatch = ExtractedTargets;

impl ExtractedTargets {
    fn new() -> Self {
        Self {
            paths: Vec::new(),
            parse_ok: true,
            parse_error: None,
        }
    }

    fn fail(&mut self, reason: &str) {
        self.parse_ok = false;
        self.parse_error.get_or_insert_with(|| reason.into());
    }

    fn path(&mut self, value: &str) {
        if value.trim().is_empty() || value.contains('\0') {
            self.fail("invalid edit path");
        } else {
            self.paths.push(value.to_owned());
        }
    }

    fn patch(&mut self, text: &str) {
        let patch = parse_apply_patch(text);
        if let Some(error) = patch.parse_error {
            self.fail(&error);
        }
        self.paths.extend(patch.paths);
    }

    fn command(&mut self, shell: ParsedShell) {
        if let Some(error) = shell.parse_error {
            self.fail(&error);
        }
        for segment in shell.segments {
            self.paths.extend(segment.write_targets);
        }
    }
}

#[derive(PartialEq)]
enum Section {
    Add,
    Delete,
    Update { hunk: bool },
    Moved,
    EndFile,
}

pub fn parse_apply_patch(raw: &str) -> ParsedPatch {
    if !raw.trim_start().starts_with("***") && raw.contains("<<") {
        let shell = parse_shell(raw);
        if shell.segments.iter().any(|s| s.program == "apply_patch") {
            let mut out = ParsedPatch::new();
            out.command(shell);
            return out;
        }
    }
    parse_patch_body(raw)
}

// Shell input has already had its envelope removed. Never interpret a damaged
// patch body as another shell command.
pub(crate) fn parse_patch_body(raw: &str) -> ParsedPatch {
    use Section::*;

    let mut out = ParsedPatch::new();
    let mut section = None;
    let mut begun = false;
    let mut ended = false;
    for line in raw.trim().lines() {
        if ended {
            out.fail("trailing content after End Patch");
        }
        if line.starts_with("*** ") {
            if section == Some(Update { hunk: false }) {
                out.fail("update requires a hunk before the next header");
            }
            if line == "*** Begin Patch" {
                if begun {
                    out.fail("duplicate Begin Patch");
                }
                begun = true;
                continue;
            }
            if !begun {
                out.fail("missing Begin Patch");
            }
            if line == "*** End Patch" {
                ended = true;
                continue;
            }
            if line == "*** End of File" && matches!(section, Some(Update { hunk: true })) {
                section = Some(EndFile);
                continue;
            }
            let (next, path) = if let Some(path) = line.strip_prefix("*** Add File:") {
                (Add, path)
            } else if let Some(path) = line.strip_prefix("*** Delete File:") {
                (Delete, path)
            } else if let Some(path) = line.strip_prefix("*** Update File:") {
                (Update { hunk: false }, path)
            } else if let Some(path) = line.strip_prefix("*** Move to:") {
                if !matches!(section, Some(Update { hunk: true } | EndFile)) {
                    out.fail("move requires a preceding update hunk");
                }
                (Moved, path)
            } else {
                out.fail("unrecognized patch header");
                continue;
            };
            out.path(path.trim());
            section = Some(next);
        } else {
            match &mut section {
                Some(Add) if line.starts_with('+') => {}
                Some(Update { hunk })
                    if line == "@@"
                        || line.starts_with("@@ ")
                        || line.starts_with(['+', '-', ' ']) =>
                {
                    *hunk = true;
                }
                _ => out.fail("unexpected patch content"),
            }
        }
    }
    if !begun || !ended || section.is_none() {
        out.fail("incomplete patch");
    }
    out
}

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct CodeModeUnwrap {
    pub commands: Vec<String>,
    pub patches: Vec<String>,
    /// Includes calls with nonliteral arguments, which have no entry in the vectors.
    pub calls_shell: bool,
    pub calls_patch: bool,
    pub has_dynamic_calls: bool,
}

#[derive(Debug, PartialEq)]
enum Token<'a> {
    Word(&'a str),
    Literal(String),
    Symbol(char),
    Dynamic,
}

fn js_literal(chars: &mut std::str::Chars<'_>, quote: char, raw: bool) -> Option<Token<'static>> {
    let mut text = String::new();
    while let Some(c) = chars.next() {
        if c == quote {
            return Some(Token::Literal(text));
        }
        if quote == '`' && c == '$' && chars.as_str().starts_with('{') {
            chars.next();
            return Some(Token::Dynamic);
        }
        if c != '\\' {
            text.push(c);
            continue;
        }
        let escaped = chars.next()?;
        if raw {
            text.push('\\');
            text.push(escaped);
            continue;
        }
        text.push(match escaped {
            'n' => '\n',
            't' => '\t',
            'r' => '\r',
            'v' => '\x0b',
            'f' => '\x0c',
            'b' => '\x08',
            '0' => '\0',
            '\n' => continue,
            '\r' => {
                if chars.as_str().starts_with('\n') {
                    chars.next();
                }
                continue;
            }
            'x' | 'u' => {
                let braced = escaped == 'u' && chars.as_str().starts_with('{');
                let size = if braced {
                    chars.next();
                    chars.as_str().find('}')?
                } else if escaped == 'u' {
                    4
                } else {
                    2
                };
                let (hex, rest) = chars.as_str().split_at_checked(size)?;
                *chars = rest.chars();
                if braced {
                    chars.next();
                }
                char::from_u32(u32::from_str_radix(hex, 16).ok()?)?
            }
            other => other,
        });
    }
    None
}

fn js_tokens(code: &str) -> Vec<Token<'_>> {
    use Token::*;
    let mut tokens = Vec::new();
    let mut chars = code.chars();
    let mut templates = Vec::new();
    let mut braces = 0usize;
    while let Some(c) = chars.next() {
        let resume = c == '}' && templates.last().is_some_and(|&(level, _)| level == braces);
        match c {
            c if c.is_whitespace() => {}
            '/' if chars.as_str().starts_with('/') => {
                chars.find(|c| matches!(c, '\r' | '\n'));
            }
            '/' if chars.as_str().starts_with('*') => {
                chars.next();
                let Some((_, rest)) = chars.as_str().split_once("*/") else {
                    break;
                };
                chars = rest.chars();
            }
            '/' if matches!(
                tokens.last(),
                None | Some(Symbol('=' | '(' | ',' | ':') | Word("return"))
            ) =>
            {
                let mut class = false;
                while let Some(c) = chars.next() {
                    match c {
                        '\\' => {
                            chars.next();
                        }
                        '[' => class = true,
                        ']' => class = false,
                        '/' if !class => break,
                        _ => {}
                    }
                }
                tokens.push(Dynamic);
            }
            c if matches!(c, '"' | '\'' | '`') || resume => {
                let (quote, raw) = if resume {
                    tokens.push(Symbol(')'));
                    ('`', templates.pop().unwrap().1)
                } else {
                    let raw =
                        c == '`' && tokens.ends_with(&[Word("String"), Symbol('.'), Word("raw")]);
                    if raw {
                        tokens.truncate(tokens.len() - 3);
                    }
                    (c, raw)
                };
                match js_literal(&mut chars, quote, raw) {
                    // An interpolation is executable JS. Keep scanning it, but never
                    // accept the surrounding template as a literal argument.
                    Some(Dynamic) => {
                        templates.push((braces, raw));
                        tokens.extend([Dynamic, Symbol('(')]);
                    }
                    Some(literal) if !resume => tokens.push(literal),
                    None => tokens.push(Dynamic),
                    _ => {}
                }
            }
            '?' if chars.as_str().starts_with('.') => {
                chars.next();
                if !chars.as_str().starts_with(['(', '[']) {
                    tokens.push(Symbol('.'));
                }
            }
            '{' | '}' => {
                braces = if c == '{' {
                    braces + 1
                } else {
                    braces.saturating_sub(1)
                };
                tokens.push(Symbol(c));
            }
            c if c.is_alphanumeric() || matches!(c, '_' | '$') => {
                let start = code.len() - chars.as_str().len() - c.len_utf8();
                let rest = chars
                    .as_str()
                    .trim_start_matches(|c: char| c.is_alphanumeric() || matches!(c, '_' | '$'));
                tokens.push(Word(&code[start..code.len() - rest.len()]));
                chars = rest.chars();
            }
            c => tokens.push(Symbol(c)),
        }
    }
    tokens
}

fn call_end(tokens: &[Token<'_>]) -> bool {
    use Token::Symbol;
    matches!(tokens, [Symbol(')'), ..] | [Symbol(','), Symbol(')'), ..])
}

// Only a top-level, unambiguous cmd property is static. Spreads and computed keys can replace it.
fn exec_arg<'a>(tokens: &'a [Token<'_>]) -> Option<&'a str> {
    use Token::*;
    let [Symbol('{'), rest @ ..] = tokens else {
        return None;
    };
    let mut command = None;
    let mut depth = 0usize;
    let mut start = 0;
    for (i, token) in rest.iter().enumerate() {
        match token {
            Symbol(',' | '}') if depth == 0 => {
                match &rest[start..i] {
                    [Word("cmd"), Symbol(':'), Literal(text)] if command.is_none() => {
                        command = Some(text.as_str())
                    }
                    [Literal(k), Symbol(':'), Literal(text)] if k == "cmd" && command.is_none() => {
                        command = Some(text.as_str())
                    }
                    [Word("cmd") | Symbol('.' | '['), ..] => return None,
                    [Literal(k), ..] if k == "cmd" => return None,
                    _ => {}
                }
                if *token == Symbol('}') {
                    return command.filter(|_| call_end(&rest[i + 1..]));
                }
                start = i + 1;
            }
            Symbol('{' | '[' | '(') => depth += 1,
            Symbol('}' | ']' | ')') => depth = depth.checked_sub(1)?,
            _ => {}
        }
    }
    None
}

pub fn unwrap_codex_code_mode(js_code: &str) -> CodeModeUnwrap {
    use Token::*;
    let tokens = js_tokens(js_code);
    let mut out = CodeModeUnwrap::default();
    for (i, token) in tokens.iter().enumerate() {
        if *token != Word("tools") {
            continue;
        }
        let (name, args) = match &tokens[i + 1..] {
            [Symbol('.'), Word(name), Symbol('('), args @ ..] => (*name, args),
            [Symbol('['), Literal(name), Symbol(']'), Symbol('('), args @ ..] => {
                (name.as_str(), args)
            }
            [Symbol('['), ..] => {
                out.has_dynamic_calls = true;
                out.calls_shell = true;
                out.calls_patch = true;
                continue;
            }
            _ => continue,
        };
        let (list, literal) = match name {
            "exec_command" => (&mut out.commands, exec_arg(args)),
            "apply_patch" => (
                &mut out.patches,
                match args {
                    [Literal(text), rest @ ..] if call_end(rest) => Some(text.as_str()),
                    _ => None,
                },
            ),
            _ => continue,
        };
        out.calls_shell |= name == "exec_command";
        out.calls_patch |= name == "apply_patch";
        if let Some(text) = literal {
            list.push(text.to_owned());
        } else {
            out.has_dynamic_calls = true;
        }
    }
    out
}

const PATH_KEYS: [&str; 7] = [
    "file_path",
    "path",
    "target_file",
    "target_notebook",
    "notebook_path",
    "old_path",
    "new_path",
];

fn structured(input: &Value, out: &mut ExtractedTargets) {
    for key in PATH_KEYS {
        if let Some(value) = input.get(key) {
            match value.as_str() {
                Some(path) => out.path(path),
                None => out.fail("expected a string path"),
            }
        }
    }
    for key in ["files", "edits"] {
        let Some(items) = input.get(key) else {
            continue;
        };
        let Some(items) = items.as_array() else {
            out.fail("expected an edit array");
            continue;
        };
        for item in items {
            match item {
                Value::String(path) if key == "files" => out.path(path),
                Value::Object(_) => {
                    let before = out.paths.len();
                    structured(item, out);
                    // MultiEdit can supply the path once, outside its list of text changes.
                    if before == out.paths.len()
                        && (key == "files" || !PATH_KEYS.iter().any(|k| input.get(k).is_some()))
                    {
                        out.fail("missing path in edit array");
                    }
                }
                _ => out.fail("invalid edit array item"),
            }
        }
    }
}

pub fn extract_edit_targets(tool_name: &str, tool_input: &Value) -> ExtractedTargets {
    let mut out = ExtractedTargets::new();
    structured(tool_input, &mut out);
    let payload = |keys: &[&str]| {
        tool_input
            .as_str()
            .or_else(|| keys.iter().find_map(|k| tool_input.get(k)?.as_str()))
    };
    match tool_name
        .strip_prefix("tools.")
        .unwrap_or(tool_name)
        .to_ascii_lowercase()
        .as_str()
    {
        "apply_patch" => match payload(&["patch", "input", "command", "cmd"]) {
            Some(text) => out.patch(text),
            None => out.fail("missing patch"),
        },
        "exec" | "code_mode" => match payload(&["code", "js_code", "input"]) {
            Some(text) => {
                let unwrapped = unwrap_codex_code_mode(text);
                if unwrapped.has_dynamic_calls {
                    out.fail("dynamic code_mode tool call");
                }
                for patch in unwrapped.patches {
                    out.patch(&patch);
                }
                for command in unwrapped.commands {
                    out.command(parse_shell(&command));
                }
            }
            None => out.fail("missing code_mode source"),
        },
        tool @ ("exec_command" | "shell_command" | "shell" | "bash" | "sh" | "powershell"
        | "pwsh" | "cmd") => match payload(&["cmd", "command"]) {
            Some(text) => out.command(parse_shell_with_dialect(
                text,
                ShellDialect::from_program(tool),
            )),
            None => out.fail("missing shell command"),
        },
        _ => {}
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const PATCH: &str = "*** Begin Patch\n*** Add File: a b\n+new\n*** Update File: old\n@@\n-x\n+y\n*** Move to: new\n*** Delete File: gone\n*** End Patch";

    #[test]
    fn patch_envelope_and_heredoc_delimiters() {
        for input in [
            PATCH.to_string(),
            format!("apply_patch <<'EOF'\n{PATCH}\nEOF\n"),
            format!("apply_patch << \"PATCH\"\n{PATCH}\nPATCH").replace('\n', "\r\n"),
            format!("apply_patch << END\n{PATCH}\nEND"),
        ] {
            let p = parse_apply_patch(&input);
            assert!(p.parse_ok, "{p:?}");
            assert_eq!(p.paths, ["a b", "old", "new", "gone"]);
        }
        let p = parse_apply_patch(&format!("apply_patch <<'EOF'\n{PATCH}\nWRONG"));
        assert!(!p.parse_ok);
        assert_eq!(p.paths, ["a b", "old", "new", "gone"]);
    }

    #[test]
    fn shell_patch_boundaries_include_later_commands_and_keep_damaged_paths() {
        let body = "*** Begin Patch\n*** Update File: ok.py\n@@\n-old\n+new\n*** End Patch";
        let raw = format!("apply_patch <<'PATCH'\n{body}\nPATCH\nrm -rf .");
        for p in [
            parse_apply_patch(&raw),
            extract_edit_targets("Bash", &json!({"command":format!("cd repo && {raw}")})),
            extract_edit_targets(
                "exec",
                &json!(format!("tools.exec_command({{cmd:`{raw}`}})")),
            ),
        ] {
            assert!(p.parse_ok, "{p:?}");
            assert_eq!(p.paths, ["ok.py", "."]);
        }
        let damaged = "cd repo && apply_patch <<'P'\n*** Begin Patch\n*** Update File: .env\nbad\nP\nrm after";
        let p = extract_edit_targets("shell", &json!({"cmd":damaged}));
        assert!(!p.parse_ok);
        assert_eq!(p.paths, [".env", "after"]);
        let p = parse_apply_patch(&format!("apply_patch <<'PATCH'\n{body}\nPATCH "));
        assert!(!p.parse_ok);
        assert_eq!(p.paths, ["ok.py"]);
    }

    #[test]
    fn every_update_needs_its_own_hunk_before_a_move_or_end() {
        for hunk in [
            "@@",
            "@@ scope",
            " context",
            "-old\n+new",
            "+new\n*** End of File",
        ] {
            let p = parse_apply_patch(&format!(
                "*** Begin Patch\n*** Update File: a\n{hunk}\n*** End Patch"
            ));
            assert!(p.parse_ok, "{hunk}: {p:?}");
        }
        for next in [
            "",
            "*** Move to: new\n",
            "*** Update File: b\n@@\n",
            "not a hunk\n",
        ] {
            let p = parse_apply_patch(&format!(
                "*** Begin Patch\n*** Update File: old\n{next}*** End Patch"
            ));
            assert!(!p.parse_ok && p.parse_error.is_some(), "{p:?}");
            assert_eq!(p.paths[0], "old");
            if next.starts_with("*** Move") {
                assert_eq!(p.paths, ["old", "new"]);
            }
        }
    }

    #[test]
    fn malformed_lines_never_erase_known_targets() {
        let p = parse_apply_patch("*** Begin Patch\n*** Update File: .env.example\n+ok\n*** Move to: .env\nbad\n*** Delete File: next\n*** End Patch\njunk");
        assert!(!p.parse_ok);
        assert_eq!(p.paths, [".env.example", ".env", "next"]);
        for invalid in [
            "",
            "*** Begin Patch\n*** End Patch",
            "*** Delete File: x\n*** End Patch",
            "*** Begin Patch\n*** Add File: x\ninvalid\n*** End Patch",
            "*** Begin Patch\n*** Delete File: \n*** End Patch",
            "*** Begin Patch\n*** Delete File: x",
            "*** Begin Patch\n*** Move to: a\n*** End Patch",
        ] {
            assert!(!parse_apply_patch(invalid).parse_ok, "{invalid}");
        }
    }

    #[test]
    fn code_mode_ignores_comments_strings_and_nested_unrelated_fields() {
        let js = r#"
            // tools.exec_command({cmd: "not me"})
            const sample = "tools.apply_patch('not me')";
            const r = /tools.apply_patch('not me')/;
            /* tools.exec_command({cmd: who}) */
            await tools . exec_command /* hi */ ({
                meta: {cmd: "not me", foo: [1, 2]}, "cmd": "git \x70ush", workdir: cwd,
            });
            tools.exec_command({cmd: 'echo \'a b\''});
            tools.exec_command({cmd: String.raw`rm C:\Users\me\file`});
            tools.apply_patch(`*** Begin Patch
*** Delete File: a
*** End Patch`);
            tools["apply_patch"]('a\nb\u0021');
        "#;
        let unwrapped = unwrap_codex_code_mode(js);
        assert!(!unwrapped.has_dynamic_calls, "{unwrapped:?}");
        assert_eq!(
            unwrapped.commands,
            ["git push", "echo 'a b'", r"rm C:\Users\me\file"]
        );
        assert_eq!(
            unwrapped.patches,
            [
                "*** Begin Patch\n*** Delete File: a\n*** End Patch",
                "a\nb!"
            ]
        );
    }

    #[test]
    fn template_expressions_can_contain_real_tool_calls() {
        let calls = unwrap_codex_code_mode(
            r#"
            const log = `${await tools.exec_command({cmd: `rm file`})} done`;
            tools?.apply_patch?.(patchVariable);
            tools.exec_command({cmd: `echo ${fn(`x${y}`)}`});
        "#,
        );
        assert_eq!(calls.commands, ["rm file"]);
        assert!(calls.has_dynamic_calls);
        assert!(unwrap_codex_code_mode("tools?.apply_patch?.(unknown)").has_dynamic_calls);
    }

    #[test]
    fn nonliteral_calls_are_never_treated_as_literal_prefixes() {
        for js in [
            "tools.apply_patch(patch)",
            "tools.apply_patch('prefix' + rest)",
            "tools.exec_command(input)",
            "tools.exec_command({cmd})",
            "tools.exec_command({cmd: 'prefix' + suffix})",
            "tools.exec_command({cmd: `rm ${file}`})",
            "tools.exec_command({cmd: 'ls', ...overrides})",
            "tools.exec_command({cmd: 'ls', cmd: computed})",
            "tools.apply_patch(String.raw`${patch}`)",
        ] {
            let result = unwrap_codex_code_mode(js);
            assert!(result.has_dynamic_calls, "{js}");
            assert!(
                result.patches.is_empty() && result.commands.is_empty(),
                "{js}"
            );
        }
    }

    #[test]
    fn structured_targets_cover_moves_notebooks_and_arrays() {
        let result = extract_edit_targets(
            "MultiEdit",
            &json!({
                "file_path":"a", "path":"b", "target_file":"c", "target_notebook":"d",
                "notebook_path":"e", "old_path":"f", "new_path":"g",
                "files": ["h", {"path": "i"}], "edits": [{"file_path":"j"}, {"old_string":"foo","new_string":"bar"}]
            }),
        );
        assert!(result.parse_ok, "{result:?}");
        assert_eq!(
            result.paths,
            ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j"]
        );
        let bad = extract_edit_targets("Edit", &json!({"files": [{"path": 1}, "valid"]}));
        assert!(!bad.parse_ok);
        assert_eq!(bad.paths, ["valid"]);
    }

    #[test]
    fn live_exec_unwraps_the_same_commands_and_patches_as_code_mode() {
        let js =
            format!("await tools.exec_command({{cmd:'rm .env'}}); tools.apply_patch(`{PATCH}`)");
        let offline = extract_edit_targets("code_mode", &json!({"code":js}));
        assert!(offline.parse_ok && offline.paths.contains(&".env".to_owned()));
        assert_eq!(extract_edit_targets("exec", &json!(js)), offline);
        assert_eq!(extract_edit_targets("exec", &json!({"input":js})), offline);
        assert!(!extract_edit_targets("exec", &json!("tools.apply_patch(dynamic)")).parse_ok);
    }

    #[test]
    fn delegated_edits_retain_static_paths_beside_dynamic_calls() {
        let js = format!("tools.apply_patch(`{PATCH}`); tools.exec_command({{cmd:'sudo rm .env'}}); tools.apply_patch(x)");
        let result = extract_edit_targets("code_mode", &json!({"code":js}));
        assert!(!result.parse_ok);
        assert_eq!(result.paths, ["a b", "old", "new", "gone", ".env"]);
        for (tool, input) in [
            ("apply_patch", json!({"input": PATCH})),
            ("tools.apply_patch", json!(PATCH)),
            (
                "Bash",
                json!({"command": format!("apply_patch <<'EOF'\n{PATCH}\nEOF")}),
            ),
        ] {
            let result = extract_edit_targets(tool, &input);
            assert!(result.parse_ok, "{result:?}");
            assert_eq!(result.paths, ["a b", "old", "new", "gone"]);
        }
    }
}
