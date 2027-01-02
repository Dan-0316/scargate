use super::*;

mod poetry;
mod python;
mod uv;

pub(super) struct RouteOutcome<'a> {
    pub(super) program: String,
    pub(super) arg_offset: usize,
    pub(super) route: Vec<RunnerKind>,
    pub(super) scope: ExecutionScope,
    pub(super) tool: ToolScope<'a>,
    pub(super) runner_preview: bool,
    pub(super) runner_unproved: bool,
    pub(super) runner_stopped_unproved: bool,
    pub(super) from_python_module: bool,
    pub(super) uv_publish_start: Option<usize>,
}

enum RunnerStep {
    Target {
        next_program: String,
        next_offset: usize,
        kind: RunnerKind,
        is_module: bool,
        unproved: bool,
    },
    UvPublish(usize),
    Preview,
    Unproved,
    NotRunner,
}

fn is_python_program(prog: &str) -> bool {
    prog.strip_prefix("python")
        .is_some_and(|v| v.chars().all(|c| c.is_ascii_digit() || c == '.'))
}

pub(super) fn route_runners<'a>(
    seg: &CommandSegment,
    initial_scope: ExecutionScope,
    shell_cwd: Option<String>,
    root: &'a str,
    resolver: Option<&'a PathResolver>,
) -> RouteOutcome<'a> {
    let poisoned = initial_scope == ExecutionScope::Unknown;
    let mut result = RouteOutcome {
        program: seg.program.clone(),
        arg_offset: 0,
        route: Vec::new(),
        scope: initial_scope,
        tool: ToolScope {
            root,
            resolver,
            cwd: shell_cwd.filter(|_| !poisoned),
            poisoned,
        },
        runner_preview: false,
        runner_unproved: false,
        runner_stopped_unproved: seg.program_dynamic,
        from_python_module: false,
        uv_publish_start: None,
    };
    if seg.program_dynamic {
        return result;
    }

    for _ in 0..MAX_RUNNER_DEPTH {
        let view = ArgView::new(seg, result.arg_offset);
        let step = match result.program.as_str() {
            prog if is_python_program(prog) || prog == "py" => python::route_python(prog, view),
            "uv" => uv::route_uv(view, &mut result.scope, &mut result.tool),
            "poetry" => poetry::route_poetry(view, &mut result.scope, &mut result.tool),
            _ => break,
        };
        match step {
            RunnerStep::Target {
                next_program,
                next_offset,
                kind,
                is_module,
                unproved,
            } => {
                result.route.push(kind);
                if kind == RunnerKind::UvRun && is_module {
                    result.route.push(RunnerKind::PythonModule);
                }
                result.program = next_program;
                result.arg_offset += next_offset;
                result.from_python_module = is_module;
                result.runner_unproved |= unproved;
            }
            RunnerStep::UvPublish(start) => {
                result.uv_publish_start = Some(start);
                break;
            }
            RunnerStep::Preview => {
                result.runner_preview = true;
                return result;
            }
            RunnerStep::Unproved => {
                result.scope = result.tool.poison();
                result.runner_unproved = true;
                result.runner_stopped_unproved = true;
                return result;
            }
            RunnerStep::NotRunner => break,
        }
    }
    if result.route.len() >= MAX_RUNNER_DEPTH
        && (is_python_program(&result.program)
            || matches!(result.program.as_str(), "py" | "uv" | "poetry"))
    {
        result.runner_unproved = true;
        result.runner_stopped_unproved = true;
        result.tool.poisoned = true;
    }
    result
}
