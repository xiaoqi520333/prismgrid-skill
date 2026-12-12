# prismgrid-skill（PrismGrid Agent 技能）

面向 [PrismGrid](https://prismgridapi.com) 的开源 **Agent Skill**。PrismGrid 是统一模型网关：OpenAI / Anthropic / Gemini 三协议原生兼容，16 档物理隔离线路，57+ 款模型。把本技能装进 Claude Code、Codex、Cursor、Cline 等支持 skills 的 Agent，Agent 就能用**实时数据**帮你接入项目、对比模型与价格、验证令牌、生成客户端配置、排查网关报错。

**仅依赖 Python 3.8+ 标准库**：无需 pip install、无需 npm，公共目录无需注册即可查询。

[English](README.md) · [PrismGrid 快速上手仓库](https://github.com/xiaoqi520333/prismgrid-quickstart) · [Agent 入口文档](https://prismgridapi.com/agents.md) · [实时价格](https://prismgridapi.com/pricing)

## 安装

克隆到对应 Agent 的 skills 目录（目录名保持 `prismgrid-skill`）。

**Claude Code**（`~/.claude/skills`）

```bash
# macOS / Linux
git clone https://github.com/xiaoqi520333/prismgrid-skill.git ~/.claude/skills/prismgrid-skill
```

```powershell
# Windows PowerShell
git clone https://github.com/xiaoqi520333/prismgrid-skill.git "$env:USERPROFILE\.claude\skills\prismgrid-skill"
```

**Codex**（`~/.codex/skills`）

```bash
git clone https://github.com/xiaoqi520333/prismgrid-skill.git ~/.codex/skills/prismgrid-skill
```

```powershell
git clone https://github.com/xiaoqi520333/prismgrid-skill.git "$env:USERPROFILE\.codex\skills\prismgrid-skill"
```

**Cursor**（`~/.cursor/skills`，或项目级 `.cursor/skills`）

```bash
git clone https://github.com/xiaoqi520333/prismgrid-skill.git ~/.cursor/skills/prismgrid-skill
```

```powershell
git clone https://github.com/xiaoqi520333/prismgrid-skill.git "$env:USERPROFILE\.cursor\skills\prismgrid-skill"
```

**Cline**（`~/.cline/skills`，或项目级 `.cline/skills`）

```bash
git clone https://github.com/xiaoqi520333/prismgrid-skill.git ~/.cline/skills/prismgrid-skill
```

```powershell
git clone https://github.com/xiaoqi520333/prismgrid-skill.git "$env:USERPROFILE\.cline\skills\prismgrid-skill"
```

**其他 Agent**：克隆到任意目录并让 Agent 读取 `SKILL.md`，或直接运行 `scripts/prismgrid.py`。

更新：`git -C <技能目录> pull`。

## 可以这样问你的 Agent

- 「把这个项目接入 PrismGrid，我的令牌是 GPT-标准版。」
- 「对比 PrismGrid 上的 `gpt-6.2-sol` 和 `claude-sonnet-5-5`，日常写代码哪个更省钱？该买哪个分档？」
- 「帮我配置 Cursor / Cline / Claude Code / Codex 使用 PrismGrid。」
- 「验证我的 PrismGrid 令牌能不能调 `deepseek-v4.1-flash`。」
- 「PrismGrid 调用报 401 / 403 / 404 / 429，帮我排查。」
- 「PrismGrid 上哪个分档跑 Claude 最划算？帮我配好 Cherry Studio。」

## 命令一览（不装 Agent 也能直接用）

```text
python scripts/prismgrid.py models [--limit N] [--search 关键词] [--tier 分档名]   # 实时目录，无需鉴权
python scripts/prismgrid.py compare <模型A> <模型B>                                # 协议/分档/价格对比
python scripts/prismgrid.py doctor --model <id> [--protocol openai|anthropic|gemini]
python scripts/prismgrid.py example --client python|node|curl|claude-code --model <id>
python scripts/prismgrid.py config --client cherry-studio|cursor|cline|chatbox|lobechat|dify|claude-code|codex
python scripts/prismgrid.py troubleshoot --status <状态码> [--message 错误文本]     # 0 = 网络/TLS 错误
```

全局参数：`--lang zh|en`（默认 `en`，中文输出加 `--lang zh`）、`--base-url`、`--timeout`、`--catalog <路径>`、`--offline`。macOS / Linux 上如无 `python` 请用 `python3`。

`models --limit 5` 真实输出（节选）：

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

> 价格说明：控制台展示的「$」只是名义单位，实际按**相同数字**以人民币（元）扣费，1:1、无汇率换算——显示 `$10.00` 即实付 10 元。

未设置令牌时 `doctor` 会干净地失败（退出码 2），并给出注入令牌的具体命令：

```text
=== PrismGrid doctor ===
base URL: https://prismgridapi.com
[FAIL] PRISMGRID_API_KEY is not set; nothing to verify.
Create a token at https://prismgridapi.com/keys (pick the tier that contains your model), then set it in your terminal:
  PowerShell: $env:PRISMGRID_API_KEY = Read-Host 'PrismGrid API key' -MaskInput
  Bash:       read -rs -p 'PrismGrid API key: ' PRISMGRID_API_KEY; export PRISMGRID_API_KEY
```

## 关键概念

- **分档绑定**：令牌创建时绑定 16 档之一，只能调用该分档内的模型。「当前分组下无可用渠道」几乎都是分档不匹配，不是代码 bug。
- **价格**：目录价格为官方原价（每 1M tokens，按控制台名义单位「$」展示）。**实际按相同数字以人民币（元）扣费，1:1、无汇率换算**——显示 `$10.00` 即实付 10 元。实付 = 原价 × 分档倍率；部分模型按峰谷时段自动计价（标 `*`）。最终扣费以控制台日志为准。
- **协议**：OpenAI 兼容 Base URL `https://prismgridapi.com/v1`；Anthropic 原生 Base URL `https://prismgridapi.com`（不带 `/v1`，请求头 `x-api-key` + `anthropic-version: 2023-06-01`）；Gemini 原生 `/v1beta`，请求头 `x-goog-api-key`。

## 安全与容错

- 令牌只从 `PRISMGRID_API_KEY`（或 `doctor --api-key`）读取，输出中**一律脱敏**，绝不写入任何文件。示例与配置全部使用占位符——请勿提交真实令牌。
- `doctor` 会发送**一次最小计费请求**（max_tokens=64），只有真实收到 200 才报 PASS。
- 网络层：自动重试 3 次 → Windows 上回退到 PowerShell `Invoke-WebRequest`（应对本机 Python TLS 间歇性失败）→ 内置目录快照（`assets/catalog-snapshot.json`，2026-12-11 捕获）并明确提示可能过期。网络错误不会抛 traceback。
- 公共目录无需鉴权；带令牌时 `GET /v1/models` 才是该令牌可用模型的权威来源。

## 链接

- 官网与控制台：[prismgridapi.com](https://prismgridapi.com) · [令牌管理](https://prismgridapi.com/keys) · [实时价格](https://prismgridapi.com/pricing) · [文档](https://prismgridapi.com/docs)
- Agent 入口：[/agents.md](https://prismgridapi.com/agents.md) · [/llms.txt](https://prismgridapi.com/llms.txt) · [/llms-full.txt](https://prismgridapi.com/llms-full.txt)
- SDK 示例、一键配置脚本、客户端图文指南：[prismgrid-quickstart](https://github.com/xiaoqi520333/prismgrid-quickstart)

## 许可证

[MIT](LICENSE)
