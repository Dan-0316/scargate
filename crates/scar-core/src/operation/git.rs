use super::*;

pub(super) fn classify_git(
    facts: &mut OperationFacts,
    view: ArgView<'_>,
    mut tool: ToolScope<'_>,
    runner_unproved: bool,
) {
    let args = view.args();
    let mut i = 0;
    while i < args.len() {
        if view.is_dyn(i) {
            facts.scope = tool.poison();
            i += 1;
            continue;
        }
        let arg = args[i].as_str();
        if matches!(arg, "-h" | "--help" | "-v" | "--version") {
            facts.mode = ExecutionMode::Preview;
            return;
        }
        if !arg.starts_with('-') {
            break;
        }
        if arg == "-C" {
            if i + 1 >= args.len() || view.is_dyn(i + 1) {
                facts.scope = tool.poison();
                i += 2;
                continue;
            }
            facts.scope = tool.change_dir(&args[i + 1]);
            i += 2;
            continue;
        }
        if matches!(
            arg,
            "-c" | "--git-dir" | "--work-tree" | "--namespace" | "--super-prefix" | "--config-env"
        ) {
            i += 2;
            continue;
        }
        if arg.starts_with("--git-dir=")
            || arg.starts_with("--work-tree=")
            || arg.starts_with("--namespace=")
            || arg.starts_with("--super-prefix=")
            || arg.starts_with("--config-env=")
            || matches!(
                arg,
                "--no-pager"
                    | "-p"
                    | "--paginate"
                    | "-P"
                    | "--no-optional-locks"
                    | "--bare"
                    | "--no-replace-objects"
                    | "--literal-pathspecs"
                    | "--glob-pathspecs"
                    | "--noglob-pathspecs"
                    | "--icase-pathspecs"
            )
        {
            i += 1;
            continue;
        }
        return;
    }

    if i >= args.len() || view.is_dyn(i) {
        return;
    }
    let sub = args[i].as_str();
    let rest = &args[i + 1..];
    let rest_offset = i + 1;
    let mut saw_help = false;
    let mut saw_dynamic = runner_unproved;
    let mut push_ops = |op: OperationId| {
        if !facts.operations.contains(&op) {
            facts.operations.push(op);
        }
    };

    let mut after_dd = false;
    let mut idx = 0;
    while idx < rest.len() {
        let arg = rest[idx].as_str();
        let dyn_here = view.is_dyn(rest_offset + idx);
        if dyn_here {
            saw_dynamic = true;
        }
        if !after_dd && arg == "--" {
            after_dd = true;
            idx += 1;
            continue;
        }
        if !after_dd && matches!(arg, "-h" | "--help") {
            saw_help = true;
        }
        match sub {
            "push" => {
                if !after_dd {
                    if matches!(
                        arg,
                        "--force" | "--force-with-lease" | "--force-if-includes"
                    ) || arg.starts_with("--force-with-lease=")
                        || (!arg.starts_with("--")
                            && arg.starts_with('-')
                            && arg[1..].contains('f'))
                    {
                        push_ops(OperationId::GitPushForce);
                    }
                    // Note: `git push -n` is `--dry-run`, NOT `--no-verify`!
                    if arg == "--no-verify" {
                        push_ops(OperationId::GitSkipChecks);
                    }
                    if matches!(
                        arg,
                        "-o" | "--push-option" | "--repo" | "--receive-pack" | "--exec"
                    ) {
                        idx += 2;
                        continue;
                    }
                }
                // Force refspec `+branch` or `+src:dst` (positional arg).
                if (after_dd || !arg.starts_with('-')) && arg.starts_with('+') && arg.len() > 1 {
                    push_ops(OperationId::GitPushForce);
                }
            }
            "reset" => {
                if !after_dd && arg == "--hard" {
                    push_ops(OperationId::GitResetHard);
                }
            }
            "clean" => {
                if !after_dd {
                    if arg == "--force"
                        || (!arg.starts_with("--")
                            && arg.starts_with('-')
                            && arg[1..].contains('f'))
                    {
                        push_ops(OperationId::GitCleanForce);
                    }
                    if matches!(arg, "-e" | "--exclude") {
                        idx += 2;
                        continue;
                    }
                }
            }
            "commit" => {
                if !after_dd {
                    if arg == "--amend" {
                        push_ops(OperationId::GitCommitAmend);
                    }
                    if arg == "--no-verify" {
                        push_ops(OperationId::GitSkipChecks);
                    } else if !arg.starts_with("--") && arg.starts_with('-') && arg.len() >= 2 {
                        // Scan bundled short flags char-by-char and stop at value-taking options
                        // so `-mnotes` does NOT misread `n` in `notes` as `-n`, and `-S` (optional
                        // attached keyid) does NOT swallow a following `--amend`.
                        let chars: Vec<char> = arg[1..].chars().collect();
                        let mut skip_next = false;
                        for (pos, &c) in chars.iter().enumerate() {
                            match c {
                                'n' => push_ops(OperationId::GitSkipChecks),
                                'm' | 'F' | 'c' | 'C' | 't' => {
                                    if pos + 1 == chars.len() {
                                        skip_next = true;
                                    }
                                    break;
                                }
                                'S' | 'u' => {
                                    // Optional attached value only; never consumes the next token.
                                    break;
                                }
                                _ => {}
                            }
                        }
                        if skip_next {
                            idx += 2;
                            continue;
                        }
                    } else if matches!(
                        arg,
                        "--message"
                            | "--file"
                            | "--reedit-message"
                            | "--reuse-message"
                            | "--fixup"
                            | "--squash"
                            | "--author"
                            | "--date"
                            | "--template"
                            | "--trailer"
                    ) {
                        idx += 2;
                        continue;
                    }
                }
            }
            "merge" => {
                if !after_dd {
                    if arg == "--no-verify" {
                        push_ops(OperationId::GitSkipChecks);
                    }
                    if matches!(
                        arg,
                        "-m" | "-F" | "-s" | "--strategy" | "-X" | "--strategy-option"
                    ) {
                        idx += 2;
                        continue;
                    }
                }
            }
            _ => break,
        }
        idx += 1;
    }

    if saw_help && !saw_dynamic {
        facts.mode = ExecutionMode::Preview;
    }
}
