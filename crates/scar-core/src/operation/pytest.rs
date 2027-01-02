use super::*;

pub(super) fn classify_pytest(
    facts: &mut OperationFacts,
    view: ArgView<'_>,
    test_env_tainted: bool,
    tool: &ToolScope<'_>,
) {
    let args = view.args();
    let seg = view.segment;
    facts.operations.push(OperationId::TestPytest);
    facts.selection = TestSelection::Default;

    if seg.env_overrides_test_options || test_env_tainted {
        push_finding(
            &mut facts.findings,
            "PYTEST_ADDOPTS/PYTEST_PLUGINS",
            FindingKind::Unsupported,
        );
        facts.mode = ExecutionMode::Invalid;
        facts.unknown_option_ambiguous = true;
    }
    let mut mode = TestMode::new(facts, seg);
    let mut saw_lf = false;
    let mut lfnf_none = false;
    let mut after_double_dash = false;
    let mut positional_targets: Vec<String> = Vec::new();
    let mut positional_has_dynamic = false;
    let mut i = 0;

    while i < args.len() {
        let arg = args[i].as_str();
        let dyn_here = view.is_dyn(i);

        if after_double_dash {
            if dyn_here {
                positional_has_dynamic = true;
                facts.selection = TestSelection::Unknown;
                facts.target_scope = Some(ExecutionScope::Unknown);
                facts.unknown_option_ambiguous = true;
                push_finding(
                    &mut facts.findings,
                    "<dynamic-target>",
                    FindingKind::Dynamic,
                );
            } else {
                if facts.selection != TestSelection::Unknown {
                    facts.selection = TestSelection::Restricted;
                }
                positional_targets.push(arg.to_owned());
            }
            i += 1;
            continue;
        }

        if arg == "--" {
            after_double_dash = true;
            i += 1;
            continue;
        }

        if dyn_here {
            // Static `--preview-flag=<dynamic>` (e.g. `--cache-show=*`) still triggers Preview
            // even though its value contains an unquoted glob or expansion.
            if let Some((name, _)) = arg
                .strip_prefix("--")
                .and_then(|_| arg.split_once('='))
                .filter(|(k, _)| !k.contains(['$', '`', '*', '?', '[']))
            {
                if let Some(def) = lookup_option(PYTEST_OPTIONS, name) {
                    if def.role == OptionRole::Preview {
                        mode.preview = true;
                        push_finding(
                            &mut facts.findings,
                            clean_flag_name(name),
                            FindingKind::Preview,
                        );
                        i += 1;
                        continue;
                    }
                }
            }
            // Dynamic argument before `--` could expand to `--collect-only` or `--help`.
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
            positional_targets.push(arg.to_owned());
            i += 1;
            continue;
        }

        if arg.starts_with("--") {
            let (name, inline_val) = match arg.split_once('=') {
                Some((k, v)) => (k, Some(v)),
                None => (arg, None),
            };
            let Some(def) = lookup_option(PYTEST_OPTIONS, name) else {
                mode.unrecognized = true;
                push_finding(
                    &mut facts.findings,
                    clean_flag_name(name),
                    FindingKind::Unrecognized,
                );
                // If an unknown `--flag` lacks `=` and is followed by a non-flag token, we cannot
                // tell whether that token is the option's value or a test target path.
                if inline_val.is_none() && i + 1 < args.len() && !args[i + 1].starts_with('-') {
                    facts.unknown_option_ambiguous = true;
                    facts.selection = TestSelection::Unknown;
                    i += 2;
                    continue;
                }
                i += 1;
                continue;
            };

            let mut value: Option<&str> = inline_val;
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
                            // An unquoted/dynamic value (e.g. `--ignore $V`) can split into
                            // extra flags like `--collect-only`. Never allow team toggle to bypass.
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
                        let next = args[i + 1].as_str();
                        // pytest's argparse rejects option-like tokens as values for required flags
                        // (e.g. `pytest -k "--help"` fails with an argument error).
                        if next.starts_with('-') && next.len() > 1 {
                            mode.invalid = true;
                            push_finding(
                                &mut facts.findings,
                                clean_flag_name(name),
                                FindingKind::Invalid,
                            );
                            i += 1;
                            continue;
                        }
                        value = Some(next);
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

            apply_pytest_option_role(
                facts,
                name,
                def.role,
                value,
                &mut mode,
                &mut saw_lf,
                &mut lfnf_none,
            );
            continue;
        }

        // Short option(s): e.g., `-q`, `-qh`, `-rs`, `-co`, `-k=--help`, `-kexpr`.
        if let Some((head, val)) = arg.split_once('=') {
            if let Some(def) = lookup_option(PYTEST_OPTIONS, head) {
                if def.arity == Arity::None {
                    mode.invalid = true;
                    push_finding(
                        &mut facts.findings,
                        clean_flag_name(head),
                        FindingKind::Invalid,
                    );
                } else {
                    apply_pytest_option_role(
                        facts,
                        head,
                        def.role,
                        Some(val),
                        &mut mode,
                        &mut saw_lf,
                        &mut lfnf_none,
                    );
                }
            } else {
                mode.unrecognized = true;
                facts.unknown_option_ambiguous = true;
                push_finding(
                    &mut facts.findings,
                    clean_flag_name(head),
                    FindingKind::Unrecognized,
                );
            }
            i += 1;
            continue;
        }

        let chars: Vec<char> = arg[1..].chars().collect();
        let mut pos = 0;
        let mut consumed_next = false;
        while pos < chars.len() {
            let mut short_buf = [0u8; 5];
            short_buf[0] = b'-';
            let ch_len = chars[pos].encode_utf8(&mut short_buf[1..]).len();
            let short_name = std::str::from_utf8(&short_buf[..1 + ch_len]).unwrap_or("-?");
            let Some(def) = lookup_option(PYTEST_OPTIONS, short_name) else {
                mode.unrecognized = true;
                facts.unknown_option_ambiguous = true;
                push_finding(
                    &mut facts.findings,
                    clean_flag_name(short_name),
                    FindingKind::Unrecognized,
                );
                pos += 1;
                continue;
            };
            match def.arity {
                Arity::None | Arity::InlineOptional => {
                    apply_pytest_option_role(
                        facts,
                        short_name,
                        def.role,
                        None,
                        &mut mode,
                        &mut saw_lf,
                        &mut lfnf_none,
                    );
                    pos += 1;
                }
                Arity::Required | Arity::Optional => {
                    // Remaining characters in the same short bundle become the flag's value
                    // (e.g. `-co` -> `-c o`, `-rs` -> `-r s`).
                    let rest: String = chars[pos + 1..].iter().collect();
                    let val_owned: Option<String> = if !rest.is_empty() {
                        Some(rest)
                    } else if i + 1 < args.len() {
                        if view.is_dyn(i + 1) {
                            // Dynamic value (e.g. `pytest -k $FILTER`) can word-split into
                            // `--collect-only`; always reject credentialing even with opt-in toggle.
                            mode.unrecognized = true;
                            facts.unknown_option_ambiguous = true;
                            facts.selection = TestSelection::Unknown;
                            push_finding(
                                &mut facts.findings,
                                short_name.to_owned(),
                                FindingKind::Dynamic,
                            );
                            consumed_next = true;
                            None
                        } else if args[i + 1].starts_with('-') && args[i + 1].len() > 1 {
                            mode.invalid = true;
                            push_finding(
                                &mut facts.findings,
                                short_name.to_owned(),
                                FindingKind::Invalid,
                            );
                            None
                        } else {
                            consumed_next = true;
                            Some(args[i + 1].clone())
                        }
                    } else {
                        mode.invalid = true;
                        push_finding(
                            &mut facts.findings,
                            short_name.to_owned(),
                            FindingKind::Invalid,
                        );
                        None
                    };
                    apply_pytest_option_role(
                        facts,
                        short_name,
                        def.role,
                        val_owned.as_deref(),
                        &mut mode,
                        &mut saw_lf,
                        &mut lfnf_none,
                    );
                    break;
                }
            }
        }
        i += if consumed_next { 2 } else { 1 };
    }

    if saw_lf && lfnf_none {
        mode.preview = true;
        push_finding(&mut facts.findings, "--lfnf=none", FindingKind::Preview);
    }

    // Derive `target_scope` whenever positional test targets are given (from either root OR a
    // subdirectory, so `cd packages/a && pytest ../b/tests` resolves `target_scope=packages/b`
    // and never authorizes `packages/a`, `pytest ../b/tests ../c/tests` resolves `Unknown` rather
    // than falling back to cwd, and `pytest packages/a/tests/test_a.py` never authorizes root).
    if !positional_targets.is_empty()
        && !positional_has_dynamic
        && facts.selection != TestSelection::Unknown
    {
        facts.target_scope = derive_pytest_target_scope(
            &positional_targets,
            &facts.scope,
            tool.root,
            tool.cwd.as_deref(),
            tool.resolver,
        );
        if matches!(facts.target_scope, Some(ExecutionScope::Unknown)) {
            facts.selection = TestSelection::Unknown;
        }
    }

    // Precedence: Preview > Invalid/Unsupported > Unrecognized > Execute.
    facts.mode = mode.finish();
}

