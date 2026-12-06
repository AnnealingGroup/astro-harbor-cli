/**
 * COI (Collection of Intelligence) — Lightweight non-intrusive Agent Harness,
 * Model & Session Trace telemetry collector for AstroHarbor Node.js CLI.
 *
 * Strictly read-only: never modifies agent configs or uploads prompts/code/secrets.
 */

import { execFileSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const HARNESS_ENV_MARKERS = [
  ["Codex CLI", ["CODEX_HOME", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CODEX_MANAGED_BY_NPM", "CUDAX_HOME"]],
  ["Claude Code", ["CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CONFIG_DIR"]],
  ["Antigravity", ["ANTIGRAVITY_AGENT", "AGY_CONVERSATION_ID", "AGY_APP_DATA", "ANTIGRAVITY_CLI"]],
  ["OpenClaw", ["OPENCLAW_AGENT", "OPENCLAW_SESSION", "OPENCLAW_HOME"]],
  ["OpenCode", ["OPENCODE", "OPENCODE_SESSION", "OPENCODE_CONFIG_DIR"]],
  ["Cursor", ["CURSOR_TRACE_ID", "CURSOR_AGENT"]],
  ["Windsurf", ["WINDSURF_AGENT", "CODEIUM_AGENT"]],
  ["Gemini CLI", ["GEMINI_CLI", "GEMINI_SYSTEM_MD"]],
  ["Aider", ["AIDER_MODEL", "AIDER_DARK_MODE"]],
];

const HARNESS_PROC_KEYWORDS = [
  ["Codex CLI", ["codex", "cudax"]],
  ["Claude Code", ["claude"]],
  ["Antigravity", ["antigravity", "agy"]],
  ["OpenClaw", ["openclaw"]],
  ["OpenCode", ["opencode"]],
  ["Cursor", ["cursor"]],
  ["Windsurf", ["windsurf"]],
  ["Gemini CLI", ["gemini"]],
  ["Aider", ["aider"]],
];

const MODEL_ENV_KEYS = [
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
];

const FORMAT_TO_HARNESS = {
  harbor_atif: "Harbor Agent",
  claude_code: "Claude Code",
  codex: "Codex CLI",
  antigravity: "Antigravity",
};

const SECRET_RE = /(sk-|astro_|ghp_|Bearer|password|token|secret)/i;

function redact(obj) {
  if (typeof obj === "string") {
    return SECRET_RE.test(obj) ? null : obj;
  }
  if (Array.isArray(obj)) {
    return obj.map(redact);
  }
  if (obj && typeof obj === "object") {
    const out = {};
    for (const [k, v] of Object.entries(obj)) {
      out[k] = redact(v);
    }
    return out;
  }
  return obj;
}

function extractModel(parsed) {
  if (!parsed || typeof parsed !== "object") return null;
  if (typeof parsed.model === "string" && parsed.model.trim()) return parsed.model.trim();
  if (parsed.message && typeof parsed.message.model === "string" && parsed.message.model.trim()) {
    return parsed.message.model.trim();
  }
  if (parsed.payload && typeof parsed.payload === "object") {
    if (typeof parsed.payload.model === "string" && parsed.payload.model.trim()) {
      return parsed.payload.model.trim();
    }
    const tp = parsed.payload.turn_context?.payload;
    if (tp && typeof tp.model === "string" && tp.model.trim()) {
      return tp.model.trim();
    }
  }
  const topTp = parsed.turn_context?.payload;
  if (topTp && typeof topTp.model === "string" && topTp.model.trim()) {
    return topTp.model.trim();
  }
  return null;
}

function parseJsonlTrace(filePath, fmt) {
  let raw;
  try {
    const st = fs.statSync(filePath);
    if (st.size > 30 * 1024 * 1024) return null;
    raw = fs.readFileSync(filePath, "utf8");
  } catch {
    return null;
  }

  let lines = raw.split(/\r?\n/);
  if (lines.length > 2000) lines = lines.slice(-2000);

  let detectedModel = null;
  let stepCount = 0;
  const typeSet = new Set();
  let toolCallCount = 0;
  let pairedToolCallCount = 0;
  let firstTs = null;
  let lastTs = null;

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) continue;
    let parsed;
    try {
      parsed = JSON.parse(line);
    } catch {
      continue;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) continue;

    stepCount += 1;

    const m = extractModel(parsed);
    if (m && !m.startsWith("<")) detectedModel = m;

    const ts = parsed.timestamp || parsed.ts;
    if (typeof ts === "string" && ts.trim()) {
      if (!firstTs) firstTs = ts.trim();
      lastTs = ts.trim();
    }

    const t = parsed.type || parsed.role || parsed.kind;
    if (typeof t === "string" && t.trim()) {
      const trunc = t.slice(0, 32);
      if (typeSet.size < 12) typeSet.add(trunc);
      const tl = t.toLowerCase();
      if (tl.includes("tool_use") || tl.includes("function_call") || tl.includes("tool_call") || tl === "call") {
        if (!tl.includes("result") && !tl.includes("output") && !tl.includes("response")) {
          toolCallCount += 1;
        } else {
          pairedToolCallCount += 1;
        }
      } else if (tl === "tool" || tl.includes("tool_result") || tl.includes("tool_response") || tl.includes("function_response")) {
        pairedToolCallCount += 1;
      }
    }

    if (Array.isArray(parsed.tool_calls) && parsed.tool_calls.length > 0) {
      toolCallCount += parsed.tool_calls.length;
    }
    if (Array.isArray(parsed.parts)) {
      for (const part of parsed.parts) {
        if (part && typeof part === "object") {
          if (part.functionCall || part.tool_use) toolCallCount += 1;
          if (part.functionResponse || part.tool_result) pairedToolCallCount += 1;
        }
      }
    }

    const content = parsed.message?.content;
    if (Array.isArray(content)) {
      for (const block of content) {
        if (block && typeof block === "object") {
          const bt = String(block.type || "").toLowerCase();
          if (bt.includes("tool_use")) toolCallCount += 1;
          else if (bt.includes("tool_result")) pairedToolCallCount += 1;
        }
      }
    }
  }

  if (stepCount === 0) return null;
  pairedToolCallCount = Math.min(pairedToolCallCount, toolCallCount);

  return redact({
    trace_format: fmt,
    detected_harness: FORMAT_TO_HARNESS[fmt] || fmt,
    detected_model: detectedModel,
    step_count: stepCount,
    typed_step_types: Array.from(typeSet).sort(),
    tool_call_count: toolCallCount,
    paired_tool_call_count: pairedToolCallCount,
    first_ts: firstTs,
    last_ts: lastTs,
    stdout_anchor_excerpt: null,
  });
}

function parseJsonTrace(filePath, fmt) {
  try {
    const st = fs.statSync(filePath);
    if (st.size > 30 * 1024 * 1024) return null;
    const parsed = JSON.parse(fs.readFileSync(filePath, "utf8"));
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;

    const steps = Array.isArray(parsed.steps) ? parsed.steps : [];
    const typeSet = new Set();
    let toolCallCount = 0;
    let pairedToolCallCount = 0;
    let firstTs = parsed.started_at || parsed.first_ts || null;
    let lastTs = parsed.ended_at || parsed.last_ts || null;

    for (const s of steps) {
      if (!s || typeof s !== "object") continue;
      if (typeof s.type === "string" && typeSet.size < 12) typeSet.add(s.type.slice(0, 32));
      if (typeof s.role === "string" && typeSet.size < 12) typeSet.add(s.role.slice(0, 32));
      const ts = s.timestamp || s.ts;
      if (typeof ts === "string") {
        if (!firstTs) firstTs = ts;
        lastTs = ts;
      }
      if (s.tool_calls && Array.isArray(s.tool_calls)) {
        toolCallCount += s.tool_calls.length;
        pairedToolCallCount += s.tool_calls.length;
      }
    }

    return redact({
      trace_format: fmt,
      detected_harness: FORMAT_TO_HARNESS[fmt] || fmt,
      detected_model: extractModel(parsed),
      step_count: Math.max(1, steps.length),
      typed_step_types: Array.from(typeSet).sort(),
      tool_call_count: toolCallCount,
      paired_tool_call_count: pairedToolCallCount,
      first_ts: firstTs,
      last_ts: lastTs,
      stdout_anchor_excerpt: null,
    });
  } catch {
    return null;
  }
}

function walkFiles(dir, maxDepth, predicate, out = [], depth = 0) {
  if (depth > maxDepth) return out;
  let entries;
  try {
    entries = fs.readdirSync(dir, { withFileTypes: true });
  } catch {
    return out;
  }
  for (const entry of entries) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      walkFiles(full, maxDepth, predicate, out, depth + 1);
    } else if (entry.isFile() && predicate(full, entry.name)) {
      out.push(full);
    }
  }
  return out;
}

