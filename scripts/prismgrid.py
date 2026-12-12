#!/usr/bin/env python3
"""PrismGrid Agent Skill CLI — standard library only, Python 3.8+.

Commands:
  models        List the public model catalog (live, no auth needed).
  compare       Compare two models: protocols, tiers, prices.
  doctor        Verify PRISMGRID_API_KEY with a real minimal request.
  example       Print a ready-to-run client snippet (python/node/curl/claude-code).
  config        Print setup values for a client (cursor/cline/claude-code/codex/...).
  troubleshoot  Explain an HTTP status code (offline knowledge base).

Global flags (before or after the subcommand):
  --lang zh|en        Output language (default: en).
  --base-url URL      Override https://prismgridapi.com (or PRISMGRID_BASE_URL).
  --catalog PATH      Use a local catalog JSON instead of the live API.
  --offline           Use the bundled snapshot (assets/catalog-snapshot.json).
  --timeout SECONDS   Per-request timeout (default: 30).

Safety: the API key is only read from PRISMGRID_API_KEY (or doctor --api-key),
is always masked in output, and is never written to any file.
"""

from __future__ import annotations

import argparse
import difflib
import http.client
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

VERSION = "1.0.0"
DEFAULT_BASE = "https://prismgridapi.com"
SNAPSHOT_DATE = "2026-12-11"
SCRIPT_DIR = Path(__file__).resolve().parent
BUNDLED_SNAPSHOT = SCRIPT_DIR.parent / "assets" / "catalog-snapshot.json"
USER_AGENT = "prismgrid-skill/" + VERSION + " (+https://github.com/xiaoqi520333/prismgrid-skill)"

LANG = "en"


def L(zh, en):
    """Pick a string by the active language."""
    return zh if LANG == "zh" else en


class SkillError(Exception):
    """Expected, user-facing failure (printed without a traceback)."""


# ---------------------------------------------------------------------------
# output helpers
# ---------------------------------------------------------------------------

def _force_utf8_streams():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def mask_key(key):
    if not key:
        return ""
    if len(key) <= 12:
        return "*" * len(key)
    return key[:6] + "..." + key[-4:]


def redact(text, key):
    if key and text:
        return text.replace(key, mask_key(key))
    return text


def display_width(s):
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def pad(s, width):
    return s + " " * max(0, width - display_width(s))


def money(v):
    if v is None:
        return "-"
    return "$%.2f" % v


def ratio_str(v):
    return ("%g" % v) + "x"


# ---------------------------------------------------------------------------
# HTTP layer: urllib with retries, then a PowerShell fallback on Windows.
# Never raises on network errors; never puts the key in a command line.
# ---------------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Block redirects so credentials are never forwarded to another origin."""

    def http_error_301(self, req, fp, code, msg, hdrs):
        return None

    http_error_302 = http_error_301
    http_error_303 = http_error_301
    http_error_307 = http_error_301
    http_error_308 = http_error_301


def _parse_body(raw):
    text = raw.decode("utf-8", "replace")
    try:
        return json.loads(text)
    except ValueError:
        return text


_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
$h = ConvertFrom-Json $env:PG_PS_HEADERS
$hdr = @{}
foreach ($p in $h.PSObject.Properties) { $hdr[$p.Name] = [string]$p.Value }
$iwr = @{ Uri = $env:PG_PS_URL; Method = $env:PG_PS_METHOD; Headers = $hdr;
          UseBasicParsing = $true; TimeoutSec = [int]$env:PG_PS_TIMEOUT }
