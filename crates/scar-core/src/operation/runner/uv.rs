use super::*;

pub(super) fn route_uv(
    view: ArgView<'_>,
    scope: &mut ExecutionScope,
    tool: &mut ToolScope<'_>,
) -> RunnerStep {
    let args = view.args();
    let mut unproved = false;
    let mut i = 0;

    let mut publish_dynamic = false;
    // 1. Parse `uv` global options until subcommand (`run` vs `publish` vs others).
    // Keep scanning across known-arity dynamic flags (both `--flag "$VAL"` and `--flag="$VAL"`)
    // so `uv --directory="$PKG" run uv publish` and `uv --directory "$PKG" publish` NEVER lose
    // their publish identity.
    while i < args.len() {
        let arg = args[i].as_str();
        if view.is_dyn(i) {
            publish_dynamic = true;
            if let Some((head, _)) = arg.split_once('=') {
                if !head.contains(['$', '`', '*', '?', '[']) {
                    if matches!(head, "--directory" | "--project") {
                        *scope = tool.poison();
                        unproved = true;
                        i += 1;
                        continue;
                    }
                    if uv_global_with_value(head) {
                        unproved = true;
                        i += 1;
                        continue;
                    }
                }
            }
            unproved = true;
            *scope = tool.poison();
            i += 1;
            continue;
        }
        if matches!(arg, "-h" | "--help" | "-V" | "--version") {
            return RunnerStep::Preview;
        }
        if !arg.starts_with('-') {
            break;
        }
        if let Some(dir) = arg.strip_prefix("--directory=") {
            *scope = tool.change_dir(dir);
            i += 1;
            continue;
        }
        if arg == "--directory" {
            let Some(val_idx) = i.checked_add(1).filter(|&idx| idx < args.len()) else {
                return RunnerStep::NotRunner;
            };
            if view.is_dyn(val_idx) {
                *scope = tool.poison();
                unproved = true;
                i += 2;
                continue;
            }
            *scope = tool.change_dir(&args[val_idx]);
            i += 2;
            continue;
        }
        if arg == "--project" || arg.starts_with("--project=") {
            // `--project` changes project discovery independently of cwd; poison scope monotonically.
            *scope = tool.poison();
            if !arg.contains('=') && i + 1 < args.len() && view.is_dyn(i + 1) {
                unproved = true;
            }
            i += if arg.contains('=') { 1 } else { 2 };
            continue;
        }
        if uv_global_no_value(arg) {
            i += 1;
            continue;
        }
        if uv_global_with_value(arg) {
            if !arg.contains('=') && i + 1 < args.len() && view.is_dyn(i + 1) {
                publish_dynamic |= view.is_multi_word(i + 1);
                unproved = true;
            }
            i += if arg.contains('=') { 1 } else { 2 };
            continue;
        }
        unproved = true;
        i += 1;
    }

    if args.get(i).is_some_and(|a| a == "publish") {
        if publish_dynamic {
            *scope = tool.poison();
        }
        return RunnerStep::UvPublish(i + 1);
    }
    if i >= args.len() || args[i] != "run" {
        return RunnerStep::NotRunner;
    }
    i += 1;

    // 2. Parse `uv run` options. Note: `-C KEY=VALUE` is `--config-setting`, NOT chdir!
    // Unify option-head recognition across static and dynamic tokens (`-Ckey=val`, `-Ckey="$VAL"`,
    // `--directory=dir`, `--directory="$DIR"`) so dynamicity ONLY affects trust/credentialing.
    let mut as_module = false;
    while i < args.len() {
        let arg = args[i].as_str();
        let dyn_here = view.is_dyn(i);
        if !dyn_here && arg == "--" {
            i += 1;
            break;
        }
        if !dyn_here && matches!(arg, "-h" | "--help" | "-V" | "--version") {
            return RunnerStep::Preview;
        }
        if !dyn_here && !arg.starts_with('-') {
            break;
        }
        // Short attached value flags (`-Ckey=val`, `-Ckey="$VAL"`, `-wpytest`, `-p3.12`)
        // MUST be checked BEFORE `split_once('=')` so `-Ckey=val` is parsed as `-C` + `key=val`.
        if arg
            .strip_prefix("-C")
            .or_else(|| arg.strip_prefix("-w"))
            .or_else(|| arg.strip_prefix("-p"))
            .is_some_and(|rest| !rest.is_empty())
        {
            if dyn_here {
                unproved = true;
            }
            i += 1;
            continue;
        }
        if let Some((head, val)) = arg.split_once('=') {
            if !head.contains(['$', '`', '*', '?', '[']) {
                if head == "--directory" {
                    if dyn_here {
                        *scope = tool.poison();
                        unproved = true;
                    } else {
                        *scope = tool.change_dir(val);
                    }
                    i += 1;
                    continue;
                }
                if matches!(head, "--project" | "--package") {
                    *scope = tool.poison();
                    if dyn_here {
                        unproved = true;
                    }
                    i += 1;
                    continue;
                }
                if matches!(head, "--script" | "--gui-script") {
                    return RunnerStep::Unproved;
                }
                if uv_run_with_value(head) {
                    if dyn_here {
                        unproved = true;
                    }
                    i += 1;
                    continue;
                }
            }
        }
        if dyn_here {
            return RunnerStep::Unproved;
        }
        if arg == "-m" || arg == "--module" {
            as_module = true;
            i += 1;
            continue;
        }
        if matches!(arg, "--script" | "--gui-script") {
            // Forces Python script execution regardless of extension; do not route as a binary.
            return RunnerStep::Unproved;
        }
        if matches!(arg, "--package" | "--project") {
            *scope = tool.poison();
            if i + 1 >= args.len() {
                return RunnerStep::Unproved;
            }
            if view.is_dyn(i + 1) {
                unproved = true;
            }
            i += 2;
            continue;
        }
        if arg == "--directory" {
            let Some(val_idx) = i.checked_add(1).filter(|&idx| idx < args.len()) else {
                return RunnerStep::Unproved;
            };
            if view.is_dyn(val_idx) {
                *scope = tool.poison();
                unproved = true;
                i += 2;
                continue;
            }
            *scope = tool.change_dir(&args[val_idx]);
            i += 2;
            continue;
        }
        if uv_run_no_value(arg) {
            i += 1;
            continue;
        }
        if uv_run_with_value(arg) {
            if i + 1 >= args.len() {
                return RunnerStep::Unproved;
            }
            if view.is_dyn(i + 1) {
                unproved = true;
            }
            i += 2;
            continue;
        }
        // Unknown `uv run` flag: stop proving target rather than guessing arity.
        return RunnerStep::Unproved;
    }

    if i >= args.len() || view.is_dyn(i) {
        return RunnerStep::Unproved;
    }
    let raw_target = args[i].as_str();
    if as_module {
        let module = raw_target.to_ascii_lowercase();
        return python::routed_python_module(&module, i + 1, RunnerKind::UvRun, unproved);
    }

    // Do not strip `uv run script.py` into a fake binary name.
    if raw_target.ends_with(".py") {
        return RunnerStep::Unproved;
    }

    RunnerStep::Target {
        next_program: crate::shell::basename(raw_target),
        next_offset: i + 1,
        kind: RunnerKind::UvRun,
        is_module: false,
        unproved,
    }
}

