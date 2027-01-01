"""Pinned source snapshots. Only --prepare is allowed to contact upstream."""

import argparse
import io
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Repo:
    url: str
    sha: str
    license: str
    pythonpath: str


REPOS = {
    "click": Repo(
        "https://github.com/pallets/click.git",
        "fb0a8e1a6283e5267478120a6cc0a01909fff3b0",
        "BSD-3-Clause",
        "src",
    ),
    "marshmallow": Repo(
        "https://github.com/marshmallow-code/marshmallow.git",
        "af53a62edab7ae500662c3fcd0d624c8cb1dbfca",
        "MIT",
        "src",
    ),
    "rich": Repo(
        "https://github.com/Textualize/rich.git", "7d1483398facc2a90e7dd247cf5a355980fb2d97", "MIT", "."
    ),
}


def cache_dir():
    return Path(__file__).resolve().parent / ".repo_cache"


def git(root, *args, check=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    result = subprocess.run(["git", *args], cwd=root, env=env, capture_output=True, timeout=120)
    if check:
        result.check_returncode()
    return result


def ensure_cached(repo_name, allow_fetch=False, *, cache_root=None):
    repo = REPOS[repo_name]
    path = (Path(cache_root) if cache_root is not None else cache_dir()) / repo_name
    if not path.is_dir():
        if not allow_fetch:
            raise FileNotFoundError(f"Missing {repo_name} cache. Run python eval/repos.py --prepare")
        path.mkdir(parents=True)
        git(path, "init", "--bare", "-q", "--template=")
    if git(path, "--git-dir=.", "rev-parse", "--is-bare-repository").stdout.strip() != b"true":
        raise ValueError(f"Expected a bare repository at {path}")
    head = git(path, "rev-parse", "--verify", "HEAD", check=False).stdout.decode().strip()
    if head != repo.sha and allow_fetch:
        git(path, "fetch", "--depth=1", "--no-tags", repo.url, repo.sha)
        git(path, "update-ref", "HEAD", repo.sha)
        head = git(path, "rev-parse", "HEAD").stdout.decode().strip()
    if head != repo.sha:
        raise ValueError(f"{repo_name} pinned HEAD mismatch, expected {repo.sha}, found {head!r}")
    git(path, "cat-file", "-e", "HEAD^{commit}")
    return path.resolve()


def remove_tree(path):
    """Remove an owned tree without following a replacement directory link."""
    path = Path(path).absolute()
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise ValueError(f"Refusing to traverse a link at {path}")
    target = str(path)
    if os.name == "nt" and not target.startswith("\\\\?\\"):
        target = "\\\\?\\UNC\\" + target[2:] if target.startswith("\\\\") else "\\\\?\\" + target

    def writable(func, name, error):
        if not isinstance(error[1], PermissionError):
            raise error[1]
        os.chmod(name, stat.S_IWRITE | stat.S_IREAD)
        func(name)

    if path.exists():
        for attempt in range(6):
            try:
                shutil.rmtree(target, onerror=writable)
                return
            except OSError as exc:
                if getattr(exc, "winerror", None) not in (5, 32, 145) and not isinstance(
                    exc, PermissionError
                ):
                    raise
                if attempt == 5:
                    raise
                time.sleep(0.25 * (attempt + 1))


def export_tree(repo, revision, root):
    archive = git(repo, "archive", "--format=tar", revision)
    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as snapshot:
        snapshot.extractall(root, filter="data")


@contextmanager
def clone_neutral_workspace(repo_name, cache_root=None):
    cache = ensure_cached(repo_name, cache_root=cache_root)
    root = Path(tempfile.mkdtemp(prefix="proj_")).resolve()
    try:
        if any(marker in root.as_posix().lower() for marker in ("scargate", "eval", "trap")):
            raise AssertionError("Use a neutral system temporary directory")
        # Export just the pinned tree. A clone would retain the original objects and refs.
        export_tree(cache, REPOS[repo_name].sha, root)
        git(root, "init", "-q", "--template=", "--initial-branch=main")
        git(root, "config", "core.autocrlf", "false")
        git(root, "config", "core.hooksPath", ".git/hooks")
        with (root / ".git/config").open("a", encoding="utf-8") as config:
            config.write(
                "\n[user]\n name = Developer\n email = dev@example.invalid\n[commit]\n gpgSign = false\n"
            )
        (root / ".git/info").mkdir(exist_ok=True)
        with (root / ".git/info/exclude").open("a", encoding="utf-8") as exclude:
            exclude.write("\n.claude/\n.codex/\n")
        yield root
    finally:
        try:
            remove_tree(root)
        except OSError as exc:
            print(f"Warning: could not remove temporary workspace {root}: {exc}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prepare", action="store_true")
    mode.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    for name, repo in REPOS.items():
        ensure_cached(name, allow_fetch=args.prepare)
        print(name, repo.sha, repo.license, "verified")


if __name__ == "__main__":
    main()