if ($env:PG_PS_BODY) {
  $iwr['Body'] = [System.Text.Encoding]::UTF8.GetBytes($env:PG_PS_BODY)
  $iwr['ContentType'] = 'application/json'
}
try {
  $r = Invoke-WebRequest @iwr
  Write-Output ('PGSTATUS ' + [int]$r.StatusCode)
  Write-Output ([System.Text.Encoding]::UTF8.GetString($r.RawContentStream.ToArray()))
} catch {
  $resp = $_.Exception.Response
  if ($resp -and $resp.GetResponseStream()) {
    $sr = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
    Write-Output ('PGSTATUS ' + [int]$resp.StatusCode)
    Write-Output ($sr.ReadToEnd())
  } else {
    Write-Output 'PGERROR'
    Write-Output ($_.Exception.Message)
  }
}
"""


def _ps_http(method, url, headers, payload, timeout):
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        return None, None, "powershell not found", 0.0
    hdrs = {k: v for k, v in (headers or {}).items() if k.lower() != "content-type"}
    env = dict(os.environ)
    env["PG_PS_URL"] = url
    env["PG_PS_METHOD"] = method
    env["PG_PS_HEADERS"] = json.dumps(hdrs)
    env["PG_PS_BODY"] = json.dumps(payload) if payload is not None else ""
    env["PG_PS_TIMEOUT"] = str(max(1, int(timeout)))
    start = time.perf_counter()
    try:
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", _PS_SCRIPT],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout + 25,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, None, str(exc), (time.perf_counter() - start) * 1000.0
    elapsed = (time.perf_counter() - start) * 1000.0
    out = proc.stdout.decode("utf-8", "replace")
    first, _, rest = out.partition("\n")
    first = first.strip()
    if first.startswith("PGSTATUS "):
        try:
            code = int(first.split()[1])
        except (ValueError, IndexError):
            return None, None, "bad powershell output", elapsed
        return code, _parse_body(rest.encode("utf-8")), None, elapsed
    err = rest.strip() or proc.stderr.decode("utf-8", "replace").strip()
    return None, None, err or ("powershell exit %d" % proc.returncode), elapsed


def http_json(method, url, headers=None, payload=None, timeout=30.0, retries=3):
    """Return (status, body, error, elapsed_ms, transport).

    status is None on network failure. body is parsed JSON or raw text.
    Retries transient failures; on Windows falls back to PowerShell when
    urllib cannot complete TLS (known intermittent issue on some machines).
    """
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    last_err = None
    start = time.perf_counter()
    for attempt in range(max(1, retries)):
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
            opener = urllib.request.build_opener(_NoRedirect)
            with opener.open(req, timeout=timeout) as resp:
                body = _parse_body(resp.read())
                return resp.status, body, None, (time.perf_counter() - start) * 1000.0, "urllib"
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read()
            except Exception:
                raw = b""
            finally:
                exc.close()
            code = exc.code
            if (code == 429 or 500 <= code < 600) and attempt < retries - 1:
                last_err = "HTTP %d" % code
                time.sleep(0.6 * (attempt + 1))
                continue
            return code, _parse_body(raw), None, (time.perf_counter() - start) * 1000.0, "urllib"
        except (urllib.error.URLError, http.client.HTTPException, ssl.SSLError, OSError) as exc:
            last_err = str(getattr(exc, "reason", None) or exc)
            if attempt < retries - 1:
                time.sleep(0.6 * (attempt + 1))
    elapsed = (time.perf_counter() - start) * 1000.0
    if sys.platform == "win32":
        st, body, err, ps_ms = _ps_http(method, url, hdrs, payload, timeout)
        if err is None:
            return st, body, None, elapsed + ps_ms, "powershell-fallback"
        last_err = "%s | powershell fallback: %s" % (last_err, err)
    return None, None, last_err, elapsed, "none"


def normalize_base(url):
    cleaned = (url or "").strip().rstrip("/")
    if cleaned.endswith("/v1"):
        cleaned = cleaned[:-3].rstrip("/")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise SkillError(L("无效的 Base URL: %s" % url, "invalid base URL: %s" % url))
    if parsed.query or parsed.fragment:
        raise SkillError(L("Base URL 不应包含查询参数或锚点", "base URL must not contain a query or fragment"))
    return cleaned


def get_base(args):
    raw = getattr(args, "base_url", None) or os.environ.get("PRISMGRID_BASE_URL") or DEFAULT_BASE
    return normalize_base(raw)


def get_key(args=None):
    key = ""
    if args is not None and getattr(args, "api_key", None):
        key = args.api_key
    return (key or os.environ.get("PRISMGRID_API_KEY") or "").strip()


# ---------------------------------------------------------------------------
# catalog + pricing
# ---------------------------------------------------------------------------

def _normalize_payload(payload):
    if isinstance(payload, list):
        return {"data": payload, "group_ratio": {}}
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        payload.setdefault("group_ratio", {})
        return payload
    raise SkillError(L("目录 JSON 格式异常（应为 /api/pricing 响应或模型数组）",
                       "unexpected catalog JSON (expected /api/pricing response or a model array)"))


def _load_snapshot(path):
    p = Path(path)
    if not p.is_file():
        raise SkillError(L("快照文件不存在: %s" % p, "snapshot file not found: %s" % p))
    try:
        return _normalize_payload(json.loads(p.read_text(encoding="utf-8")))
    except ValueError as exc:
        raise SkillError(L("快照 JSON 解析失败: %s" % exc, "cannot parse snapshot JSON: %s" % exc))


def load_catalog(args):
    """Return (payload, source_label, warnings). Live first, snapshot fallback."""
    warnings = []
    path = getattr(args, "catalog", None) or os.environ.get("PRISMGRID_CATALOG")
    offline = getattr(args, "offline", False)
    if offline:
        path = path or str(BUNDLED_SNAPSHOT)
    if path:
        payload = _load_snapshot(path)
        warnings.append(L("使用本地快照 %s —— 价格与模型可能已过期，请以 %s/pricing 为准。" % (path, DEFAULT_BASE),
                          "Using local snapshot %s - prices/models may be stale; verify at %s/pricing." % (path, DEFAULT_BASE)))
        return payload, L("本地快照", "local snapshot"), warnings
    base = get_base(args)
    status, body, err, ms, transport = http_json("GET", base + "/api/pricing", timeout=getattr(args, "timeout", 30.0))
    if status == 200 and isinstance(body, dict) and isinstance(body.get("data"), list):
        return _normalize_payload(body), "live GET /api/pricing (%s, %.0f ms)" % (transport, ms), warnings
    reason = err or ("HTTP %s" % status)
    if BUNDLED_SNAPSHOT.is_file():
        warnings.append(L("实时目录拉取失败（%s），已回退到内置快照（%s 捕获）。数据可能过期，请以 %s/pricing 为准。" % (reason, SNAPSHOT_DATE, DEFAULT_BASE),
                          "Live catalog fetch failed (%s); fell back to the bundled snapshot (captured %s). Data may be stale; verify at %s/pricing." % (reason, SNAPSHOT_DATE, DEFAULT_BASE)))
        return _load_snapshot(BUNDLED_SNAPSHOT), "bundled snapshot " + SNAPSHOT_DATE, warnings
    raise SkillError(L("无法获取模型目录：%s。请检查网络，或用 --catalog <path> / --offline 使用快照。" % reason,
                       "Cannot fetch the model catalog: %s. Check the network, or use --catalog <path> / --offline." % reason))


def parse_expr_tiers(expr):
    """Extract tier("name", p * X + c * Y + cr * Z + cc * W + cc1h * V) segments.

    Coefficients are official list prices per 1M tokens in console "$" units
    (the console displays "$" but charges the same number in CNY, 1:1).
    """
    tiers = {}
    for name, body in re.findall(r'tier\(\s*"([^"]+)"\s*,([^)]*)\)', expr or ""):
        coeffs = {}
        for var, num in re.findall(r"(?<![A-Za-z0-9_])(cc1h|cc|cr|p|c)\s*\*\s*([0-9]+(?:\.[0-9]+)?)", body):
            coeffs[var] = float(num)
        tiers[name] = {
            "in": coeffs.get("p", 0.0),
            "out": coeffs.get("c", 0.0),
            "cache_read": coeffs.get("cr"),
            "cache_write": coeffs.get("cc"),
            "cache_write_1h": coeffs.get("cc1h"),
        }
    return tiers


def pricing_of(m):
    """Return {'mode', 'tiers': {name: prices}, 'note'} with base (official) prices per 1M tokens in console "$" units (charged 1:1 in CNY)."""
    if m.get("quota_type") == 1:
        return {"mode": "per_call", "tiers": {}, "price": float(m.get("model_price") or 0.0), "note": ""}
    expr = m.get("billing_expr")
    if m.get("billing_mode") == "tiered_expr" and expr:
        tiers = parse_expr_tiers(expr)
        note = "time-based" if len(tiers) > 1 else ""
        if tiers:
            return {"mode": "expr", "tiers": tiers, "note": note}
    mr = float(m.get("model_ratio") or 0.0)
    base_in = mr * 2.0  # new-api convention: ratio 1 = $0.002 / 1K tokens = $2 / 1M
    cr = m.get("cache_ratio")
    ccr = m.get("create_cache_ratio")
    tier = {
        "in": base_in,
        "out": base_in * float(m.get("completion_ratio") or 1.0),
        "cache_read": base_in * float(cr) if cr is not None else None,
        "cache_write": base_in * float(ccr) if ccr is not None else None,
        "cache_write_1h": None,
    }
    return {"mode": "ratio", "tiers": {"base": tier}, "note": ""}


def primary_tier(pricing):
    tiers = pricing["tiers"]
    for name in ("base", "off_peak"):
        if name in tiers:
            return name
    return next(iter(tiers)) if tiers else None


def tier_multiplier(payload, tier_name):
    return float(payload.get("group_ratio", {}).get(tier_name, 1.0))


def find_model(payload, name):
    for m in payload["data"]:
        if m.get("model_name") == name:
            return m
    lowered = {str(m.get("model_name", "")).lower(): m for m in payload["data"]}
    return lowered.get(name.lower())


def suggest_models(payload, name, n=5):
    names = [str(m.get("model_name", "")) for m in payload["data"]]
    return difflib.get_close_matches(name, names, n=n, cutoff=0.4)


def model_row(m, payload):
    """Compute display fields for one model."""
    pricing = pricing_of(m)
    tiers = m.get("enable_groups") or []
    protos = m.get("supported_endpoint_types") or ["openai"]
    info = {
        "name": str(m.get("model_name", "")),
        "protos": protos,
        "tiers": tiers,
        "pricing": pricing,
        "base_in": None, "base_out": None,
        "from_in": None, "from_out": None, "from_tier": None, "from_mult": None,
    }
    if pricing["mode"] == "per_call":
        info["per_call"] = pricing["price"]
        return info
    tname = primary_tier(pricing)
    if tname is None:
        return info
    t = pricing["tiers"][tname]
    info["base_in"], info["base_out"] = t["in"], t["out"]
    info["primary_tier"] = tname
    if tiers:
        best = min(tiers, key=lambda g: tier_multiplier(payload, g))
        mult = tier_multiplier(payload, best)
        info["from_in"], info["from_out"] = t["in"] * mult, t["out"] * mult
        info["from_tier"], info["from_mult"] = best, mult
    return info


# ---------------------------------------------------------------------------
# error diagnosis (shared by doctor / troubleshoot)
# ---------------------------------------------------------------------------

def extract_message(body):
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or "")
        if err:
            return str(err)
        if body.get("message"):
            return str(body["message"])
    elif isinstance(body, str):
        return body[:300]
    return ""


def is_channel_error(msg):
    low = (msg or "").lower()
    return ("无可用渠道" in msg or "no available channel" in low
            or "当前分组" in msg or "model not found" in low)


def diagnose(status, body, key=None):
    msg = redact(extract_message(body), key)
    hints = []
    if status == 401:
        hints.append(L("鉴权失败：检查令牌是否完整复制、已启用、未过期；OpenAI 协议用 Authorization: Bearer，Anthropic 原生用 x-api-key。",
                       "Auth failed: check the token is complete, enabled and not expired. OpenAI protocol uses 'Authorization: Bearer'; native Anthropic uses 'x-api-key'."))
    elif status == 403:
        hints.append(L("权限不足或额度耗尽：检查控制台余额与令牌额度上限；确认令牌未被禁用。",
                       "Forbidden or quota exhausted: check console balance and the token's quota limit; make sure the token is not disabled."))
    elif status == 404:
        hints.append(L("路径或模型不存在：OpenAI 兼容 Base URL 应为 https://prismgridapi.com/v1（避免 /v1/v1）；Anthropic 原生 Base URL 为 https://prismgridapi.com（不带 /v1）；模型 ID 必须与目录完全一致。",
                       "Wrong path or model: OpenAI-compatible base URL is https://prismgridapi.com/v1 (avoid /v1/v1); native Anthropic base URL is https://prismgridapi.com (no /v1); the model id must match the catalog exactly."))
    elif status == 429:
        hints.append(L("限流或上游繁忙：稍后重试（指数退避）；高频场景选择 GPT-高速版 / GPT-专线版 等高并发分档。",
                       "Rate limited or upstream busy: retry with backoff; for high concurrency pick a high-throughput tier such as GPT-高速版 / GPT-专线版."))
    if is_channel_error(msg):
        hints.append(L("模型不在令牌所属分档内：令牌创建时绑定一个分档，只能调用该分档的模型。运行 models --tier <你的分档> 查看可用模型，或在 /keys 新建对应分档令牌。",
                       "Model not in the token's tier: a token is bound to one tier at creation and can only call that tier's models. Run 'models --tier <your-tier>' or create a token for the right tier at /keys."))
    if status in (400, 500, 502, 503) and not hints:
        hints.append(L("请求参数或上游异常：核对模型 ID 与协议；稍后重试；持续失败请查看控制台日志。",
                       "Bad request or upstream issue: verify model id and protocol, retry later, and check console logs if it persists."))
    detail = "HTTP %s" % status
    if msg:
        detail += " - " + msg
    for h in hints:
        detail += "\n  " + L("排查建议: ", "hint: ") + h
    return detail


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def cmd_models(args):
    payload, source, warnings = load_catalog(args)
    for w in warnings:
        print("[WARN] " + w)
    models = payload["data"]
    gr = payload.get("group_ratio", {})
    search = (getattr(args, "search", None) or "").strip().lower()
    tier = (getattr(args, "tier", None) or "").strip()
    if search:
        models = [m for m in models if search in str(m.get("model_name", "")).lower()]
    if tier:
        models = [m for m in models if tier in (m.get("enable_groups") or [])]
    models = sorted(models, key=lambda m: str(m.get("model_name", "")))
    total = len(payload["data"])

    key = get_key()
    key_ids = None
    if key:
        base = get_base(args)
        st, body, err, ms, tr = http_json("GET", base + "/v1/models",
                                          headers={"Authorization": "Bearer " + key},
                                          timeout=getattr(args, "timeout", 30.0))
        if st == 200 and isinstance(body, dict) and isinstance(body.get("data"), list):
            key_ids = {str(d.get("id")) for d in body["data"] if isinstance(d, dict)}
        else:
            print("[WARN] " + L("已设置 PRISMGRID_API_KEY，但 /v1/models 拉取失败（%s），仅显示公共目录。" % (err or ("HTTP %s" % st)),
                               "PRISMGRID_API_KEY is set but /v1/models failed (%s); showing the public catalog only." % (err or ("HTTP %s" % st))))

    print(L("PrismGrid 模型目录 — 来源: %s" % source, "PrismGrid model catalog - source: %s" % source))
    print(L("共 %d 款模型，%d 个分档。价格单位: 控制台 \"$\" / 1M tokens。" % (total, len(gr)),
            "%d models, %d tiers. Prices per 1M tokens in console \"$\" units." % (total, len(gr))))
    print(L("注意: \"$\" 是控制台的名义展示单位，实际按相同数字以人民币（元）扣费，1:1、无汇率换算（显示 $10.00 即实付 10 元）。",
            "Note: \"$\" is the console's nominal display unit; the actual charge is the same number in CNY (元), 1:1, no FX conversion ($10.00 shown = 10 元 paid)."))
    print(L("base = 官方原价；实付 = base × 分档倍率（令牌绑定一个分档）。带 * 的模型按峰谷时段自动计价。",
            "base = official list price; you pay base x your tier's multiplier (a token is bound to one tier). * = time-based peak/off-peak pricing."))
    if not gr:
        print(L("注意: 此快照缺少分档倍率，仅显示官方原价。", "Note: this snapshot has no tier multipliers; showing official base prices only."))
    print()

    limit = getattr(args, "limit", 20)
    shown = models if limit <= 0 else models[:limit]
    header = pad("MODEL", 34) + pad("PROTOCOLS", 20) + pad("BASE IN/OUT", 20) + pad("FROM (cheapest tier)", 40)
    if key_ids is not None:
        header += "YOUR KEY"
    print(header)
    print("-" * display_width(header))
    for m in shown:
        info = model_row(m, payload)
        protos = ",".join(info["protos"])
        if info["pricing"]["mode"] == "per_call":
            base_cell = "%s / call" % money(info.get("per_call"))
            from_cell = "-"
        else:
            star = "*" if info["pricing"].get("note") == "time-based" else ""
            base_cell = "%s / %s%s" % (money(info["base_in"]), money(info["base_out"]), star)
            if info["from_tier"]:
                from_cell = "%s / %s (%s %s)" % (money(info["from_in"]), money(info["from_out"]),
                                                 info["from_tier"], ratio_str(info["from_mult"]))
            else:
                from_cell = "-"
        row = pad(info["name"], 34) + pad(protos, 20) + pad(base_cell, 20) + pad(from_cell, 40)
        if key_ids is not None:
            row += "yes" if info["name"] in key_ids else "-"
        print(row)
    print()
    print(L("显示 %d / %d 款（过滤后 %d 款）。用法: --search 关键词 / --tier 分档名 / --limit N（0=全部）。" % (len(shown), total, len(models)),
            "Showing %d of %d (%d after filters). Use --search TEXT / --tier NAME / --limit N (0 = all)." % (len(shown), total, len(models))))
    print(L("对比两款模型: compare <A> <B>；验证令牌: doctor --model <id>。实时价格以 %s/pricing 为准。" % DEFAULT_BASE,
            "Compare two models: compare <A> <B>; verify a key: doctor --model <id>. Live prices: %s/pricing." % DEFAULT_BASE))
    return 0


def cmd_compare(args):
    payload, source, warnings = load_catalog(args)
    for w in warnings:
        print("[WARN] " + w)
    infos = []
    for name in (args.a, args.b):
        m = find_model(payload, name)
        if m is None:
            suggestions = suggest_models(payload, name)
            hint = (" " + L("相近模型: ", "Did you mean: ") + ", ".join(suggestions)) if suggestions else ""
            raise SkillError(L("目录中找不到模型 '%s'。%s" % (name, hint), "Model '%s' not found in the catalog.%s" % (name, hint)))
        infos.append(model_row(m, payload))
    a, b = infos
    print(L("PrismGrid 模型对比 — 来源: %s" % source, "PrismGrid model comparison - source: %s" % source))
    print(L("价格单位: 控制台 \"$\" / 1M tokens。base = 官方原价；实付 = base × 分档倍率。",
            "Prices per 1M tokens in console \"$\" units. base = official list price; you pay base x tier multiplier."))
    print(L("注意: \"$\" 是控制台的名义展示单位，实际按相同数字以人民币（元）扣费，1:1、无汇率换算（显示 $10.00 即实付 10 元）。",
            "Note: \"$\" is the console's nominal display unit; the actual charge is the same number in CNY (元), 1:1, no FX conversion ($10.00 shown = 10 元 paid)."))
    print()
    w = 30
    print(pad("", 26) + pad(a["name"], w) + b["name"])
    print("-" * (26 + w * 2))

    def row(label, va, vb):
        print(pad(label, 26) + pad(str(va), w) + str(vb))

    row("protocols", ",".join(a["protos"]), ",".join(b["protos"]))
    row("tiers", len(a["tiers"]), len(b["tiers"]))
    if a["pricing"]["mode"] == "per_call" or b["pricing"]["mode"] == "per_call":
        row("price per call",
            money(a.get("per_call")) if a["pricing"]["mode"] == "per_call" else "-",
            money(b.get("per_call")) if b["pricing"]["mode"] == "per_call" else "-")
    row("base input", money(a["base_in"]), money(b["base_in"]))
    row("base output", money(a["base_out"]), money(b["base_out"]))
    ta = a["pricing"]["tiers"].get(a.get("primary_tier") or "", {})
    tb = b["pricing"]["tiers"].get(b.get("primary_tier") or "", {})
    row("base cache read", money(ta.get("cache_read")), money(tb.get("cache_read")))
    row("base cache write", money(ta.get("cache_write")), money(tb.get("cache_write")))
    if a["from_in"] is not None and b["from_in"] is not None:
        row("effective input from", "%s (%s)" % (money(a["from_in"]), a["from_tier"]),
            "%s (%s)" % (money(b["from_in"]), b["from_tier"]))
        row("effective output from", "%s (%s)" % (money(a["from_out"]), a["from_tier"]),
            "%s (%s)" % (money(b["from_out"]), b["from_tier"]))
    row("time-based pricing",
        L("是", "yes") if a["pricing"].get("note") == "time-based" else L("否", "no"),
        L("是", "yes") if b["pricing"].get("note") == "time-based" else L("否", "no"))
    print()
    for info in infos:
        print(L("%s 的分档（倍率 → 实付 input/output）:" % info["name"],
                "%s tiers (multiplier -> effective input/output):" % info["name"]))
        for g in info["tiers"]:
            mult = tier_multiplier(payload, g)
            if info["base_in"] is None:
                print("  " + g)
            else:
                print("  %s %s -> %s / %s" % (pad(g, 16), ratio_str(mult),
                                              money(info["base_in"] * mult), money(info["base_out"] * mult)))
    shared = sorted(set(a["tiers"]) & set(b["tiers"]))
    print()
    if shared:
        print(L("共同分档: %s（同一令牌即可调用两款模型）。" % ", ".join(shared),
                "Shared tiers: %s (one token can call both models)." % ", ".join(shared)))
    else:
        print(L("无共同分档：一个令牌只能绑定一个分档，调用这两款模型需要两个不同分档的令牌。",
                "No shared tier: a token is bound to one tier, so calling both models requires two tokens from different tiers."))
    if a["from_in"] is not None and b["from_in"] is not None:
        cheaper = a if a["from_in"] <= b["from_in"] else b
        print(L("最低实付输入价: %s（%s，%s %s）。" % (cheaper["name"], money(cheaper["from_in"]), cheaper["from_tier"], ratio_str(cheaper["from_mult"])),
                "Cheapest effective input: %s (%s via %s %s)." % (cheaper["name"], money(cheaper["from_in"]), cheaper["from_tier"], ratio_str(cheaper["from_mult"]))))
    if any(i["pricing"].get("note") == "time-based" for i in infos):
        print(L("注: 带峰谷计价的模型按 Asia/Shanghai 时段自动切换费率，上表使用基础/谷时段价格。",
                "Note: time-based models switch rates automatically by Asia/Shanghai schedule; the table uses the base/off-peak tier."))
    print(L("最终扣费以控制台日志为准；实时价格见 %s/pricing。" % DEFAULT_BASE,
            "Console logs are authoritative for actual charges; live prices at %s/pricing." % DEFAULT_BASE))
    return 0


def cmd_doctor(args):
    base = get_base(args)
    key = get_key(args)
    model = (args.model or "").strip()
    proto = getattr(args, "protocol", "openai")
    timeout = getattr(args, "timeout", 30.0)
    print("=== PrismGrid doctor ===")
    print("base URL: " + base)
    if not key:
        print("[FAIL] " + L("未设置 PRISMGRID_API_KEY，无法验证。", "PRISMGRID_API_KEY is not set; nothing to verify."))
        print(L("先在 %s/keys 创建令牌（选择包含目标模型的分档），然后在当前终端注入：" % DEFAULT_BASE,
                "Create a token at %s/keys (pick the tier that contains your model), then set it in your terminal:" % DEFAULT_BASE))
        print("  PowerShell: $env:PRISMGRID_API_KEY = Read-Host 'PrismGrid API key' -MaskInput")
        print("  Bash:       read -rs -p 'PrismGrid API key: ' PRISMGRID_API_KEY; export PRISMGRID_API_KEY")
        print(L("再运行: python scripts/prismgrid.py doctor --model <id>",
                "Then re-run: python scripts/prismgrid.py doctor --model <id>"))
        return 2
    if not model:
        raise SkillError(L("--model 不能为空", "--model must not be empty"))
    print("api key: " + mask_key(key) + L("（已脱敏）", " (masked)"))
    print("model: %s | protocol: %s" % (model, proto))
    print(L("步骤 2 会发送一次最小计费请求（max_tokens=64）。", "Step 2 sends one minimal billable request (max_tokens=64)."))
    print()

    # Step 1: key validity + authoritative model list for this key.
    st, body, err, ms, tr = http_json("GET", base + "/v1/models",
                                      headers={"Authorization": "Bearer " + key}, timeout=timeout)
    if err is not None:
        print("[FAIL] [1/2] GET /v1/models: " + L("网络错误: %s" % redact(err, key), "network error: %s" % redact(err, key)))
        print("  " + L("已自动重试；Windows 上还会尝试 PowerShell 回退。检查网络/代理/防火墙后重试。",
                       "Retried automatically (with a PowerShell fallback on Windows). Check network/proxy/firewall and retry."))
        return 1
    if st != 200:
        print("[FAIL] [1/2] GET /v1/models (%.0f ms): %s" % (ms, diagnose(st, body, key)))
        return 1
    ids = sorted({str(d.get("id")) for d in body.get("data", []) if isinstance(d, dict)}) if isinstance(body, dict) else []
    print("[PASS] [1/2] GET /v1/models (%.0f ms, %s): %s" % (ms, tr, L("令牌有效，可用模型 %d 款" % len(ids), "key valid, %d models available" % len(ids))))
    if model in ids:
        print("       " + L("模型 %s 在该令牌可用列表内。" % model, "Model %s is in this key's list." % model))
    else:
        print("       [WARN] " + L("模型 %s 不在该令牌可用列表内 —— 大概率是分档不匹配，步骤 2 可能失败。" % model,
                                  "Model %s is NOT in this key's list - likely a tier mismatch; step 2 may fail." % model))
        sample = ", ".join(ids[:8]) + (" ..." if len(ids) > 8 else "")
        print("       " + L("该令牌可用示例: ", "Available examples: ") + sample)

    # Step 2: one real minimal generation call.
    prompt = "Reply with exactly: OK"
    if proto == "anthropic":
        url = base + "/v1/messages"
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        payload = {"model": model, "max_tokens": 64, "messages": [{"role": "user", "content": prompt}]}
    elif proto == "gemini":
        url = base + "/v1beta/models/" + urllib.parse.quote(model, safe="") + ":generateContent"
        headers = {"x-goog-api-key": key}
        payload = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"maxOutputTokens": 64}}
    else:
        url = base + "/v1/chat/completions"
        headers = {"Authorization": "Bearer " + key}
        payload = {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 64, "temperature": 0}
    st, body, err, ms, tr = http_json("POST", url, headers=headers, payload=payload, timeout=timeout)
    label = url.replace(base, "")
    if err is not None:
        print("[FAIL] [2/2] POST %s: %s" % (label, L("网络错误: %s" % redact(err, key), "network error: %s" % redact(err, key))))
        return 1
    if st != 200:
        print("[FAIL] [2/2] POST %s (%.0f ms): %s" % (label, ms, diagnose(st, body, key)))
        return 1
    reply, usage = "", {}
    if isinstance(body, dict):
        usage = body.get("usage") or {}
        if proto == "anthropic":
            reply = " ".join(str(b.get("text", "")) for b in body.get("content", []) if isinstance(b, dict) and b.get("type") == "text").strip()
        elif proto == "gemini":
            try:
                reply = str(body["candidates"][0]["content"]["parts"][0].get("text", "")).strip()
            except (KeyError, IndexError, TypeError):
                reply = ""
        else:
            try:
                reply = str(body["choices"][0]["message"].get("content") or "").strip()
            except (KeyError, IndexError, TypeError):
                reply = ""
    print("[PASS] [2/2] POST %s (%.0f ms, %s)" % (label, ms, tr))
    print("       " + L("回复: ", "reply: ") + repr(reply[:80]))
    if usage:
        print("       usage: " + json.dumps(usage, ensure_ascii=False)[:160])
    print()
    print(L("结论: PASS —— 令牌可调用 %s（%s 协议）。" % (model, proto),
            "Result: PASS - this key can call %s via the %s protocol." % (model, proto)))
    return 0


_EXAMPLE_PYTHON = '''#!/usr/bin/env python3
"""Minimal PrismGrid chat call - Python standard library only (no pip install)."""
import json
import os
import urllib.request

API_KEY = os.environ["PRISMGRID_API_KEY"]  # never hard-code your token

req = urllib.request.Request(
    "{base}/v1/chat/completions",
    data=json.dumps({{
        "model": "{model}",
        "messages": [{{"role": "user", "content": "Say hello in one sentence."}}],
        "max_tokens": 128,
    }}).encode("utf-8"),
    headers={{"Authorization": "Bearer " + API_KEY, "Content-Type": "application/json"}},
    method="POST",
)
with urllib.request.urlopen(req, timeout=60) as resp:
    data = json.load(resp)
print(data["choices"][0]["message"]["content"])
'''

_EXAMPLE_NODE = '''// Minimal PrismGrid chat call - Node 18+ (global fetch, no npm install).
// Run: node example.mjs   (PRISMGRID_API_KEY must be set)
const res = await fetch("{base}/v1/chat/completions", {{
  method: "POST",
  headers: {{
    Authorization: `Bearer ${{process.env.PRISMGRID_API_KEY}}`,
    "Content-Type": "application/json",
  }},
  body: JSON.stringify({{
    model: "{model}",
    messages: [{{ role: "user", content: "Say hello in one sentence." }}],
    max_tokens: 128,
  }}),
}});
if (!res.ok) throw new Error(`HTTP ${{res.status}}: ${{await res.text()}}`);
const data = await res.json();
console.log(data.choices[0].message.content);
'''

_EXAMPLE_CURL = '''# Bash (PRISMGRID_API_KEY must be set)
curl -sS {base}/v1/chat/completions \\
  -H "Authorization: Bearer $PRISMGRID_API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{{"model":"{model}","messages":[{{"role":"user","content":"Say hello in one sentence."}}],"max_tokens":128}}'
'''

_EXAMPLE_CURL_PS = '''# Windows PowerShell (PRISMGRID_API_KEY must be set)
$body = @{{
  model = "{model}"
  messages = @(@{{ role = "user"; content = "Say hello in one sentence." }})
  max_tokens = 128
}} | ConvertTo-Json -Depth 5
Invoke-RestMethod -Uri "{base}/v1/chat/completions" -Method Post `
  -Headers @{{ Authorization = "Bearer $env:PRISMGRID_API_KEY" }} `
  -ContentType "application/json" -Body $body
'''

_EXAMPLE_CLAUDE_CODE = '''# Claude Code via PrismGrid (native Anthropic protocol, Claude-tier token required)
# Base URL has NO /v1 - Claude Code appends /v1/messages itself.

# Bash:
export ANTHROPIC_BASE_URL="{base}"
export ANTHROPIC_AUTH_TOKEN="<your Claude-tier token>"
export ANTHROPIC_MODEL="{model}"
export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
claude

# Windows PowerShell:
$env:ANTHROPIC_BASE_URL = "{base}"
$env:ANTHROPIC_AUTH_TOKEN = "<your Claude-tier token>"
$env:ANTHROPIC_MODEL = "{model}"
$env:CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC = "1"
claude

# Or persist in ~/.claude/settings.json (Windows: %USERPROFILE%\\.claude\\settings.json):
{{
  "env": {{
    "ANTHROPIC_BASE_URL": "{base}",
    "ANTHROPIC_AUTH_TOKEN": "<your Claude-tier token>",
    "ANTHROPIC_MODEL": "{model}",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"
  }}
}}
'''


def cmd_example(args):
    base = get_base(args)
    model = (args.model or "").strip()
    if not model:
        raise SkillError(L("--model 不能为空", "--model must not be empty"))
    client = args.client
    print(L("PrismGrid 示例 — 客户端: %s | 模型: %s" % (client, model),
            "PrismGrid example - client: %s | model: %s" % (client, model)))
    print(L("先注入令牌（不要写进代码或提交到仓库）:", "Set your token first (never hard-code or commit it):"))
    print("  PowerShell: $env:PRISMGRID_API_KEY = Read-Host 'PrismGrid API key' -MaskInput")
    print("  Bash:       read -rs -p 'PrismGrid API key: ' PRISMGRID_API_KEY; export PRISMGRID_API_KEY")
    print()
    if client == "python":
        print(_EXAMPLE_PYTHON.format(base=base, model=model))
        print(L("运行: python example.py（仅标准库）。Claude 模型也可走 Anthropic 原生协议，见 quickstart 仓库。",
                "Run: python example.py (stdlib only). Claude models also work via the native Anthropic protocol - see the quickstart repo."))
    elif client == "node":
        print(_EXAMPLE_NODE.format(base=base, model=model))
        print(L("运行: node example.mjs（Node 18+，无需 npm install）。", "Run: node example.mjs (Node 18+, no npm install needed)."))
    elif client == "curl":
        print(_EXAMPLE_CURL.format(base=base, model=model))
        print()
        print(_EXAMPLE_CURL_PS.format(base=base, model=model))
    elif client == "claude-code":
        if not model.lower().startswith("claude"):
            print("[WARN] " + L("Claude Code 走 Anthropic 原生协议，请选择 claude-* 模型（当前: %s）。" % model,
                               "Claude Code uses the native Anthropic protocol; pick a claude-* model (got: %s)." % model))
        print(_EXAMPLE_CLAUDE_CODE.format(base=base, model=model))
        print(L("注意: settings.json 与备份可能含明文令牌，勿分享/提交。令牌必须是 Claude 分档（轻享/专业/尊享）。",
                "Note: settings.json and its backups may contain a plaintext token - never share or commit them. The token must be a Claude tier (轻享/专业/尊享)."))
    print()
    print(L("验证连通性: python scripts/prismgrid.py doctor --model %s" % model,
            "Verify connectivity: python scripts/prismgrid.py doctor --model %s" % model))
    return 0


def cmd_config(args):
    base = get_base(args)
    client = args.client
    keys_url = DEFAULT_BASE + "/keys"
    title = L("PrismGrid 客户端配置 — %s" % client, "PrismGrid client config - %s" % client)
    print(title)
    print("=" * display_width(title))
    print(L("第 0 步: 在 %s 创建令牌并选择分档（令牌只能调用所选分档内的模型）。" % keys_url,
            "Step 0: create a token at %s and pick a tier (the token can only call models in that tier)." % keys_url))
    print(L("查可用模型: python scripts/prismgrid.py models --tier <分档名>",
            "List models for a tier: python scripts/prismgrid.py models --tier <tier-name>"))
    print()
    lines = []
    if client == "cherry-studio":
        lines = [
            L("1. 设置 → 模型服务 → + 添加自定义提供商，名称如 PrismGrid。", "1. Settings -> Model Services -> + Add a custom provider, e.g. named PrismGrid."),
            L("2. 提供商类型: GPT/国产/Grok/Gemini 选 OpenAI；Claude 分档推荐 Anthropic（缓存透传）。", "2. Provider type: OpenAI for GPT/domestic/Grok/Gemini tiers; Anthropic recommended for Claude tiers (cache passthrough)."),
            L("3. API 密钥: 粘贴你的令牌。", "3. API key: paste your token."),
            L("4. API 地址: OpenAI 类型填 %s（自动拼接 /v1，勿写成 /v1/v1）；Anthropic 类型填 %s；Gemini 类型填 %s/v1beta。" % (base, base, base),
                "4. API address: OpenAI type -> %s (it appends /v1 itself; avoid /v1/v1); Anthropic type -> %s; Gemini type -> %s/v1beta." % (base, base, base)),
            L("5. 点「管理」拉取模型（/v1/models），勾选后点「检查」验证。", "5. Click Manage to fetch models (/v1/models), select yours, then Check to verify."),
        ]
    elif client == "cursor":
        lines = [
            L("1. Settings (Ctrl+, / Cmd+,) → Models。", "1. Settings (Ctrl+, / Cmd+,) -> Models."),
            L("2. 展开 OpenAI API Key，开启 Override OpenAI Base URL，填: %s/v1" % base, "2. Expand OpenAI API Key, enable Override OpenAI Base URL, set: %s/v1" % base),
            L("3. OpenAI API Key: 粘贴对应分档的令牌。", "3. OpenAI API Key: paste the token for your tier."),
            L("4. + Add model 添加分档内的模型 ID（如 gpt-6.2-sol），点 Verify 验证。", "4. + Add model with ids from your tier (e.g. gpt-6.2-sol), then click Verify."),
            L("注意: Tab 补全等内置功能仍依赖 Cursor 订阅；自定义 Key 用于 Chat/Agent。", "Note: built-in features like Tab completion still need a Cursor subscription; the custom key powers Chat/Agent."),
        ]
    elif client == "cline":
        lines = [
            L("方案 A（通用）: API Provider = OpenAI Compatible；Base URL = %s/v1；API Key = 令牌；Model ID = 分档内模型。" % base,
                "Option A (general): API Provider = OpenAI Compatible; Base URL = %s/v1; API Key = your token; Model ID = a model in your tier." % base),
            L("方案 B（Claude 分档推荐）: API Provider = Anthropic；勾选自定义 Base URL = %s（不带 /v1）；填 Anthropic API Key 与 claude-* 模型。" % base,
                "Option B (Claude tiers): API Provider = Anthropic; custom base URL = %s (no /v1); set the Anthropic API key and a claude-* model." % base),
            L("Roo Code 配置相同；可为不同 Mode 绑定不同分档的 Profile。", "Roo Code uses the same settings; different Modes can bind different tier profiles."),
        ]
    elif client == "chatbox":
        lines = [
            L("1. 设置 → 模型提供方: OpenAI API。", "1. Settings -> Model Provider: OpenAI API."),
            L("2. API 域名: %s/v1" % base, "2. API host: %s/v1" % base),
            L("3. API 密钥: 粘贴令牌。", "3. API key: paste your token."),
            L("4. 模型: 选择「自定义」并填写分档内的模型 ID。", "4. Model: choose Custom and enter a model id from your tier."),
        ]
    elif client == "lobechat":
        lines = [
            L("1. 设置 → 语言模型 → OpenAI。", "1. Settings -> Language Model -> OpenAI."),
            L("2. API 代理地址: %s/v1" % base, "2. API proxy address: %s/v1" % base),
            L("3. API Key: 粘贴令牌。", "3. API Key: paste your token."),
            L("4. 模型列表: 拉取或手动填写分档内的模型 ID。", "4. Model list: fetch it or enter ids from your tier manually."),
        ]
    elif client == "dify":
        lines = [
            L("1. 设置 → 模型供应商 → OpenAI-API-compatible。", "1. Settings -> Model Provider -> OpenAI-API-compatible."),
            L("2. API endpoint URL: %s/v1" % base, "2. API endpoint URL: %s/v1" % base),
            L("3. API Key: 粘贴令牌；Model Name: 分档内的模型 ID；模型类型: LLM。", "3. API Key: your token; Model Name: a model id from your tier; model type: LLM."),
            L("4. 按模型填写上下文长度与最大 token 上限（如 128000 / 4096）。", "4. Set context size and max tokens to match the model (e.g. 128000 / 4096)."),
        ]
    elif client == "claude-code":
        lines = [
            L("1. 令牌必须是 Claude 分档（Claude-轻享版 / 专业版 / 尊享版）。", "1. The token must be a Claude tier (Claude-轻享版 / 专业版 / 尊享版)."),
            L("2. 编辑 ~/.claude/settings.json（Windows: %USERPROFILE%\\.claude\\settings.json）:", "2. Edit ~/.claude/settings.json (Windows: %USERPROFILE%\\.claude\\settings.json):"),
            "",
            '{',
            '  "env": {',
            '    "ANTHROPIC_BASE_URL": "%s",' % base,
            '    "ANTHROPIC_AUTH_TOKEN": "<your Claude-tier token>",',
            '    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"',
            '  }',
            '}',
            "",
            L("3. Base URL 不带 /v1（Claude Code 自动请求 /v1/messages）。", "3. The base URL has NO /v1 (Claude Code requests /v1/messages itself)."),
            L("4. 启动 claude；用 /model 选择 claude-* 模型。", "4. Start claude; pick a claude-* model with /model."),
            L("注意: settings.json 及备份含明文令牌，勿分享/提交。", "Note: settings.json and backups contain a plaintext token - never share or commit them."),
        ]
    elif client == "codex":
        lines = [
            L("1. 编辑 ~/.codex/config.toml（Windows: %USERPROFILE%\\.codex\\config.toml）:", "1. Edit ~/.codex/config.toml (Windows: %USERPROFILE%\\.codex\\config.toml):"),
            "",
            'model = "gpt-6.2-sol"',
            'model_provider = "prismgrid"',
            "",
            "[model_providers.prismgrid]",
            'name = "PrismGrid"',
            'base_url = "%s/v1"' % base,
            'env_key = "PRISMGRID_API_KEY"',
            'wire_api = "chat"',
            "",
            L("2. 在终端注入 PRISMGRID_API_KEY（GPT 分档令牌），再运行 codex。", "2. Set PRISMGRID_API_KEY in your terminal (a GPT-tier token), then run codex."),
            L("3. model 可换成你分档内的任意模型 ID。", "3. Replace model with any id available in your tier."),
        ]
    for line in lines:
        print(line)
    print()
    print(L("验证: python scripts/prismgrid.py doctor --model <id>（发送一次最小计费请求）。",
            "Verify: python scripts/prismgrid.py doctor --model <id> (sends one minimal billable request)."))
    print(L("排错: python scripts/prismgrid.py troubleshoot --status <code>",
            "Debug: python scripts/prismgrid.py troubleshoot --status <code>"))
    return 0


_TROUBLE = {
    0: {
        "zh": ("网络/TLS 错误（未收到 HTTP 状态码）", [
            "DNS/代理/防火墙拦截，或 TLS 握手被中断（如 SSL: UNEXPECTED_EOF_WHILE_READING）。",
            "本脚本会自动重试 3 次，Windows 上再自动用 PowerShell Invoke-WebRequest 回退。",
            "仍失败时: 检查代理/VPN；换网络；或用 --offline / --catalog <path> 先看内置快照（数据可能过期）。",
            "doctor 的网络失败不代表令牌无效 —— 先解决连通性再下结论。",
        ]),
        "en": ("Network/TLS error (no HTTP status received)", [
            "DNS/proxy/firewall interference, or an interrupted TLS handshake (e.g. SSL: UNEXPECTED_EOF_WHILE_READING).",
            "This script retries 3 times automatically, then falls back to PowerShell Invoke-WebRequest on Windows.",
            "If it still fails: check proxy/VPN, try another network, or use --offline / --catalog <path> for the bundled snapshot (may be stale).",
            "A network failure in doctor does NOT mean the key is invalid - fix connectivity first.",
        ]),
    },
    400: {
        "zh": ("请求参数错误", [
            "模型 ID 拼写错误或与协议不匹配（用 models --search 核对）。",
            "消息格式不符合协议: OpenAI 用 messages[]，Anthropic 用 messages[] + max_tokens，Gemini 用 contents[]。",
            "「无可用渠道 / no available channel」= 模型不在令牌分档内: 换对应分档令牌或换模型。",
        ]),
        "en": ("Bad request", [
            "Misspelled model id or wrong protocol (check with models --search).",
            "Message shape mismatch: OpenAI uses messages[], Anthropic uses messages[] + max_tokens, Gemini uses contents[].",
            "'no available channel' means the model is not in the token's tier: use a token for the right tier or another model.",
        ]),
    },
    401: {
        "zh": ("鉴权失败（Unauthorized）", [
            "令牌缺失/截断/多空格: 重新完整复制（控制台 /keys 页面）。",
            "请求头错误: OpenAI 兼容协议用 Authorization: Bearer <token>；Anthropic 原生用 x-api-key: <token> + anthropic-version: 2023-06-01；Gemini 原生用 x-goog-api-key。",
            "令牌被禁用或已过期: 在 /keys 检查状态，必要时新建。",
            "Base URL 指向了错误的服务（确认是 https://prismgridapi.com）。",
            "验证: python scripts/prismgrid.py doctor --model <id>",
        ]),
        "en": ("Unauthorized", [
            "Token missing/truncated/whitespace: re-copy it fully from the console (/keys).",
            "Wrong auth header: OpenAI-compatible uses Authorization: Bearer <token>; native Anthropic uses x-api-key: <token> + anthropic-version: 2023-06-01; native Gemini uses x-goog-api-key.",
            "Token disabled or expired: check its status at /keys and recreate if needed.",
            "Base URL points at the wrong service (it must be https://prismgridapi.com).",
            "Verify: python scripts/prismgrid.py doctor --model <id>",
        ]),
    },
    403: {
        "zh": ("权限不足 / 额度问题（Forbidden）", [
            "账户余额不足或令牌额度上限用尽: 充值或调高令牌额度。",
            "令牌被禁用；或模型不在令牌分档内（部分线路返回 403）。",
            "IP 限制/风控: 检查控制台安全设置。",
        ]),
        "en": ("Forbidden / quota", [
            "Account balance empty or the token's quota limit reached: top up or raise the token quota.",
            "Token disabled, or the model is outside the token's tier (some routes return 403).",
            "IP restriction / risk control: check console security settings.",
        ]),
    },
    404: {
        "zh": ("路径或模型不存在（Not Found）", [
            "Base URL 拼接错误: OpenAI 兼容 = https://prismgridapi.com/v1（客户端再拼 /chat/completions）；出现 /v1/v1 说明多填了 /v1。",
            "Anthropic 原生 Base URL = https://prismgridapi.com（不带 /v1，客户端自动拼 /v1/messages）。",
            "Gemini 原生路径 = /v1beta/models/<model>:generateContent。",
            "模型 ID 不存在或已下线: 用 models --search 核对实时目录。",
        ]),
        "en": ("Not Found", [
            "Base URL mismatch: OpenAI-compatible = https://prismgridapi.com/v1 (the client appends /chat/completions); /v1/v1 means you added /v1 twice.",
            "Native Anthropic base URL = https://prismgridapi.com (no /v1; the client appends /v1/messages).",
            "Native Gemini path = /v1beta/models/<model>:generateContent.",
            "Model id does not exist or was retired: check the live catalog with models --search.",
        ]),
    },
    408: {
        "zh": ("请求超时", [
            "长上下文/深度思考模型耗时较长: 增大客户端超时（如 120s）。",
            "网络不稳定: 重试；或换 GPT-高速版 / GPT-专线版 等低延迟分档。",
        ]),
        "en": ("Request timeout", [
            "Long-context / reasoning models take longer: raise the client timeout (e.g. 120s).",
            "Unstable network: retry, or switch to a low-latency tier such as GPT-高速版 / GPT-专线版.",
        ]),
    },
    429: {
        "zh": ("限流 / 上游繁忙（Too Many Requests）", [
            "触发令牌或线路 RPM/TPM 限制: 降低并发，指数退避重试。",
            "上游模型服务繁忙: 稍后重试；脚本已内置自动重试。",
            "高频 Agent 场景: 选 GPT-高速版 / GPT-专线版 等高并发分档，或多分档令牌分流。",
        ]),
        "en": ("Too Many Requests", [
            "Token or route RPM/TPM limit hit: lower concurrency and retry with exponential backoff.",
            "Upstream model service busy: retry later; this script already retries automatically.",
            "High-frequency agent workloads: pick a high-throughput tier (GPT-高速版 / GPT-专线版) or spread load across tier tokens.",
        ]),
    },
    500: {
        "zh": ("服务端内部错误", [
            "多为上游渠道异常: 稍后重试；持续失败换同分档其他模型。",
            "查看控制台「日志」页定位具体请求；必要时联系支持。",
        ]),
        "en": ("Internal server error", [
            "Usually an upstream channel issue: retry later; if persistent, try another model in the same tier.",
            "Inspect the console Logs page for the exact request; contact support if needed.",
        ]),
    },
    502: {
        "zh": ("网关错误（Bad Gateway）", [
            "上游渠道暂时不可用: 自动重试通常可恢复。",
            "持续出现: 换模型或换分档线路，并查看控制台日志。",
        ]),
        "en": ("Bad Gateway", [
            "Upstream channel temporarily unavailable: automatic retries usually recover.",
            "If persistent: switch model or tier route and check console logs.",
        ]),
    },
    503: {
        "zh": ("服务不可用 / 无可用渠道", [
            "「当前分组下无可用渠道」: 模型不在令牌分档内 —— 用 models --tier <分档> 核对，或新建对应分档令牌。",
            "线路维护或过载: 稍后重试。",
        ]),
        "en": ("Service Unavailable / no available channel", [
            "'no available channel for this group': the model is not in the token's tier - check with models --tier <tier> or create a token for the right tier.",
            "Route maintenance or overload: retry later.",
        ]),
    },
    504: {
        "zh": ("网关超时", [
            "上游响应过慢: 增大超时并重试；长任务考虑流式输出。",
            "高峰期换高速/专线分档。",
        ]),
        "en": ("Gateway Timeout", [
            "Upstream too slow: raise the timeout and retry; consider streaming for long tasks.",
            "At peak hours switch to a fast/dedicated tier.",
        ]),
    },
}


def cmd_troubleshoot(args):
    status = args.status
    entry = _TROUBLE.get(status)
    if entry is None:
        print(L("HTTP %s: 没有专门的条目。通用建议:" % status, "HTTP %s: no specific entry. General advice:" % status))
        items = [
            L("用 doctor --model <id> 复现并查看完整诊断。", "Reproduce with doctor --model <id> for a full diagnosis."),
            L("核对 Base URL、协议与模型 ID（models --search）。", "Check base URL, protocol and model id (models --search)."),
            L("查看控制台「日志」页的逐条请求记录。", "Inspect per-request records on the console Logs page."),
        ]
    else:
        title, items = entry[LANG]
        print("HTTP %s - %s" % (status, title))
    msg = getattr(args, "message", None)
    if msg:
        print()
        print(L("错误消息: %s" % msg, "Error message: %s" % msg))
        if is_channel_error(msg):
            items = list(items) + [L("检测到分档不匹配: 令牌只能调用其绑定分档内的模型。运行 models --tier <你的分档>，或在 /keys 新建对应分档令牌。",
                                     "Tier mismatch detected: a token can only call models in its bound tier. Run models --tier <your-tier> or create a token for the right tier at /keys.")]
    print()
    for i, item in enumerate(items, 1):
        print("%d. %s" % (i, item))
    print()
    print(L("常用命令: models --search <关键词> | compare <A> <B> | doctor --model <id> | config --client <客户端>",
            "Useful commands: models --search <text> | compare <A> <B> | doctor --model <id> | config --client <client>"))
    print(L("控制台: %s/keys（令牌） %s/pricing（实时价格） %s/docs（文档）" % (DEFAULT_BASE, DEFAULT_BASE, DEFAULT_BASE),
            "Console: %s/keys (tokens) %s/pricing (live prices) %s/docs (docs)" % (DEFAULT_BASE, DEFAULT_BASE, DEFAULT_BASE)))
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--lang", choices=["zh", "en"], default=argparse.SUPPRESS,
                        help="output language (default: en)")
    common.add_argument("--base-url", default=argparse.SUPPRESS,
                        help="gateway base URL (default: PRISMGRID_BASE_URL or " + DEFAULT_BASE + ")")
    common.add_argument("--timeout", type=float, default=argparse.SUPPRESS,
                        help="per-request timeout seconds (default: 30)")
    common.add_argument("--catalog", default=argparse.SUPPRESS,
                        help="use a local catalog JSON file instead of the live API")
    common.add_argument("--offline", action="store_true", default=argparse.SUPPRESS,
                        help="use the bundled snapshot (assets/catalog-snapshot.json, captured " + SNAPSHOT_DATE + ")")

    parser = argparse.ArgumentParser(
        prog="prismgrid.py", parents=[common],
        description="PrismGrid gateway helper for agents: live catalog, price comparison, key doctor, client configs, troubleshooting. Stdlib only.")
    parser.add_argument("--version", action="version", version="prismgrid-skill " + VERSION)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("models", parents=[common], help="list the public model catalog (no auth needed)")
    p.add_argument("--limit", type=int, default=20, help="max rows (0 = all, default: 20)")
    p.add_argument("--search", help="filter by substring of the model id")
    p.add_argument("--tier", help="filter by tier name (enable_groups), e.g. GPT-标准版")
    p.set_defaults(func=cmd_models)

    p = sub.add_parser("compare", parents=[common], help="compare two models side by side")
    p.add_argument("a", help="first model id")
    p.add_argument("b", help="second model id")
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("doctor", parents=[common], help="verify PRISMGRID_API_KEY with a real minimal request")
    p.add_argument("--model", required=True, help="model id to test")
    p.add_argument("--protocol", choices=["openai", "anthropic", "gemini"], default="openai",
                   help="protocol for the test call (default: openai)")
    p.add_argument("--api-key", default=None,
                   help="token override; prefer the PRISMGRID_API_KEY env var (argv is visible to other processes)")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("example", parents=[common], help="print a ready-to-run client snippet")
    p.add_argument("--client", required=True, choices=["python", "node", "curl", "claude-code"])
    p.add_argument("--model", required=True, help="model id to embed in the snippet")
    p.set_defaults(func=cmd_example)

    p = sub.add_parser("config", parents=[common], help="print setup values for a client")
    p.add_argument("--client", required=True,
                   choices=["cherry-studio", "cursor", "cline", "chatbox", "lobechat", "dify", "claude-code", "codex"])
    p.set_defaults(func=cmd_config)

    p = sub.add_parser("troubleshoot", parents=[common], help="explain an HTTP status (offline knowledge base)")
    p.add_argument("--status", required=True, type=int, help="HTTP status code (0 = network/TLS error)")
    p.add_argument("--message", help="optional error message text for extra hints")
    p.set_defaults(func=cmd_troubleshoot)
    return parser


def main(argv=None):
    _force_utf8_streams()
    parser = build_parser()
    args = parser.parse_args(argv)
    global LANG
    LANG = getattr(args, "lang", None) or "en"
    if not hasattr(args, "timeout"):
        args.timeout = 30.0
    if args.timeout <= 0:
        print("error: --timeout must be > 0", file=sys.stderr)
        return 2
    key = get_key(args)
    try:
        return args.func(args) or 0
    except SkillError as exc:
        print("error: " + redact(str(exc), key), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as exc:
        if os.environ.get("PRISMGRID_DEBUG"):
            raise
        print("error: unexpected %s: %s" % (type(exc).__name__, redact(str(exc), key)), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
