---
name: prismgrid-skill
description: Use when connecting a project or tool to the PrismGrid API gateway (prismgridapi.com), choosing or comparing PrismGrid models, tiers or prices, verifying a PrismGrid API key, generating client configuration (Cursor, Cline, Claude Code, Codex, Cherry Studio, Chatbox, LobeChat, Dify), writing OpenAI/Anthropic/Gemini-compatible call examples, or debugging PrismGrid HTTP 401/403/404/429 and "no available channel" errors. Triggers include any mention of PrismGrid or prismgridapi.com, or requests to route LLM API calls through it.
---

# PrismGrid Agent Skill

PrismGrid (https://prismgridapi.com) is a unified model gateway: one account, 16 physically isolated tiers, 57+ models from OpenAI / Anthropic / Google / xAI / domestic vendors. It speaks three protocols natively:

| Protocol | Base URL | Auth header | Generation path |
| --- | --- | --- | --- |
| OpenAI-compatible | `https://prismgridapi.com/v1` | `Authorization: Bearer <token>` | `/chat/completions`, `/responses` |
| Anthropic native | `https://prismgridapi.com` (no `/v1`) | `x-api-key` + `anthropic-version: 2023-06-01` | `/v1/messages` |
| Gemini native | `https://prismgridapi.com` | `x-goog-api-key` | `/v1beta/models/<model>:generateContent` |

**Tier binding is the #1 gotcha:** a token is bound to ONE of 16 tiers at creation and can only call models in that tier. Calling a model outside the tier returns "no available channel" (often HTTP 400/403/503), not a quota error.

## Operating rules (follow in order)

1. **Read ids and prices live, never from memory.** Run `models` / `compare` before recommending anything. The public catalog `GET /api/pricing` needs no auth. With a key, `GET /v1/models` is authoritative for what THAT key can call.
2. **Never print, log, or commit a full API key.** Read it from `PRISMGRID_API_KEY`. The script masks keys automatically; keep it that way in your own output. Never write keys into files, configs you commit, or chat transcripts.
3. **Verify with a real request before claiming success.** `doctor --model <id>` sends one minimal billable request (max_tokens=64). Tell the user it is billable. Only report "connected/works" after doctor prints PASS. A network failure is NOT proof the key is invalid.
4. **Respect tier binding.** On "no available channel" / model-not-found, check the token's tier (`models --tier <name>`) before touching code. Do not "fix" it by retrying or switching base URLs.
5. **Prices:** catalog prices are official base prices per 1M tokens, shown in the console's nominal "$" unit. **The actual charge is the same number in CNY (元), 1:1 — no FX conversion** ($10.00 shown = 10 元 paid). What the user pays = base × their tier's multiplier (`group_ratio` in the catalog). Console logs are authoritative for actual charges. Never quote snapshot prices as current without saying they may be stale.
6. **Degrade gracefully on network errors.** The script retries, falls back to PowerShell on Windows, and can use `--offline` / `--catalog <path>`. If you fall back to a snapshot, say so explicitly.

## Commands

Run from the skill directory (or use the absolute path to `scripts/prismgrid.py`). Python 3.8+, standard library only — no pip install. On macOS/Linux use `python3` if `python` is absent. Global flags `--lang zh|en`, `--base-url`, `--timeout`, `--catalog`, `--offline` work before or after the subcommand.

```sh
# Catalog (no auth). --limit 0 = all; --search filters ids; --tier filters by tier name.
python scripts/prismgrid.py models --limit 20
python scripts/prismgrid.py models --search gpt --tier GPT-标准版

# Compare two real model ids: protocols, tiers, base + effective prices, shared tiers.
python scripts/prismgrid.py compare gpt-6.2-sol claude-sonnet-5-5

# Verify a key end-to-end (needs PRISMGRID_API_KEY; one minimal billable call).
python scripts/prismgrid.py doctor --model gpt-6.2-sol
python scripts/prismgrid.py doctor --model claude-sonnet-5-5 --protocol anthropic

# Ready-to-run snippets (never embed a real key; they read PRISMGRID_API_KEY).
python scripts/prismgrid.py example --client python --model deepseek-v4.1-flash
python scripts/prismgrid.py example --client node --model gpt-6.2-sol
python scripts/prismgrid.py example --client curl --model gpt-6.2-sol
python scripts/prismgrid.py example --client claude-code --model claude-sonnet-5-5

# Client setup values.
python scripts/prismgrid.py config --client cursor   # cherry-studio|cursor|cline|chatbox|lobechat|dify|claude-code|codex

# Offline error knowledge base (0 = network/TLS failure).
python scripts/prismgrid.py troubleshoot --status 401
python scripts/prismgrid.py troubleshoot --status 503 --message "当前分组下无可用渠道"

# Chinese output for any command:
python scripts/prismgrid.py models --limit 5 --lang zh
```

Exit codes: `0` success, `1` failure (bad key, model not found, network dead), `2` usage error / missing key.

## Task → command guide

| User wants | Do this |
| --- | --- |
| Connect a project/tool to PrismGrid | `config --client <client>`, then `example --client <lang>`, then `doctor` to verify |
| Pick a model or tier for a budget | `models --search <family>` + `compare <a> <b>`; recommend a tier, not just a model |
| "Does my key work?" | `doctor --model <id>` (ask which model; billable minimal call) |
| 401 / 403 / 404 / 429 / "no available channel" | `troubleshoot --status <code> [--message ...]`, then `doctor` |
| Claude Code / Codex setup | `config --client claude-code` / `codex`; Claude Code needs a Claude-tier token and base URL WITHOUT `/v1` |
| Offline / flaky network | `models --offline` (bundled snapshot, warn about staleness) |

## More context

- Agent entry points: https://prismgridapi.com/agents.md , https://prismgridapi.com/llms.txt , https://prismgridapi.com/llms-full.txt
- Console: https://prismgridapi.com/keys (tokens) · https://prismgridapi.com/pricing (live prices) · https://prismgridapi.com/docs
- Runnable SDK examples & setup scripts: https://github.com/xiaoqi520333/prismgrid-quickstart
