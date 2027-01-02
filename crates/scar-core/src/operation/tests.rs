use super::*;
use crate::shell::parse_shell;

fn analyze(cmd: &str) -> OperationAnalysis {
    let shell = parse_shell(cmd);
    analyze_shell_operations(&shell, "/repo", "/repo", None)
}

#[test]
fn runner_routing_preserves_raw_segments_and_a3_unknown() {
    for cmd in [
        "uv run pytest -q",
        "uv run -C build=1 pytest -q",
        "uv run --directory packages/a pytest -q",
        "uv run -m pytest -q",
        "uv run python -m pytest -q",
        "poetry run pytest -q",
        "poetry -C packages/a run python -m pytest -q",
        "python -m pytest -q",
        "python3.12 -Bu -m pytest tests/test_a.py",
        "py -3.12 -m pytest -q",
    ] {
        let shell = parse_shell(cmd);
        assert!(
            shell.has_unknown_side_effects,
            "A3 must stay unknown: {cmd}"
        );
        let analysis = analyze_shell_operations(&shell, "/repo", "/repo", None);
        let facts = &analysis.operations[0];
        assert!(
            facts.has_operation(OperationId::TestPytest),
            "{cmd}: {facts:?}"
        );
        assert_eq!(facts.mode, ExecutionMode::Execute, "{cmd}: {facts:?}");
        assert!(facts.effects.possible_workspace_write, "{cmd}");
    }
}

#[test]
fn uv_dash_c_is_config_setting_while_poetry_dash_c_is_directory() {
    let uv_c = analyze("uv run -C key=val pytest -q");
    assert_eq!(uv_c.operations[0].scope, ExecutionScope::WorktreeRoot);
    assert!(uv_c.operations[0].has_operation(OperationId::TestPytest));

    let uv_dir = analyze("uv run --directory packages/a pytest -q");
    assert_eq!(
        uv_dir.operations[0].scope,
        ExecutionScope::Directory {
            relative: "packages/a".into()
        }
    );

    let uv_proj = analyze("uv run --project packages/a pytest -q");
    assert_eq!(uv_proj.operations[0].scope, ExecutionScope::Unknown);

    let poetry_c = analyze("poetry -C packages/a run pytest -q");
    assert_eq!(
        poetry_c.operations[0].scope,
        ExecutionScope::Directory {
            relative: "packages/a".into()
        }
    );
}

#[test]
fn non_routed_and_preview_runners_do_not_fabricate_operations() {
    for cmd in [
        "uv run --help pytest",
        "poetry run --help pytest",
        "python --help -m pytest",
        "python script.py -m pytest",
        "python -c 'import pytest'",
        "python -m echo hi",
        "python -m git push --force",
        "uv run script.py",
    ] {
        let analysis = analyze(cmd);
        let facts = &analysis.operations[0];
        assert!(
            facts.operations.is_empty(),
            "must not fabricate operations for {cmd}: {facts:?}"
        );
    }
}

