use super::*;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Arity {
    None,
    Required,
    Optional,
    /// Accepts `--flag` or `--flag=value`, never consumes a following separate token.
    InlineOptional,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum OptionRole {
    Normal,
    Preview,
    Selection,
    Configuration,
    Directory,
    Project,
    Conditional,
    Unsupported,
}

#[derive(Debug, Clone, Copy)]
pub struct OptionDef {
    pub names: &'static [&'static str],
    pub arity: Arity,
    pub role: OptionRole,
}

#[derive(Debug, Clone, Serialize)]
pub struct ClassifiedOption {
    pub name: &'static str,
    pub arity: Arity,
    pub role: OptionRole,
}

const fn option(names: &'static [&'static str], arity: Arity, role: OptionRole) -> OptionDef {
    OptionDef { names, arity, role }
}

/// Single source of truth for pytest CLI options (covers all 112 spellings registered in
/// pytest 7.4.4 including `--help`-folded hyphenless aliases, plus pytest 8.x/9.x builtins).
pub static PYTEST_OPTIONS: &[OptionDef] = &[
    // Preview / non-execution options (never earn a release credential).
    option(&["-h", "--help"], Arity::None, OptionRole::Preview),
    option(&["-V", "--version"], Arity::None, OptionRole::Preview),
    option(
        &["--co", "--collect-only", "--collectonly"],
        Arity::None,
        OptionRole::Preview,
    ),
    option(
        &["--fixtures", "--funcargs"],
        Arity::None,
        OptionRole::Preview,
    ),
    option(&["--fixtures-per-test"], Arity::None, OptionRole::Preview),
    option(&["--markers"], Arity::None, OptionRole::Preview),
    option(
        &["--setup-only", "--setuponly"],
        Arity::None,
        OptionRole::Preview,
    ),
    option(
        &["--setup-plan", "--setupplan"],
        Arity::None,
        OptionRole::Preview,
    ),
    option(&["--cache-show"], Arity::Optional, OptionRole::Preview),
    // Conditional execution: `--lf --lfnf=none` deselects all tests when no prior failure exists
    // (exiting 5 / NO_TESTS_COLLECTED with 0 tests executed).
    option(
        &["--lfnf", "--last-failed-no-failures"],
        Arity::Required,
        OptionRole::Conditional,
    ),
    // Selection-narrowing options (valid execution, Restricted selection).
    option(&["-k"], Arity::Required, OptionRole::Selection),
    option(&["-m"], Arity::Required, OptionRole::Selection),
    option(&["--ignore"], Arity::Required, OptionRole::Selection),
    option(&["--ignore-glob"], Arity::Required, OptionRole::Selection),
    option(&["--deselect"], Arity::Required, OptionRole::Selection),
    option(
        &["--lf", "--last-failed"],
        Arity::None,
        OptionRole::Selection,
    ),
    option(&["--sw", "--stepwise"], Arity::None, OptionRole::Selection),
    option(
        &["--sw-skip", "--stepwise-skip"],
        Arity::None,
        OptionRole::Selection,
    ),
    option(
        &["--sw-reset", "--stepwise-reset"],
        Arity::None,
        OptionRole::Selection,
    ),
    // Unsupported / interactive / error-masking options (explicitly classified, do not issue credentials).
    option(&["--pdb"], Arity::None, OptionRole::Unsupported),
    option(&["--pdbcls"], Arity::Required, OptionRole::Unsupported),
    option(&["--trace"], Arity::None, OptionRole::Unsupported),
    option(
        &["--continue-on-collection-errors"],
        Arity::None,
        OptionRole::Unsupported,
    ),
    option(
        &["--doctest-ignore-import-errors"],
        Arity::None,
        OptionRole::Unsupported,
    ),
    option(
        &["--doctest-continue-on-failure"],
        Arity::None,
        OptionRole::Unsupported,
    ),
    // Scope / directory & configuration options.
    option(&["--rootdir"], Arity::Required, OptionRole::Directory),
    option(
        &["-c", "--config-file"],
        Arity::Required,
        OptionRole::Configuration,
    ),
    option(
        &["-o", "--override-ini"],
        Arity::Required,
        OptionRole::Configuration,
    ),
    option(&["-p"], Arity::Required, OptionRole::Configuration),
    option(&["--assert"], Arity::Required, OptionRole::Configuration),
    option(&["--basetemp"], Arity::Required, OptionRole::Configuration),
    option(
        &["--confcutdir"],
        Arity::Required,
        OptionRole::Configuration,
    ),
    option(&["--noconftest"], Arity::None, OptionRole::Configuration),
    option(
        &["--import-mode"],
        Arity::Required,
        OptionRole::Configuration,
    ),
    option(&["--pyargs"], Arity::None, OptionRole::Configuration),
    // Normal reporting / runtime options.
    option(&["-q", "--quiet"], Arity::None, OptionRole::Normal),
    option(&["-v", "--verbose"], Arity::None, OptionRole::Normal),
    option(&["--verbosity"], Arity::Required, OptionRole::Normal),
    option(&["-x", "--exitfirst"], Arity::None, OptionRole::Normal),
    option(&["-s"], Arity::None, OptionRole::Normal),
    option(&["--capture"], Arity::Required, OptionRole::Normal),
    option(&["-r"], Arity::Required, OptionRole::Normal),
    option(&["-l", "--showlocals"], Arity::None, OptionRole::Normal),
    option(&["--no-showlocals"], Arity::None, OptionRole::Normal),
    option(&["--tb"], Arity::Required, OptionRole::Normal),
    option(
        &["--full-trace", "--fulltrace"],
        Arity::None,
        OptionRole::Normal,
    ),
    option(&["--show-capture"], Arity::Required, OptionRole::Normal),
    option(&["--no-header"], Arity::None, OptionRole::Normal),
    option(&["--no-summary"], Arity::None, OptionRole::Normal),
    option(&["--no-fold-skipped"], Arity::None, OptionRole::Normal),
    option(&["--force-short-summary"], Arity::None, OptionRole::Normal),
    option(
        &["--disable-warnings", "--disable-pytest-warnings"],
        Arity::None,
        OptionRole::Normal,
    ),
    option(&["--color"], Arity::Required, OptionRole::Normal),
    option(&["--code-highlight"], Arity::Required, OptionRole::Normal),
    option(&["--durations"], Arity::Required, OptionRole::Normal),
    option(&["--durations-min"], Arity::Required, OptionRole::Normal),
    option(&["--maxfail"], Arity::Required, OptionRole::Normal),
    option(&["--strict-config"], Arity::None, OptionRole::Normal),
    option(&["--strict-markers"], Arity::None, OptionRole::Normal),
    option(&["--strict"], Arity::None, OptionRole::Normal),
    option(&["--runxfail"], Arity::None, OptionRole::Normal),
    option(&["--cache-clear"], Arity::None, OptionRole::Normal),
    option(&["--ff", "--failed-first"], Arity::None, OptionRole::Normal),
    option(&["--nf", "--new-first"], Arity::None, OptionRole::Normal),
    option(
        &["--setup-show", "--setupshow"],
        Arity::None,
        OptionRole::Normal,
    ),
    option(
        &["--trace-config", "--traceconfig"],
        Arity::None,
        OptionRole::Normal,
    ),
    option(
        &["--keep-duplicates", "--keepduplicates"],
        Arity::None,
        OptionRole::Normal,
    ),
    option(
        &["--collect-in-virtualenv"],
        Arity::None,
        OptionRole::Normal,
    ),
    option(&["--doctest-modules"], Arity::None, OptionRole::Normal),
    option(&["--doctest-report"], Arity::Required, OptionRole::Normal),
    option(&["--doctest-glob"], Arity::Required, OptionRole::Normal),
    option(
        &["--junit-xml", "--junitxml"],
        Arity::Required,
        OptionRole::Normal,
    ),
    option(
        &["--junit-prefix", "--junitprefix"],
        Arity::Required,
        OptionRole::Normal,
    ),
    option(&["--pastebin"], Arity::Required, OptionRole::Normal),
    option(&["--debug"], Arity::Optional, OptionRole::Normal),
    option(
        &["-W", "--pythonwarnings"],
        Arity::Required,
        OptionRole::Normal,
    ),
    option(&["--log-level"], Arity::Required, OptionRole::Normal),
    option(&["--log-format"], Arity::Required, OptionRole::Normal),
    option(&["--log-date-format"], Arity::Required, OptionRole::Normal),
    option(&["--log-cli-level"], Arity::Required, OptionRole::Normal),
    option(&["--log-cli-format"], Arity::Required, OptionRole::Normal),
    option(
        &["--log-cli-date-format"],
        Arity::Required,
        OptionRole::Normal,
    ),
    option(&["--log-file"], Arity::Required, OptionRole::Normal),
    option(&["--log-file-level"], Arity::Required, OptionRole::Normal),
    option(&["--log-file-format"], Arity::Required, OptionRole::Normal),
    option(
        &["--log-file-date-format"],
        Arity::Required,
        OptionRole::Normal,
    ),
    option(&["--log-auto-indent"], Arity::Required, OptionRole::Normal),
    option(&["--log-disable"], Arity::Required, OptionRole::Normal),
    // pytest 8.x/9.x additional builtin options (subtests/strictness/output).
    option(&["--strict-passed-setup"], Arity::None, OptionRole::Normal),
    option(&["--no-subtests"], Arity::None, OptionRole::Configuration),
    option(&["--subtests"], Arity::None, OptionRole::Normal),
];

