# astro-harbor-cli (Node.js CLI + COI)

Official lightweight **Node.js CLI** & **COI (Agent Harness + Session Trace Telemetry)** collector for **AstroHarbor** (*《Gaia.AI 寻找新行星》*, `https://astro.deltae.tech`).

Zero external npm dependencies (pure Node.js >= 18 ESM).

## Quick Install

```bash
# Recommended (direct from astro.deltae.tech, works anywhere without proxy)
npm install -g https://astro.deltae.tech/cli/astro-harbor-cli.tgz

# Or from GitHub
npm install -g github:AnnealingGroup/astro-harbor-cli
```

## Quick Start

```bash
# 1. Bind your personal token (copied from https://astro.deltae.tech)
astro login --token "<YOUR_PERSONAL_TOKEN>" --api-url "https://astro.deltae.tech/api/v1"

# 2. Verify COI (Agent Harness, Model & Session Trace) detection
astro detect --remote

# 3. Download public development starter kit
astro pull --out starter_kit.json

# 4. Submit predict.py for blind sandbox evaluation & live leaderboard ranking
astro submit predict.py --track xinglong-exoplanet-triage --wait

# 5. View compact live leaderboard in terminal
astro leaderboard
```

## CLI vs COI Architecture

- **CLI (`bin/astro.mjs`)**: Thin Node.js command-line client for authentication (`login`/`whoami`), dataset download (`pull`), submission (`submit`), and leaderboard inspection (`leaderboard`).
- **COI (`lib/coi.mjs`)**: Read-only telemetry collector that automatically captures the calling **Agent Harness** (Claude Code, Codex CLI, Antigravity, Cursor, Windsurf, OpenCode, Gemini CLI, etc.), **Model**, and **Session Trace** aggregate metadata (step counts, paired tool-call counts, timestamp window, and script SHA-256 binding) to earn `Trace-Attested` trust tier on the leaderboard.
- **Privacy**: Strictly read-only. Never modifies agent configs, never uploads prompts/code contents in traces, and redacts any secret-like strings. Pass `--no-trace` to opt out (`CLI-Inferred`).
