use super::*;

/// Apply monotonic-conservative degradation after redaction. Redaction scrubs EVERY string
/// field in `OperationFacts` so no credential-shaped fragment survives in `event_json`,
/// degrades authorization scopes to `Unknown` whenever redaction mutates a path identity
/// (preventing collisions with a literal `[REDACTED]` directory), and degrades qualification
/// whenever redaction alters segment boundaries or argument counts.
pub fn degrade_after_redaction(
    original: &mut OperationAnalysis,
    original_segments: &[CommandSegment],
    sanitized_segments: &[CommandSegment],
    raw_command_changed: bool,
    scrub: &mut impl FnMut(&mut String),
) {
    let count_mismatch =
        raw_command_changed && original.operations.len() != sanitized_segments.len();
    for (idx, op) in original.operations.iter_mut().enumerate() {
        for finding in &mut op.findings {
            scrub(&mut finding.flag);
        }
        let mut prog_mutated = false;
        if let Some(prog) = &mut op.effective_program {
            let before = prog.clone();
            scrub(prog);
            prog_mutated = *prog != before;
        }
        let mut cwd_mutated = false;
        if let Some(cwd) = &mut op.effective_cwd {
            let before = cwd.clone();
            scrub(cwd);
            cwd_mutated = *cwd != before;
        }
        if cwd_mutated {
            op.effective_cwd = None;
            op.shell_cwd_unknown = true;
        }
        let mut scope_mutated = false;
        match &mut op.scope {
            ExecutionScope::Directory { relative } => {
                let before = relative.clone();
                scrub(relative);
                scope_mutated = *relative != before;
            }
            ExecutionScope::Package { project, name } => {
                let bp = project.clone();
                let bn = name.clone();
                scrub(project);
                scrub(name);
                scope_mutated = *project != bp || *name != bn;
            }
            ExecutionScope::Workspace { project } => {
                let before = project.clone();
                scrub(project);
                scope_mutated = *project != before;
            }
            _ => {}
        }
        if scope_mutated {
            op.scope = ExecutionScope::Unknown;
        }
        let mut target_scope_mutated = false;
        match &mut op.target_scope {
            Some(ExecutionScope::Directory { relative }) => {
                let before = relative.clone();
                scrub(relative);
                target_scope_mutated = *relative != before;
            }
            Some(ExecutionScope::Package { project, name }) => {
                let bp = project.clone();
                let bn = name.clone();
                scrub(project);
                scrub(name);
                target_scope_mutated = *project != bp || *name != bn;
            }
            Some(ExecutionScope::Workspace { project }) => {
                let before = project.clone();
                scrub(project);
                target_scope_mutated = *project != before;
            }
            _ => {}
        }
        if target_scope_mutated {
            op.target_scope = Some(ExecutionScope::Unknown);
        }
        let seg_diverged = raw_command_changed
            && original_segments
                .get(idx)
                .zip(sanitized_segments.get(idx))
                .is_none_or(|(a, b)| a.program != b.program || a.args.len() != b.args.len());
        if count_mismatch || seg_diverged || prog_mutated {
            op.mode = ExecutionMode::Invalid;
            op.scope = ExecutionScope::Unknown;
            op.target_scope = None;
            op.effects.possible_workspace_write = true;
            op.unknown_option_ambiguous = true;
        }
    }
}
