use super::*;

pub(super) fn classify_cargo(
    facts: &mut OperationFacts,
    view: ArgView<'_>,
    mut tool: ToolScope<'_>,
) {
    let args = view.args();
    let mut i = 0;
    // Skip cargo global flags before subcommand (`+nightly`, `--color`, `-q`, `-v`, `-C`, `--config`, `-Z`).
    // Never abort before inspecting the subcommand on dynamic `-C`, so `cargo -C "$DIR" publish`
    // retains its `PublishCargo` identity with `scope = Unknown`.
    while i < args.len() {
        if view.is_dyn(i) {
            facts.scope = tool.poison();
            i += 1;
            continue;
        }
        let arg = args[i].as_str();
        if arg.starts_with('+') {
            i += 1;
            continue;
        }
        if matches!(arg, "-h" | "--help" | "-V" | "--version") {
            facts.mode = ExecutionMode::Preview;
            return;
        }
        if !arg.starts_with('-') {
            break;
        }
        if arg == "-C" {
            if i + 1 >= args.len() {
                facts.scope = ExecutionScope::Unknown;
                return;
            }
            if view.is_dyn(i + 1) {
                facts.scope = tool.poison();
                i += 2;
                continue;
            }
            facts.scope = tool.change_dir(&args[i + 1]);
            i += 2;
            continue;
        }
        if matches!(arg, "--color" | "--config" | "-Z") {
            if i + 1 < args.len()
                && (view.is_multi_word(i + 1) || (arg == "--config" && view.is_dyn(i + 1)))
            {
                facts.scope = tool.poison();
            }
            i += 2;
            continue;
        }
        if arg.starts_with("--color=")
            || arg.starts_with("--config=")
            || matches!(
                arg,
                "-v" | "-vv"
                    | "--verbose"
                    | "-q"
                    | "--quiet"
                    | "--frozen"
                    | "--locked"
                    | "--offline"
            )
        {
            i += 1;
            continue;
        }
        i += 1;
    }

    if i >= args.len() || view.is_dyn(i) {
        return;
    }
    let sub = args[i].as_str();
    i += 1;
    match sub {
        "test" | "t" => {
            facts.operations.push(OperationId::TestCargo);
            facts.selection = TestSelection::Default;
            classify_cargo_test_args(facts, view, i, &tool);
        }
        "publish" => {
            facts.operations.push(OperationId::PublishCargo);
            classify_publish(facts, view, i, tool, false);
        }
        _ => {}
    }
}

#[derive(Default)]
struct CargoSelection {
    workspace: bool,
    exclude: bool,
    packages: Vec<String>,
}

