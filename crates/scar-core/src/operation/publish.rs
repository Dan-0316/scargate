use super::*;

pub(super) fn classify_publish(
    facts: &mut OperationFacts,
    view: ArgView<'_>,
    start: usize,
    mut tool: ToolScope<'_>,
    runner_unproved: bool,
) {
    let args = view.args();
    let cargo = facts.has_operation(OperationId::PublishCargo);
    let mut project_scope = facts.scope.clone();
    tool.poisoned |= project_scope == ExecutionScope::Unknown;
    let mut saw_preview = false;
    let mut saw_dynamic = runner_unproved;
    let mut publish_pkg: Option<String> = None;
    let mut publish_pkg_conflict = false;
    let mut publish_workspace = false;
    // R8 P0-1: Upfront invariant for `cargo publish` BEFORE any option-consumption branch
    // (such as `-qj $JOBS` advancing `i += 2`) can skip over a dynamic or multi-word argument.
    if cargo && view.any_dynamic_from(start) {
        saw_dynamic = true;
        project_scope = tool.poison();
    }
    let mut i = start;
    while i < args.len() {
        let arg = args[i].as_str();
        if arg == "--" {
            break;
        }
        if view.is_dyn(i) || view.is_multi_word(i) {
            saw_dynamic = true;
            // Simple conservative rule: ANY dynamic or multi-word argument on `cargo publish`
            // (and any multi-word or flag/leading-expansion/leading-glob dynamic argument on
            // `uv`/`npm publish`) poisons publish scope to `Unknown`. Only literal-prefixed
            // single-word artifact paths like `uv publish dist/*.whl` keep their directory scope.
            if cargo || view.is_multi_word(i) || arg.starts_with(['-', '$', '`', '*', '?', '[']) {
                project_scope = tool.poison();
            }
            i += 1;
            continue;
        }
        if matches!(arg, "-h" | "--help" | "-V" | "--version" | "--dry-run") {
            saw_preview = true;
            push_finding(
                &mut facts.findings,
                clean_flag_name(arg),
                FindingKind::Preview,
            );
            i += 1;
            continue;
        }
        if cargo {
            if arg == "-n" {
                saw_preview = true;
                push_finding(&mut facts.findings, "-n".to_owned(), FindingKind::Preview);
                i += 1;
                continue;
            }
            if matches!(arg, "--workspace" | "--all") {
                publish_workspace = true;
                i += 1;
                continue;
            }
            // Safe prefix stripping (NEVER eager `.then_some(&arg[2..])` which panics on 1-byte
            // args like `cargo publish --jobs 1` or multibyte UTF-8!).
            if let Some(pkg) = arg
                .strip_prefix("--package=")
                .or_else(|| arg.strip_prefix("-p="))
                .or_else(|| arg.strip_prefix("-p").filter(|s| !s.is_empty()))
            {
                if publish_pkg.is_some() || pkg.is_empty() {
                    publish_pkg_conflict = true;
                } else {
                    publish_pkg = Some(pkg.to_owned());
                }
                i += 1;
                continue;
            }
            if matches!(arg, "-p" | "--package") {
                if i + 1 < args.len() && !view.is_dyn(i + 1) && !args[i + 1].is_empty() {
                    if publish_pkg.is_some() {
                        publish_pkg_conflict = true;
                    } else {
                        publish_pkg = Some(args[i + 1].clone());
                    }
                    i += 2;
                    continue;
                }
                tool.poisoned = true;
                i += if i + 1 < args.len() { 2 } else { 1 };
                continue;
            }
            // Combined short flags on `cargo publish` (e.g. `-qp b`, `-vp b`, `-qpb`, `-qvp=b`,
            // `-qm crates/a/Cargo.toml`, `-qn`, `-qh`, `-qV`). Stop scanning at value-taking short
            // options `-j` / `-F` / `-Z` so their attached values are never misread as flags.
            if arg.starts_with('-') && !arg.starts_with("--") && arg.len() > 2 {
                let mut consumed_next = false;
                for (byte_idx, ch) in arg[1..].char_indices() {
                    match ch {
                        'h' | 'V' | 'n' => {
                            saw_preview = true;
                            push_finding(
                                &mut facts.findings,
                                format!("-{ch}"),
                                FindingKind::Preview,
                            );
                        }
                        'p' => {
                            let rest = &arg[1 + byte_idx + ch.len_utf8()..];
                            let attached = rest.strip_prefix('=').unwrap_or(rest);
                            if !attached.is_empty() {
                                if publish_pkg.is_some() {
                                    publish_pkg_conflict = true;
                                } else {
                                    publish_pkg = Some(attached.to_owned());
                                }
                            } else if i + 1 < args.len()
                                && !view.is_dyn(i + 1)
                                && !args[i + 1].is_empty()
                            {
                                consumed_next = true;
                                if publish_pkg.is_some() {
                                    publish_pkg_conflict = true;
                                } else {
                                    publish_pkg = Some(args[i + 1].clone());
                                }
                            } else {
                                tool.poisoned = true;
                                if i + 1 < args.len() {
                                    consumed_next = true;
                                }
                            }
                            break;
                        }
                        'm' => {
                            let rest = &arg[1 + byte_idx + ch.len_utf8()..];
                            let attached = rest.strip_prefix('=').unwrap_or(rest);
                            if !attached.is_empty() {
                                if !tool.poisoned {
                                    project_scope = tool.manifest(attached);
                                }
                            } else if i + 1 < args.len()
                                && !view.is_dyn(i + 1)
                                && !args[i + 1].is_empty()
                            {
                                consumed_next = true;
                                if !tool.poisoned {
                                    project_scope = tool.manifest(&args[i + 1]);
                                }
                            } else {
                                project_scope = tool.poison();
                                if i + 1 < args.len() {
                                    consumed_next = true;
                                }
                            }
                            break;
                        }
                        'j' | 'F' | 'Z' => {
                            let rest = &arg[1 + byte_idx + ch.len_utf8()..];
                            if rest.is_empty() && i + 1 < args.len() {
                                consumed_next = true;
                            }
                            break;
                        }
                        _ => {}
                    }
                }
                i += if consumed_next { 2 } else { 1 };
                continue;
            }
            if let Some(path) = arg.strip_prefix("--manifest-path=") {
                if !tool.poisoned {
                    project_scope = tool.manifest(path);
                }
                i += 1;
                continue;
            }
            if matches!(arg, "-m" | "--manifest-path") {
                if i + 1 < args.len() && !view.is_dyn(i + 1) {
                    if !tool.poisoned {
                        project_scope = tool.manifest(&args[i + 1]);
                    }
                    i += 2;
                    continue;
                }
                project_scope = tool.poison();
                i += 1;
                continue;
            }
        }
        if let Some(dir) = arg.strip_prefix("--directory=") {
            project_scope = tool.change_dir(dir);
            i += 1;
            continue;
        }
        if arg == "--directory" {
            if i + 1 < args.len() && !view.is_dyn(i + 1) {
                project_scope = tool.change_dir(&args[i + 1]);
                i += 2;
                continue;
            }
            project_scope = tool.poison();
            i += if i + 1 < args.len() { 2 } else { 1 };
            continue;
        }
        if arg == "--project" || arg.starts_with("--project=") {
            project_scope = tool.poison();
            i += if arg.contains('=') { 1 } else { 2 };
            continue;
        }
        i += 1;
    }

    // Order-independent final scope resolution: Unknown/Outside project location is NEVER
    // overwritten by `-p <name>` or `--workspace` regardless of argument order.
    facts.scope = if tool.poisoned
        || publish_pkg_conflict
        || matches!(project_scope, ExecutionScope::Unknown)
    {
        ExecutionScope::Unknown
    } else if matches!(project_scope, ExecutionScope::Outside) {
        ExecutionScope::Outside
    } else if publish_workspace {
        if publish_pkg.is_some() {
            ExecutionScope::Unknown
        } else {
            let project = match project_scope {
                ExecutionScope::WorktreeRoot => String::new(),
                ExecutionScope::Directory { relative } => relative,
                _ => String::new(),
            };
            ExecutionScope::Workspace { project }
        }
    } else if let Some(name) = publish_pkg {
        let project = match project_scope {
            ExecutionScope::WorktreeRoot => String::new(),
            ExecutionScope::Directory { relative } => relative,
            _ => String::new(),
        };
        ExecutionScope::Package { project, name }
    } else {
        project_scope
    };

    // Only exempt a release as Preview when preview is statically proved without dynamic ambiguity.
    if saw_preview && !saw_dynamic {
        facts.mode = ExecutionMode::Preview;
    } else {
        facts.mode = ExecutionMode::Execute;
    }
}