fn apply_pytest_option_role(
    facts: &mut OperationFacts,
    flag: &str,
    role: OptionRole,
    value: Option<&str>,
    mode: &mut TestMode,
    saw_lf: &mut bool,
    lfnf_none: &mut bool,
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
        OptionRole::Conditional => {
            // `--lfnf=none` only skips execution when combined with `--lf` / `--last-failed`.
            match value {
                Some(v) if v.eq_ignore_ascii_case("all") => {}
                Some(v) if v.eq_ignore_ascii_case("none") => {
                    *lfnf_none = true;
                }
                _ => {
                    mode.invalid = true;
                    push_finding(
                        &mut facts.findings,
                        clean_flag_name(flag),
                        FindingKind::Invalid,
                    );
                }
            }
        }
        OptionRole::Selection => {
            if matches!(flag, "--lf" | "--last-failed") {
                *saw_lf = true;
            }
            if facts.selection != TestSelection::Unknown {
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
            // `--rootdir` changes pytest project discovery WITHOUT changing process cwd.
            // Never overwrite `facts.scope` or `facts.effective_cwd` to claim another package's cwd.
            facts.selection = TestSelection::Unknown;
            push_finding(
                &mut facts.findings,
                clean_flag_name(flag),
                FindingKind::Unsupported,
            );
            mode.invalid = true;
        }
        OptionRole::Configuration => {
            // Guard against `-o addopts=--collect-only` smuggling preview modes through ini overrides.
            if matches!(flag, "-o" | "--override-ini") {
                if let Some(v) = value {
                    let key = v.split_once('=').map_or(v, |(k, _)| k).trim();
                    if key.eq_ignore_ascii_case("addopts") {
                        mode.invalid = true;
                        push_finding(
                            &mut facts.findings,
                            "-o addopts".to_owned(),
                            FindingKind::Unsupported,
                        );
                    }
                }
            }
        }
        OptionRole::Normal | OptionRole::Project => {}
    }
}

