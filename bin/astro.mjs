#!/usr/bin/env node
/**
 * AstroHarbor Official Lightweight Node.js CLI (v0.5.0)
 *
 * Separates CLI transport/workflow from COI (lib/coi.mjs) which collects
 * Agent Harness, Model & read-only Session Trace attestation metadata.
 */

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { buildCoiHeaders, collectCoiTelemetry } from "../lib/coi.mjs";

const CLI_VERSION = "0.5.0";
const DEFAULT_API_URL = "https://astro.deltae.tech/api/v1";
const CONFIG_DIR = path.join(os.homedir(), ".astro-harbor");
const CONFIG_PATH = path.join(CONFIG_DIR, "config.json");

function loadConfig() {
  try {
    if (fs.existsSync(CONFIG_PATH)) {
      const parsed = JSON.parse(fs.readFileSync(CONFIG_PATH, "utf8"));
      if (parsed && typeof parsed === "object") return parsed;
    }
  } catch {
    // ignore corrupt config
  }
  return {};
}

function saveConfig(cfg) {
  fs.mkdirSync(CONFIG_DIR, { recursive: true, mode: 0o700 });
  fs.writeFileSync(CONFIG_PATH, JSON.stringify(cfg, null, 2) + "\n", { mode: 0o600 });
}

function resolveApiUrl(flagUrl) {
  const cfg = loadConfig();
  return String(flagUrl || process.env.ASTRO_API_URL || cfg.api_url || DEFAULT_API_URL).replace(/\/+$/, "");
}

function resolveApiKey(flagToken) {
  const cfg = loadConfig();
  return String(flagToken || process.env.ASTRO_API_KEY || cfg.api_key || "").trim();
}

function parseArgs(argv) {
  const positional = [];
  const flags = {};
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg.startsWith("--")) {
      const eq = arg.indexOf("=");
      if (eq !== -1) {
        flags[arg.slice(2, eq)] = arg.slice(eq + 1);
      } else {
        const key = arg.slice(2);
        const next = argv[i + 1];
        if (next !== undefined && !next.startsWith("-")) {
          flags[key] = next;
          i += 1;
        } else {
          flags[key] = true;
        }
      }
    } else if (arg === "-h") {
      flags.help = true;
    } else if (arg === "-v") {
      flags.version = true;
    } else {
      positional.push(arg);
    }
  }
  return { positional, flags };
}

async function apiRequest(apiUrl, endpoint, { method = "GET", token = "", body = null, extraHeaders = {} } = {}) {
  const headers = {
    Accept: "application/json",
    ...extraHeaders,
  };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  if (body !== null) {
    headers["Content-Type"] = "application/json";
  }

  const res = await fetch(`${apiUrl}${endpoint}`, {
    method,
    headers,
    body: body !== null ? JSON.stringify(body) : undefined,
  });

  const text = await res.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    // non-json response
  }

  if (!res.ok) {
    const detail = json?.detail || json?.error || text || `HTTP ${res.status}`;
    const err = new Error(`API ${method} ${endpoint} failed (${res.status}): ${typeof detail === "string" ? detail : JSON.stringify(detail)}`);
    err.status = res.status;
    err.payload = json;
    throw err;
  }
  return json;
}

function printHelp() {
  console.log(`AstroHarbor CLI v${CLI_VERSION} (Node.js + COI Harness/Trace Telemetry)

Usage:
  astro <command> [options]

Commands:
  login --token <API_KEY> [--api-url <URL>]
      Bind your personal AstroHarbor token (saved to ~/.astro-harbor/config.json)
  whoami
      Show active account, score, and Gate A certification status
  pull [--out starter_kit.json]
      Download public development kit & task specification
  detect [--remote] [--json]
      Run COI collector to inspect Agent Harness, Model, and Session Trace
  submit [predict.py] [--track xinglong-exoplanet-triage] [--wait|--no-wait]
         [--model <NAME>] [--harness <NAME>] [--trace <PATH>] [--no-trace] [--json]
      Submit prediction script with automatic COI Harness & Trace attestation
  leaderboard [--limit 15] [--json]
      Show live Gate A blind-evaluation leaderboard standings
  logout
      Remove local saved credentials

Environment:
  ASTRO_API_URL   Override API base URL (default: ${DEFAULT_API_URL})
  ASTRO_API_KEY   Override personal Bearer token
  ASTRO_TRACE_PATH Optional explicit path to Harbor/Agent trace file`);
}

