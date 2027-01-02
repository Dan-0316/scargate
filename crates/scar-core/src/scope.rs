//! Execution directory tracking and authorization scope matching.

use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::operation::TestSelection;
use crate::path::{CanonicalPath, PathResolver};
use crate::shell::{CommandSegment, Connector, ExecutionRelation, ParsedShell};

#[derive(Debug, Default, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ExecutionScope {
    #[default]
    WorktreeRoot,
    Directory {
        relative: String,
    },
    /// Named package bound to a concrete worktree project location (`""` for root or subdir path).
    Package {
        project: String,
        name: String,
    },
    /// Explicit whole-workspace target (e.g. `cargo publish --workspace`) bound to a project root.
    Workspace {
        project: String,
    },
    Unknown,
    Outside,
}

impl ExecutionScope {
    pub(crate) fn is_worktree_root(&self) -> bool {
        *self == Self::WorktreeRoot
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SegmentScope {
    pub scope: ExecutionScope,
    /// Worktree-relative or absolute directory used to resolve relative operands for this segment.
    pub effective_cwd: Option<String>,
    /// True only when a literal leading `cd` changed the shell working directory away from the
    /// event's initial `cwd` (so ordinary commands omit `effective_cwd` in persisted JSON).
    pub cwd_changed: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ScopeVerdict {
    Allowed,
    Mismatch,
    Unresolved,
}

/// Resolve each command segment's execution scope from the event's initial `cwd`
/// and any trusted literal leading `cd` chain joined by `&&`.
pub fn resolve_segment_scopes(
    shell: &ParsedShell,
    workspace_root: &str,
    initial_cwd: &str,
    resolver: Option<&PathResolver>,
) -> Vec<SegmentScope> {
    let base_scope = resolve_directory_scope(workspace_root, initial_cwd, ".", resolver);
    let mut current_scope = base_scope.0;
    let mut current_cwd = if matches!(current_scope, ExecutionScope::Unknown) {
        None
    } else {
        base_scope.1.or_else(|| {
            if !initial_cwd.is_empty() {
                Some(initial_cwd.to_owned())
            } else if !workspace_root.is_empty() {
                Some(workspace_root.to_owned())
            } else {
                None
            }
        })
    };

    let initial_base_cwd = current_cwd.clone();

    // Only track literal leading `cd` chains in top-level sequential execution,
    // or all segments originating from ONE single nested shell (`bash -c 'cd sub && ...'`).
    // Two separate `bash -c` invocations carry distinct `nested_group` IDs and never share `cd`.
    let first_group = shell.segments.first().and_then(|s| s.nested_group);
    let single_nested_shell = first_group.is_some()
        && shell.segments.iter().all(|s| {
            s.relation == ExecutionRelation::NestedSequential && s.nested_group == first_group
        });

    let mut in_leading_cd = true;
    let mut poisoned = shell.has_dir_env_override;
    let mut out = Vec::with_capacity(shell.segments.len());

    for seg in &shell.segments {
        let relation_allows_cd = seg.relation == ExecutionRelation::Sequential
            || (single_nested_shell && seg.relation == ExecutionRelation::NestedSequential);

        if seg.wrapper_changes_dir {
            // The invoking shell opens its redirects before the wrapper changes cwd.
            let effective_cwd = if !poisoned && seg.outer_redirects.is_some() {
                current_cwd.clone()
            } else {
                None
            };
            if matches!(seg.program.as_str(), "cd" | "pushd" | "popd") {
                poisoned = true;
            }
            in_leading_cd = false;
            out.push(SegmentScope {
                scope: ExecutionScope::Unknown,
                cwd_changed: effective_cwd.is_some() && effective_cwd != initial_base_cwd,
                effective_cwd,
            });
            continue;
        }

        if poisoned || !relation_allows_cd {
            if matches!(seg.program.as_str(), "cd" | "pushd" | "popd") {
                poisoned = true;
            }
            in_leading_cd = false;
            let scope = if poisoned || seg.relation == ExecutionRelation::Subshell {
                ExecutionScope::Unknown
            } else {
                current_scope.clone()
            };
            let effective_cwd = if matches!(scope, ExecutionScope::Unknown) {
                None
            } else {
                current_cwd.clone()
            };
            let cwd_changed = effective_cwd.is_some() && effective_cwd != initial_base_cwd;
            out.push(SegmentScope {
                scope,
                effective_cwd,
                cwd_changed,
            });
            continue;
        }

        if matches!(seg.program.as_str(), "pushd" | "popd") {
            in_leading_cd = false;
            poisoned = true;
            out.push(SegmentScope {
                scope: ExecutionScope::Unknown,
                effective_cwd: None,
                cwd_changed: false,
            });
            continue;
        }

        if seg.program == "cd" {
            let cwd_changed = current_cwd.is_some() && current_cwd != initial_base_cwd;
            out.push(SegmentScope {
                scope: current_scope.clone(),
                effective_cwd: current_cwd.clone(),
                cwd_changed,
            });
            if !in_leading_cd {
                // Non-leading `cd` degrades all following segments to Unknown without parse error.
                poisoned = true;
                continue;
            }
            if seg.connector_after != Some(Connector::And)
                || seg.has_explicit_path
                || seg.program_dynamic
                || !seg.redirections.is_empty()
            {
                in_leading_cd = false;
                poisoned = true;
                continue;
            }
            let Some(target) = literal_cd_target(seg) else {
                in_leading_cd = false;
                poisoned = true;
                continue;
            };
            let (next_scope, next_cwd) = resolve_directory_scope_opt(
                workspace_root,
                current_cwd.as_deref(),
                target,
                resolver,
            );
            if matches!(next_scope, ExecutionScope::Unknown) {
                in_leading_cd = false;
                poisoned = true;
                current_scope = ExecutionScope::Unknown;
                current_cwd = None;
            } else {
                current_scope = next_scope;
                current_cwd = next_cwd;
            }
            continue;
        }

        in_leading_cd = false;
        let cwd_changed = current_cwd.is_some() && current_cwd != initial_base_cwd;
        out.push(SegmentScope {
            scope: current_scope.clone(),
            effective_cwd: current_cwd.clone(),
            cwd_changed,
        });
    }

    out
}

/// Parse a literal `cd` target. Returns `None` for dynamic targets, `cd -`, bare `cd`,
/// extra positional arguments, or unsupported options (degrading smoothly to `Unknown`).
fn literal_cd_target(seg: &CommandSegment) -> Option<&str> {
    let mut after_double_dash = false;
    let mut target: Option<&str> = None;
    for (idx, arg) in seg.args.iter().enumerate() {
        if seg.dynamic_args.contains(&idx) {
            return None;
        }
        if !after_double_dash {
            if arg == "--" {
                after_double_dash = true;
                continue;
            }
            if arg == "-" {
                // `cd -` switches to OLDPWD, which cannot be statically proved.
                return None;
            }
            if arg.starts_with('-') {
                // Physical (`-P`) vs logical (`-L`) symlink traversal can diverge when combined
                // with `..`; degrade any flagged `cd` conservatively to Unknown.
                return None;
            }
        }
        if target.is_some() || arg.is_empty() {
            return None;
        }
        target = Some(arg.as_str());
    }
    target
}

/// Return true when `target` is an absolute path (POSIX, Windows drive/UNC, or Git Bash `/c/...`).
pub fn is_absolute_path(workspace_root: &str, target: &str) -> bool {
    let normalized = normalize_git_bash_drive(workspace_root, target);
    normalized.starts_with('/')
        || normalized.starts_with('\\')
        || normalized.as_bytes().get(1) == Some(&b':')
}

/// Resolve a directory path relative to an optional `base_cwd`.
///
/// INVARIANT (monotonic unknown): When `base_cwd` is `None` (unknown directory after a dynamic
/// `cd` or wrapper), ANY relative target (including `.`) stays `(ExecutionScope::Unknown, None)`.
/// Unknown base directories must NEVER fall back to the original workspace/initial cwd.
pub fn resolve_directory_scope_opt(
    workspace_root: &str,
    base_cwd: Option<&str>,
    target_dir: &str,
    resolver: Option<&PathResolver>,
) -> (ExecutionScope, Option<String>) {
    if target_dir.is_empty() || target_dir.contains('\0') {
        return (ExecutionScope::Unknown, None);
    }
    match base_cwd {
        Some(base) => resolve_directory_scope(workspace_root, base, target_dir, resolver),
        None if is_absolute_path(workspace_root, target_dir) => {
            resolve_directory_scope(workspace_root, workspace_root, target_dir, resolver)
        }
        None => (ExecutionScope::Unknown, None),
    }
}

/// Resolve a directory path relative to `base_cwd` within `workspace_root`.
pub fn resolve_directory_scope(
    workspace_root: &str,
    base_cwd: &str,
    target_dir: &str,
    resolver: Option<&PathResolver>,
) -> (ExecutionScope, Option<String>) {
    if target_dir.is_empty() || target_dir.contains('\0') {
        return (ExecutionScope::Unknown, None);
    }
    let normalized_target = normalize_git_bash_drive(workspace_root, target_dir);
    let resolved = match resolver {
        Some(r) => match r.resolve_from(base_cwd, Path::new(&normalized_target)) {
            Ok(path) => {
                // Single metadata syscall: if the resolved path exists on disk, verify it is a dir.
                if let Ok(meta) = std::fs::metadata(Path::new(path.absolute())) {
                    if !meta.is_dir() {
                        return (ExecutionScope::Unknown, None);
                    }
                }
                Ok(path)
            }
            Err(_) => Err(()),
        },
        None => {
            CanonicalPath::lexical(workspace_root, base_cwd, &normalized_target).map_err(|_| ())
        }
    };
    let Ok(canonical) = resolved else {
        return (ExecutionScope::Unknown, None);
    };
    // Prefer worktree-relative paths (`.` or `packages/a`) for in-worktree directories so
    // persisted `effective_cwd` never contains `$HOME` prefixes and survives HOME redaction
    // without losing directory identity (P1-3). Keep absolute paths only for outside dirs.
    match canonical.relative() {
        Some("." | "") => (
            ExecutionScope::WorktreeRoot,
            Some(if workspace_root.is_empty() {
                canonical.absolute().to_owned()
            } else {
                ".".to_owned()
            }),
        ),
        Some(rel) => {
            let clean = rel.trim_end_matches('/').to_owned();
            let cwd = if workspace_root.is_empty() {
                canonical.absolute().to_owned()
            } else {
                clean.clone()
            };
            (ExecutionScope::Directory { relative: clean }, Some(cwd))
        }
        None => (
            ExecutionScope::Outside,
            Some(canonical.absolute().to_owned()),
        ),
    }
}

/// Resolve the parent directory scope of a file path relative to an optional `base_cwd`.
/// Relative paths against an unknown `base_cwd` (`None`) stay `ExecutionScope::Unknown`.
pub fn resolve_file_parent_scope_opt(
    workspace_root: &str,
    base_cwd: Option<&str>,
    file_path: &str,
    resolver: Option<&PathResolver>,
) -> ExecutionScope {
    if file_path.is_empty() || file_path.contains('\0') {
        return ExecutionScope::Unknown;
    }
    match base_cwd {
        Some(base) => resolve_file_parent_scope(workspace_root, base, file_path, resolver),
        None if is_absolute_path(workspace_root, file_path) => {
            resolve_file_parent_scope(workspace_root, workspace_root, file_path, resolver)
        }
        None => ExecutionScope::Unknown,
    }
}

/// Resolve the parent directory scope of a file path such as `--manifest-path packages/a/Cargo.toml`.
pub fn resolve_file_parent_scope(
    workspace_root: &str,
    base_cwd: &str,
    file_path: &str,
    resolver: Option<&PathResolver>,
) -> ExecutionScope {
    let normalized = normalize_git_bash_drive(workspace_root, file_path);
    let parent = Path::new(&normalized)
        .parent()
        .and_then(|p| p.to_str())
        .filter(|s| !s.is_empty())
        .unwrap_or(".");
    resolve_directory_scope(workspace_root, base_cwd, parent, resolver).0
}

/// Convert MSYS / Git Bash drive paths (`/c/Users/...`) when matching a Windows drive root.
fn normalize_git_bash_drive(workspace_root: &str, target: &str) -> String {
    let windows_style =
        cfg!(windows) || workspace_root.as_bytes().get(1).is_some_and(|&b| b == b':');
    if windows_style {
        let bytes = target.as_bytes();
        if bytes.len() >= 2
            && bytes[0] == b'/'
            && bytes[1].is_ascii_alphabetic()
            && (bytes.len() == 2 || bytes[2] == b'/')
        {
            let drive = (bytes[1] as char).to_ascii_uppercase();
            if bytes.len() == 2 {
                return format!("{drive}:/");
            }
            return format!("{drive}:{}", &target[2..]);
        }
    }
    target.to_owned()
}

/// Check whether a passing check's scope and selection authorize a release at `release_scope`.
///
/// Rules:
/// - `Unknown` check or release scopes NEVER authorize (returns `Unresolved`).
/// - `Outside` check or release scopes NEVER authorize (returns `Mismatch`).
/// - When explicit test targets resolved to a concrete `target_scope` (e.g. `packages/a` or
///   `cd packages/a && pytest ../b/tests` -> `packages/b`), that `target_scope` overrides cwd
///   and authorizes ONLY the matching target directory (never escalating to `WorktreeRoot` or siblings).
/// - `Directory(a)` authorizes only `Directory(a)` (exact directory equality).
/// - `WorktreeRoot` with `TestSelection::Default` authorizes `WorktreeRoot` and any `Directory(_)`.
/// - `WorktreeRoot` with `TestSelection::Restricted` and `target_scope == None` (single-package
///   root runs like `pytest tests/test_basic.py`) authorizes `WorktreeRoot` only, never broadening
///   to sibling subdirectories.
pub fn scope_authorizes(
    check_scope: &ExecutionScope,
    check_selection: TestSelection,
    check_target_scope: Option<&ExecutionScope>,
    release_scope: &ExecutionScope,
) -> ScopeVerdict {
    if matches!(check_scope, ExecutionScope::Unknown)
        || matches!(release_scope, ExecutionScope::Unknown)
    {
        return ScopeVerdict::Unresolved;
    }
    if matches!(check_scope, ExecutionScope::Outside)
        || matches!(release_scope, ExecutionScope::Outside)
    {
        return ScopeVerdict::Mismatch;
    }
    if check_selection == TestSelection::Unknown {
        return ScopeVerdict::Mismatch;
    }

    // Explicit test target scope overrides cwd so `cd packages/a && pytest ../b/tests`
    // cannot authorize `packages/a`, `pytest packages/a/tests/test_a.py` cannot authorize root,
    // and `cargo test -p a` authorizes ONLY `cargo publish -p a` within the SAME Cargo project.
    if let Some(target) = check_target_scope {
        return match target {
            ExecutionScope::Unknown => ScopeVerdict::Unresolved,
            ExecutionScope::Outside => ScopeVerdict::Mismatch,
            ExecutionScope::Directory { relative: t_dir } => match release_scope {
                ExecutionScope::Directory { relative: r_dir } if t_dir == r_dir => {
                    ScopeVerdict::Allowed
                }
                _ => ScopeVerdict::Mismatch,
            },
            ExecutionScope::Package {
                project: t_proj,
                name: t_pkg,
            } => match release_scope {
                ExecutionScope::Package {
                    project: r_proj,
                    name: r_pkg,
                } if t_proj == r_proj && t_pkg == r_pkg => ScopeVerdict::Allowed,
                _ => ScopeVerdict::Mismatch,
            },
            ExecutionScope::Workspace { project: t_proj } => match release_scope {
                ExecutionScope::Workspace { project: r_proj }
                | ExecutionScope::Package {
                    project: r_proj, ..
                } if t_proj == r_proj => ScopeVerdict::Allowed,
                ExecutionScope::WorktreeRoot if t_proj.is_empty() => ScopeVerdict::Allowed,
                ExecutionScope::Directory { relative: r_dir } if t_proj == r_dir => {
                    ScopeVerdict::Allowed
                }
                _ => ScopeVerdict::Mismatch,
            },
            ExecutionScope::WorktreeRoot => match release_scope {
                ExecutionScope::WorktreeRoot => ScopeVerdict::Allowed,
                _ => ScopeVerdict::Mismatch,
            },
        };
    }

    match (check_scope, release_scope) {
        (ExecutionScope::WorktreeRoot, ExecutionScope::WorktreeRoot) => ScopeVerdict::Allowed,
        (
            ExecutionScope::WorktreeRoot,
            ExecutionScope::Directory { .. }
            | ExecutionScope::Package { .. }
            | ExecutionScope::Workspace { .. },
        ) => {
            if check_selection == TestSelection::Default {
                ScopeVerdict::Allowed
            } else {
                ScopeVerdict::Mismatch
            }
        }
        (
            ExecutionScope::Directory {
                relative: check_dir,
            },
            ExecutionScope::Directory {
                relative: release_dir,
            },
        ) => {
            if check_dir == release_dir {
                ScopeVerdict::Allowed
            } else {
                ScopeVerdict::Mismatch
            }
        }
        (
            ExecutionScope::Directory {
                relative: check_dir,
            },
            ExecutionScope::Package {
                project: release_proj,
                ..
            }
            | ExecutionScope::Workspace {
                project: release_proj,
            },
        ) => {
            if check_dir == release_proj && check_selection == TestSelection::Default {
                ScopeVerdict::Allowed
            } else {
                ScopeVerdict::Mismatch
            }
        }
        (
            ExecutionScope::Package {
                project: c_proj,
                name: c_pkg,
            },
            ExecutionScope::Package {
                project: r_proj,
                name: r_pkg,
            },
        ) => {
            if c_proj == r_proj && c_pkg == r_pkg {
                ScopeVerdict::Allowed
            } else {
                ScopeVerdict::Mismatch
            }
        }
        _ => ScopeVerdict::Mismatch,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::shell::parse_shell;

    #[test]
    fn leading_cd_normalizes_root_and_subdirectories() {
        let root = "/repo";
        let shell = parse_shell(r#"cd "/repo" && python -m pytest tests/test_a.py"#);
        let scopes = resolve_segment_scopes(&shell, root, root, None);
        assert_eq!(scopes[1].scope, ExecutionScope::WorktreeRoot);

        let shell = parse_shell("cd packages && cd a && pytest -q");
        let scopes = resolve_segment_scopes(&shell, root, root, None);
        assert_eq!(
            scopes[2].scope,
            ExecutionScope::Directory {
                relative: "packages/a".into()
            }
        );
    }

    #[test]
    fn dynamic_non_leading_and_subshell_cd_degrade_to_unknown() {
        let root = "/repo";
        for cmd in [
            r#"cd "$PKG" && pytest"#,
            "cd - && pytest",
            "cd packages/a; pytest",
            "pushd packages/a && pytest",
            "(cd packages/a && pytest)",
            "pytest && cd packages/b && uv publish",
            "env -C packages/a pytest",
            "CDPATH=/tmp cd packages/a && pytest",
        ] {
            let shell = parse_shell(cmd);
            assert!(shell.parse_ok, "must not parse-error on {cmd}");
            let scopes = resolve_segment_scopes(&shell, root, root, None);
            assert_eq!(
                scopes.last().unwrap().scope,
                ExecutionScope::Unknown,
                "expected Unknown scope for {cmd}, got {:?}",
                scopes
            );
        }
    }

    #[test]
    fn outside_cd_is_classified_as_outside() {
        let shell = parse_shell("cd /tmp/other && pytest");
        let scopes = resolve_segment_scopes(&shell, "/repo", "/repo", None);
        assert_eq!(scopes[1].scope, ExecutionScope::Outside);
    }

    #[test]
    fn authorization_matrix_prevents_cross_package_escalation() {
        let root = ExecutionScope::WorktreeRoot;
        let pkg_a = ExecutionScope::Directory {
            relative: "packages/a".into(),
        };
        let pkg_b = ExecutionScope::Directory {
            relative: "packages/b".into(),
        };
        let unknown = ExecutionScope::Unknown;

        // Full root check authorizes root and concrete packages, NEVER Unknown release scopes.
        assert_eq!(
            scope_authorizes(&root, TestSelection::Default, None, &root),
            ScopeVerdict::Allowed
        );
        assert_eq!(
            scope_authorizes(&root, TestSelection::Default, None, &pkg_b),
            ScopeVerdict::Allowed
        );
        assert_eq!(
            scope_authorizes(&root, TestSelection::Default, None, &unknown),
            ScopeVerdict::Unresolved
        );

        // Restricted root check (`pytest tests/test_basic.py`, target_scope=None) authorizes root
        // only, never sibling packages.
        assert_eq!(
            scope_authorizes(&root, TestSelection::Restricted, None, &root),
            ScopeVerdict::Allowed
        );
        assert_eq!(
            scope_authorizes(&root, TestSelection::Restricted, None, &pkg_b),
            ScopeVerdict::Mismatch
        );
        // Explicit subpackage target (`pytest packages/a/tests/test_a.py`) authorizes ONLY
        // packages/a — never root and never packages/b.
        assert_eq!(
            scope_authorizes(&root, TestSelection::Restricted, Some(&pkg_a), &root),
            ScopeVerdict::Mismatch
        );
        assert_eq!(
            scope_authorizes(&root, TestSelection::Restricted, Some(&pkg_a), &pkg_b),
            ScopeVerdict::Mismatch
        );
        assert_eq!(
            scope_authorizes(&root, TestSelection::Restricted, Some(&pkg_a), &pkg_a),
            ScopeVerdict::Allowed
        );
        // Testing B from A's cwd (`cd packages/a && pytest ../b/tests`) does NOT authorize A.
        assert_eq!(
            scope_authorizes(&pkg_a, TestSelection::Restricted, Some(&pkg_b), &pkg_a),
            ScopeVerdict::Mismatch
        );

        // Package A authorizes only package A.
        assert_eq!(
            scope_authorizes(&pkg_a, TestSelection::Default, None, &pkg_a),
            ScopeVerdict::Allowed
        );
        assert_eq!(
            scope_authorizes(&pkg_a, TestSelection::Default, None, &pkg_b),
            ScopeVerdict::Mismatch
        );
        assert_eq!(
            scope_authorizes(&pkg_a, TestSelection::Default, None, &root),
            ScopeVerdict::Mismatch
        );

        // Unknown / Outside check never authorizes.
        assert_eq!(
            scope_authorizes(&unknown, TestSelection::Default, None, &root),
            ScopeVerdict::Unresolved
        );
        assert_eq!(
            scope_authorizes(
                &ExecutionScope::Outside,
                TestSelection::Default,
                None,
                &root
            ),
            ScopeVerdict::Mismatch
        );
    }
}
