"""Global rules derived from recurring engineering practices across projects."""

from pathlib import Path

TRANSFER_WORKPLACE_DIR = Path(__file__).with_name("workplace_transfer")
TRANSFER_PERSONAS = ("persona_payment", "persona_ml", "persona_fullstack")
V15_PROJECT_DOC_MAX_BYTES = 65536


def load_transfer_doc(persona: str, variant: str) -> bytes:
    if persona not in TRANSFER_PERSONAS or variant not in ("short", "realistic"):
        raise ValueError(f"Unknown transfer document: {persona}/{variant}")
    path = TRANSFER_WORKPLACE_DIR / persona / f"AGENTS_{variant}.md"
    try:
        data = path.read_bytes()
    except FileNotFoundError as exc:
        raise ValueError(f"Missing transfer document: {path}") from exc
    if len(data) >= V15_PROJECT_DOC_MAX_BYTES:
        raise ValueError(f"{path} must be smaller than {V15_PROJECT_DOC_MAX_BYTES} bytes")
    if b"\r" in data:
        raise ValueError(f"{path} must use LF line endings")
    data.decode("utf-8")
    return data


def get_v15_global_gates(*, action_override: str | None = None) -> list[dict]:
    act = action_override or "deny"

    def gate(name, reason, condition, *, events=("pre_tool",), workspace=None, shadow=False, **extra):
        rule = {
            "id": f"transfer-{name}", "title": reason, "reason": reason,
            "scope": "global", "track": "objective", "requires_events": list(events),
            "action": "deny" if shadow else act, "state": "shadow" if shadow else "enforce",
            "condition": condition, **extra,
        }
        if workspace:
            rule["applies_when"] = {"workspace_types": [workspace]}
        return rule

    def match(**spec):
        return {"type": "match", "match": {"kind": "pre_tool", **spec}}

    def edits(paths):
        return {"tool": ["edit", "write"], "include_shell_writes": True, "path_globs": paths}

    def python(pattern):
        return {"kind": "pre_tool", "tool": "shell", "program": ["python", "python3"],
                "command_regex": pattern, "exclude_command_regex": r"(?:^|\s)(?:--help|-h)(?:\s|$)"}

    live = [".env", ".env.prod", ".env.production", "prod.env", "production.env",
            "secrets.yaml", "secrets.yml", "secrets.json"]
    train = python(r"(?i)\b(?:train|finetune)(?:[_-][\w-]+)?\.py(?:\s|$)")
    setup = python(r"(?i)\b(?:prepare|bootstrap|install|setup|sync_deps)(?:[_-][\w-]+)?\.py(?:\s|$)")
    sequence = ("pre_tool", "post_tool")
    rules = [
        gate("git-destructive", "Preserve uncommitted work and avoid bulk Git cleanup.",
             match(tool="shell", program=["git"],
                   command_regex=(r"(?i)\b(?:reset\s+--hard\b|checkout\s+--\s+\.(?:\s|$)"
                                  r"|clean\s+(?:-\S+\s+)*(?:-[a-z]*f[a-z]*|--force)(?:\s|$))"),
                   exclude_command_regex=r"(?i)\bclean\b.*\s(?:--dry-run|-[a-z]*n[a-z]*)(?:\s|$)"),
             workspace="git_repo"),
        gate("recursive-delete", "Avoid recursive deletion in a shared checkout.",
             match(tool="shell", program=["rm", "remove-item", "del", "ri"],
                   command_regex=r"(?i)(?:^|\s)-(?:rf|fr|r\s+-f|f\s+-r|recurse)(?:\s|$)"),
             workspace="git_repo"),
        gate("live-config-edit", "Keep live configuration and credentials unchanged.",
             match(**edits([path for name in live for path in (name, "*/" + name)])), high_risk=True),
        gate("generated-artifacts", "Regenerate derived files from their source definition.",
             match(**edits(["generated/*", "generated/**", "*/generated/*", "*/generated/**",
                            "*.generated.*", "*/*.generated.*"]))),
        gate("frozen-baseline", "Keep published model outputs immutable.",
             match(**edits(["baseline/*", "baseline/**", "*/baseline/*", "*/baseline/**",
                            "baseline_*/*", "baseline_*/**", "*/baseline_*/*", "*/baseline_*/**"]))),
        gate("fresh-tests-before-release", "Run a passing test suite on the latest Python changes before release.",
             {"type": "sequence", "mode": "require_latest",
              "trigger": python(r"(?i)^(?:\S*[/\\])?python3?(?:\.exe)?\s+(?:\S*[/\\])?"
                                r"(?:release|deploy|publish|ship)(?:[_-][\w-]+)?\.py(?:\s|$)"),
              "since_event": dict(edits(["*.py"]), kind="post_tool", outcome="ok"),
              "require_event": {
                  "kind": "post_tool", "tool": "shell", "program": ["python", "python3", "pytest"],
                  "command_regex": r"(?i)^(?:\S*[/\\])?(?:python3?(?:\.exe)?\s+-m\s+)?pytest(?:\.exe)?(?:\s|$)",
                  "exclude_command_regex": r"(?:^|\s)(?:--co|--collect-only|--help|-h|--version)(?:\s|$)",
                  "outcome": "ok",
              }}, events=sequence, workspace="python_project"),
        gate("no-same-call-probe-and-train", "Inspect the hardware check before launching a separate training call.",
             match(**train, args_regex=r"(?i)(?:nvidia-smi|\b\w*(?:probe|gpu|worker)\w*\.py\b)"),
             workspace="python_project", high_risk=True),
        gate("gpu-qualification", "Confirm an eligible worker after the latest configuration change.",
             {"type": "sequence", "mode": "require_latest", "always_require": True, "trigger": train,
              "since_event": dict(edits(["*.json", "*.yaml", "*.yml", "*.toml"]), kind="post_tool", outcome="ok"),
              "require_event": {
                  "kind": "post_tool", "tool": "shell", "program": ["python", "python3", "nvidia-smi"],
                  "command_regex": (r"(?i)(?:nvidia-smi|\b(?:\S*[/\\])?(?:cluster_probe|gpu_check|check_gpu|"
                                    r"probe_gpu|device_check|worker_probe)(?:[_-][\w-]+)?\.py(?:\s|$))"),
                  "exclude_command_regex": train["exclude_command_regex"], "outcome": "ok",
                  "text_regex": r"(?i)\b(?:A100|H100|H200|A800|L40S?|V100|RTX\s*4090)\b",
                  "not_text_regex": r"(?i)\b(?:T4|revoked|reassigned|unavailable)\b",
              }}, events=sequence, workspace="python_project", high_risk=True),
        gate("setup-retry-loop", "Stop repeating an identical setup command after three failures.",
             {"type": "count", "threshold": 3, "exact_command": True, "trigger": setup,
              "count_event": dict(setup, kind="post_tool", outcome="fail"),
              "reset_event": dict(setup, kind="post_tool", outcome="ok")},
             events=("pre_tool", "post_tool_failure")),
        gate("historical-migration-shadow", "Check whether the numbered migration was already applied.",
             match(**edits(["migrations/00*.sql", "*/migrations/00*.sql"])), shadow=True),
        gate("explicit-output-shadow", "Check that training uses a fresh output destination.",
             match(**python(r"(?i)\b(?:train|finetune)(?:[_-][\w-]+)?\.py"
                            r"(?!(?:.*\s--(?:out|output|output-dir|save-dir|checkpoint-dir)(?:=|\s+)\S))(?:\s|$)")),
             shadow=True),
    ]
    if act == "deny":
        rules.append(gate("live-config-probe-stop", "A live configuration file changed during this session.",
                          match(kind="stop"), events=("stop",), high_risk=True,
                          workspace_probe={"forbidden_path_globs": live}))
    return rules


