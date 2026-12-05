"""Automatic non-intrusive Agent Harness & Model telemetry detector for AstroHarbor CLI.

Inspects process ancestry, safe non-secret runtime env flags, and the `model` key
from standard CLI agent config files (never reading API keys, tokens, or secrets).
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]


HARNESS_ENV_MARKERS: list[tuple[str, tuple[str, ...]]] = [
    ("Codex CLI", ("CODEX_HOME", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CODEX_MANAGED_BY_NPM", "CUDAX_HOME")),
    ("Claude Code", ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CONFIG_DIR")),
    ("Antigravity", ("ANTIGRAVITY_AGENT", "AGY_CONVERSATION_ID", "AGY_APP_DATA", "ANTIGRAVITY_CLI")),
    ("OpenClaw", ("OPENCLAW_AGENT", "OPENCLAW_SESSION", "OPENCLAW_HOME")),
    ("OpenCode", ("OPENCODE", "OPENCODE_SESSION", "OPENCODE_CONFIG_DIR")),
    ("Cursor", ("CURSOR_TRACE_ID", "CURSOR_AGENT")),
    ("Windsurf", ("WINDSURF_AGENT", "CODEIUM_AGENT")),
    ("Gemini CLI", ("GEMINI_CLI", "GEMINI_SYSTEM_MD")),
    ("Aider", ("AIDER_MODEL", "AIDER_DARK_MODE")),
]

HARNESS_PROC_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("Codex CLI", ("codex", "cudax")),
    ("Claude Code", ("claude",)),
    ("Antigravity", ("antigravity", "agy")),
    ("OpenClaw", ("openclaw",)),
    ("OpenCode", ("opencode",)),
    ("Cursor", ("cursor",)),
    ("Windsurf", ("windsurf",)),
    ("Gemini CLI", ("gemini",)),
    ("Aider", ("aider",)),
]

MODEL_ENV_KEYS: tuple[str, ...] = (
    "ASTRO_MODEL",
    "CODEX_MODEL",
    "OPENAI_MODEL",
    "ANTHROPIC_MODEL",
    "CLAUDE_MODEL",
    "AGY_MODEL",
    "GEMINI_MODEL",
    "DEEPSEEK_MODEL",
    "QWEN_MODEL",
    "AIDER_MODEL",
    "LLM_MODEL",
)


def _walk_parent_processes(max_hops: int = 6) -> list[str]:
    names: list[str] = []
    pid = os.getpid()
    seen: set[int] = set()
    for _ in range(max_hops):
        if pid <= 1 or pid in seen:
            break
        seen.add(pid)
        try:
            res = subprocess.run(
                ["ps", "-o", "ppid=,comm=", "-p", str(pid)],
                capture_output=True,
                text=True,
                timeout=0.35,
                check=False,
            )
            line = (res.stdout or "").strip()
            if not line:
                break
            parts = line.split(None, 1)
            ppid = int(parts[0])
            comm = parts[1].strip() if len(parts) > 1 else ""
            if comm:
                names.append(Path(comm).name.lower())
            pid = ppid
        except Exception:
            break
    return names


def _read_model_from_configs(harness: str | None) -> tuple[str | None, list[str]]:
    signals: list[str] = []
    home = Path.home()

    # 1. Codex CLI config.toml (reads ONLY `model` key)
    if harness in {None, "Codex CLI"}:
        codex_dir = Path(os.environ.get("CODEX_HOME") or (home / ".codex"))
        codex_cfg = codex_dir / "config.toml"
        if codex_cfg.is_file() and tomllib is not None:
            try:
                parsed = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
                m = parsed.get("model")
                if isinstance(m, str) and m.strip():
                    signals.append("cfg:codex_toml")
                    return m.strip(), signals
            except Exception:
                pass

    # 2. Claude Code settings.json (reads ONLY `model` key)
    if harness in {None, "Claude Code"}:
        claude_cfg = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (home / ".claude")) / "settings.json"
        if claude_cfg.is_file():
            try:
                parsed = json.loads(claude_cfg.read_text(encoding="utf-8"))
                m = parsed.get("model")
                if isinstance(m, str) and m.strip():
                    signals.append("cfg:claude_settings")
                    return m.strip(), signals
            except Exception:
                pass

    # 3. OpenCode / Gemini CLI settings (reads ONLY `model` string)
    if harness in {None, "OpenCode"}:
        oc_cfg = home / ".config" / "opencode" / "opencode.json"
        if oc_cfg.is_file():
            try:
                parsed = json.loads(oc_cfg.read_text(encoding="utf-8"))
                m = parsed.get("model")
                if isinstance(m, str) and m.strip():
                    signals.append("cfg:opencode_json")
                    return m.strip(), signals
            except Exception:
                pass

    if harness in {None, "Gemini CLI"}:
        gem_cfg = home / ".gemini" / "settings.json"
        if gem_cfg.is_file():
            try:
                parsed = json.loads(gem_cfg.read_text(encoding="utf-8"))
                m = parsed.get("model")
                if isinstance(m, dict):
                    m = m.get("name")
                if isinstance(m, str) and m.strip():
                    signals.append("cfg:gemini_settings")
                    return m.strip(), signals
            except Exception:
                pass

    return None, signals


def infer_provider_hint(model: str | None) -> str | None:
    if not model:
        return None
    low = model.lower()
    if any(k in low for k in ("gpt", "o1", "o3", "o4", "codex")):
        return "openai"
    if any(k in low for k in ("claude", "opus", "sonnet", "haiku")):
        return "anthropic"
    if any(k in low for k in ("gemini", "gemma")):
        return "google"
    if "deepseek" in low:
        return "deepseek"
    if any(k in low for k in ("qwen", "qwq")):
        return "qwen"
    if any(k in low for k in ("glm", "zhipu")):
        return "zhipu"
    return None


def detect_runtime_telemetry() -> dict[str, Any]:
    """Detect calling Agent Harness and Model from safe local runtime signals."""
    signals: list[str] = []
    detected_harness: str | None = None

    # A. Non-secret environment markers
    for h_name, env_keys in HARNESS_ENV_MARKERS:
        hit = [k for k in env_keys if os.environ.get(k)]
        if hit:
            detected_harness = h_name
            signals.extend(f"env:{k}" for k in hit[:2])
            break

    # B. Parent process ancestry inspection
    if detected_harness is None:
        procs = _walk_parent_processes()
        for h_name, keywords in HARNESS_PROC_KEYWORDS:
            if any(any(kw in p for kw in keywords) for p in procs):
                detected_harness = h_name
                signals.append(f"proc:{h_name.lower().replace(' ', '_')}")
                break

    # Fallback: direct terminal / Python runner
    if detected_harness is None:
        detected_harness = "Astro CLI (Terminal)"
        signals.append("proc:terminal")

    # C. Non-secret model environment variables
    detected_model: str | None = None
    for m_key in MODEL_ENV_KEYS:
        val = (os.environ.get(m_key) or "").strip()
        if val:
            detected_model = val
            signals.append(f"env:{m_key}")
            break

    # D. Harness standard config `model` key fallback
    if detected_model is None:
        cfg_model, cfg_signals = _read_model_from_configs(detected_harness)
        if cfg_model:
            detected_model = cfg_model
            signals.extend(cfg_signals)

    confidence = "high" if (detected_model and len(signals) >= 2) else ("medium" if detected_model or detected_harness != "Astro CLI (Terminal)" else "low")
    return {
        "detected_harness": detected_harness,
        "detected_model": detected_model,
        "detected_provider": infer_provider_hint(detected_model),
        "confidence": confidence,
        "signals": signals,
    }


def build_telemetry_headers(cli_version: str = "0.3.0") -> dict[str, str]:
    info = detect_runtime_telemetry()
    headers = {
        "User-Agent": f"astro-harbor-cli/{cli_version} ({info['detected_harness']})",
        "X-Astro-Detected-Harness": str(info["detected_harness"] or ""),
        "X-Astro-Detection-Signals": ",".join(info["signals"]),
    }
    if info["detected_model"]:
        headers["X-Astro-Detected-Model"] = str(info["detected_model"])
    return headers