/// Derive the concrete target scope from explicit positional pytest targets.
///
/// INVARIANT (monotonic unknown / no cross-package fallback):
/// - If every target resolves to the same single package/directory -> `Some(Directory { relative })`.
/// - If targets span multiple distinct directories or mix root + subpackage -> `Some(Unknown)`
///   (NEVER `None`, which would falsely fall back to `cwd`).
/// - If every target is root-level (`tests/test_basic.py`, `.`) and `cwd_scope == WorktreeRoot`
///   -> `None` (single-package root test authorizes root only).
/// - If every target is root-level when invoked from a subdirectory (`cd packages/a && pytest ../tests`)
///   -> `Some(WorktreeRoot)` (so it cannot authorize `packages/a`).
fn derive_pytest_target_scope(
    targets: &[String],
    cwd_scope: &ExecutionScope,
    workspace_root: &str,
    base_cwd: Option<&str>,
    resolver: Option<&PathResolver>,
) -> Option<ExecutionScope> {
    let mut dirs: Vec<String> = Vec::with_capacity(targets.len());
    let mut saw_root = false;
    for raw in targets {
        // Strip nodeid suffix (`path/to/test_a.py::TestCls::test_fn`).
        let path_part = raw.split("::").next().unwrap_or(raw);
        if path_part.is_empty() {
            return Some(ExecutionScope::Unknown);
        }
        let scope = if path_part.ends_with(".py") {
            resolve_file_parent_scope_opt(workspace_root, base_cwd, path_part, resolver)
        } else {
            resolve_directory_scope_opt(workspace_root, base_cwd, path_part, resolver).0
        };
        match scope {
            ExecutionScope::Outside => return Some(ExecutionScope::Outside),
            ExecutionScope::Unknown => return Some(ExecutionScope::Unknown),
            ExecutionScope::Directory { relative } => {
                // Trim a trailing `/tests` or `/test` component so `packages/a/tests/test_a.py`
                // maps cleanly to `packages/a` while `tests/test_basic.py` stays root-level.
                let pkg = relative
                    .strip_suffix("/tests")
                    .or_else(|| relative.strip_suffix("/test"))
                    .unwrap_or(&relative);
                if matches!(pkg, "" | "." | "tests" | "test") {
                    saw_root = true;
                } else {
                    dirs.push(pkg.to_owned());
                }
            }
            ExecutionScope::WorktreeRoot => {
                saw_root = true;
            }
            ExecutionScope::Package { .. } | ExecutionScope::Workspace { .. } => {
                return Some(ExecutionScope::Unknown)
            }
        }
    }
    if saw_root && !dirs.is_empty() {
        return Some(ExecutionScope::Unknown);
    }
    if saw_root {
        return if matches!(cwd_scope, ExecutionScope::WorktreeRoot) {
            None
        } else {
            Some(ExecutionScope::WorktreeRoot)
        };
    }
    let first = dirs.first()?;
    if dirs.iter().all(|d| d == first) {
        Some(ExecutionScope::Directory {
            relative: first.clone(),
        })
    } else {
        Some(ExecutionScope::Unknown)
    }
}
