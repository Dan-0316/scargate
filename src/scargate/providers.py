"""Dual LLMProvider abstraction for offline mining & `scar pin`.

Runtime hook execution NEVER imports or calls this module (0 tokens at runtime).
Supports:
  1. OpenAICompatibleProvider (BYOK via pure stdlib urllib: OpenAI / DeepSeek / Qwen / Ollama)
  2. LocalCLIProvider (zero-key fallback calling local logged-in qodercli / claude / codex / agy
     with SCARGATE_DISABLE=1 and tools disabled to prevent self-contamination)
  3. ExportPromptProvider (`--export-prompt` / `--import-response` air-gapped fallback)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any


class LLMProvider(ABC):
    name: str = "base"

    @abstractmethod
    def complete(self, prompt: str, *, system: str = "") -> str:
        """Return raw model completion text for a redacted prompt."""


class OpenAICompatibleProvider(LLMProvider):
    """BYOK provider using only Python stdlib urllib (zero extra deps)."""

    name = "byok_openai_compat"

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str = "",
        api_key_env: str = "OPENAI_API_KEY",
        timeout_sec: int = 90,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key or os.environ.get(api_key_env, "")
        self.timeout_sec = timeout_sec

    def complete(self, prompt: str, *, system: str = "") -> str:
        url = self.base_url
        if not url.endswith("/chat/completions"):
            url = url + "/chat/completions"

        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        body = json.dumps({"model": self.model, "messages": messages, "temperature": 0.1}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:400]
            raise RuntimeError(f"BYOK API HTTP {e.code}: {detail}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"BYOK API connection failed: {e.reason}") from e

        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"BYOK API returned no choices: {str(data)[:300]}")
        return str((choices[0].get("message") or {}).get("content") or "")


def safe_which(binary_name: str) -> str | None:
    """Resolve executable on PATH while strictly excluding CWD and relative PATH entries.

    Note: Python's `shutil.which` unconditionally prepends `os.curdir` on Windows, so we
    probe sanitized absolute PATH directories directly instead of delegating to `shutil.which`.
    """
    name = (binary_name or "").strip()
    if not name or os.path.dirname(name):
        return None
    raw_path = os.environ.get("PATH") or ""
    cwd_norm = os.path.normcase(os.path.abspath(os.getcwd()))
    safe_dirs: list[str] = []
    for entry in raw_path.split(os.pathsep):
        cleaned = entry.strip().strip('"')
        if not cleaned or not os.path.isabs(cleaned):
            continue
        if os.path.normcase(os.path.abspath(cleaned)) == cwd_norm:
            continue
        safe_dirs.append(cleaned)
    if not safe_dirs:
        return None

    if os.name == "nt":
        pathext_raw = os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
        exts = [e.strip() for e in pathext_raw.split(os.pathsep) if e.strip()]
        has_ext = any(name.lower().endswith(e.lower()) for e in exts)
        names = [name] if has_ext else [name + e for e in exts]
        for d in safe_dirs:
            for cand_name in names:
                cand = os.path.join(d, cand_name)
                if os.path.isfile(cand):
                    return cand
        return None

    for d in safe_dirs:
        cand = os.path.join(d, name)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _appx_version_key(package_full_name: str) -> tuple[tuple[int, ...], str]:
    parts = package_full_name.split("_")
    nums: list[int] = []
    if len(parts) >= 2:
        for seg in parts[1].split("."):
            if seg.isdigit():
                nums.append(int(seg))
            else:
                nums = []
                break
    return (tuple(nums), package_full_name)


def _discover_windows_codex_appx() -> list[Path]:
    """Locate Microsoft Store OpenAI.Codex `codex.exe` via Windows AppModel registry.

    `C:\\Program Files\\WindowsApps` denies directory listing to standard users even when
    traversing directly into `PackageRootFolder` works. Resolving the real package binary
    avoids falling back to `~/.codex/.sandbox-bin/codex.exe`, which lacks sibling Windows
    sandbox helpers (`codex-windows-sandbox-setup.exe`, `codex-command-runner.exe`).
    """
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []

    subkey = (
        r"Software\Classes\Local Settings\Software\Microsoft\Windows"
        r"\CurrentVersion\AppModel\Repository\Packages"
    )
    matches: list[tuple[tuple[tuple[int, ...], str], Path]] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as root_key:
            idx = 0
            while True:
                try:
                    pkg_name = winreg.EnumKey(root_key, idx)
                    idx += 1
                except OSError:
                    break
                if not pkg_name.startswith("OpenAI.Codex_"):
                    continue
                try:
                    with winreg.OpenKey(root_key, pkg_name) as pkg_key:
                        pkg_root, _ = winreg.QueryValueEx(pkg_key, "PackageRootFolder")
                except OSError:
                    continue
                exe = Path(str(pkg_root)) / "app" / "resources" / "codex.exe"
                if exe.is_file():
                    matches.append((_appx_version_key(pkg_name), exe))
    except OSError:
        return []
    matches.sort(key=lambda item: item[0], reverse=True)
    return [exe for _, exe in matches]


def discover_local_cli_binary(cli_kind: str) -> str | None:
    """Locate local installed CLI binary cleanly without probing CWD or undocumented services."""
    kind = cli_kind.lower().strip()
    home = Path.home()
    local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))

    codex_cands: list[Path] = _discover_windows_codex_appx()
    winapps = Path(r"C:\Program Files\WindowsApps")
    if not codex_cands and winapps.exists():
        try:
            for pkg in sorted(winapps.glob("OpenAI.Codex_*"), reverse=True):
                exe = pkg / "app" / "resources" / "codex.exe"
                if exe.exists():
                    codex_cands.append(exe)
        except OSError:
            pass
    codex_cands.append(home / ".codex" / ".sandbox-bin" / "codex.exe")

    dsh_cands = [
        local_app / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd",
        local_app / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "cli" / "bin" / "dsh",
        Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"),
    ]
    cursor_cands = [
        local_app / "cursor-agent" / "cursor-agent.cmd",
        local_app / "Programs" / "cursor" / "resources" / "app" / "bin" / "cursor.cmd",
        Path("/Applications/Cursor.app/Contents/Resources/app/bin/cursor"),
    ]

    candidates: dict[str, list[Path]] = {
        "qodercli": [home / ".qoder" / "bin" / "qodercli" / "qodercli.exe"],
        "claude": [home / ".local" / "bin" / "claude.exe", home / "AppData" / "Roaming" / "npm" / "claude.cmd"],
        "codex": codex_cands,
        "agy": [home / ".local" / "bin" / "agy.exe"],
        "dsh": dsh_cands,
        "cursor-agent": cursor_cands,
    }
    # Prefer known absolute install locations first (prevents CWD/PATH shadowing)
    for cand in candidates.get(kind, []):
        if cand.exists():
            return str(cand)
    return safe_which(kind)


class LocalCLIProvider(LLMProvider):
    """Zero-key provider delegating to an already-logged-in local CLI in tool-free headless mode."""

    def __init__(
        self,
        cli_kind: str = "qodercli",
        *,
        model: str = "fast",
        binary_path: str | None = None,
        timeout_sec: int = 120,
    ) -> None:
        self.cli_kind = cli_kind.lower().strip()
        self.model = model
        self.binary = binary_path or discover_local_cli_binary(self.cli_kind)
        self.timeout_sec = timeout_sec
        self.name = f"local_cli:{self.cli_kind}"

    def complete(self, prompt: str, *, system: str = "") -> str:
        if not self.binary:
            raise RuntimeError(f"Local CLI '{self.cli_kind}' not found on this machine.")

        combined = f"{system}\n\n{prompt}".strip() if system else prompt
        env = dict(os.environ)
        # Critical self-contamination guard: disable scargate hooks for internal provider runs!
        env["SCARGATE_DISABLE"] = "1"

        if self.cli_kind == "qodercli":
            cmd = [
                self.binary,
                "-m",
                self.model,
                "--no-session-persistence",
                "--tools",
                "",
                "--strict-mcp-config",
                "-p",
            ]
        elif self.cli_kind == "claude":
            cmd = [self.binary, "--no-session-persistence", "--tools", "", "-p"]
            if self.model and self.model != "default":
                cmd.extend(["--model", self.model])
        elif self.cli_kind == "codex":
            cmd = [self.binary, "exec", "--ephemeral", "--skip-git-repo-check"]
            if self.model and self.model != "default":
                cmd.extend(["-m", self.model])
        else:
            cmd = [self.binary, "-p"]

        proc = subprocess.run(
            cmd,
            input=combined.encode("utf-8"),
            capture_output=True,
            env=env,
            timeout=self.timeout_sec,
        )
        stdout = proc.stdout.decode("utf-8", errors="replace").strip()
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        if proc.returncode != 0:
            raise RuntimeError(f"{self.cli_kind} exited with {proc.returncode}: {(stderr or stdout)[:400]}")
        return stdout


class ExportPromptProvider(LLMProvider):
    """Air-gapped fallback: writes redacted prompt to disk for manual paste / `--import-response`."""

    name = "export_prompt"

    def __init__(self, export_path: Path) -> None:
        self.export_path = export_path

    def complete(self, prompt: str, *, system: str = "") -> str:
        self.export_path.parent.mkdir(parents=True, exist_ok=True)
        payload = f"# System\n\n{system}\n\n# Prompt\n\n{prompt}\n"
        self.export_path.write_text(payload, encoding="utf-8")
        raise RuntimeError(
            f"Exported redacted prompt to {self.export_path}. "
            f"Paste the model JSON response into a file and run with `--import-response <file>`."
        )


def build_provider(config: dict[str, Any] | None = None, *, state_dir: Path | None = None) -> LLMProvider:
    """Explicit arguments take precedence over the environment, then config.toml."""
    cfg = config or {}
    root = state_dir or Path(os.environ.get("SCARGATE_HOME") or Path.home() / ".scargate")
    path = root / "config.toml"
    settings = {}
    if path.is_file():
        try:
            import tomllib
        except ImportError:  # Python 3.10
            try:
                import tomli as tomllib
            except ImportError as exc:
                raise RuntimeError("Reading config.toml on Python 3.10 requires tomli") from exc
        settings = tomllib.loads(path.read_text(encoding="utf-8-sig"))

    mode = str(cfg.get("provider") or os.getenv("SCARGATE_PROVIDER") or settings.get("provider") or "auto").lower()
    model = cfg.get("model") or os.getenv("SCARGATE_MODEL") or settings.get("model")
    if mode == "byok" or (mode == "auto" and os.getenv("SCARGATE_API_KEY")):
        base_url = (
            cfg.get("base_url") or os.getenv("SCARGATE_BASE_URL") or os.getenv("OPENAI_BASE_URL")
            or settings.get("base_url") or "https://api.openai.com/v1"
        )
        api_key = cfg.get("api_key") or os.getenv("SCARGATE_API_KEY") or os.getenv("OPENAI_API_KEY") or settings.get("api_key")
        return OpenAICompatibleProvider(base_url=base_url, model=model or "gpt-4o-mini", api_key=api_key or "")

    cli_kind = (cfg.get("cli") or settings.get("cli") or "qodercli") if mode == "auto" else mode
    if cli_kind not in ("qodercli", "claude", "codex", "agy"):
        raise ValueError(f"Unknown provider '{cli_kind}'")
    return LocalCLIProvider(cli_kind=cli_kind, model=model or ("fast" if cli_kind == "qodercli" else "default"))