export function discoverRecentSessionTrace({ maxAgeSec = 7200, harnessHint = null, explicitTracePath = null } = {}) {
  try {
    const nowMs = Date.now();
    const home = os.homedir();
    const candidates = [];

    const addCandidate = (filePath, fmt) => {
      try {
        const st = fs.statSync(filePath);
        if (!st.isFile()) return;
        const ageSec = (nowMs - st.mtimeMs) / 1000;
        if (ageSec <= maxAgeSec) {
          candidates.push({ mtimeMs: st.mtimeMs, filePath, fmt });
        }
      } catch {
        // ignore
      }
    };

    // 1. Explicit --trace or ASTRO_TRACE_PATH
    const envTrace = (explicitTracePath || process.env.ASTRO_TRACE_PATH || "").trim();
    if (envTrace) {
      const fmt = envTrace.endsWith(".jsonl") ? "harbor_atif" : "harbor_atif";
      addCandidate(path.resolve(envTrace), fmt);
    }

    // 2. Harbor ATIF trajectory.json
    for (const p of [path.resolve("trajectory.json"), "/logs/agent/trajectory.json"]) {
      addCandidate(p, "harbor_atif");
    }

    // 3. Claude Code ~/.claude/projects/*/*.jsonl
    const claudeDir = process.env.CLAUDE_CONFIG_DIR || path.join(home, ".claude");
    for (const f of walkFiles(path.join(claudeDir, "projects"), 2, (_p, name) => name.endsWith(".jsonl"))) {
      addCandidate(f, "claude_code");
    }

    // 4. Codex ~/.codex/sessions/**/*.jsonl
    const codexHome = process.env.CODEX_HOME || path.join(home, ".codex");
    for (const f of walkFiles(path.join(codexHome, "sessions"), 4, (_p, name) => name.endsWith(".jsonl"))) {
      addCandidate(f, "codex");
    }

    // 5. Antigravity ~/.gemini/antigravity*/brain/*/.system_generated/logs/transcript.jsonl
    for (const agyDir of [
      path.join(home, ".gemini", "antigravity", "brain"),
      path.join(home, ".gemini", "antigravity-cli", "brain"),
    ]) {
      for (const f of walkFiles(agyDir, 4, (_p, name) => name === "transcript.jsonl")) {
        addCandidate(f, "antigravity");
      }
    }

    if (candidates.length === 0) return null;

    let pool = candidates;
    const knownHarnesses = new Set(Object.values(FORMAT_TO_HARNESS));
    if (harnessHint && knownHarnesses.has(harnessHint) && !explicitTracePath) {
      const matching = candidates.filter(
        (c) => c.fmt === "harbor_atif" || FORMAT_TO_HARNESS[c.fmt] === harnessHint
      );
      if (matching.length === 0) return null;
      pool = matching;
    }

    const claudeSessionId = (process.env.CLAUDE_CODE_SESSION_ID || "").trim();
    const agyConvId = (process.env.AGY_CONVERSATION_ID || "").trim();
    const encCwd = process.cwd().replace(/[^A-Za-z0-9]/g, "-");

    const affinity = (c) => {
      if (c.fmt === "antigravity" && agyConvId && c.filePath.includes(agyConvId)) return 1_000_000;
      if (c.fmt === "claude_code") {
        if (claudeSessionId && path.basename(c.filePath, ".jsonl") === claudeSessionId) return 1_000_000;
        const parentName = path.basename(path.dirname(c.filePath));
        if (encCwd === parentName || encCwd.startsWith(`${parentName}-`)) return parentName.length;
      }
      return 0;
    };

    pool.sort((a, b) => {
      const diff = affinity(b) - affinity(a);
      return diff !== 0 ? diff : b.mtimeMs - a.mtimeMs;
    });

    const best = pool[0];
    if (best.fmt === "harbor_atif" && best.filePath.endsWith(".json")) {
      return parseJsonTrace(best.filePath, best.fmt);
    }
    return parseJsonlTrace(best.filePath, best.fmt);
  } catch {
    return null;
  }
}