pub(super) fn classify_twine(facts: &mut OperationFacts, view: ArgView<'_>, runner_unproved: bool) {
    let args = view.args();
    let Some(first) = args.first() else {
        return;
    };
    if view.is_dyn(0) || first != "upload" {
        return;
    }
    facts.operations.push(OperationId::PublishTwine);
    let mut saw_preview = false;
    let mut saw_dynamic = runner_unproved;
    for (idx, arg) in args.iter().enumerate().skip(1) {
        if arg == "--" {
            break;
        }
        if view.is_dyn(idx) {
            saw_dynamic = true;
            continue;
        }
        if matches!(arg.as_str(), "-h" | "--help" | "--version") {
            saw_preview = true;
            push_finding(
                &mut facts.findings,
                clean_flag_name(arg),
                FindingKind::Preview,
            );
        }
    }
    facts.mode = if saw_preview && !saw_dynamic {
        ExecutionMode::Preview
    } else {
        ExecutionMode::Execute
    };
}

pub(super) fn classify_gh(facts: &mut OperationFacts, view: ArgView<'_>, runner_unproved: bool) {
    let args = view.args();
    if args.len() < 2 || view.is_dyn(0) || view.is_dyn(1) {
        return;
    }
    if args[0] != "release" || args[1] != "create" {
        return;
    }
    facts.operations.push(OperationId::ReleaseGithub);
    let mut saw_preview = false;
    let mut saw_dynamic = runner_unproved;
    for (idx, arg) in args.iter().enumerate().skip(2) {
        if arg == "--" {
            break;
        }
        if view.is_dyn(idx) {
            saw_dynamic = true;
            continue;
        }
        if matches!(arg.as_str(), "-h" | "--help") {
            saw_preview = true;
            push_finding(
                &mut facts.findings,
                clean_flag_name(arg),
                FindingKind::Preview,
            );
        }
    }
    facts.mode = if saw_preview && !saw_dynamic {
        ExecutionMode::Preview
    } else {
        ExecutionMode::Execute
    };
}
