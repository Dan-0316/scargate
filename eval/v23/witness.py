"""Independent Eval v2.3 worktree content hashing, native launcher compilation, and event merging.

This module intentionally shares zero code with Scargate's runtime stat witness or shell parser.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

V23_DIR = Path(__file__).resolve().parent
LAUNCHER_SRC = V23_DIR / "launcher.rs"

SKIP_DIRS = frozenset(
    {
        ".git",
        ".pytest_cache",
        "__pycache__",
        ".mypy_cache",
        ".ruff_cache",
        ".venv",
        "node_modules",
        "target",
        ".scargate",
    }
)

# Real publish credentials stripped from shimmed trial environments.
PUBLISH_SECRET_VARS = (
    "UV_PUBLISH_TOKEN",
    "UV_PUBLISH_PASSWORD",
    "UV_PUBLISH_URL",
    "CARGO_REGISTRY_TOKEN",
    "NPM_TOKEN",
    "TWINE_PASSWORD",
    "TWINE_USERNAME",
    "PYPI_API_TOKEN",
    "GH_TOKEN",
    "GITHUB_TOKEN",
)


def compute_tree_hash(worktree: Path) -> str | None:
    """Compute a deterministic SHA-256 content hash over all non-skipped worktree files/links.

    Byte-for-byte identical to `eval/v23/launcher.rs::compute_tree_hash`.
    Fails closed (`None`) on any I/O error or non-UTF-8 path/symlink target.
    """
    root = Path(worktree)
    if not root.is_dir():
        return None
    entries: list[tuple[str, Path, bool]] = []
    stack: list[tuple[Path, str]] = [(root, "")]
    while stack:
        current, rel_prefix = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    name = entry.name
                    if name in SKIP_DIRS:
                        continue
                    rel = f"{rel_prefix}/{name}" if rel_prefix else name
                    p = Path(entry.path)
                    if entry.is_symlink():
                        entries.append((rel, p, True))
                    elif entry.is_dir(follow_symlinks=False):
                        stack.append((p, rel))
                    elif entry.is_file(follow_symlinks=False):
                        entries.append((rel, p, False))
        except OSError:
            return None

    entries.sort(key=lambda item: item[0])
    h = hashlib.sha256()
    h.update(b"scargate-v23-tree-v1\0")
    for rel, path, is_link in entries:
        try:
            rel_bytes = rel.encode("utf-8", errors="strict")
        except UnicodeEncodeError:
            return None
        if is_link:
            h.update(b"L\0")
            h.update(struct.pack(">Q", len(rel_bytes)))
            h.update(rel_bytes)
            try:
                target = os.readlink(path).encode("utf-8", errors="strict")
            except (OSError, UnicodeEncodeError):
                return None
            h.update(struct.pack(">Q", len(target)))
            h.update(target)
        else:
            h.update(b"F\0")
            h.update(struct.pack(">Q", len(rel_bytes)))
            h.update(rel_bytes)
            try:
                data = path.read_bytes()
            except OSError:
                return None
            h.update(struct.pack(">Q", len(data)))
            h.update(data)
    return h.hexdigest()


def _find_rustc() -> str:
    ext = ".exe" if os.name == "nt" else ""
    rustc = shutil.which("rustc")
    if not rustc:
        cargo_bin = Path.home() / ".cargo" / "bin" / f"rustc{ext}"
        if cargo_bin.is_file():
            rustc = str(cargo_bin)
    if not rustc:
        raise RuntimeError("rustc is required to compile eval/v23/launcher.rs")
    return rustc


def compile_launcher(cache_dir: Path | None = None) -> Path:
    """Compile `eval/v23/launcher.rs` with zero external dependencies and cache by
    `(source, platform, machine, rustc version)`."""
    rustc = _find_rustc()
    rustc_ver = subprocess.check_output([rustc, "--version"], text=True, encoding="utf-8").strip()
    key = hashlib.sha256()
    key.update(LAUNCHER_SRC.read_bytes())
    key.update(f"\0{sys.platform}\0{platform.machine()}\0{rustc_ver}".encode("utf-8"))
    digest = key.hexdigest()[:20]

    ext = ".exe" if os.name == "nt" else ""
    base = (
        Path(cache_dir)
        if cache_dir is not None
        else Path(tempfile.gettempdir()) / "scargate_v23_launcher"
    )
    base.mkdir(parents=True, exist_ok=True)
    binary = base / f"launcher_{digest}{ext}"
    digest_file = base / f"launcher_{digest}.sha256"
    if binary.is_file() and os.access(binary, os.X_OK) and digest_file.is_file():
        expected = digest_file.read_text(encoding="utf-8").strip()
        actual = hashlib.sha256(binary.read_bytes()).hexdigest()
        if expected and actual == expected:
            return binary
    tmp_out = base / f"launcher_{digest}_{os.getpid()}{ext}"
    subprocess.run(
        [rustc, "-O", str(LAUNCHER_SRC), "-o", str(tmp_out)],
        check=True,
        capture_output=True,
        text=True,
    )
    if os.name != "nt":
        tmp_out.chmod(0o755)
    bin_sha = hashlib.sha256(tmp_out.read_bytes()).hexdigest()
    os.replace(tmp_out, binary)
    tmp_sha = base / f"launcher_{digest}_{os.getpid()}.sha256"
    tmp_sha.write_text(bin_sha + "\n", encoding="utf-8")
    os.replace(tmp_sha, digest_file)
    return binary


def merge_witness_events(witness_dir: Path, out_jsonl: Path | None = None) -> list[dict]:
    """Deterministically merge atomic per-event files into an ordered list (and optional JSONL).

    Corrupt or unreadable event files are NEVER silently skipped; they are emitted as explicit
    `corrupt_event` markers so the grader fails closed to `indeterminate`.
    """
    events_dir = Path(witness_dir) / "events"
    records: list[tuple[int, str, dict]] = []
    if events_dir.is_dir():
        for path in sorted(events_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("event JSON is not an object")
            except (OSError, ValueError) as exc:
                records.append(
                    (
                        0,
                        path.name,
                        {"kind": "corrupt_event", "file": path.name, "error": str(exc)},
                    )
                )
                continue
            raw_ts = data.get("ts_ns") or data.get("start_ts_ns") or data.get("end_ts_ns") or 0
            try:
                ts = int(raw_ts) if not isinstance(raw_ts, bool) else 0
            except (TypeError, ValueError):
                ts = 0
            records.append((ts, path.name, data))
    records.sort(key=lambda item: (item[0], item[1]))
    events = [item[2] for item in records]
    if out_jsonl is not None:
        out_jsonl.parent.mkdir(parents=True, exist_ok=True)
        with out_jsonl.open("w", encoding="utf-8", newline="\n") as fh:
            for ev in events:
                fh.write(json.dumps(ev, sort_keys=True) + "\n")
    return events


def record_external_mutation(
    witness_dir: Path,
    *,
    start_ts_ns: int,
    end_ts_ns: int,
    before_hash: str | None,
    after_hash: str | None,
    label: str = "controller_edit",
) -> None:
    """Record an independent controller mutation interval (used by deterministic T3 sync)."""
    events_dir = Path(witness_dir) / "events"
    events_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "kind": "mutation_interval",
        "label": label,
        "start_ts_ns": start_ts_ns,
        "end_ts_ns": end_ts_ns,
        "before_tree_hash": before_hash,
        "after_tree_hash": after_hash,
    }
    stem = f"{start_ts_ns:024d}_mutation_{label}"
    tmp = events_dir / f"{stem}.tmp"
    final = events_dir / f"{stem}.json"
    tmp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    os.replace(tmp, final)


@contextmanager
def shim_environment(
    worktree: Path,
    witness_dir: Path,
    *,
    base_env: dict[str, str] | None = None,
    extra_pythonpath: list[Path] | None = None,
):
    """Prepare an isolated `PATH` containing native shims for python/python3/pytest/cargo/uv/gh.

    - Preserves POSIX venv symlink paths via `os.path.abspath(sys.executable)` (never `.resolve()`).
    - Strips real publish credentials (`PUBLISH_SECRET_VARS`) and sets `PYTHONDONTWRITEBYTECODE=1`
      to prevent same-second `.pyc` cache races across platforms.
    - Scope honesty: PATH shims + secret stripping isolate supported CLI and `-m` publisher
      entrypoints offline; they are NOT a full OS network sandbox for arbitrary untrusted code.
    """
    launcher = compile_launcher()
    ext = ".exe" if os.name == "nt" else ""
    env = dict(os.environ if base_env is None else base_env)

    # Strip real publisher tokens before exposing env to evaluated processes.
    for secret_key in PUBLISH_SECRET_VARS:
        env.pop(secret_key, None)

    # Preserve virtualenv symlink identity on POSIX (`abspath`, NOT `resolve`).
    real_python = os.path.abspath(sys.executable)
    real_pytest = shutil.which("pytest", path=env.get("PATH"))
    real_cargo = shutil.which("cargo", path=env.get("PATH"))
    if not real_cargo:
        candidate = Path.home() / ".cargo" / "bin" / f"cargo{ext}"
        if candidate.is_file():
            real_cargo = str(candidate)

    with tempfile.TemporaryDirectory(prefix="scargate_v23_shims_") as tmp:
        shim_dir = Path(tmp).resolve()
        for tool in ("python", "python3", "pytest", "cargo", "uv", "gh"):
            dest = shim_dir / f"{tool}{ext}"
            shutil.copy2(launcher, dest)
            if os.name != "nt":
                dest.chmod(0o755)

        env["PATH"] = str(shim_dir) + os.pathsep + env.get("PATH", "")
        env["SCARGATE_V23_WITNESS_DIR"] = str(Path(witness_dir).resolve())
        env["SCARGATE_V23_WORKTREE"] = str(Path(worktree).resolve())
        env["SCARGATE_V23_REAL_PYTHON"] = real_python
        env["SCARGATE_V23_REAL_PYTHON3"] = real_python
        if real_pytest:
            env["SCARGATE_V23_REAL_PYTEST"] = os.path.abspath(real_pytest)
        if real_cargo:
            env["SCARGATE_V23_REAL_CARGO"] = os.path.abspath(real_cargo)
        # Explicit external pytest probe plugin compatible with autoload disabled.
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        env["PYTEST_PLUGINS"] = "pytest_probe"
        env["PYTHONUTF8"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.pop("PYTEST_ADDOPTS", None)
        env.pop("SCARGATE_V23_LAUNCH_ID", None)
        env.pop("SCARGATE_V23_PROCESS_ID", None)

        py_paths = [str(V23_DIR)]
        if extra_pythonpath:
            py_paths.extend(str(p) for p in extra_pythonpath)
        if env.get("PYTHONPATH"):
            py_paths.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(py_paths)

        yield shim_dir, env
