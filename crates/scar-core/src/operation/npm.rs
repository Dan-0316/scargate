use super::*;

fn classify_npm_if_present(arg: &str) -> Option<ExecutionMode> {
    if arg == "--if-present" {
        return Some(ExecutionMode::Preview);
    }
    if arg == "--no-if-present" {
        return Some(ExecutionMode::Execute);
    }
    let val = arg.strip_prefix("--if-present=")?;
    match val.to_ascii_lowercase().as_str() {
        "true" | "1" | "yes" | "" => Some(ExecutionMode::Preview),
        "false" | "0" | "no" => Some(ExecutionMode::Execute),
        _ => Some(ExecutionMode::Invalid),
    }
}

pub(super) fn classify_npm(facts: &mut OperationFacts, view: ArgView<'_>, mut tool: ToolScope<'_>) {
    let args = view.args();
    let mut i = 0;
    let mut pre_if_present: Option<ExecutionMode> = None;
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
        if let Some(mode) = classify_npm_if_present(arg) {
            pre_if_present = Some(mode);
            i += 1;
            continue;
        }
        if let Some(dir) = arg.strip_prefix("--prefix=") {
            facts.scope = tool.change_dir(dir);
            i += 1;
            continue;
        }
        if arg == "--prefix" {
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
        if matches!(arg, "-w" | "--workspace") {
            facts.scope = tool.poison();
            i += 2;
            continue;
        }
        if arg.starts_with("--workspace=") || arg == "--workspaces" || arg == "-ws" {
            facts.scope = tool.poison();
            i += 1;
            continue;
        }
        i += 1;
    }

    if i >= args.len() || view.is_dyn(i) {
        return;
    }
    let sub = args[i].as_str();
    let rest_start = if sub == "run" || sub == "run-script" {
        if i + 1 < args.len() && !view.is_dyn(i + 1) && args[i + 1] == "test" {
            i + 2
        } else {
            return;
        }
    } else if matches!(sub, "test" | "t") {
        i + 1
    } else if sub == "publish" {
        facts.operations.push(OperationId::PublishNpm);
        classify_publish(facts, view, i + 1, tool, false);
        return;
    } else {
        return;
    };

    facts.operations.push(OperationId::TestNpm);
    facts.selection = TestSelection::Default;
    let mut mode = TestMode::new(facts, view.segment);
    match pre_if_present {
        Some(ExecutionMode::Preview) => {
            mode.preview = true;
            push_finding(&mut facts.findings, "--if-present", FindingKind::Preview);
        }
        Some(ExecutionMode::Invalid) => {
            mode.invalid = true;
            facts.unknown_option_ambiguous = true;
            push_finding(&mut facts.findings, "--if-present", FindingKind::Invalid);
        }
        _ => {}
    }
    for (offset, arg) in args[rest_start..].iter().enumerate() {
        let idx = rest_start + offset;
        if arg == "--" {
            break;
        }
        if view.is_dyn(idx) {
            mode.unrecognized = true;
            facts.unknown_option_ambiguous = true;
            push_finding(&mut facts.findings, "<dynamic-arg>", FindingKind::Dynamic);
            continue;
        }
        if let Some(option_mode) = classify_npm_if_present(arg) {
            match option_mode {
                ExecutionMode::Preview => {
                    mode.preview = true;
                    push_finding(&mut facts.findings, "--if-present", FindingKind::Preview);
                }
                ExecutionMode::Invalid => {
                    mode.invalid = true;
                    facts.unknown_option_ambiguous = true;
                    push_finding(&mut facts.findings, "--if-present", FindingKind::Invalid);
                }
                _ => {}
            }
        } else if matches!(arg.as_str(), "-h" | "--help" | "--version") {
            mode.preview = true;
            push_finding(
                &mut facts.findings,
                clean_flag_name(arg),
                FindingKind::Preview,
            );
        } else if matches!(arg.as_str(), "-w" | "--workspace" | "--workspaces" | "-ws")
            || arg.starts_with("--workspace=")
        {
            facts.scope = ExecutionScope::Unknown;
            facts.target_scope = Some(ExecutionScope::Unknown);
            facts.selection = TestSelection::Unknown;
        }
    }

    facts.mode = mode.finish();
}
