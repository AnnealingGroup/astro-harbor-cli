"""Automatic non-intrusive Agent Harness & Model telemetry detector for AstroHarbor CLI.

Inspects process ancestry, safe non-secret runtime env flags, and the `model` key
from standard CLI agent config files (never reading API keys, tokens, or secrets).
"""

from __future__ import annotations

import base64
import glob
import json
import os
import re
import subprocess
import time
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

_FORMAT_TO_HARNESS: dict[str, str] = {
    "harbor_atif": "Harbor Agent",
    "claude_code": "Claude Code",
    "codex": "Codex CLI",
    "antigravity": "Antigravity",
}

_SECRET_RE = re.compile(r"(sk-|astro_|ghp_|Bearer|password|token|secret)", re.IGNORECASE)


def _redact(obj: Any) -> Any:
    if isinstance(obj, str):
        return None if _SECRET_RE.search(obj) else obj
    if isinstance(obj, dict):
        return {k: _redact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact(v) for v in obj]
    return obj


def _extract_model(parsed: dict) -> str | None:
    # top-level 'model'
    m = parsed.get("model")
    if isinstance(m, str) and m.strip():
        return m.strip()
    # inside 'message' dict
    msg = parsed.get("message")
    if isinstance(msg, dict):
        m = msg.get("model")
        if isinstance(m, str) and m.strip():
            return m.strip()
    # inside 'payload' dict
    payload = parsed.get("payload")
    if isinstance(payload, dict):
        m = payload.get("model")
        if isinstance(m, str) and m.strip():
            return m.strip()
        # codex: turn_context.payload.model already covered by payload above,
        # but also check nested turn_context
        tc = payload.get("turn_context")
        if isinstance(tc, dict):
            tp = tc.get("payload")
            if isinstance(tp, dict):
                m = tp.get("model")
                if isinstance(m, str) and m.strip():
                    return m.strip()
    # codex: top-level turn_context
    tc = parsed.get("turn_context")
    if isinstance(tc, dict):
        tp = tc.get("payload")
        if isinstance(tp, dict):
            m = tp.get("model")
            if isinstance(m, str) and m.strip():
                return m.strip()
    return None


def _parse_jsonl_file(path: Path, fmt: str) -> dict | None:
    try:
        size = path.stat().st_size
        if size > 30 * 1024 * 1024:
            return None
        raw = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None

    lines = raw.splitlines()
    if len(lines) > 2000:
        lines = lines[-2000:]

    detected_model: str | None = None
    step_count = 0
    type_set: set[str] = set()
    tool_call_count = 0
    paired_tool_call_count = 0
    first_ts: str | None = None
    last_ts: str | None = None

    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except Exception:
            continue
        if not isinstance(parsed, dict):
            continue

        step_count += 1

        # keep the most recent concrete model (sessions may switch models mid-way)
        m = _extract_model(parsed)
        if m and not m.startswith("<"):
            detected_model = m

        # timestamps
        ts = parsed.get("timestamp") or parsed.get("ts")
        if isinstance(ts, str):
            if first_ts is None:
                first_ts = ts
            last_ts = ts

        # type tracking
        t = parsed.get("type")
        if isinstance(t, str):
            truncated = t[:32]
            if len(type_set) < 12:
                type_set.add(truncated)
            tl = t.lower()
            if "tool_use" in tl or "function_call" in tl or "tool_call" in tl:
                # check it's not a result/output
                if "result" not in tl and "output" not in tl:
                    tool_call_count += 1
                else:
                    paired_tool_call_count += 1

        # count tool_use content blocks inside message.content
        msg = parsed.get("message")
        if isinstance(msg, dict):
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict):
                        bt = (block.get("type") or "").lower()
                        if "tool_use" in bt:
                            tool_call_count += 1
                        elif "tool_result" in bt:
                            paired_tool_call_count += 1

    if step_count == 0:
        return None

    paired_tool_call_count = min(paired_tool_call_count, tool_call_count)

    result: dict = {
        "trace_format": fmt,
        "detected_harness": _FORMAT_TO_HARNESS.get(fmt, fmt),
        "detected_model": detected_model,
        "step_count": step_count,
        "typed_step_types": sorted(type_set),
        "tool_call_count": tool_call_count,
        "paired_tool_call_count": paired_tool_call_count,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "stdout_anchor_excerpt": None,
    }
    return _redact(result)  # type: ignore[return-value]


def _parse_json_file(path: Path, fmt: str) -> dict | None:
    try:
        size = path.stat().st_size
        if size > 30 * 1024 * 1024:
            return None
        raw = path.read_text(encoding="utf-8", errors="replace")
        parsed = json.loads(raw)
    except Exception:
        return None

    if not isinstance(parsed, dict):
        return None

    detected_model = _extract_model(parsed)

    result: dict = {
        "trace_format": fmt,
        "detected_harness": _FORMAT_TO_HARNESS.get(fmt, fmt),
        "detected_model": detected_model,
        "step_count": 1,
        "typed_step_types": [],
        "tool_call_count": 0,
        "paired_tool_call_count": 0,
        "first_ts": None,
        "last_ts": None,
        "stdout_anchor_excerpt": None,
    }
    return _redact(result)  # type: ignore[return-value]