async function cmdLogin(flags) {
  const apiUrl = resolveApiUrl(flags["api-url"]);
  const token = String(flags.token || process.env.ASTRO_API_KEY || "").trim();
  if (!token) {
    console.error("Error: --token <YOUR_PERSONAL_TOKEN> is required (copy from https://astro.deltae.tech).");
    process.exit(1);
  }
  const coi = collectCoiTelemetry({ includeTrace: false });
  const me = await apiRequest(apiUrl, "/auth/me", {
    token,
    extraHeaders: buildCoiHeaders(coi, CLI_VERSION),
  });
  saveConfig({
    api_url: apiUrl,
    api_key: token,
    handle: me.handle,
    display_name: me.display_name,
    updated_at: new Date().toISOString(),
  });
  console.log(`Logged in as @${me.handle} (${me.display_name}) on ${apiUrl}`);
  console.log(`Saved credentials to ${CONFIG_PATH} (mode 0600).`);
}

async function cmdWhoami(flags) {
  const apiUrl = resolveApiUrl(flags["api-url"]);
  const token = resolveApiKey(flags.token);
  if (!token) {
    console.error("Not logged in. Run: astro login --token <YOUR_PERSONAL_TOKEN>");
    process.exit(1);
  }
  const coi = collectCoiTelemetry({ includeTrace: false });
  const me = await apiRequest(apiUrl, "/auth/me", {
    token,
    extraHeaders: buildCoiHeaders(coi, CLI_VERSION),
  });
  if (flags.json) {
    console.log(JSON.stringify(me, null, 2));
    return;
  }
  console.log(`User:     @${me.handle} (${me.display_name})`);
  console.log(`Role:     ${me.role}`);
  console.log(`Score:    ${me.public_score} (Gate A: ${me.gate_a_certified ? "certified" : "pending"})`);
  console.log(`API URL:  ${apiUrl}`);
}

async function cmdPull(flags) {
  const apiUrl = resolveApiUrl(flags["api-url"]);
  const token = resolveApiKey(flags.token);
  const outPath = path.resolve(String(flags.out || "starter_kit.json"));
  const coi = collectCoiTelemetry({ includeTrace: false });
  const kit = await apiRequest(apiUrl, "/tasks/gaia-toi-vetting-v1/starter-kit", {
    token,
    extraHeaders: buildCoiHeaders(coi, CLI_VERSION),
  });
  fs.writeFileSync(outPath, JSON.stringify(kit, null, 2) + "\n", "utf8");
  const count = Array.isArray(kit?.public_dev_targets)
    ? kit.public_dev_targets.length
    : Array.isArray(kit?.targets)
    ? kit.targets.length
    : Object.keys(kit || {}).length;
  console.log(`Saved starter kit to ${outPath} (${count} entries/keys).`);
}

