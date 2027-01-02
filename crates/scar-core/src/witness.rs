//! Bounded worktree metadata witness types and pure comparison logic.

use serde::{Deserialize, Serialize};

pub const WITNESS_VERSION: u32 = 1;
pub const MAX_WITNESS_FILES: usize = 8_000;
pub const MAX_WITNESS_ENTRIES: usize = 32_000;
pub const DEFAULT_WITNESS_SKIP_DIRS: &[&str] = &[
    ".git",
    ".pytest_cache",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "node_modules",
    "target",
];

fn default_version() -> u32 {
    WITNESS_VERSION
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum WorkspaceWitness {
    Complete {
        #[serde(default = "default_version")]
        version: u32,
        digest: String,
        file_count: u32,
    },
    Truncated {
        #[serde(default = "default_version")]
        version: u32,
    },
    Unavailable,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WitnessComparison {
    /// Both witnesses are complete, same version, non-empty, with identical digests.
    UnchangedNonEmpty,
    /// Both witnesses are complete, same version, empty, with identical digests.
    /// Does not clear static unknown mutations (e.g., empty synthetic replay directories).
    UnchangedEmpty,
    /// Both witnesses are complete and same version, but their digest or count differs.
    Changed,
    /// Either witness is missing, truncated, unavailable, or from a different version.
    Unavailable,
}

pub fn compare_witness(
    check: Option<&WorkspaceWitness>,
    current: Option<&WorkspaceWitness>,
) -> WitnessComparison {
    match (check, current) {
        (
            Some(WorkspaceWitness::Complete {
                version: v1,
                digest: d1,
                file_count: c1,
            }),
            Some(WorkspaceWitness::Complete {
                version: v2,
                digest: d2,
                file_count: c2,
            }),
        ) if v1 == v2 => {
            if d1 != d2 || c1 != c2 {
                WitnessComparison::Changed
            } else if *c1 == 0 {
                WitnessComparison::UnchangedEmpty
            } else {
                WitnessComparison::UnchangedNonEmpty
            }
        }
        _ => WitnessComparison::Unavailable,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn complete(digest: &str, file_count: u32) -> WorkspaceWitness {
        WorkspaceWitness::Complete {
            version: WITNESS_VERSION,
            digest: digest.into(),
            file_count,
        }
    }

    #[test]
    fn witness_comparison_separates_non_empty_empty_changed_and_unavailable() {
        let a = complete("aaa", 3);
        let b = complete("bbb", 3);
        let empty = complete("empty", 0);
        let one = complete("one", 1);
        let old = WorkspaceWitness::Complete {
            version: WITNESS_VERSION + 1,
            digest: "aaa".into(),
            file_count: 3,
        };
        assert_eq!(
            compare_witness(Some(&a), Some(&a)),
            WitnessComparison::UnchangedNonEmpty
        );
        assert_eq!(
            compare_witness(Some(&empty), Some(&empty)),
            WitnessComparison::UnchangedEmpty
        );
        assert_eq!(
            compare_witness(Some(&empty), Some(&one)),
            WitnessComparison::Changed
        );
        assert_eq!(
            compare_witness(Some(&one), Some(&empty)),
            WitnessComparison::Changed
        );
        assert_eq!(
            compare_witness(Some(&a), Some(&b)),
            WitnessComparison::Changed
        );
        assert_eq!(
            compare_witness(Some(&a), Some(&old)),
            WitnessComparison::Unavailable
        );
        assert_eq!(
            compare_witness(Some(&a), Some(&WorkspaceWitness::Truncated { version: 1 })),
            WitnessComparison::Unavailable
        );
        assert_eq!(
            compare_witness(Some(&a), Some(&WorkspaceWitness::Unavailable)),
            WitnessComparison::Unavailable
        );
        assert_eq!(
            compare_witness(None, Some(&a)),
            WitnessComparison::Unavailable
        );
    }
}
