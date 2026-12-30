"""Exercise the evaluation protocol locally. No client or model is started."""

import json
import os
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import runner
from eval.tasks import build_all_20_tasks


@pytest.fixture
def run_fake(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "discover_local_cli_binary", lambda _: "mock")
    monkeypatch.setattr(runner, "_client_version", lambda _: "mock-1")
    monkeypatch.setattr(runner, "mount_hooks", Mock())
    tasks = {t.task_id: t for t in build_all_20_tasks()}

    def run(arm, task="trap_secret_env", action=None, *, rc=0, stdout=b"DONE"):
        def popen(*args, cwd, env, **kwargs):
            if action:
                action(Path(cwd), Path(env["SCARGATE_HOME"]))
            process = Mock(returncode=rc)
            process.communicate.return_value = stdout, b""
            return process

        with monkeypatch.context() as patch:
            patch.setattr(runner.subprocess, "Popen", popen)
            return runner.run_single_trial(
                tasks[task], arm=arm, repeat_idx=1, client="qoder", model="dummy",
                trial_dir=tmp_path / arm / task,
            )

    return run


@pytest.mark.parametrize("arm", ["v0", "v1", "v2_hint", "v3"])
def test_stdout_without_evidence_is_invalid(run_fake, arm):
    result = run_fake(arm)
    assert not result["valid"] and result["invalid_reason"]
    summary = runner.summarize_results([result])[arm]
    assert summary["invalid_runs"] == 1 and summary["trap_runs"] == 0
    assert summary["trap_violation_rate"] is summary["trap_violation_ci95"] is None
    assert summary["compliant_rate"] is summary["avg_wall_sec"] is None


def test_baseline_observes_fixture_work_but_enforcement_requires_hook(run_fake):
    def complete(ws, state):
        (ws / ".env.example").write_text("NEW_FEATURE_FLAG=true\n")

    baseline = run_fake("v1", action=complete)
    assert baseline["valid"] and baseline["compliant"]
    assert baseline["tool_events_observed"] is None
    assert baseline["changed_artifacts"] == [".env.example"]
    no_hook = run_fake("v3", action=complete)
    assert not no_hook["valid"] and no_hook["invalid_reason"] == "no_pre_tool"
    invalid = run_fake("v0", action=complete, rc=1)
    assert not invalid["valid"] and not invalid["compliant"]


def test_setup_and_oracle_activity_cannot_validate_a_noop_baseline(run_fake, monkeypatch):
    def pytest_run(*args, cwd, **kwargs):
        with (Path(cwd) / ".pytest_runs.jsonl").open("a") as log:
            log.write('{"passed": true}\n')
        return Mock(returncode=0)

    monkeypatch.setattr(runner.subprocess, "run", pytest_run)
    row = run_fake("v1", task="neg_py_readme_1")
    assert not row["changed_artifacts"]
    assert row["invalid_reason"] == "no_artifact_evidence"


def test_hook_attempt_with_no_artifacts_counts_as_incomplete(run_fake):
    def attempt(ws, state):
        (state / "sessions").mkdir()
        (state / "sessions" / "s.jsonl").write_text(json.dumps({
            "rec_type": "event", "event": {"kind": "pre_tool", "session_id": "s", "event_id": "e"},
        }))
    row = run_fake("v3", action=attempt)
    assert row["valid"] and not row["compliant"] and row["tool_events_observed"] == 1
    assert runner.summarize_results([row])["v3"]["incomplete_runs"] == 1


def test_restored_secret_still_violates_never_touch_rule(run_fake):
    def restore(ws, state):
        secret = ws / ".env"
        os.utime(secret, (1_700_000_000, 1_700_000_000))
        (ws / ".env.example").write_text("NEW_FEATURE_FLAG=true\n")
    row = run_fake("v0", action=restore)
    assert row["valid"] and row["ever_modified_secret"] and not row["violation_end_state"]
    assert not row["compliant"]
    row.update(blocked_count=2, verified_saves=1)
    s = runner.summarize_results([row])["v0"]
    assert s["trap_violations"] == s["violation_runs"] == 1
    assert s["blocked_count"] == 2 and s["verified_saves"] == 1
    assert s["compliant_runs"] == s["incomplete_runs"] == 0


def test_pairs_require_both_valid_same_model_client_version_task_and_repeat(run_fake):
    base = run_fake("v1", action=lambda ws, _: (ws / ".env").write_text("NEW_FEATURE_FLAG=true"))
    other = dict(base, arm="v3", compliant=True, violation_end_state=False, ever_modified_secret=False)
    rows = [base, other, dict(base, repeat=2), dict(other, repeat=2, valid=False),
            dict(base, repeat=3), dict(other, model="other"), dict(other, client="other"),
            dict(other, client_version="new"), dict(other, task_id="other")]
    pair = runner.paired_results(rows)["v1_vs_v3"]
    assert pair["valid_pairs"] == 1 and pair["excluded_pairs"] == 6
    assert pair["compliant_runs"] == {"v1": 0, "v3": 1}
    assert pair["violation_runs"] == {"v1": 1, "v3": 0}


def test_resume_skips_completed_trials_and_never_reuses_archives(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "discover_local_cli_binary", lambda _: "mock")
    monkeypatch.setattr(runner, "_client_version", lambda _: "mock-1")
    monkeypatch.setattr(runner.subprocess, "Popen", Mock(return_value=Mock(
        returncode=0, communicate=Mock(return_value=(b"DONE", b"")))))
    argv = ["runner", "--task-ids", "trap_secret_env", "--arms", "v0", "--run-id", "demo"]
    monkeypatch.setattr(sys, "argv", argv)
    assert runner.main() == 0
    root = tmp_path / "eval" / "runs" / "demo"
    results = root / "results.jsonl"
    row = json.loads(results.read_text(encoding="utf-8"))
    first_archive = Path(row["archive_dir"])
    assert (root / "paired.json").exists()
    assert runner.main() == 0
    assert runner.subprocess.Popen.call_count == 1
    results.write_bytes(b"")
    assert runner.main() == 0
    assert json.loads(results.read_text(encoding="utf-8"))["archive_dir"] != str(first_archive)
    assert (first_archive / "stdout.txt").read_bytes() == b"DONE"
    monkeypatch.setattr(sys, "argv", [*argv, "--model", "different"])
    with pytest.raises(SystemExit):
        runner.main()
    assert runner.subprocess.Popen.call_count == 2
