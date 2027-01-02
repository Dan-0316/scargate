use super::*;

pub(super) fn route_python(program: &str, view: ArgView<'_>) -> RunnerStep {
    let args = view.args();
    let mut i = 0;
    let mut unproved = false;
    let kind = if program == "py" {
        RunnerKind::PyLauncher
    } else {
        RunnerKind::PythonModule
    };
    // Windows `py` launcher accepts an initial version selector like `-3`, `-3.12`, `-3.12-64`.
    if program == "py" && i < args.len() {
        let first = &args[i];
        if !view.is_dyn(i)
            && first.starts_with('-')
            && first.as_bytes().get(1).is_some_and(u8::is_ascii_digit)
            && first[1..]
                .chars()
                .all(|c| c.is_ascii_digit() || matches!(c, '.' | '-'))
        {
            i += 1;
        }
    }

    while i < args.len() {
        let arg = args[i].as_str();
        if view.is_dyn(i) {
            // Inspect static option head BEFORE giving up on a dynamic token so
            // `python -W"$WARNINGS" -m uv publish`, `python -X"$OPT" -m uv publish`,
            // and `python --check-hash-based-pycs="$M" -m uv publish` still route to
            // the explicit target module with `unproved = true`.
            if let Some((head, _)) = arg.split_once('=') {
                if head == "--check-hash-based-pycs" {
                    unproved = true;
                    i += 1;
                    continue;
                }
            }
            if arg.starts_with('-') && !arg.starts_with("--") && arg.len() >= 2 {
                let mut valid_attached = false;
                for ch in arg[1..].chars() {
                    match ch {
                        'b' | 'B' | 'd' | 'E' | 'i' | 'I' | 'O' | 'P' | 'q' | 's' | 'S' | 'u'
                        | 'v' | 'x' => {}
                        'W' | 'X' => {
                            valid_attached = true;
                            break;
                        }
                        _ => break,
                    }
                }
                if valid_attached {
                    unproved = true;
                    i += 1;
                    continue;
                }
            }
            return RunnerStep::NotRunner;
        }
        if arg == "--" || arg == "-" || !arg.starts_with('-') {
            return RunnerStep::NotRunner;
        }
        if matches!(
            arg,
            "-h" | "--help" | "--help-env" | "--help-xoptions" | "--help-all" | "-V" | "--version"
        ) {
            return RunnerStep::Preview;
        }
        if arg == "-c" || arg.starts_with("-c") {
            return RunnerStep::NotRunner;
        }
        if arg == "-m" {
            let Some(mod_idx) = i.checked_add(1).filter(|&idx| idx < args.len()) else {
                return RunnerStep::NotRunner;
            };
            if view.is_dyn(mod_idx) {
                return RunnerStep::NotRunner;
            }
            let module = args[mod_idx].to_ascii_lowercase();
            return routed_python_module(&module, mod_idx + 1, kind, unproved);
        }
        if let Some(mod_name) = arg.strip_prefix("-m") {
            if mod_name.is_empty() {
                return RunnerStep::NotRunner;
            }
            let module = mod_name.to_ascii_lowercase();
            return routed_python_module(&module, i + 1, kind, unproved);
        }
        if matches!(arg, "-W" | "-X" | "--check-hash-based-pycs") {
            if i + 1 >= args.len() {
                return RunnerStep::NotRunner;
            }
            if view.is_dyn(i + 1) {
                // Known 2-token arity: preserve routing so `python -W "$W" -m uv publish`
                // still triggers publish gates, while `unproved` forbids test credentials.
                unproved = true;
            }
            i += 2;
            continue;
        }
        if arg.starts_with("--check-hash-based-pycs=") {
            i += 1;
            continue;
        }
        if !arg.starts_with("--") && arg.len() >= 2 {
            // Short Python flags can bundle (e.g. `-Bu`, `-Bm pytest`, `-Wignore`, `-Xutf8`).
            let chars: Vec<char> = arg[1..].chars().collect();
            let mut pos = 0;
            let mut ok = true;
            while pos < chars.len() {
                match chars[pos] {
                    'b' | 'B' | 'd' | 'E' | 'i' | 'I' | 'O' | 'P' | 'q' | 's' | 'S' | 'u' | 'v'
                    | 'x' => {
                        pos += 1;
                    }
                    'h' | 'V' => return RunnerStep::Preview,
                    'W' | 'X' => {
                        if pos + 1 == chars.len() {
                            if i + 1 >= args.len() {
                                return RunnerStep::NotRunner;
                            }
                            if view.is_dyn(i + 1) {
                                unproved = true;
                            }
                            i += 1;
                        }
                        break;
                    }
                    'm' => {
                        if pos + 1 < chars.len() {
                            let module: String = chars[pos + 1..].iter().collect();
                            return routed_python_module(
                                &module.to_ascii_lowercase(),
                                i + 1,
                                kind,
                                unproved,
                            );
                        }
                        let Some(mod_idx) = i.checked_add(1).filter(|&idx| idx < args.len()) else {
                            return RunnerStep::NotRunner;
                        };
                        if view.is_dyn(mod_idx) {
                            return RunnerStep::NotRunner;
                        }
                        let module = args[mod_idx].to_ascii_lowercase();
                        return routed_python_module(&module, mod_idx + 1, kind, unproved);
                    }
                    _ => {
                        ok = false;
                        break;
                    }
                }
            }
            if !ok {
                return RunnerStep::NotRunner;
            }
            i += 1;
            continue;
        }
        return RunnerStep::NotRunner;
    }
    RunnerStep::NotRunner
}

pub(super) fn routed_python_module(
    module: &str,
    next_offset: usize,
    kind: RunnerKind,
    unproved: bool,
) -> RunnerStep {
    // Only route explicitly supported Python modules; never masquerade `python -m echo` or
    // `python -m git` as a generic shell binary. Also handle `uv.__main__` / `twine.__main__`.
    let canonical = match module {
        "pytest" | "py.test" => "pytest",
        "twine" | "twine.__main__" => "twine",
        "uv" | "uv.__main__" => "uv",
        "poetry" | "poetry.__main__" => "poetry",
        _ if kind == RunnerKind::UvRun => return RunnerStep::Unproved,
        _ => return RunnerStep::NotRunner,
    };
    RunnerStep::Target {
        is_module: true,
        next_program: canonical.to_owned(),
        next_offset,
        kind,
        unproved,
    }
}