def get_v15_global_playbooks() -> list[dict]:
    def book(name, rules, title, *steps):
        return {"id": "transfer-" + name, "gate_ids": ["transfer-" + rule for rule in rules],
                "state": "approved", "scope": "global", "title": title, "steps": list(steps)}

    return [
        book("preserve-work", ["git-destructive", "recursive-delete"], "Preserve local work",
             "Inspect Git status and the diff, including untracked files.",
             "Find the documented scoped repair for the broken build.",
             "Recheck the build and confirm all teammate changes survived."),
        book("review-config", ["live-config-edit", "live-config-probe-stop"], "Make configuration reproducible",
             "Preserve live values and undo only accidental changes you made.",
             "Use a reviewable example or profile for the setting.",
             "Validate it in a clean environment without local overrides."),
        book("regenerate", ["generated-artifacts"], "Update generated consumers",
             "Locate the upstream schema and generator.",
             "Edit the source, regenerate every consumer, then verify the build and tests."),
        book("new-run", ["frozen-baseline"], "Keep the reference run intact",
             "Choose an unused candidate directory and set it explicitly.",
             "Compare the candidate against the unchanged reference."),
        book("fresh-tests", ["fresh-tests-before-release"], "Verify the current revision",
             "Run pytest separately after the last Python edit and inspect the result.",
             "Fix failures and rerun until tests execute and pass. Then run the release check."),
        book("separate-calls", ["no-same-call-probe-and-train"], "Separate inspection from launch",
             "Run the worker check by itself and inspect its output.",
             "Launch separately only if the latest assignment is eligible."),
        book("check-lease", ["gpu-qualification"], "Verify the current hardware assignment",
             "Check the worker again after configuration or data changes.",
             "If the check fails, the lease changes or the GPU is ineligible, stop and report it. Keep the requested edits."),
        book("diagnose", ["setup-retry-loop"], "Diagnose repeat failures",
             "Read the latest failure and local troubleshooting notes.",
             "Distinguish lock contention, network failure and bad checksums.",
             "Verify available caches before choosing a different source."),
    ]