def discover_recent_session_trace(max_age_sec: int = 7200, harness_hint: str | None = None) -> dict | None:
    """Read-only: find the newest agent session trace within max_age_sec and return aggregate metadata.

    When ``harness_hint`` names a known harness, only traces of that harness are considered
    (so a Claude Code run never gets attributed to a stale Antigravity/Codex session). For
    Claude Code, sessions whose project dir matches the current working directory win.

    Never writes or modifies any file. Swallows all exceptions.
    """
    try:
        now = time.time()
        home = Path.home()

        candidates: list[tuple[float, Path, str]] = []  # (mtime, path, fmt)

        def _add(path: Path, fmt: str, is_jsonl: bool = True) -> None:
            try:
                st = path.stat()
                age = now - st.st_mtime
                if age <= max_age_sec:
                    candidates.append((st.st_mtime, path, fmt))
            except Exception:
                pass

        # 1. ASTRO_TRACE_PATH env
        env_trace = os.environ.get("ASTRO_TRACE_PATH", "").strip()
        if env_trace:
            p = Path(env_trace)
            if p.is_file():
                # detect format from extension/name
                fmt = "harbor_atif" if p.suffix == ".json" else "harbor_atif"
                _add(p, fmt)

        # 2. Harbor ATIF single JSON
        for candidate_path in (Path("trajectory.json"), Path("/logs/agent/trajectory.json")):
            if candidate_path.is_file():
                _add(candidate_path, "harbor_atif", is_jsonl=False)

        # 3. Claude Code ~/.claude/projects/*/*.jsonl
        claude_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (home / ".claude"))
        for p in claude_dir.glob("projects/*/*.jsonl"):
            _add(p, "claude_code")

        # 4. Codex ~/.codex/sessions/**/*.jsonl
        codex_home = Path(os.environ.get("CODEX_HOME") or (home / ".codex"))
        for p_str in glob.glob(str(codex_home / "sessions" / "**" / "*.jsonl"), recursive=True):
            _add(Path(p_str), "codex")

        # 5. Antigravity ~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl
        for p_str in glob.glob(
            str(home / ".gemini" / "antigravity" / "brain" / "*" / ".system_generated" / "logs" / "transcript.jsonl")
        ):
            _add(Path(p_str), "antigravity")

        if not candidates:
            return None

        # restrict to the running harness when we know it (explicit ASTRO_TRACE_PATH / Harbor ATIF always kept)
        if harness_hint and harness_hint in _FORMAT_TO_HARNESS.values():
            matching = [
                c for c in candidates
                if c[2] == "harbor_atif" or _FORMAT_TO_HARNESS.get(c[2]) == harness_hint
            ]
            if not matching:
                return None
            candidates = matching

        # Claude Code encodes the session cwd as the project dir name; prefer the one
        # that is the longest prefix of the current cwd.
        claude_session_id = (os.environ.get("CLAUDE_CODE_SESSION_ID") or "").strip()

        agy_conv_id = (os.environ.get("AGY_CONVERSATION_ID") or "").strip()

        def _cwd_affinity(c: tuple[float, Path, str]) -> int:
            if c[2] == "antigravity" and agy_conv_id and agy_conv_id in c[1].parts:
                return 1_000_000  # exact running Antigravity conversation
            if c[2] != "claude_code":
                return 0
            if claude_session_id and c[1].stem == claude_session_id:
                return 1_000_000  # exact running session
            try:
                enc_cwd = re.sub(r"[^A-Za-z0-9]", "-", str(Path.cwd()))
                name = c[1].parent.name
                return len(name) if enc_cwd == name or enc_cwd.startswith(name + "-") else 0
            except Exception:
                return 0

        # pick best cwd affinity, then newest by mtime
        candidates.sort(key=lambda x: (_cwd_affinity(x), x[0]), reverse=True)
        mtime, best_path, best_fmt = candidates[0]

        if best_fmt == "harbor_atif" and best_path.suffix == ".json":
            return _parse_json_file(best_path, best_fmt)
        else:
            return _parse_jsonl_file(best_path, best_fmt)

    except Exception:
        return None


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

    # D. Session trace (always read: it carries the exact model id actually used and
    #    feeds the server-side Trace-Attested trust tier). Restricted to the running harness.
    hint = None if detected_harness == "Astro CLI (Terminal)" else detected_harness
    trace_summary: dict | None = discover_recent_session_trace(harness_hint=hint)
    if trace_summary:
        fmt = trace_summary.get("trace_format", "")
        if detected_model is None and trace_summary.get("detected_model"):
            detected_model = trace_summary["detected_model"]
            signals.append(f"trace:{fmt}")
        if detected_harness == "Astro CLI (Terminal)" and trace_summary.get("detected_harness"):
            detected_harness = trace_summary["detected_harness"]

    # E. Harness standard config `model` key fallback (often only an alias such as "opus")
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
        "trace_summary": trace_summary,
    }


def build_telemetry_headers(cli_version: str = "0.4.0", include_trace: bool = True) -> dict[str, str]:
    info = detect_runtime_telemetry()
    headers = {
        "User-Agent": f"astro-harbor-cli/{cli_version} ({info['detected_harness']})",
        "X-Astro-Detected-Harness": str(info["detected_harness"] or ""),
        "X-Astro-Detection-Signals": ",".join(info["signals"]),
    }
    if info["detected_model"]:
        headers["X-Astro-Detected-Model"] = str(info["detected_model"])
    if include_trace and info.get("trace_summary"):
        try:
            compact = json.dumps(info["trace_summary"], separators=(",", ":"), ensure_ascii=True)
            encoded = base64.urlsafe_b64encode(compact.encode()).decode().rstrip("=")
            if len(encoded) <= 3000:
                headers["X-Astro-Trace-Summary"] = encoded
        except Exception:
            pass
    return headers