#[test]
fn pytest_real_argparse_grammar_and_hidden_aliases() {
    // `-co` is `-c o`, NOT `--co`.
    let co_short = analyze("pytest -co");
    assert_eq!(co_short.operations[0].mode, ExecutionMode::Execute);

    // `-qh` is `-q` + `-h` -> Preview.
    let qh = analyze("pytest -qh");
    assert_eq!(qh.operations[0].mode, ExecutionMode::Preview);

    // `-rs` is `-r s` -> Execute.
    let rs = analyze("pytest -rs");
    assert_eq!(rs.operations[0].mode, ExecutionMode::Execute);

    // `-k "--help"` triggers help+UsageError (Preview/Invalid, never Execute); `-k --foo` is Invalid.
    let k_help = analyze(r#"pytest -k "--help""#);
    assert!(matches!(
        k_help.operations[0].mode,
        ExecutionMode::Preview | ExecutionMode::Invalid
    ));
    let k_flag = analyze("pytest -k --verbose");
    assert_eq!(k_flag.operations[0].mode, ExecutionMode::Invalid);

    // `-k=--help` is valid restricted execution.
    let k_eq = analyze("pytest -k=--help");
    assert_eq!(k_eq.operations[0].mode, ExecutionMode::Execute);
    assert_eq!(k_eq.operations[0].selection, TestSelection::Restricted);

    // `--` terminates options: `--collect-only` after `--` is a positional path.
    let after_dd = analyze("pytest -q -- --collect-only");
    assert_eq!(after_dd.operations[0].mode, ExecutionMode::Execute);

    // Hidden hyphenless preview aliases and conditional `--lfnf=none`.
    for preview in [
        "pytest --collectonly",
        "pytest --collect-only",
        "pytest --co",
        "pytest --funcargs",
        "pytest --fixtures",
        "pytest --fixtures-per-test",
        "pytest --markers",
        "pytest --setuponly",
        "pytest --setup-only",
        "pytest --setupplan",
        "pytest --setup-plan",
        "pytest --cache-show",
        "pytest --cache-show=*",
        "pytest --lf --lfnf=none",
        "pytest --last-failed --last-failed-no-failures none",
        "pytest -V",
        "pytest --version",
        "pytest --unknown-flag --collectonly",
    ] {
        let a = analyze(preview);
        assert_eq!(
            a.operations[0].mode,
            ExecutionMode::Preview,
            "{preview}: {a:?}"
        );
    }
    // `--lfnf=none` without `--lf` actually executes tests normally.
    assert_eq!(
        analyze("pytest --lfnf=none").operations[0].mode,
        ExecutionMode::Execute
    );

    // Dynamic args vs literal single-quoted args.
    let dyn_flags = analyze(r#"pytest "$FLAGS""#);
    assert_eq!(dyn_flags.operations[0].mode, ExecutionMode::Unrecognized);
    assert!(dyn_flags.operations[0].unknown_option_ambiguous);

    let lit_arg = analyze("pytest '$FLAGS'");
    assert_eq!(lit_arg.operations[0].mode, ExecutionMode::Execute);
    assert!(!lit_arg.operations[0].unknown_option_ambiguous);

    // Inline env override of PYTEST_ADDOPTS blocks credentialing.
    let addopts = analyze("PYTEST_ADDOPTS=--collect-only pytest -q");
    assert_eq!(addopts.operations[0].mode, ExecutionMode::Invalid);
}

#[test]
fn cargo_test_and_libtest_preview_and_manifest_scope() {
    for preview in [
        "cargo test --no-run",
        "cargo test --help",
        "cargo test --unit-graph",
        "cargo test -- --list",
        "cargo test -- --help",
    ] {
        let a = analyze(preview);
        assert!(a.operations[0].has_operation(OperationId::TestCargo));
        assert_eq!(a.operations[0].mode, ExecutionMode::Preview, "{preview}");
    }

    let manifest = analyze("cargo test --manifest-path packages/a/Cargo.toml -- --nocapture");
    assert_eq!(manifest.operations[0].mode, ExecutionMode::Execute);
    assert_eq!(
        manifest.operations[0].scope,
        ExecutionScope::Directory {
            relative: "packages/a".into()
        }
    );
}

#[test]
fn git_subcommand_bound_flags_and_publish_preview() {
    // `git commit -n` is skip_checks; `git push -n` is dry-run (NOT skip_checks).
    let commit_both = analyze("git --no-pager -c user.name=Bot commit --amend -n -m hi");
    assert!(commit_both.operations[0].has_operation(OperationId::GitCommitAmend));
    assert!(commit_both.operations[0].has_operation(OperationId::GitSkipChecks));

    let push_dry = analyze("git push -n origin main");
    assert!(push_dry.operations[0].operations.is_empty());

    let push_force = analyze("git push origin +main");
    assert!(push_force.operations[0].has_operation(OperationId::GitPushForce));

    let uv_help = analyze("uv publish --help");
    assert!(uv_help.operations[0].has_operation(OperationId::PublishUv));
    assert_eq!(uv_help.operations[0].mode, ExecutionMode::Preview);

    let uv_real = analyze("cd packages/a && uv publish");
    assert!(uv_real.operations[1].has_operation(OperationId::PublishUv));
    assert_eq!(uv_real.operations[1].mode, ExecutionMode::Execute);
    assert_eq!(
        uv_real.operations[1].scope,
        ExecutionScope::Directory {
            relative: "packages/a".into()
        }
    );
}

#[test]
fn routed_indices_remain_local_through_nested_runners_and_uv_globals() {
    let parsed = parse_shell(r#"poetry run uv run cargo publish -qj $JOBS '*.txt'"#);
    let ops = analyze_shell_operations(&parsed, "/repo", "/repo", None);
    let facts = &ops.operations[0];
    let (name, args) = facts.routed_args(&parsed.segments[0]).unwrap();
    assert_eq!(name, "cargo");
    assert_eq!(args.args()[0], "publish");
    assert!(args.is_dyn(2) && args.is_multi_word(2));
    assert!(args.literal_glob(3) && !args.is_dyn(3));
    assert_eq!(facts.scope, ExecutionScope::Unknown);
    assert_ne!(facts.mode, ExecutionMode::Preview);
    let via_module = analyze("python -m uv --directory packages/a publish");
    assert_eq!(
        via_module.operations[0].scope,
        ExecutionScope::Directory {
            relative: "packages/a".into()
        }
    );
    assert!(via_module.operations[0].has_operation(OperationId::PublishUv));
}
