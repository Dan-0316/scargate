//! Static command analysis. The lexer never expands variables or executes a shell.

use serde::{Deserialize, Serialize};

const MAX_CHARS: usize = 65_536;
const MAX_SHELL_DEPTH: usize = 4;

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
    pub is_nested: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ParsedShell {
    pub parse_ok: bool,
    pub parse_error: Option<String>,
    pub segments: Vec<CommandSegment>,
    pub has_compound_or_semi: bool,
    pub has_loop: bool,
    pub has_inline_script: bool,
    pub primary_signature: String,
}

pub fn parse_shell(mut raw: &str) -> ParsedShell {
    let mut parser = Parser::default();
    let segments = if raw.chars().nth(MAX_CHARS).is_some() {
        parser.error = Some("shell input exceeds 65536 characters");
        Vec::new()
    } else if raw.contains('\0') {
        parser.error = Some("NUL in shell input");
        Vec::new()
    } else {
        parser.list(&mut raw, None, 0)
    };
    let first = segments.iter().find(|s| !s.program.is_empty());
    ParsedShell {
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
    match cmd.program.as_str() {
        "iex" | "invoke-expression" => true,
        "pwsh" | "powershell" => options.clone().any(|a| {
            matches!(
                a.to_ascii_lowercase().as_str(),
                "-encodedcommand" | "-ec" | "-e" | "-enc"
            )
        }),
        "node" | "nodejs" | "perl" | "ruby" => short("-e") || short("--eval"),
        "py" => short("-c"),
        name => name
            .strip_prefix("python")
            .is_some_and(|v| v.chars().all(|c| c.is_ascii_digit() || c == '.') && short("-c")),
    }
}

#[derive(Default)]
struct Parser {
    error: Option<&'static str>,
    compound: bool,
    shell_depth: usize,
}

#[derive(Default)]
struct Word {
    text: String,
    expansions: Vec<std::ops::Range<usize>>,
}

impl Word {
    // Outer-shell substitutions already produced their own segments. Only their
    // unknown output reaches the nested interpreter, never their source text.
    fn script(mut self) -> String {
        for span in self.expansions.into_iter().rev() {
            self.text.replace_range(span, "${_}");
        }
        self.text
    }
}

#[derive(Default)]
struct Command {
    words: Vec<Word>,
    raw: Vec<String>,
    redirects: Vec<Redirection>,
    children: Vec<CommandSegment>,
    file_call: bool,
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
    let op = ["&>>", "&>", ">>", ">|", ">&", "<&", "<<", "<>", ">", "<"]
        .into_iter()
        .find(|op| rest.starts_with(op))?;
    Some(&s[..s.len() - rest.len() + op.len()])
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
        use Connector::*;
        if depth > 24 {
            self.error = Some("shell group nesting limit exceeded");
            *s = "";
            return Vec::new();
        }
        let mut segments = Vec::new();
        let mut cmd = Command::default();
        let mut previous = None;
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
            if closing || s.is_empty() || next.is_some() {
                if cmd.file_call {
                    self.error.get_or_insert("unclosed file method call");
                }
                if !cmd.raw.is_empty() || !cmd.children.is_empty() {
                    // A trailing '&' backgrounds even a single command.
                    self.compound |= matches!(previous, Some(Or | Semi | Pipe | Amp))
                        || matches!(next, Some((Amp, _)));
                    previous = next.map(|(op, _)| op);
                    self.emit(std::mem::take(&mut cmd), previous, depth, &mut segments);
                } else if matches!(next, Some((And | Or | Pipe, _))) {
                    self.error.get_or_insert("missing command before connector");
                }
                if let Some((_, length)) = next {
                    *s = &s[length..];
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
            if s.starts_with('(') && cmd.words.last().is_some_and(|w| file_method(&w.text)) {
                cmd.file_call = true;
                *s = &s[1..];
            } else if cmd.file_call && s.starts_with([',', ')']) {
                cmd.file_call = !s.starts_with(')');
                *s = &s[1..];
            } else if s.starts_with('(') || (s.starts_with('{') && !s.starts_with("{}")) {
                let close = if take_char(s) == '(' { ')' } else { '}' };
                cmd.children.extend(self.list(s, Some(close), depth + 1));
                continue;
            } else if s.starts_with([')', '}']) {
                self.error.get_or_insert("unexpected closing delimiter");
                *s = &s[1..];
                continue;
            } else if let Some(op) = redirection(s) {
                *s = s[op.len()..].trim_start_matches([' ', '\t']);
                if op.ends_with("<<") {
                    self.error.get_or_insert("unsupported shell heredoc");
                }
                let before = *s;
                let target = self.word(s, end, depth, &mut cmd).text;
                if before.len() == s.len() || target.is_empty() {
                    self.error.get_or_insert("missing redirection target");
                }
                cmd.redirects.push(Redirection {
                    operator: op.into(),
                    target,
                });
            } else {
                let word = self.word(s, end, depth, &mut cmd);
                cmd.words.push(word);
            }
            cmd.raw.push(start[..start.len() - s.len()].to_owned());
        }
        segments
    }

    fn word(&mut self, s: &mut &str, end: Option<char>, depth: usize, cmd: &mut Command) -> Word {
        let mut value = String::new();
        let mut expansions = Vec::new();
        let mut quote = None;
        let mut windows = false;
        let mut braces = 0usize;
        while let Some(c) = s.chars().next() {
            if quote.is_none() {
                if " \t\r\n;&|<>()".contains(c) || (cmd.file_call && c == ',') {
                    break;
                }
                // A compact PowerShell block can touch both the alias and its last argument.
                match c {
                    '{' if value == "%"
                        || value.eq_ignore_ascii_case("foreach-object")
                        || value.eq_ignore_ascii_case("foreach") =>
                    {
                        break
                    }
                    '{' => braces += 1,
                    '}' if end == Some('}') && braces == 0 => break,
                    '}' => braces = braces.saturating_sub(1),
                    _ => {}
                }
            }
            if quote == Some(c) {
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
                if c == '$' {
                    *s = &s[2..];
                    cmd.children.extend(self.list(s, Some(')'), depth + 1));
                } else {
                    let (mut script, rest) = s[1..].split_once('`').unwrap();
                    cmd.children.extend(self.list(&mut script, None, depth + 1));
                    *s = rest;
                }
                let offset = value.len();
                value.push_str(&start[..start.len() - s.len()]);
                expansions.push(offset..value.len());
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
                value.push(take_char(s));
            }
        }
        if quote.is_some() {
            self.error.get_or_insert("unclosed shell quote");
        }
        Word {
            text: value,
            expansions,
        }
    }

    fn emit(
        &mut self,
        mut cmd: Command,
        after: Option<Connector>,
        depth: usize,
        out: &mut Vec<CommandSegment>,
    ) {
        let (program, args) = self.unwrap(cmd.words, depth);
        let mut targets: Vec<_> = cmd
            .redirects
            .iter()
            .filter(|r| {
                r.operator.contains('>')
                    && !(r.operator.ends_with(">&")
                        && (r.target == "-" || r.target.bytes().all(|c| c.is_ascii_digit())))
            })
            .map(|r| r.target.clone())
            .collect();

        let start = out.len();
        match shell_script(&program, &args) {
            Err(reason) => {
                self.error.get_or_insert(reason);
            }
            Ok(Some(_)) if self.shell_depth == MAX_SHELL_DEPTH => {
                self.error.get_or_insert("nested shell depth exceeds 4");
            }
            Ok(Some(script)) => {
                self.shell_depth += 1;
                out.extend(self.list(&mut script.as_str(), None, depth + 1));
                self.shell_depth -= 1;
            }
            Ok(None) => {}
        }
        if program.is_empty() {
            out.append(&mut cmd.children);
        }
        if start < out.len() {
            out[start].redirections.extend(cmd.redirects);
            out[start].write_targets.extend(targets);
            if after.is_some() {
                out.last_mut().unwrap().connector_after = after;
            }
        } else if !program.is_empty() || !cmd.redirects.is_empty() {
            write_targets(&program, &args, &mut targets);
            out.push(CommandSegment {
                program,
                args,
                raw_tokens: cmd.raw,
                connector_after: after,
                redirections: cmd.redirects,
                write_targets: targets,
                is_nested: depth != 0,
            });
        }
        out.extend(cmd.children);
    }

    fn unwrap(&mut self, words: Vec<Word>, depth: usize) -> (String, Vec<String>) {
        let mut words = std::collections::VecDeque::from(words);
        while let Some(word) = words.pop_front() {
            if word.text.split_once('=').is_some_and(|(k, _)| {
                !k.is_empty() && k.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
            }) {
                continue;
            }
            let name = basename(&word.text);
            let value_flags: &[&str] = match name.as_str() {
                "sudo" => &[
                    "-u", "-g", "-p", "-C", "-h", "-D", "-T", "--user", "--group", "--prompt",
                    "--host", "--chdir",
                ],
                "env" => &["-u", "--unset", "-C", "--chdir"],
                "exec" => &["-a"],
                "time" => &["-f", "-o", "--format", "--output"],
                "xargs" => &[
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
                "command" | "builtin" | "nohup" => &[],
                "do" | "then" | "else" | "if" | "!" => continue,
                "bash" | "sh" | "dash" | "zsh" | "pwsh" | "powershell" | "cmd" => {
                    return (name, words.into_iter().map(Word::script).collect())
                }
                _ => return (name, words.into_iter().map(|w| w.text).collect()),
            };
            while words.front().is_some_and(|a| a.text.starts_with('-')) {
                let flag = words.pop_front().unwrap().script();
                if flag == "--" {
                    break;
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
                    words.pop_front();
                }
            }
        }
        (String::new(), Vec::new())
    }
}

fn basename(word: &str) -> String {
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

// Only -c's next argument is shell source. Later POSIX arguments are $0, $1, ...
fn shell_script(program: &str, args: &[String]) -> Result<Option<String>, &'static str> {
    let mut args = args.iter().map(String::as_str);
    let missing = "missing shell command";
    while let Some(arg) = args.next() {
        let first = match program {
            "bash" | "sh" | "zsh" | "dash" => {
                if !arg.starts_with('-') || arg == "--" {
                    break;
                }
                if !arg.starts_with("--") && arg.contains('c') {
                    return Ok(Some(args.next().ok_or(missing)?.to_owned()));
                }
                if matches!(arg, "-o" | "-O" | "--rcfile" | "--init-file") {
                    args.next();
                }
                continue;
            }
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
        return Ok(Some(script));
    }
    Ok(None)
}

fn file_method(name: &str) -> bool {
    name.eq_ignore_ascii_case("[io.file]::writealltext")
        || name.eq_ignore_ascii_case("[system.io.file]::writealltext")
}

fn write_targets(program: &str, args: &[String], out: &mut Vec<String>) {
    match program {
        "sed" => sed_targets(args, out),
        "dd" => out.extend(
            args.iter()
                .filter_map(|a| a.strip_prefix("of="))
                .map(str::to_owned),
        ),
        "cp" | "mv" | "rm" | "unlink" | "tee" | "truncate" => {
            let mut args = args.iter();
            let mut operands = Vec::new();
            let mut target_dir = None;
            while let Some(arg) = args.next() {
                if arg == "--" {
                    operands.extend(args);
                    break;
                }
                if matches!(program, "mv" | "cp") {
                    if matches!(arg.as_str(), "-t" | "--target-directory") {
                        target_dir = args.next().map(String::as_str);
                        continue;
                    }
                    if let Some(dir) = arg
                        .strip_prefix("-t")
                        .or_else(|| arg.strip_prefix("--target-directory="))
                    {
                        target_dir = Some(dir);
                        continue;
                    }
                    if matches!(arg.as_str(), "-S" | "--suffix") {
                        args.next();
                        continue;
                    }
                }
                if program == "truncate"
                    && matches!(arg.as_str(), "-s" | "--size" | "-r" | "--reference")
                {
                    args.next();
                } else if !arg.starts_with('-') || arg == "-" {
                    operands.push(arg);
                }
            }
            if program != "cp" {
                out.extend(operands.iter().copied().cloned());
            } else if target_dir.is_none() {
                out.extend(operands.last().copied().cloned());
            }
            out.extend(target_dir.map(str::to_owned));
        }
        name if file_method(name) => out.extend(args.first().cloned()),
        _ => powershell_targets(program, args, out),
    }
}

fn sed_targets(args: &[String], out: &mut Vec<String>) {
    let mut inplace = false;
    let mut script = false;
    let mut operands = Vec::new();
    let mut iter = args.iter().peekable();
    while let Some(arg) = iter.next() {
        match arg.as_str() {
            "--" => {
                operands.extend(iter);
                break;
            }
            "-i" => {
                inplace = true;
                if iter
                    .peek()
                    .is_some_and(|a| a.is_empty() || a.as_str() == ".bak")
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
        out.extend(operands.into_iter().skip(usize::from(!script)).cloned());
    }
}

fn powershell_targets(program: &str, args: &[String], out: &mut Vec<String>) {
    let (copy, move_item, remove) = match program {
        "copy-item" | "cpi" => (true, false, false),
        "move-item" | "mi" | "rename-item" | "rni" => (false, true, false),
        "remove-item" | "ri" | "del" => (false, false, true),
        "set-content" | "sc" | "add-content" | "ac" | "out-file" | "new-item" | "ni"
        | "tee-object" | "clear-content" | "clc" => (false, false, false),
        _ => return,
    };
    let mut paths = Vec::new();
    let mut dest = None;
    let mut positionals = Vec::new();
    let mut args = args.iter().map(String::as_str);
    while let Some(arg) = args.next() {
        let Some(flag) = arg.strip_prefix('-') else {
            positionals.push(arg);
            continue;
        };
        let (key, attached) = flag
            .split_once(':')
            .map_or((flag, None), |(k, v)| (k, Some(v)));
        let key = key.to_ascii_lowercase();
        let mut value = || attached.or_else(|| args.next());
        match key.as_str() {
            "path" | "pa" | "p" | "literalpath" | "lp" | "filepath" | "file" | "pspath" => {
                paths.extend(value());
            }
            "destination" | "dest" | "d" | "newname" | "name" => dest = value(),
            "value" | "v" | "encoding" | "inputobject" | "itemtype" | "type" | "filter"
            | "erroraction" | "ea" | "variable" | "width" => {
                value();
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
    if !copy {
        out.extend(paths.into_iter().map(str::to_owned));
    }
    out.extend(dest.map(str::to_owned));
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
        ] {
            assert!(!parsed(raw).has_compound_or_semi, "{raw}");
        }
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
}