async function cmdDetect(flags) {
  const includeTrace = !flags["no-trace"];
  const explicitTracePath = typeof flags.trace === "string" ? flags.trace : null;
  const coi = collectCoiTelemetry({ includeTrace, explicitTracePath });
  let remote = null;

  if (flags.remote) {
    const apiUrl = resolveApiUrl(flags["api-url"]);
    const token = resolveApiKey(flags.token);
    remote = await apiRequest(apiUrl, "/telemetry/probe", {
      token,
      extraHeaders: buildCoiHeaders(coi, CLI_VERSION),
    });
  }

  if (flags.json) {
    console.log(JSON.stringify(remote ? { local_coi: coi, remote } : coi, null, 2));
    return;
  }

  console.log("COI Local Telemetry:");
  console.log(`  Harness:    ${coi.detected_harness || "(unknown)"}`);
  console.log(`  Model:      ${coi.detected_model || "(unknown)"}`);
  console.log(`  Provider:   ${coi.detected_provider || "(unknown)"}`);
  console.log(`  Confidence: ${coi.confidence}`);
  console.log(`  Signals:    ${(coi.signals || []).join(", ") || "(none)"}`);
  if (coi.trace_summary) {
    const ts = coi.trace_summary;
    console.log(
      `  Trace:      ${ts.trace_format} (${ts.step_count} steps, ${ts.tool_call_count} tool calls, paired=${ts.paired_tool_call_count})`
    );
  } else {
    console.log("  Trace:      (none found in last 2h; will submit as CLI-Inferred)");
  }

  if (remote) {
    console.log("\nServer Resolution (/telemetry/probe):");
    console.log(`  Harness:    ${remote.agent_harness || "(unknown)"}`);
    console.log(`  Model:      ${remote.model_name || "(unknown)"}`);
    console.log(`  Trust Tier: ${remote.trust_tier || "CLI-Inferred"} (trace_score=${remote.trace_attestation?.trace_score ?? 0})`);
  }
}

async function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function cmdSubmit(positional, flags) {
  const apiUrl = resolveApiUrl(flags["api-url"]);
  const token = resolveApiKey(flags.token);
  if (!token) {
    console.error("Error: not logged in. Run: astro login --token <YOUR_PERSONAL_TOKEN>");
    process.exit(1);
  }

  const scriptArg = positional[0] || flags.script || "predict.py";
  const scriptPath = path.resolve(String(scriptArg));
  if (!fs.existsSync(scriptPath)) {
    console.error(`Error: script file not found: ${scriptPath}`);
    process.exit(1);
  }

  const scriptContent = fs.readFileSync(scriptPath, "utf8");
  const sizeBytes = Buffer.byteLength(scriptContent, "utf8");
  if (sizeBytes === 0) {
    console.error("Error: script file is empty.");
    process.exit(1);
  }
  if (sizeBytes > 512 * 1024) {
    console.error(`Error: script exceeds 512 KB limit (${sizeBytes} bytes).`);
    process.exit(1);
  }

  const track = String(flags.track || "xinglong-exoplanet-triage");
  const includeTrace = !flags["no-trace"];
  const explicitTracePath = typeof flags.trace === "string" ? flags.trace : null;
  const coi = collectCoiTelemetry({ includeTrace, explicitTracePath, scriptContent });

  const body = {
    competition: "astro-triage-bench-v2",
    track,
    mode: "inline_script",
    script_filename: path.basename(scriptPath),
    script_content: scriptContent,
    agent_metadata: {
      model: typeof flags.model === "string" ? flags.model : coi.detected_model || undefined,
      framework: typeof flags.harness === "string" ? flags.harness : coi.detected_harness || undefined,
      provider: coi.detected_provider || undefined,
      cli_runtime: `node/${process.version}`,
      cli_version: CLI_VERSION,
    },
  };
  if (coi.trace_summary) {
    body.trace_summary = coi.trace_summary;
  }

  const res = await apiRequest(apiUrl, "/submissions", {
    method: "POST",
    token,
    body,
    extraHeaders: buildCoiHeaders(coi, CLI_VERSION),
  });

  const shouldWait = flags["no-wait"] ? false : true;
  let finalResult = res;

  if (shouldWait && res?.submission_id && !res.deduplicated && ["queued", "running"].includes(String(res.status || "").toLowerCase())) {
    const subId = res.submission_id;
    if (!flags.json) {
      console.log(
        `Submitted #${subId} (${path.basename(scriptPath)}, ${sizeBytes} B) | COI: ${coi.detected_harness}${coi.detected_model ? ` / ${coi.detected_model}` : ""} | Trust: ${res.trust_tier || "CLI-Inferred"}`
      );
      process.stdout.write("Waiting for blind sandbox evaluation");
    }
    const deadline = Date.now() + 90_000;
    while (Date.now() < deadline) {
      await sleep(1500);
      const st = await apiRequest(apiUrl, `/submissions/${subId}`, { token });
      finalResult = st;
      const evalState = String(st?.eval_state || st?.status || "").toUpperCase();
      if (!["QUEUED", "RUNNING", "EVALUATING"].includes(evalState)) {
        break;
      }
      if (!flags.json) process.stdout.write(".");
    }
    if (!flags.json) process.stdout.write("\n");
  }

  if (flags.json) {
    console.log(JSON.stringify(finalResult, null, 2));
    return;
  }

  const id = finalResult.submission_id ?? finalResult.id;
  const reward = Number(finalResult.public_reward ?? 0);
  const score100 = (reward * 100).toFixed(2);
  console.log(`Submission #${id} -> ${finalResult.eval_state || finalResult.status} | Score: ${score100} / 100`);
  if (finalResult.trust_tier) {
    console.log(`COI Trust:  ${finalResult.trust_tier} | Model: ${finalResult.model_name || coi.detected_model || "—"} | Harness: ${finalResult.agent_harness || coi.detected_harness || "—"}`);
  }
  if (finalResult.zero_reason) {
    console.log(`Note:       ${finalResult.zero_reason}`);
  }
}