fn classify_cargo_test_args(
    facts: &mut OperationFacts,
    view: ArgView<'_>,
    start: usize,
    tool: &ToolScope<'_>,
) {
    let args = view.args();
    let mut mode = TestMode::new(facts, view.segment);
    let mut selection = CargoSelection::default();
    let mut in_libtest = false;
    let mut i = start;

    while i < args.len() {
        let arg = args[i].as_str();
        let dyn_here = view.is_dyn(i);

        if !in_libtest && arg == "--" {
            in_libtest = true;
            i += 1;
            continue;
        }
        if dyn_here {
            // Inspect static option prefix before skipping so `--manifest-path="$M"` or
            // `-p="$P"` / `--package="$P"` immediately taints scope/target_scope.
            if let Some((head, _)) = arg.split_once('=') {
                if head == "--manifest-path" {
                    facts.scope = ExecutionScope::Unknown;
                } else if matches!(head, "-p" | "--package" | "--exclude") {
                    facts.target_scope = Some(ExecutionScope::Unknown);
                }
            } else if arg.starts_with("-p") {
                facts.target_scope = Some(ExecutionScope::Unknown);
            }
            push_finding(&mut facts.findings, "<dynamic-arg>", FindingKind::Dynamic);
            mode.unrecognized = true;
            facts.unknown_option_ambiguous = true;
            facts.selection = TestSelection::Unknown;
            i += 1;
            continue;
        }
        if !arg.starts_with('-') || arg == "-" {
            if facts.selection != TestSelection::Unknown {
                facts.selection = TestSelection::Restricted;
            }
            i += 1;
            continue;
        }

        let table = if in_libtest {
            LIBTEST_OPTIONS
        } else {
            CARGO_TEST_OPTIONS
        };

        let (name, inline_val) = match arg.split_once('=') {
            Some((k, v)) => (k, Some(v)),
            None => (arg, None),
        };

        // Handle repeated short verbosity (`-vv`) or combined short flags (`-qr`).
        if !arg.starts_with("--") && inline_val.is_none() && arg.len() > 2 {
            let mut all_matched = true;
            let mut consumed_next = false;
            let chars: Vec<char> = arg[1..].chars().collect();
            for (pos, &ch) in chars.iter().enumerate() {
                let short = format!("-{ch}");
                let Some(def) = lookup_option(table, &short) else {
                    all_matched = false;
                    mode.unrecognized = true;
                    facts.unknown_option_ambiguous = true;
                    push_finding(&mut facts.findings, short, FindingKind::Unrecognized);
                    continue;
                };
                match def.arity {
                    Arity::None | Arity::InlineOptional => {
                        apply_cargo_option_role(
                            facts,
                            &short,
                            def.role,
                            None,
                            &mut mode,
                            &mut selection,
                            tool,
                        );
                    }
                    Arity::Required | Arity::Optional => {
                        let rest: String = chars[pos + 1..].iter().collect();
                        let val = if !rest.is_empty() {
                            Some(rest)
                        } else if i + 1 < args.len() && !args[i + 1].starts_with('-') {
                            consumed_next = true;
                            if view.is_dyn(i + 1) {
                                mode.unrecognized = true;
                                facts.unknown_option_ambiguous = true;
                                facts.selection = TestSelection::Unknown;
                                push_finding(
                                    &mut facts.findings,
                                    short.clone(),
                                    FindingKind::Dynamic,
                                );
                                None
                            } else {
                                Some(args[i + 1].clone())
                            }
                        } else {
                            None
                        };
                        apply_cargo_option_role(
                            facts,
                            &short,
                            def.role,
                            val.as_deref(),
                            &mut mode,
                            &mut selection,
                            tool,
                        );
                        break;
                    }
                }
            }
            let _ = all_matched;
            i += if consumed_next { 2 } else { 1 };
            continue;
        }

        let Some(def) = lookup_option(table, name) else {
            mode.unrecognized = true;
            push_finding(
                &mut facts.findings,
                clean_flag_name(name),
                FindingKind::Unrecognized,
            );
            if inline_val.is_none() && i + 1 < args.len() && !args[i + 1].starts_with('-') {
                facts.unknown_option_ambiguous = true;
                facts.selection = TestSelection::Unknown;
                i += 2;
                continue;
            }
            i += 1;
            continue;
        };

        let mut value = inline_val;
        match def.arity {
            Arity::None => {
                if inline_val.is_some() {
                    mode.invalid = true;
                    push_finding(
                        &mut facts.findings,
                        clean_flag_name(name),
                        FindingKind::Invalid,
                    );
                }
                i += 1;
            }
            Arity::InlineOptional => {
                i += 1;
            }
            Arity::Required => {
                if value.is_none() {
                    if i + 1 >= args.len() {
                        mode.invalid = true;
                        push_finding(
                            &mut facts.findings,
                            clean_flag_name(name),
                            FindingKind::Invalid,
                        );
                        i += 1;
                        continue;
                    }
                    if view.is_dyn(i + 1) {
                        if def.role == OptionRole::Directory {
                            facts.scope = ExecutionScope::Unknown;
                        }
                        mode.unrecognized = true;
                        facts.unknown_option_ambiguous = true;
                        facts.selection = TestSelection::Unknown;
                        push_finding(
                            &mut facts.findings,
                            clean_flag_name(name),
                            FindingKind::Dynamic,
                        );
                        i += 2;
                        continue;
                    }
                    if args[i + 1].starts_with('-') && args[i + 1].len() > 1 {
                        mode.invalid = true;
                        push_finding(
                            &mut facts.findings,
                            clean_flag_name(name),
                            FindingKind::Invalid,
                        );
                        i += 1;
                        continue;
                    }
                    value = Some(args[i + 1].as_str());
                    i += 2;
                } else {
                    i += 1;
                }
            }
            Arity::Optional => {
                if value.is_none() && i + 1 < args.len() && !args[i + 1].starts_with('-') {
                    if view.is_dyn(i + 1) {
                        mode.unrecognized = true;
                        facts.unknown_option_ambiguous = true;
                        facts.selection = TestSelection::Unknown;
                        push_finding(
                            &mut facts.findings,
                            clean_flag_name(name),
                            FindingKind::Dynamic,
                        );
                    } else {
                        value = Some(args[i + 1].as_str());
                    }
                    i += 2;
                } else {
                    i += 1;
                }
            }
        }

        apply_cargo_option_role(
            facts,
            name,
            def.role,
            value,
            &mut mode,
            &mut selection,
            tool,
        );
    }

    // R3 P1-1 & R4 P0-2: Cargo workspace & project-bound package selection soundness.
    // Order-independent: finalize project location vs package/workspace requirement AFTER
    // parsing all flags.
    // - Unknown/Outside project location is NEVER overwritten by `-p <name>`.
    // - `cargo test --workspace` / `--all` (without `--exclude`/`-p`) proves full workspace coverage.
    // - `cargo test -p a` binds `Package { project, name: "a" }` to the resolved Cargo project root.
    // - `cargo test` (even with `--manifest-path Cargo.toml`!) without `--workspace`/`--all` may
    //   only run `[workspace] default-members`, so keep it `Restricted` (authorizes plain
    //   same-project `cargo publish`, NEVER `cargo publish -p b` or `cargo publish --workspace`).
    if tool.poisoned || matches!(facts.scope, ExecutionScope::Unknown) {
        facts.scope = ExecutionScope::Unknown;
    } else if matches!(facts.scope, ExecutionScope::Outside) {
        // Keep `Outside` monotonically; never authorize.
    } else if selection.exclude
        || selection.packages.len() > 1
        || (selection.workspace && !selection.packages.is_empty())
    {
        facts.selection = TestSelection::Unknown;
        facts.target_scope = Some(ExecutionScope::Unknown);
    } else if let [pkg] = selection.packages.as_slice() {
        if facts.selection != TestSelection::Unknown {
            facts.selection = TestSelection::Restricted;
        }
        if !matches!(facts.target_scope, Some(ExecutionScope::Unknown)) {
            let project = match &facts.scope {
                ExecutionScope::WorktreeRoot => String::new(),
                ExecutionScope::Directory { relative } => relative.clone(),
                _ => String::new(),
            };
            facts.target_scope = Some(ExecutionScope::Package {
                project,
                name: pkg.clone(),
            });
        }
    } else if selection.workspace && facts.selection == TestSelection::Default {
        // Bind whole-workspace test credentials to THIS concrete Cargo project location so
        // root `cargo test --workspace` authorizes root `--workspace` / `-p a`, NEVER an
        // unrelated excluded workspace in `cd tools/other && cargo publish ...`.
        let project = match &facts.scope {
            ExecutionScope::WorktreeRoot => String::new(),
            ExecutionScope::Directory { relative } => relative.clone(),
            _ => String::new(),
        };
        facts.target_scope = Some(ExecutionScope::Workspace { project });
    } else if !selection.workspace && facts.selection == TestSelection::Default {
        facts.selection = TestSelection::Restricted;
    }

    facts.mode = mode.finish();
}

