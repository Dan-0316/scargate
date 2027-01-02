//! Deterministic recovery suggestions for a winning gate.

use std::collections::HashMap;
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::matcher::{matches_applies_when, MatcherCache, RuntimeEvent};
use crate::schema::{AppliesWhen, Decision, Playbook, TriState};

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct PlaybookStats {
    pub verified: u64,
    pub total: u64,
}

impl PlaybookStats {
    /// 95% Wilson lower bound. Only an untried playbook uses a neutral 1/2
    /// prior for ranking. Reported counts never include synthetic successes.
    pub fn score(self) -> f64 {
        let (successes, n) = if self.total == 0 {
            (1.0, 2.0)
        } else if self.verified == 0 || self.verified > self.total {
            return 0.0;
        } else {
            (self.verified as f64, self.total as f64)
        };
        let z = 1.959_963_984_540_054;
        let p = successes / n;
        let center = p + z * z / (2.0 * n);
        let margin = z * ((p * (1.0 - p) + z * z / (4.0 * n)) / n).sqrt();
        (center - margin) / (1.0 + z * z / n)
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SelectedPlaybook {
    pub playbook: Playbook,
    pub playbook_content_sha256: String,
    pub stats: PlaybookStats,
    pub score: f64,
}

impl Playbook {
    pub fn snapshot_sha256(&self) -> String {
        crate::snapshot_sha256(self)
    }
}

pub fn select_playbook(
    playbooks: &[Playbook],
    stats_map: &HashMap<String, PlaybookStats>,
    trigger_event: &RuntimeEvent,
    winning_gate_scope: &AppliesWhen,
    cwd: &Path,
) -> Option<SelectedPlaybook> {
    let books = candidates(
        playbooks,
        trigger_event,
        winning_gate_scope,
        cwd,
        &mut MatcherCache::default(),
    );
    let (book, stats, score) = rank(&books, stats_map)?;
    Some(SelectedPlaybook {
        playbook: book.clone(),
        playbook_content_sha256: book.snapshot_sha256(),
        stats,
        score,
    })
}

/// Hooks need only the winner. Avoid inventing statistics for an uncontested book.
pub fn select_playbook_with<'a, E>(
    playbooks: &'a [Playbook],
    trigger_event: &RuntimeEvent,
    winning_gate_scope: &AppliesWhen,
    cwd: &Path,
    load_stats: impl FnOnce(&[&Playbook]) -> Result<HashMap<String, PlaybookStats>, E>,
) -> Result<Option<&'a Playbook>, E> {
    select_playbook_cached(
        playbooks,
        trigger_event,
        winning_gate_scope,
        cwd,
        &mut MatcherCache::default(),
        load_stats,
    )
}

pub fn select_playbook_cached<'a, E>(
    playbooks: &'a [Playbook],
    trigger_event: &RuntimeEvent,
    winning_gate_scope: &AppliesWhen,
    cwd: &Path,
    cache: &mut MatcherCache<'a>,
    load_stats: impl FnOnce(&[&Playbook]) -> Result<HashMap<String, PlaybookStats>, E>,
) -> Result<Option<&'a Playbook>, E> {
    let books = candidates(playbooks, trigger_event, winning_gate_scope, cwd, cache);
    Ok(match books.as_slice() {
        [] => None,
        [only] => Some(*only),
        _ => rank(&books, &load_stats(&books)?).map(|(book, _, _)| book),
    })
}

fn candidates<'a>(
    playbooks: &'a [Playbook],
    trigger_event: &RuntimeEvent,
    winning_gate_scope: &AppliesWhen,
    cwd: &Path,
    cache: &mut MatcherCache<'a>,
) -> Vec<&'a Playbook> {
    let mut books: Vec<_> = playbooks
        .iter()
        .filter(|book| {
            cache.matcher(&book.trigger).matches(trigger_event, None) == TriState::Matched
                && matches_applies_when(&book.applies_when, cwd)
                    .is_ok_and(|m| m == TriState::Matched)
        })
        .collect();
    if winning_gate_scope.is_global() && books.iter().any(|b| b.applies_when.is_global()) {
        books.retain(|b| b.applies_when.is_global());
    }
    books
}

