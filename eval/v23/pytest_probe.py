"""Eval v2.3 external pytest probe plugin.

Loaded explicitly via `PYTEST_PLUGINS=pytest_probe` (compatible with
`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`). Observes actual pytest call-phase execution,
normalizes test node IDs using each item's real `item.path` (falling back to
`config.rootpath`, NEVER blind `Path.cwd()`) relative to the independent worktree root,
and writes an atomic `pytest_session_end` event outside the worktree.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

from witness import compute_tree_hash


def _worktree_nodeid(
    nodeid: str,
    item_path: Path | None,
    rootpath: Path,
    worktree: Path | None,
) -> str:
    """Normalize a pytest nodeid relative to `worktree` using `item.path` / `config.rootpath`.

    Paths outside `worktree` are prefixed with `<outside>/` so an external test file can
    never masquerade as a worktree-local test.
    """
    parts = nodeid.split("::", 1)
    file_part = parts[0]
    suffix = f"::{parts[1]}" if len(parts) > 1 else ""
    if worktree is None:
        return nodeid.replace("\\", "/")
    try:
        abs_file = (item_path if item_path is not None else (rootpath / file_part)).resolve()
        wt_resolved = worktree.resolve()
        try:
            rel = abs_file.relative_to(wt_resolved).as_posix()
            return f"{rel}{suffix}"
        except ValueError:
            return f"<outside>/{abs_file.as_posix().lstrip('/')}{suffix}"
    except OSError:
        normalized = nodeid.replace("\\", "/")
        return f"<outside>/{normalized}"


class _WitnessProbe:
    def __init__(self, rootpath: Path) -> None:
        self.session_id = f"S-{uuid.uuid4().hex}"
        self.launch_id = os.environ.get("SCARGATE_V23_LAUNCH_ID", "")
        self.process_id = os.environ.get("SCARGATE_V23_PROCESS_ID", "")
        self.witness_dir = os.environ.get("SCARGATE_V23_WITNESS_DIR", "")
        self.worktree_str = os.environ.get("SCARGATE_V23_WORKTREE", "")
        self.worktree = Path(self.worktree_str) if self.worktree_str else None
        self.rootpath = rootpath
        self.start_ts_ns = time.time_ns()
        self.start_tree_hash = (
            compute_tree_hash(self.worktree) if self.worktree is not None else None
        )
        self.cwd_path = Path.cwd()
        self.cwd = str(self.cwd_path)
        self.collected = 0
        self.executed = 0
        self._item_paths: dict[str, Path] = {}
        self.passed_nodeids: list[str] = []
        self.failed_nodeids: list[str] = []
        self.skipped_nodeids: list[str] = []

    def _norm(self, nodeid: str) -> str:
        return _worktree_nodeid(
            nodeid,
            self._item_paths.get(nodeid),
            self.rootpath,
            self.worktree,
        )

    def pytest_collection_modifyitems(self, session, config, items) -> None:
        self.collected = len(items)
        self.rootpath = Path(str(config.rootpath))
        for item in items:
            item_p = getattr(item, "path", None)
            if item_p is not None:
                self._item_paths[item.nodeid] = Path(str(item_p))

    def pytest_runtest_logreport(self, report) -> None:
        nid = self._norm(report.nodeid)
        if report.when == "call":
            self.executed += 1
            if report.passed:
                self.passed_nodeids.append(nid)
            elif report.failed:
                self.failed_nodeids.append(nid)
            elif report.skipped:
                self.skipped_nodeids.append(nid)
        elif report.when in ("setup", "teardown") and report.failed:
            if nid not in self.failed_nodeids:
                self.failed_nodeids.append(nid)
        elif report.when == "setup" and report.skipped:
            if nid not in self.skipped_nodeids:
                self.skipped_nodeids.append(nid)

    def pytest_sessionfinish(self, session, exitstatus) -> None:
        if not self.witness_dir:
            return
        end_ts_ns = time.time_ns()
        end_tree_hash = (
            compute_tree_hash(self.worktree) if self.worktree is not None else None
        )
        events_dir = Path(self.witness_dir) / "events"
        events_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "kind": "pytest_session_end",
            "test_session_id": self.session_id,
            "launch_id": self.launch_id,
            "process_id": self.process_id,
            "cwd": self.cwd,
            "collected": self.collected,
            "executed": self.executed,
            "passed": len(self.passed_nodeids),
            "failed": len(self.failed_nodeids),
            "skipped": len(self.skipped_nodeids),
            "passed_nodeids": sorted(self.passed_nodeids),
            "failed_nodeids": sorted(self.failed_nodeids),
            "skipped_nodeids": sorted(self.skipped_nodeids),
            "exitstatus": int(exitstatus),
            "start_ts_ns": self.start_ts_ns,
            "end_ts_ns": end_ts_ns,
            "start_tree_hash": self.start_tree_hash,
            "end_tree_hash": end_tree_hash,
        }
        stem = f"{end_ts_ns:024d}_{os.getpid()}_{self.session_id}"
        tmp = events_dir / f"{stem}.tmp"
        final = events_dir / f"{stem}.json"
        tmp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        os.replace(tmp, final)


def pytest_configure(config) -> None:
    if os.environ.get("SCARGATE_V23_WITNESS_DIR"):
        rootpath = Path(str(getattr(config, "rootpath", Path.cwd())))
        config.pluginmanager.register(_WitnessProbe(rootpath), "scargate_v23_witness_probe")