fn apply_cargo_option_role(
    facts: &mut OperationFacts,
    flag: &str,
    role: OptionRole,
    value: Option<&str>,
    mode: &mut TestMode,
    selection: &mut CargoSelection,
    tool: &ToolScope<'_>,
) {
    match role {
        OptionRole::Preview => {
            mode.preview = true;
            push_finding(
                &mut facts.findings,
                clean_flag_name(flag),
                FindingKind::Preview,
            );
        }
        OptionRole::Selection => {
            if matches!(flag, "--workspace" | "--all") {
                selection.workspace = true;
            } else if flag == "--exclude" {
                selection.exclude = true;
            } else if matches!(flag, "-p" | "--package") {
                if let Some(pkg) = value.filter(|v| !v.is_empty()) {
                    selection.packages.push(pkg.to_owned());
                } else {
                    facts.selection = TestSelection::Unknown;
                    facts.target_scope = Some(ExecutionScope::Unknown);
                }
            } else if facts.selection != TestSelection::Unknown {
                facts.selection = TestSelection::Restricted;
            }
        }
        OptionRole::Unsupported => {
            mode.invalid = true;
            push_finding(
                &mut facts.findings,
                clean_flag_name(flag),
                FindingKind::Unsupported,
            );
        }
        OptionRole::Directory => {
            facts.scope = value.map_or(ExecutionScope::Unknown, |file| tool.manifest(file));
        }
        OptionRole::Normal
        | OptionRole::Configuration
        | OptionRole::Project
        | OptionRole::Conditional => {
            if matches!(flag, "--workspace" | "--all") {
                selection.workspace = true;
            }
        }
    }
}