/// Single source of truth for `cargo test` CLI options.
pub static CARGO_TEST_OPTIONS: &[OptionDef] = &[
    option(&["-h", "--help"], Arity::None, OptionRole::Preview),
    option(&["--no-run"], Arity::None, OptionRole::Preview),
    option(&["--unit-graph"], Arity::None, OptionRole::Preview),
    option(&["-Z"], Arity::Required, OptionRole::Unsupported),
    option(
        &["-m", "--manifest-path"],
        Arity::Required,
        OptionRole::Directory,
    ),
    option(&["-p", "--package"], Arity::Optional, OptionRole::Selection),
    option(&["--exclude"], Arity::Required, OptionRole::Selection),
    option(&["--lib"], Arity::None, OptionRole::Selection),
    option(&["--bins"], Arity::None, OptionRole::Selection),
    option(&["--bin"], Arity::Optional, OptionRole::Selection),
    option(&["--examples"], Arity::None, OptionRole::Selection),
    option(&["--example"], Arity::Optional, OptionRole::Selection),
    option(&["--tests"], Arity::None, OptionRole::Selection),
    option(&["--test"], Arity::Optional, OptionRole::Selection),
    option(&["--benches"], Arity::None, OptionRole::Selection),
    option(&["--bench"], Arity::Optional, OptionRole::Selection),
    option(&["--doc"], Arity::None, OptionRole::Selection),
    option(&["--workspace", "--all"], Arity::None, OptionRole::Normal),
    option(&["--all-targets"], Arity::None, OptionRole::Normal),
    option(&["--no-fail-fast"], Arity::None, OptionRole::Normal),
    option(
        &["--future-incompat-report"],
        Arity::None,
        OptionRole::Normal,
    ),
    option(&["--message-format"], Arity::Required, OptionRole::Normal),
    option(&["-q", "--quiet"], Arity::None, OptionRole::Normal),
    option(&["-v", "--verbose"], Arity::None, OptionRole::Normal),
    option(&["--color"], Arity::Required, OptionRole::Normal),
    option(&["--config"], Arity::Required, OptionRole::Configuration),
    option(&["-F", "--features"], Arity::Required, OptionRole::Normal),
    option(&["--all-features"], Arity::None, OptionRole::Normal),
    option(&["--no-default-features"], Arity::None, OptionRole::Normal),
    option(&["-j", "--jobs"], Arity::Required, OptionRole::Normal),
    option(&["-r", "--release"], Arity::None, OptionRole::Normal),
    option(&["--profile"], Arity::Required, OptionRole::Normal),
    option(&["--target"], Arity::Optional, OptionRole::Normal),
    option(
        &["--target-dir"],
        Arity::Required,
        OptionRole::Configuration,
    ),
    option(&["--timings"], Arity::InlineOptional, OptionRole::Normal),
    option(&["--ignore-rust-version"], Arity::None, OptionRole::Normal),
    option(&["--locked"], Arity::None, OptionRole::Normal),
    option(&["--offline"], Arity::None, OptionRole::Normal),
    option(&["--frozen"], Arity::None, OptionRole::Normal),
    option(
        &["--lockfile-path"],
        Arity::Required,
        OptionRole::Configuration,
    ),
    option(
        &["--artifact-dir"],
        Arity::Required,
        OptionRole::Configuration,
    ),
];