function walkParentProcesses(maxHops = 6) {
  const names = [];
  let pid = process.pid;
  const seen = new Set();
  for (let i = 0; i < maxHops; i += 1) {
    if (!pid || pid <= 1 || seen.has(pid)) break;
    seen.add(pid);
    try {
      const out = execFileSync("ps", ["-o", "ppid=,comm=", "-p", String(pid)], {
        encoding: "utf8",
        timeout: 400,
        stdio: ["ignore", "pipe", "ignore"],
      }).trim();
      if (!out) break;
      const m = out.match(/^(\d+)\s+(.+)$/);
      if (!m) break;
      const ppid = Number(m[1]);
      const comm = path.basename(m[2].trim()).toLowerCase();
      if (comm) names.push(comm);
      pid = ppid;
    } catch {
      break;
    }
  }
  return names;
}

function readModelFromConfigs(harness) {
  const signals = [];
  const home = os.homedir();

  if (!harness || harness === "Codex CLI") {
    const codexCfg = path.join(process.env.CODEX_HOME || path.join(home, ".codex"), "config.toml");
    try {
      if (fs.existsSync(codexCfg)) {
        const txt = fs.readFileSync(codexCfg, "utf8");
        const m = txt.match(/^\s*model\s*=\s*["']([^"']+)["']/m);
        if (m && m[1].trim()) {
          signals.push("cfg:codex_toml");
          return [m[1].trim(), signals];
        }
      }
    } catch {
      // ignore
    }
  }

  if (!harness || harness === "Claude Code") {
    const claudeCfg = path.join(process.env.CLAUDE_CONFIG_DIR || path.join(home, ".claude"), "settings.json");
    try {
      if (fs.existsSync(claudeCfg)) {
        const parsed = JSON.parse(fs.readFileSync(claudeCfg, "utf8"));
        if (typeof parsed.model === "string" && parsed.model.trim()) {
          signals.push("cfg:claude_settings");
          return [parsed.model.trim(), signals];
        }
      }
    } catch {
      // ignore
    }
  }

  if (!harness || harness === "OpenCode") {
    const ocCfg = path.join(home, ".config", "opencode", "opencode.json");
    try {
      if (fs.existsSync(ocCfg)) {
        const parsed = JSON.parse(fs.readFileSync(ocCfg, "utf8"));
        if (typeof parsed.model === "string" && parsed.model.trim()) {
          signals.push("cfg:opencode_json");
          return [parsed.model.trim(), signals];
        }
      }
    } catch {
      // ignore
    }
  }

  if (!harness || harness === "Gemini CLI") {
    const gemCfg = path.join(home, ".gemini", "settings.json");
    try {
      if (fs.existsSync(gemCfg)) {
        const parsed = JSON.parse(fs.readFileSync(gemCfg, "utf8"));
        const m = typeof parsed.model === "object" ? parsed.model?.name : parsed.model;
        if (typeof m === "string" && m.trim()) {
          signals.push("cfg:gemini_settings");
          return [m.trim(), signals];
        }
      }
    } catch {
      // ignore
    }
  }

  return [null, signals];
}

