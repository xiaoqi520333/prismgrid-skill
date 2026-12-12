# prismgrid-skill

An open-source **Agent Skill** for [PrismGrid](https://prismgridapi.com) — a unified model gateway (OpenAI / Anthropic / Gemini protocols, 16 physically isolated tiers, 57+ models). Install it into Claude Code, Codex, Cursor, Cline, or any skills-aware agent, and the agent can connect projects to PrismGrid, compare models and prices, verify keys, generate client configs, and debug gateway errors — using live data instead of guesses.

Everything runs on **Python 3.8+ standard library only**. No pip install, no npm, no account needed for the public catalog.

[中文文档](README.zh-CN.md) · [PrismGrid quickstart repo](https://github.com/xiaoqi520333/prismgrid-quickstart) · [Agent entry point](https://prismgridapi.com/agents.md) · [Live pricing](https://prismgridapi.com/pricing)

## Install

Clone into your agent's skills directory (the folder name must stay `prismgrid-skill`).

**Claude Code** (`~/.claude/skills`)

```bash
# macOS / Linux
git clone https://github.com/xiaoqi520333/prismgrid-skill.git ~/.claude/skills/prismgrid-skill
```

```powershell
# Windows PowerShell
git clone https://github.com/xiaoqi520333/prismgrid-skill.git "$env:USERPROFILE\.claude\skills\prismgrid-skill"
```

**Codex** (`~/.codex/skills`)

```bash
git clone https://github.com/xiaoqi520333/prismgrid-skill.git ~/.codex/skills/prismgrid-skill
```

```powershell
git clone https://github.com/xiaoqi520333/prismgrid-skill.git "$env:USERPROFILE\.codex\skills\prismgrid-skill"
```

**Cursor** (`~/.cursor/skills`, or per-project `.cursor/skills`)

```bash
git clone https://github.com/xiaoqi520333/prismgrid-skill.git ~/.cursor/skills/prismgrid-skill
```

```powershell
git clone https://github.com/xiaoqi520333/prismgrid-skill.git "$env:USERPROFILE\.cursor\skills\prismgrid-skill"
```

**Cline** (`~/.cline/skills`, or per-project `.cline/skills`)

```bash
git clone https://github.com/xiaoqi520333/prismgrid-skill.git ~/.cline/skills/prismgrid-skill
```

```powershell
git clone https://github.com/xiaoqi520333/prismgrid-skill.git "$env:USERPROFILE\.cline\skills\prismgrid-skill"
```

**Any other agent**: clone anywhere and point the agent at `SKILL.md`, or just run `scripts/prismgrid.py` yourself.

Update later with `git -C <skill-dir> pull`.

## What to ask your agent

- "Connect this project to PrismGrid — I have a GPT-标准版 token."
- "Compare `gpt-6.2-sol` and `claude-sonnet-5-5` on PrismGrid. Which is cheaper for daily coding, and which tier should I buy?"
- "Set up Cursor / Cline / Claude Code / Codex to use PrismGrid."
- "Verify my PrismGrid key works with `deepseek-v4.1-flash`."
- "My PrismGrid call returns 401 / 403 / 404 / 429 — debug it."
- "PrismGrid 上哪个分档跑 Claude 最划算？帮我配好 Cherry Studio。"

## Commands (also usable without an agent)

```text
python scripts/prismgrid.py models [--limit N] [--search TEXT] [--tier NAME]   # live catalog, no auth
python scripts/prismgrid.py compare <model-a> <model-b>                        # protocols, tiers, prices
python scripts/prismgrid.py doctor --model <id> [--protocol openai|anthropic|gemini]
python scripts/prismgrid.py example --client python|node|curl|claude-code --model <id>
python scripts/prismgrid.py config --client cherry-studio|cursor|cline|chatbox|lobechat|dify|claude-code|codex
python scripts/prismgrid.py troubleshoot --status <code> [--message TEXT]      # 0 = network/TLS
```

Global flags: `--lang zh|en` (default `en`), `--base-url`, `--timeout`, `--catalog <path>`, `--offline`. On macOS/Linux use `python3` if needed.

Real output of `models --limit 5` (abridged):

```text
PrismGrid model catalog - source: live GET /api/pricing (urllib, 1071 ms)
57 models, 16 tiers. Prices per 1M tokens in console "$" units.
Note: "$" is the console's nominal display unit; the actual charge is the same number in CNY (元), 1:1, no FX conversion ($10.00 shown = 10 元 paid).
base = official list price; you pay base x your tier's multiplier (a token is bound to one tier). * = time-based peak/off-peak pricing.

MODEL                             PROTOCOLS           BASE IN/OUT         FROM (cheapest tier)
claude-fable-5                    anthropic,openai    $10.00 / $50.00     $5.00 / $25.00 (Claude-专业版 0.5x)
claude-haiku-4-5                  anthropic,openai    $1.00 / $5.00       $0.15 / $0.75 (Claude-轻享版 0.15x)
...
```

`doctor` without a key fails cleanly (exit code 2) and tells you exactly how to set one:

```text
=== PrismGrid doctor ===
base URL: https://prismgridapi.com
[FAIL] PRISMGRID_API_KEY is not set; nothing to verify.
Create a token at https://prismgridapi.com/keys (pick the tier that contains your model), then set it in your terminal:
  PowerShell: $env:PRISMGRID_API_KEY = Read-Host 'PrismGrid API key' -MaskInput
  Bash:       read -rs -p 'PrismGrid API key: ' PRISMGRID_API_KEY; export PRISMGRID_API_KEY
```

## Key concepts

- **Tier binding**: a token is bound to one of 16 tiers at creation and can only call models in that tier. "No available channel" almost always means tier mismatch, not a bug.
- **Prices**: catalog values are official base prices per 1M tokens, shown in the console's nominal "$" unit. **The actual charge is the same number in CNY (元), 1:1 — no FX conversion** (`$10.00` shown = 10 元 paid). What you pay = base × your tier's multiplier. Some models use time-based peak/off-peak rates (marked `*`). Console logs are authoritative.
- **Protocols**: OpenAI-compatible base `https://prismgridapi.com/v1`; Anthropic native base `https://prismgridapi.com` (no `/v1`, header `x-api-key` + `anthropic-version: 2023-06-01`); Gemini native `/v1beta` with `x-goog-api-key`.

## Safety & resilience

- The key is read from `PRISMGRID_API_KEY` (or `doctor --api-key`), **always masked** in output, and never written to any file. Snippets and configs use placeholders — never commit real tokens.
- `doctor` sends **one minimal billable request** (max_tokens=64) and only reports PASS after a real 200 response.
- Network layer: 3 retries with backoff → PowerShell `Invoke-WebRequest` fallback on Windows (for machines where Python's TLS stack intermittently fails) → bundled catalog snapshot (`assets/catalog-snapshot.json`, captured 2026-12-11) with an explicit staleness warning. No tracebacks on network errors.
- The public catalog needs no auth; `GET /v1/models` with your key is authoritative for that key.

## Links

- Site & console: [prismgridapi.com](https://prismgridapi.com) · [keys](https://prismgridapi.com/keys) · [pricing](https://prismgridapi.com/pricing) · [docs](https://prismgridapi.com/docs)
- Agent entry points: [/agents.md](https://prismgridapi.com/agents.md) · [/llms.txt](https://prismgridapi.com/llms.txt) · [/llms-full.txt](https://prismgridapi.com/llms-full.txt)
- Runnable SDK examples, setup scripts, client guides: [prismgrid-quickstart](https://github.com/xiaoqi520333/prismgrid-quickstart)

## License

[MIT](LICENSE)