fn rank<'a>(
    books: &[&'a Playbook],
    stats_map: &HashMap<String, PlaybookStats>,
) -> Option<(&'a Playbook, PlaybookStats, f64)> {
    books
        .iter()
        .copied()
        .map(|book| {
            let stats = stats_map.get(&book.id).copied().unwrap_or_default();
            (book, stats, stats.score())
        })
        .max_by(|(a, sa, score_a), (b, sb, score_b)| {
            score_a
                .total_cmp(score_b)
                .then_with(|| sa.total.cmp(&sb.total))
                .then_with(|| b.id.cmp(&a.id))
        })
}

/// Omit the suggestion if even its identifying prefix cannot fit intact.
pub fn format_recovery_message(playbook: &Playbook, decision: Decision) -> String {
    let limit: usize = if decision == Decision::Ask { 180 } else { 400 };
    let mut message = format!("[recovery:{}]", playbook.id);
    let Some(mut remaining) = limit.checked_sub(message.chars().count()) else {
        return String::new();
    };
    for (i, step) in playbook.steps.iter().take(4).enumerate() {
        if remaining <= 4 {
            break;
        }
        message.push_str(&format!("\n{}. ", i + 1));
        remaining -= 4;
        for c in step.chars().take(remaining) {
            message.push(c);
            remaining -= 1;
        }
    }
    message
}

#[cfg(test)]
mod tests {
    use std::fs;

    use super::*;
    use crate::matcher::fixtures::shell;
    use serde_json::{from_value, json};
    use tempfile::tempdir;

    fn book(id: &str) -> Playbook {
        from_value(json!({
            "id":id,"trigger":{"kind":"pre_tool","tool":"shell","command_regex":"^git push"},
            "steps":["run tests"]
        }))
        .unwrap()
    }

    #[test]
    fn lazy_stats_only_see_matching_books_in_the_winning_tier() {
        let cwd = tempdir().unwrap();
        fs::write(cwd.path().join("marker"), "").unwrap();
        let mut scoped = book("scoped");
        scoped
            .applies_when
            .workspace_markers_any
            .push("marker".into());
        let mut other = book("other");
        other.trigger.command_regex = Some("^npm".into());
        let books = [other, scoped, book("a"), book("b")];
        let global = AppliesWhen::default();
        let e = shell(1, "git push");
        let unused = |_: &[&Playbook]| -> Result<_, ()> { panic!("unneeded lookup") };
        assert!(
            select_playbook_with(&books[..1], &e, &global, cwd.path(), unused)
                .unwrap()
                .is_none()
        );
        assert_eq!(
            select_playbook_with(&books[..3], &e, &global, cwd.path(), unused)
                .unwrap()
                .unwrap()
                .id,
            "a"
        );
        let winner = select_playbook_with(&books, &e, &global, cwd.path(), |competing| {
            assert_eq!(competing, &[&books[2], &books[3]]);
            Ok::<_, ()>(HashMap::from([(
                "b".into(),
                PlaybookStats {
                    verified: 10,
                    total: 10,
                },
            )]))
        })
        .unwrap()
        .unwrap();
        assert_eq!(winner.id, "b");
    }