/// Single source of truth for Rust libtest (`cargo test -- <ARGS>`) options.
pub static LIBTEST_OPTIONS: &[OptionDef] = &[
    option(&["-h", "--help"], Arity::None, OptionRole::Preview),
    option(&["--list"], Arity::None, OptionRole::Preview),
    option(&["-Z"], Arity::Required, OptionRole::Unsupported),
    option(&["--ignored"], Arity::None, OptionRole::Selection),
    option(
        &["--exclude-should-panic"],
        Arity::None,
        OptionRole::Selection,
    ),
    option(&["--bench"], Arity::None, OptionRole::Selection),
    option(&["--skip"], Arity::Required, OptionRole::Selection),
    option(&["--exact"], Arity::None, OptionRole::Selection),
    option(&["--include-ignored"], Arity::None, OptionRole::Normal),
    option(&["--force-run-in-process"], Arity::None, OptionRole::Normal),
    option(&["--test"], Arity::None, OptionRole::Normal),
    option(&["--fail-fast"], Arity::None, OptionRole::Normal),
    option(&["--logfile"], Arity::Required, OptionRole::Normal),
    option(
        &["--no-capture", "--nocapture"],
        Arity::None,
        OptionRole::Normal,
    ),
    option(&["--test-threads"], Arity::Required, OptionRole::Normal),
    option(&["-q", "--quiet"], Arity::None, OptionRole::Normal),
    option(&["--color"], Arity::Required, OptionRole::Normal),
    option(&["--format"], Arity::Required, OptionRole::Normal),
    option(&["--show-output"], Arity::None, OptionRole::Normal),
    option(&["--report-time"], Arity::None, OptionRole::Normal),
    option(&["--ensure-time"], Arity::None, OptionRole::Normal),
    option(&["--shuffle"], Arity::None, OptionRole::Normal),
    option(&["--shuffle-seed"], Arity::Required, OptionRole::Normal),
];

