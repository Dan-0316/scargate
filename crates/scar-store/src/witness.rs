//! Bounded worktree metadata witness sampling.

use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};

use scar_core::witness::{
    WorkspaceWitness, DEFAULT_WITNESS_SKIP_DIRS, MAX_WITNESS_ENTRIES, MAX_WITNESS_FILES,
    WITNESS_VERSION,
};
use sha2::{Digest, Sha256};

use crate::trust::{hash_header, hex, is_link, mtime_ns};

const WITNESS_DOMAIN: &[u8] = b"scargate-witness-v1";
const DB_FILES: &[&str] = &[
    "state.db",
    "state.db-wal",
    "state.db-shm",
    "state.db-journal",
];

struct WitnessEntry {
    relpath: String,
    kind: u8,
    size: u64,
    modified: i128,
}

fn path_match_key(path: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        path.to_string_lossy().to_lowercase().into()
    }
    #[cfg(not(windows))]
    {
        path.to_path_buf()
    }
}

fn excluded_db_paths(
    canon_root: &Path,
    active_state_dir: Option<&Path>,
) -> Option<HashSet<PathBuf>> {
    let Some(state_dir) = active_state_dir else {
        return Some(HashSet::new());
    };
    // Fail closed if the active state directory cannot be canonicalized.
    let canon_state = fs::canonicalize(state_dir).ok()?;
    if !canon_state.starts_with(canon_root) {
        return Some(HashSet::new());
    }
    Some(
        DB_FILES
            .iter()
            .map(|name| path_match_key(&canon_state.join(name)))
            .collect(),
    )
}

pub fn capture_workspace_witness(
    workspace_root: &Path,
    active_state_dir: Option<&Path>,
) -> WorkspaceWitness {
    capture_workspace_witness_with_limits(
        workspace_root,
        active_state_dir,
        MAX_WITNESS_FILES,
        MAX_WITNESS_ENTRIES,
    )
}