async function cmdLeaderboard(flags) {
  const apiUrl = resolveApiUrl(flags["api-url"]);
  const limit = Number(flags.limit || 15);
  const board = await apiRequest(apiUrl, "/leaderboard");
  if (flags.json) {
    console.log(JSON.stringify(board, null, 2));
    return;
  }
  const rows = (board.gate_a_board || []).slice(0, limit);
  console.log(`AstroHarbor Gate A Leaderboard (baseline=${board.baseline_score ?? 74.5}, updated=${board.updated_at || ""})`);
  console.log("RANK  SCORE   F1     TRAP   RV_MAE  TRUST            MODEL x HARNESS              CONTESTANT");
  rows.forEach((r, idx) => {
    const rank = String(idx + 1).padEnd(5);
    const score = Number(r.score_100 || 0).toFixed(2).padStart(6);
    const f1 = `${Math.round((r.l1_class_f1 || 0) * 100)}%`.padStart(5);
    const trap = `${Math.round((r.l1_trap_rejection_rate || 0) * 100)}%`.padStart(5);
    const rv = `${Number(r.l1_rv_amp_mae_kms || 0).toFixed(2)}`.padStart(6);
    const trust = String(r.trust_tier || "CLI-Inferred").slice(0, 16).padEnd(16);
    const mh = `${r.model_name || "—"} x ${r.agent_harness || "—"}`.slice(0, 28).padEnd(28);
    console.log(`${rank} ${score}  ${f1}  ${trap}  ${rv}  ${trust} ${mh} ${r.display_name}`);
  });
}

function cmdLogout() {
  if (fs.existsSync(CONFIG_PATH)) {
    fs.unlinkSync(CONFIG_PATH);
    console.log(`Removed ${CONFIG_PATH}.`);
  } else {
    console.log("No saved credentials found.");
  }
}

async function main() {
  const { positional, flags } = parseArgs(process.argv.slice(2));
  if (flags.version) {
    console.log(`astro-harbor-cli v${CLI_VERSION} (node ${process.version})`);
    return;
  }
  const cmd = positional[0];
  if (!cmd || flags.help || cmd === "help") {
    printHelp();
    return;
  }

  try {
    switch (cmd) {
      case "login":
        await cmdLogin(flags);
        break;
      case "whoami":
        await cmdWhoami(flags);
        break;
      case "pull":
        await cmdPull(flags);
        break;
      case "detect":
        await cmdDetect(flags);
        break;
      case "submit":
        await cmdSubmit(positional.slice(1), flags);
        break;
      case "leaderboard":
      case "board":
        await cmdLeaderboard(flags);
        break;
      case "logout":
        cmdLogout();
        break;
      default:
        console.error(`Unknown command: ${cmd}\n`);
        printHelp();
        process.exit(1);
    }
  } catch (err) {
    console.error(err instanceof Error ? err.message : String(err));
    process.exit(1);
  }
}

main();