fn expand_options(defs: &[OptionDef]) -> Vec<ClassifiedOption> {
    defs.iter()
        .flat_map(|def| {
            def.names.iter().map(move |&name| ClassifiedOption {
                name,
                arity: def.arity,
                role: def.role,
            })
        })
        .collect()
}

pub fn classified_options_for(tool: &str) -> Option<Vec<ClassifiedOption>> {
    match tool {
        "pytest" => Some(expand_options(PYTEST_OPTIONS)),
        "cargo-test" | "cargo_test" => Some(expand_options(CARGO_TEST_OPTIONS)),
        "libtest" => Some(expand_options(LIBTEST_OPTIONS)),
        _ => None,
    }
}

pub(super) fn lookup_option<'a>(defs: &'a [OptionDef], flag: &str) -> Option<&'a OptionDef> {
    defs.iter().find(|def| def.names.contains(&flag))
}

/// Sanitize an option name for diagnostics (never store option values or unbounded text).
pub(super) fn clean_flag_name(raw: &str) -> String {
    let head = raw.split_once('=').map_or(raw, |(k, _)| k);
    let trimmed = head.trim();
    let mut out = String::new();
    for c in trimmed.chars().take(MAX_FLAG_LEN) {
        if c.is_ascii_graphic() {
            out.push(c);
        }
    }
    if out.is_empty() {
        "<option>".into()
    } else {
        out
    }
}

pub(super) fn push_finding(
    findings: &mut Vec<OptionFinding>,
    flag: impl Into<String>,
    kind: FindingKind,
) {
    let flag = flag.into();
    if !findings.iter().any(|f| f.flag == flag && f.kind == kind) {
        findings.push(OptionFinding { flag, kind });
    }
}