pub(crate) fn capture_workspace_witness_with_limits(
    workspace_root: &Path,
    active_state_dir: Option<&Path>,
    max_files: usize,
    max_entries: usize,
) -> WorkspaceWitness {
    let Ok(canon_root) = fs::canonicalize(workspace_root) else {
        return WorkspaceWitness::Unavailable;
    };
    if !canon_root.is_dir() {
        return WorkspaceWitness::Unavailable;
    }
    let Some(excluded_db) = excluded_db_paths(&canon_root, active_state_dir) else {
        return WorkspaceWitness::Unavailable;
    };

    let mut pending: Vec<(PathBuf, String)> = vec![(canon_root, String::new())];
    let mut entries: Vec<WitnessEntry> = Vec::new();
    let mut visited: usize = 0;

    while let Some((dir, prefix)) = pending.pop() {
        if !prefix.is_empty() {
            // Re-check before opening directory in case it was swapped for a link.
            let Ok(dir_meta) = fs::symlink_metadata(&dir) else {
                return WorkspaceWitness::Unavailable;
            };
            if is_link(&dir_meta) || !dir_meta.is_dir() {
                return WorkspaceWitness::Unavailable;
            }
        }
        let Ok(read_dir) = fs::read_dir(&dir) else {
            return WorkspaceWitness::Unavailable;
        };
        for item in read_dir {
            visited += 1;
            if visited > max_entries {
                return WorkspaceWitness::Truncated {
                    version: WITNESS_VERSION,
                };
            }
            let Ok(item) = item else {
                return WorkspaceWitness::Unavailable;
            };
            let os_name = item.file_name();
            let Some(name) = os_name.to_str() else {
                return WorkspaceWitness::Unavailable;
            };
            let path = item.path();
            let Ok(meta) = fs::symlink_metadata(&path) else {
                return WorkspaceWitness::Unavailable;
            };
            let link = is_link(&meta);
            // `.git` is skipped whether directory or gitfile; cache/build dirs only when directories.
            if name == ".git"
                || (!link && meta.is_dir() && DEFAULT_WITNESS_SKIP_DIRS.contains(&name))
            {
                continue;
            }
            let relpath = if prefix.is_empty() {
                name.to_owned()
            } else {
                format!("{prefix}/{name}")
            };
            if !excluded_db.is_empty() && excluded_db.contains(&path_match_key(&path)) {
                continue;
            }
            if !link && meta.is_dir() {
                pending.push((path, relpath));
                continue;
            }
            if entries.len() >= max_files {
                return WorkspaceWitness::Truncated {
                    version: WITNESS_VERSION,
                };
            }
            let Ok(modified) = mtime_ns(&meta) else {
                return WorkspaceWitness::Unavailable;
            };
            let kind = if link {
                b'l'
            } else if meta.is_file() {
                b'f'
            } else {
                b'o'
            };
            entries.push(WitnessEntry {
                relpath,
                kind,
                size: meta.len(),
                modified,
            });
        }
    }

    entries.sort_unstable_by(|a, b| a.relpath.cmp(&b.relpath));
    let mut hash = Sha256::new();
    hash.update(WITNESS_DOMAIN);
    hash.update(WITNESS_VERSION.to_be_bytes());
    for entry in &entries {
        hash.update([entry.kind]);
        hash_header(&mut hash, &entry.relpath, entry.size);
        hash.update(entry.modified.to_be_bytes());
    }
    WorkspaceWitness::Complete {
        version: WITNESS_VERSION,
        digest: hex(hash),
        file_count: entries.len() as u32,
    }
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use scar_core::witness::{compare_witness, WitnessComparison};
    use tempfile::tempdir;

    use super::*;

    #[test]
    fn witness_detects_modifications_skips_caches_and_excludes_only_active_db() {
        let tmp = tempdir().unwrap();
        let root = tmp.path();
        fs::create_dir_all(root.join(".git/objects")).unwrap();
        fs::write(root.join(".git/HEAD"), "ref: refs/heads/main\n").unwrap();
        fs::create_dir_all(root.join(".pytest_cache")).unwrap();
        fs::write(root.join(".pytest_cache/v"), "1").unwrap();
        fs::create_dir_all(root.join("src")).unwrap();
        fs::write(root.join("src/app.py"), "x = 1\n").unwrap();
        fs::write(root.join("pyproject.toml"), "[project]\nname='a'\n").unwrap();
        fs::create_dir_all(root.join(".scargate/gates")).unwrap();
        fs::write(root.join(".scargate/gates/a.toml"), "").unwrap();

        let state = root.join(".scar-state");
        fs::create_dir_all(&state).unwrap();
        fs::write(state.join("state.db"), "db1").unwrap();
        fs::write(state.join("state.db-wal"), "wal1").unwrap();
        fs::write(state.join("state.db-shm"), "shm1").unwrap();
        // Unrelated business database elsewhere in the repo must stay witnessed.
        fs::write(root.join("src/state.db"), "biz1").unwrap();

        let first = capture_workspace_witness(root, Some(&state));
        assert!(matches!(
            first,
            WorkspaceWitness::Complete { file_count: 4, .. }
        ));

        // Mutating ignored caches, .git, and active SQLite WAL does not alter witness.
        fs::write(root.join(".git/HEAD"), "ref: refs/heads/other\n").unwrap();
        fs::write(root.join(".pytest_cache/v"), "2222").unwrap();
        fs::write(state.join("state.db"), "db2-longer").unwrap();
        fs::write(state.join("state.db-wal"), "wal2-longer").unwrap();
        let second = capture_workspace_witness(root, Some(&state));
        assert_eq!(
            compare_witness(Some(&first), Some(&second)),
            WitnessComparison::UnchangedNonEmpty
        );

        // Mutating source, lockfile, .scargate policy, or unrelated state.db changes witness.
        for target in [
            root.join("src/app.py"),
            root.join("pyproject.toml"),
            root.join(".scargate/gates/a.toml"),
            root.join("src/state.db"),
        ] {
            let before = capture_workspace_witness(root, Some(&state));
            let old = fs::read(&target).unwrap();
            let modified = fs::metadata(&target).unwrap().modified().unwrap();
            fs::write(&target, [old.as_slice(), b"x"].concat()).unwrap();
            fs::File::options()
                .write(true)
                .open(&target)
                .unwrap()
                .set_modified(modified + Duration::from_secs(2))
                .unwrap();
            let after = capture_workspace_witness(root, Some(&state));
            assert_eq!(
                compare_witness(Some(&before), Some(&after)),
                WitnessComparison::Changed,
                "{target:?}"
            );
        }
    }

    #[test]
    fn witness_enforces_exact_file_and_entry_limits_and_empty_to_nonempty() {
        let tmp = tempdir().unwrap();
        let root = tmp.path();
        let empty = capture_workspace_witness(root, None);
        assert!(matches!(
            empty,
            WorkspaceWitness::Complete { file_count: 0, .. }
        ));
        for i in 0..3 {
            fs::write(root.join(format!("f{i}.txt")), "hi").unwrap();
        }
        let three = capture_workspace_witness_with_limits(root, None, 3, 100);
        assert!(matches!(
            three,
            WorkspaceWitness::Complete { file_count: 3, .. }
        ));
        assert_eq!(
            compare_witness(Some(&empty), Some(&three)),
            WitnessComparison::Changed
        );
        // 4th file exceeds limit of 3 -> immediately Truncated.
        fs::write(root.join("f3.txt"), "hi").unwrap();
        let over_files = capture_workspace_witness_with_limits(root, None, 3, 100);
        assert_eq!(
            over_files,
            WorkspaceWitness::Truncated {
                version: WITNESS_VERSION
            }
        );
        // Entry budget also truncates pathological directory trees.
        let over_entries = capture_workspace_witness_with_limits(root, None, 100, 2);
        assert_eq!(
            over_entries,
            WorkspaceWitness::Truncated {
                version: WITNESS_VERSION
            }
        );
    }

    #[test]
    fn witness_skips_gitfile_and_never_follows_symlink_directories() {
        let tmp = tempdir().unwrap();
        let root = tmp.path().join("worktree");
        let outside = tmp.path().join("outside");
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(&outside).unwrap();
        fs::write(root.join(".git"), "gitdir: ../.git/worktrees/w1\n").unwrap();
        fs::write(root.join("main.py"), "ok\n").unwrap();
        fs::write(outside.join("secret.txt"), "1").unwrap();

        let link = root.join("linked_dir");
        #[cfg(unix)]
        std::os::unix::fs::symlink(&outside, &link).unwrap();
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            let status = std::process::Command::new("cmd.exe")
                .args(["/D", "/C", "mklink", "/J"])
                .arg(&link)
                .arg(&outside)
                .creation_flags(0x08000000)
                .status()
                .unwrap();
            assert!(status.success());
        }

        let first = capture_workspace_witness(&root, None);
        // main.py + linked_dir entry itself (2), not outside/secret.txt; .git gitfile skipped.
        assert!(matches!(
            first,
            WorkspaceWitness::Complete { file_count: 2, .. }
        ));
        // Mutating files inside the symlink target outside the worktree does not alter witness.
        fs::write(outside.join("secret.txt"), "changed-content-much-longer").unwrap();
        fs::write(outside.join("another.txt"), "extra").unwrap();
        let second = capture_workspace_witness(&root, None);
        assert_eq!(
            compare_witness(Some(&first), Some(&second)),
            WitnessComparison::UnchangedNonEmpty
        );

        // Missing/unresolvable active state directory fails closed to Unavailable.
        assert_eq!(
            capture_workspace_witness(&root, Some(&root.join("missing-state-dir"))),
            WorkspaceWitness::Unavailable
        );
    }
}
