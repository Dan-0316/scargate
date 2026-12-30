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


def discover_local_cli_binary(cli_kind: str) -> str | None:
    """Locate local installed CLI binary cleanly without probing undocumented services."""
    kind = cli_kind.lower().strip()
    in_path = shutil.which(kind)
    if in_path:
        return in_path

    home = Path.home()
    codex_cands: list[Path] = []
    winapps = Path(r"C:\Program Files\WindowsApps")
    if winapps.exists():
        try:
            for pkg in sorted(winapps.glob("OpenAI.Codex_*"), reverse=True):
                exe = pkg / "app" / "resources" / "codex.exe"
                if exe.exists():
                    codex_cands.append(exe)
        except OSError:
            pass
    codex_cands.append(home / ".codex" / ".sandbox-bin" / "codex.exe")

    candidates: dict[str, list[Path]] = {
        "qodercli": [home / ".qoder" / "bin" / "qodercli" / "qodercli.exe"],
        "claude": [home / ".local" / "bin" / "claude.exe", home / "AppData" / "Roaming" / "npm" / "claude.cmd"],
        "codex": codex_cands,
        "agy": [home / ".local" / "bin" / "agy.exe"],
    }
    for cand in candidates.get(kind, []):
        if cand.exists():
            return str(cand)
    return None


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