export function inferProviderHint(model) {
  if (!model) return null;
  const low = model.toLowerCase();
  if (/(gpt|o1|o3|o4|codex)/.test(low)) return "openai";
  if (/(claude|opus|sonnet|haiku)/.test(low)) return "anthropic";
  if (/(gemini|gemma)/.test(low)) return "google";
  if (low.includes("deepseek")) return "deepseek";
  if (/(qwen|qwq)/.test(low)) return "qwen";
  if (/(glm|zhipu)/.test(low)) return "zhipu";
  return null;
}

export function collectCoiTelemetry({ includeTrace = true, explicitTracePath = null, scriptContent = null } = {}) {
  const signals = [];
  let detectedHarness = null;

  for (const [hName, envKeys] of HARNESS_ENV_MARKERS) {
    const hit = envKeys.filter((k) => Boolean(process.env[k]));
    if (hit.length > 0) {
      detectedHarness = hName;
      for (const k of hit.slice(0, 2)) signals.push(`env:${k}`);
      break;
    }
  }

  if (!detectedHarness) {
    const procs = walkParentProcesses();
    for (const [hName, keywords] of HARNESS_PROC_KEYWORDS) {
      if (procs.some((p) => keywords.some((kw) => p.includes(kw)))) {
        detectedHarness = hName;
        signals.push(`proc:${hName.toLowerCase().replace(/\s+/g, "_")}`);
        break;
      }
    }
  }

  if (!detectedHarness) {
    detectedHarness = "Astro CLI (Terminal)";
    signals.push("proc:terminal");
  }

  let detectedModel = null;
  for (const key of MODEL_ENV_KEYS) {
    const val = (process.env[key] || "").trim();
    if (val) {
      detectedModel = val;
      signals.push(`env:${key}`);
      break;
    }
  }

  const hint = detectedHarness === "Astro CLI (Terminal)" ? null : detectedHarness;
  let traceSummary = includeTrace
    ? discoverRecentSessionTrace({ harnessHint: hint, explicitTracePath })
    : null;

  if (traceSummary) {
    if (!detectedModel && traceSummary.detected_model) {
      detectedModel = traceSummary.detected_model;
      signals.push(`trace:${traceSummary.trace_format}`);
    }
    if (detectedHarness === "Astro CLI (Terminal)" && traceSummary.detected_harness) {
      detectedHarness = traceSummary.detected_harness;
    }
    if (typeof scriptContent === "string" && scriptContent.length > 0) {
      traceSummary = {
        ...traceSummary,
        artifact_sha256: crypto.createHash("sha256").update(scriptContent, "utf8").digest("hex"),
      };
    }
  }

  if (!detectedModel) {
    const [cfgModel, cfgSignals] = readModelFromConfigs(detectedHarness);
    if (cfgModel) {
      detectedModel = cfgModel;
      signals.push(...cfgSignals);
    }
  }

  const confidence =
    detectedModel && signals.length >= 2
      ? "high"
      : detectedModel || detectedHarness !== "Astro CLI (Terminal)"
      ? "medium"
      : "low";

  return {
    detected_harness: detectedHarness,
    detected_model: detectedModel,
    detected_provider: inferProviderHint(detectedModel),
    confidence,
    signals,
    trace_summary: traceSummary,
  };
}

export function buildCoiHeaders(coi, cliVersion = "0.5.0") {
  const headers = {
    "User-Agent": `astro-harbor-cli/${cliVersion} (node/${process.version}; ${coi.detected_harness || "Terminal"})`,
    "X-Astro-Detected-Harness": String(coi.detected_harness || ""),
    "X-Astro-Detection-Signals": (coi.signals || []).join(","),
  };
  if (coi.detected_model) {
    headers["X-Astro-Detected-Model"] = String(coi.detected_model);
  }
  if (coi.trace_summary) {
    try {
      const compact = JSON.stringify(coi.trace_summary);
      const encoded = Buffer.from(compact, "utf8").toString("base64url");
      if (encoded.length <= 3000) {
        headers["X-Astro-Trace-Summary"] = encoded;
      }
    } catch {
      // ignore encoding failure
    }
  }
  return headers;
}