fn uv_global_no_value(arg: &str) -> bool {
    matches!(
        arg,
        "-q" | "--quiet"
            | "-v"
            | "--verbose"
            | "--no-color"
            | "--no-progress"
            | "--no-cache"
            | "-n"
            | "--offline"
            | "--no-config"
            | "--native-tls"
            | "--managed-python"
            | "--no-managed-python"
            | "--no-python-downloads"
            | "--preview"
            | "--no-preview"
    )
}

fn uv_global_with_value(arg: &str) -> bool {
    let head = arg.split_once('=').map_or(arg, |(k, _)| k);
    matches!(
        head,
        "--color"
            | "--cache-dir"
            | "--config-file"
            | "--python-preference"
            | "--python-fetch"
            | "--allow-insecure-host"
    )
}

fn uv_run_no_value(arg: &str) -> bool {
    uv_global_no_value(arg)
        || matches!(
            arg,
            "--isolated"
                | "--no-sync"
                | "--frozen"
                | "--locked"
                | "--no-project"
                | "--all-extras"
                | "--all-groups"
                | "--no-dev"
                | "--no-default-groups"
                | "--only-dev"
                | "--exact"
                | "--no-env-file"
                | "--active"
                | "--refresh"
                | "--no-build-isolation"
        )
}

fn uv_run_with_value(arg: &str) -> bool {
    if uv_global_with_value(arg) {
        return true;
    }
    let head = arg.split_once('=').map_or(arg, |(k, _)| k);
    matches!(
        head,
        "-w" | "--with"
            | "--with-editable"
            | "--with-requirements"
            | "-p"
            | "--python"
            | "-C"
            | "--config-setting"
            | "--group"
            | "--only-group"
            | "--no-group"
            | "--extra"
            | "--no-extra"
            | "--env-file"
            | "--index"
            | "--default-index"
            | "--index-url"
            | "--extra-index-url"
            | "--find-links"
            | "--resolution"
            | "--prerelease"
            | "--exclude-newer"
            | "--from"
            | "--max-resolution-depth"
            | "--refresh-package"
    )
}
