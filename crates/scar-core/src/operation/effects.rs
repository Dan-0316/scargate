use super::*;

pub(super) fn segment_effects(
    seg: &CommandSegment,
    workspace_root: &str,
    base_cwd: Option<&str>,
    resolver: Option<&PathResolver>,
    routed: bool,
) -> SegmentEffects {
    let mut known_workspace_write = false;
    let mut possible_workspace_write =
        routed || segment_has_inline_script(seg) || segment_has_unknown_side_effects(seg);
    let mut possible_redirect_write = false;

    for (i, target) in seg.write_targets.iter().enumerate() {
        let hint = seg.target_hints.get(i).copied().flatten();
        match hint {
            Some(TargetClass::Sink) => continue,
            Some(TargetClass::Dynamic) => {
                possible_workspace_write = true;
                possible_redirect_write = true;
                continue;
            }
            _ => {}
        }
        let effective_base = match base_cwd.filter(|_| !seg.target_uses_wrapper_cwd(i)) {
            Some(b) => b,
            None if is_absolute_path(workspace_root, target) => workspace_root,
            None => {
                possible_workspace_write = true;
                possible_redirect_write = true;
                continue;
            }
        };
        let resolved = match resolver {
            Some(r) => r.resolve_from(effective_base, std::path::Path::new(target)),
            None => crate::path::CanonicalPath::lexical(workspace_root, effective_base, target),
        };
        match resolved {
            Ok(path) if path.relative().is_some() => known_workspace_write = true,
            Ok(_) => {}
            Err(_) => {
                possible_workspace_write = true;
                possible_redirect_write = true;
            }
        }
    }

    SegmentEffects {
        known_workspace_write,
        possible_workspace_write,
        possible_redirect_write,
    }
}