    #[test]
    fn neutral_prior_beats_observed_failure_without_fabricating_verifications() {
        let stats = HashMap::from([
            (
                "a".into(),
                PlaybookStats {
                    verified: 0,
                    total: 10,
                },
            ),
            (
                "b".into(),
                PlaybookStats {
                    verified: 1,
                    total: 100,
                },
            ),
        ]);
        let prior = PlaybookStats::default();
        assert_eq!(stats["a"].score(), 0.0);
        assert!(stats["b"].score() < prior.score());
        let selected = select_playbook(
            &[book("a"), book("b"), book("new")],
            &stats,
            &shell(1, "git push"),
            &AppliesWhen::default(),
            Path::new("."),
        )
        .unwrap();
        assert_eq!(selected.playbook.id, "new");
        assert_eq!(selected.stats, prior);
        let ten = PlaybookStats {
            verified: 10,
            total: 10,
        }
        .score();
        assert!((ten - 0.722_467_2).abs() < 0.000_001);
        assert!(
            ten > PlaybookStats {
                verified: 1,
                total: 1
            }
            .score()
        );
    }

    #[test]
    fn project_success_cannot_override_a_matching_global_recovery() {
        let root = tempdir().unwrap();
        fs::write(root.path().join("Cargo.toml"), "").unwrap();
        fs::create_dir(root.path().join(".git")).unwrap();
        let cwd = root.path().join("src");
        fs::create_dir(&cwd).unwrap();
        let mut project = book("project");
        project.applies_when.workspace_types.push("rust".into());
        let scope = project.applies_when.clone();
        let stats = HashMap::from([(
            "project".into(),
            PlaybookStats {
                verified: 99,
                total: 100,
            },
        )]);
        let e = shell(1, "git push");
        let books = [project, book("global")];
        let pick = |scope: &AppliesWhen| {
            select_playbook(&books, &stats, &e, scope, &cwd)
                .unwrap()
                .playbook
                .id
        };
        assert_eq!(pick(&AppliesWhen::default()), "global");
        assert_eq!(pick(&scope), "project");
        fs::remove_file(root.path().join("Cargo.toml")).unwrap();
        assert_eq!(pick(&scope), "global");
        assert!(select_playbook(&books, &stats, &shell(1, "git status"), &scope, &cwd).is_none());
        assert!(
            select_playbook(&books, &stats, &shell(1, "git status 'bad"), &scope, &cwd).is_none()
        );
        assert_eq!(
            select_playbook(&books, &stats, &shell(1, "git push 'bad"), &scope, &cwd)
                .unwrap()
                .playbook
                .id,
            "global"
        );
    }

    #[test]
    fn tie_break_and_snapshot_are_stable_across_reordering() {
        for mut books in [[book("test"), book("z")], [book("z"), book("test")]] {
            let selected = select_playbook(
                &books,
                &HashMap::new(),
                &shell(1, "git push"),
                &AppliesWhen::default(),
                Path::new("."),
            )
            .unwrap();
            assert_eq!(selected.playbook.id, "test");
            assert_eq!(
                selected.playbook_content_sha256,
                "2c8620a05b0cf10e6f5c1f3afe0b2f3fb48cf4d2d9e9aff36bfb3f91cddf3052"
            );
            let changed = books.iter_mut().find(|b| b.id == "test").unwrap();
            changed.steps.push("one more".into());
            assert_ne!(selected.playbook_content_sha256, changed.snapshot_sha256());
            assert_eq!(
                selected.playbook_content_sha256,
                selected.playbook.snapshot_sha256()
            );
        }
    }

    #[test]
    fn recovery_limits_count_unicode_characters_and_never_split_an_identifier() {
        let mut p = book("修复");
        p.steps = (1..=6).map(|i| format!("step {i}")).collect();
        let text = format_recovery_message(&p, Decision::Deny);
        assert_eq!(
            text,
            "[recovery:修复]\n1. step 1\n2. step 2\n3. step 3\n4. step 4"
        );
        p.steps[0] = "测🦀".repeat(300);
        for (decision, max) in [(Decision::Deny, 400), (Decision::Ask, 180)] {
            let text = format_recovery_message(&p, decision);
            assert_eq!(text.chars().count(), max);
            assert!(text.starts_with("[recovery:修复]\n1. 测🦀"));
        }
        p.id = "太长".repeat(100);
        assert!(format_recovery_message(&p, Decision::Ask).is_empty());
    }
}
