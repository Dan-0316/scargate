use super::*;

pub(super) fn route_poetry(
    view: ArgView<'_>,
    scope: &mut ExecutionScope,
    tool: &mut ToolScope<'_>,
) -> RunnerStep {
    let args = view.args();
    let mut unproved = false;
    let mut i = 0;

    let mut run = false;
    // Directory and display flags work on both sides of "run". Project selection
    // belongs to the global option list only.
    while i < args.len() {
        let arg = args[i].as_str();
        let dyn_here = view.is_dyn(i);
        if !dyn_here {
            match arg {
                "run" if !run => {
                    run = true;
                    i += 1;
                    continue;
                }
                "--" if run => {
                    i += 1;
                    break;
                }
                "-h" | "--help" | "-V" | "--version" => return RunnerStep::Preview,
                _ if !arg.starts_with('-') => break,
                _ => {}
            }
        }
        if let Some(dir) = arg
            .strip_prefix("--directory=")
            .or_else(|| arg.strip_prefix("-C="))
            .or_else(|| arg.strip_prefix("-C").filter(|s| !s.is_empty()))
        {
            if dyn_here {
                *scope = tool.poison();
                unproved = true;
            } else {
                *scope = tool.change_dir(dir);
            }
            i += 1;
            continue;
        }
        if !run
            && arg
                .strip_prefix("--project=")
                .or_else(|| arg.strip_prefix("-P="))
                .or_else(|| arg.strip_prefix("-P").filter(|s| !s.is_empty()))
                .is_some()
        {
            *scope = tool.poison();
            if dyn_here {
                unproved = true;
            }
            i += 1;
            continue;
        }
        if dyn_here {
            return RunnerStep::Unproved;
        }
        if matches!(arg, "-C" | "--directory") {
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
        if !run && matches!(arg, "-P" | "--project") {
            if i + 1 >= args.len() {
                return RunnerStep::Unproved;
            }
            *scope = tool.poison();
            if view.is_dyn(i + 1) {
                unproved = true;
            }
            i += 2;
            continue;
        }
        if matches!(
            arg,
            "-q" | "--quiet"
                | "-v"
                | "-vv"
                | "-vvv"
                | "--verbose"
                | "--ansi"
                | "--no-ansi"
                | "-n"
                | "--no-interaction"
                | "--no-plugins"
                | "--no-cache"
        ) {
            i += 1;
            continue;
        }
        return RunnerStep::Unproved;
    }

    if !run {
        return RunnerStep::NotRunner;
    }
    if i >= args.len() || view.is_dyn(i) {
        return RunnerStep::Unproved;
    }
    let raw_target = args[i].as_str();
    RunnerStep::Target {
        next_program: crate::shell::basename(raw_target),
        next_offset: i + 1,
        kind: RunnerKind::PoetryRun,
        is_module: false,
        unproved,
    }
}
