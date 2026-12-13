"""Normalized read-only schema, telemetry usage indexing, and cost estimation."""

from __future__ import annotations

from collections import Counter, OrderedDict
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any

VALID_STATES = frozenset(
    {"running", "done", "killed", "error", "interrupted", "stale", "waiting", "queued"}
)

VALID_LINK_KINDS = frozenset({"thread", "resume", "session", "transcript"})

_UUID_RE = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.IGNORECASE,
)

_CLAUDE_SUBAGENT_FILE_RE = re.compile(r"^(agent-[A-Za-z0-9_-]+)\.jsonl$", re.IGNORECASE)
_USAGE_CACHE_SCAN_RE = re.compile(r"^usage-scan-cache-v(\d+)\.json$")

_EFFORT_SUFFIX_RE = re.compile(
    r"-(?:low|medium|high|xhigh|max|ultra|ultrathink|fast|build)$",
    re.IGNORECASE,
)
_EFFORT_MODEL_SUFFIX_RE = re.compile(
    r"-(low|medium|high|xhigh|max|ultra|ultrathink)$",
    re.IGNORECASE,
)
_NON_EFFORT_MODEL_SUFFIX_RE = re.compile(
    r"codex-max$",
    re.IGNORECASE,
)
_BRIEF_SECRET_TOKEN_RE = re.compile(
    r"(?:\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{12,}\b"
    r"|\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{12,}\b"
    r"|\bAIza[0-9A-Za-z_-]{20,}\b"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\bxox[baprs]-[A-Za-z0-9-]{12,}\b"
    r"|\bBearer\s+[A-Za-z0-9._~+/=-]{16,})"
)
_BRIEF_SECRET_ASSIGN_RE = re.compile(
    r"(\b[A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD)\s*=\s*)([^\s'\"`]+|\"[^\"]*\"|'[^']*')",
    re.IGNORECASE,
)
_VALID_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
_EFFORT_ALIAS_MAP: dict[str, str] = {
    "med": "medium",
    "minimal": "low",
    "ultra": "max",
    "ultrathink": "max",
    "extra_high": "xhigh",
    "extra-high": "xhigh",
}
_EFFORT_OPTION_KEYS = frozenset(
    {"reasoningeffort", "effort", "thought_level", "thinkinglevel", "reasoning_effort"}
)

_MODEL_COST_ALIASES: dict[str, str] = {
    "gemini-pro-orchestrator-neon": "gemini-4-neon",
}

_RATES_FILE_CACHE_MAX = 8
_USAGE_FILE_CACHE_MAX = 8
_CLAUDE_JSONL_INDEX_CACHE_MAX = 16
_CLAUDE_JSONL_USAGE_CACHE_MAX = 256
_LOOKUP_CACHE_MAX = 2048
_RATES_CACHE_LOCK = threading.Lock()
_USAGE_CACHE_LOCK = threading.Lock()
_CLAUDE_CACHE_LOCK = threading.RLock()

_RATES_FILE_CACHE: OrderedDict[
    str,
    tuple[tuple[int, int], dict[str, tuple[float, float, float | None, float | None, float | None]]],
] = OrderedDict()
_USAGE_FILE_CACHE: OrderedDict[
    str,
    tuple[
        tuple[int, int],
        dict[str, tuple[int, int, int, int, int, int, str | None, float | None, int | None]],
    ],
] = OrderedDict()
_USAGE_PATH_CACHE: tuple[float, str, Path] | None = None
_CLAUDE_JSONL_INDEX_CACHE: OrderedDict[
    str, tuple[tuple[tuple[str, tuple[int, int, int] | None], ...], dict[str, Path]]
] = OrderedDict()
_CLAUDE_JSONL_USAGE_CACHE: OrderedDict[str, tuple[tuple[int, int], dict[str, Any]]] = OrderedDict()

REPO_RATES_OVERRIDE_PATH = Path(__file__).resolve().parent / "rates_override.json"

_DOC_OPEN_RE = re.compile(r'"document"\s*:\s*\{')
_JSON_SCAN_RE = re.compile(r'"(?:\\.|[^"\\])*"|\{|\}')
_JSON_CHUNK_SCAN_RE = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|\{|\}|"')
_JSON_STRING_RE = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"')
_USAGE_TOK_RE = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|\{|\}|\[|\]|:|,|"')
_NUM_AFTER_COLON_RE = re.compile(r"\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)")
_TARGET_RATE_TOKENS = frozenset(
    {
        '"input_cost_per_token"',
        '"output_cost_per_token"',
        '"cache_read_input_token_cost"',
        '"cache_creation_input_token_cost"',
        '"cache_creation_input_token_cost_above_1hr"',
    }
)
_STREAM_RATES_MIN_BYTES = 262_144
_STREAM_USAGE_MIN_BYTES = 131_072
_STREAM_CHUNK_CHARS = 65_536


def default_t3_userdata_dir() -> Path:
    """Resolve T3 userdata directory across env override, Linux, and macOS paths."""
    env_dir = os.environ.get("T3_USERDATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    home = Path.home()
    linux_path = home / ".t3" / "userdata"
    if linux_path.is_dir():
        return linux_path
    macos_path = home / "Library" / "Application Support" / "T3 Code" / "userdata"
    if macos_path.is_dir():
        return macos_path
    if sys.platform == "darwin" and macos_path.parent.is_dir():
        return macos_path
    return linux_path


def _safe_nonneg_int(val: Any) -> int | None:
    """Parse a non-negative integer counter, returning None on malformed non-numeric values."""
    if val is None:
        return 0
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return max(0, val)
    if isinstance(val, float):
        if not math.isfinite(val):
            return None
        return max(0, int(val))
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return 0
        try:
            return max(0, int(s))
        except ValueError:
            return None
    return None


def _file_sig(path: Path) -> tuple[str, int | None, int | None]:
    try:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(path), None, None)


def _extract_rate_tuple(
    val: Any,
) -> tuple[float, float, float | None, float | None, float | None] | None:
    if not isinstance(val, dict):
        return None
    try:
        in_rate = float(val.get("input_cost_per_token") or 0.0)
        out_rate = float(val.get("output_cost_per_token") or 0.0)
    except (TypeError, ValueError):
        return None
    if in_rate == 0.0 and out_rate == 0.0:
        return None
    cr_raw = val.get("cache_read_input_token_cost")
    cw_raw = val.get("cache_creation_input_token_cost")
    cw1h_raw = val.get("cache_creation_input_token_cost_above_1hr")
    cr_rate = float(cr_raw) if isinstance(cr_raw, (int, float)) else None
    cw_rate = float(cw_raw) if isinstance(cw_raw, (int, float)) else None
    cw1h_rate = float(cw1h_raw) if isinstance(cw1h_raw, (int, float)) else None
    return (in_rate, out_rate, cr_rate, cw_rate, cw1h_rate)


def _parse_override_file(
    path: Path,
) -> dict[str, tuple[float, float, float | None, float | None, float | None]]:
    """Parse a rates_override.json file into compact lowercase rate tuples."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    mapping = raw.get("models")
    if not isinstance(mapping, dict):
        mapping = raw.get("document")
    if not isinstance(mapping, dict):
        mapping = raw
    out: dict[str, tuple[float, float, float | None, float | None, float | None]] = {}
    for key, val in mapping.items():
        k_str = str(key).strip().lower()
        if not k_str or k_str.startswith("_"):
            continue
        tup = _extract_rate_tuple(val)
        if tup is not None:
            out[k_str] = tup
    return out


def _parse_compact_rates_streaming(
    text: str,
) -> dict[str, tuple[float, float, float | None, float | None, float | None]]:
    """Parse large LiteLLM rates JSON with low peak memory (no 7k temporary dict allocation)."""
    m_doc = _DOC_OPEN_RE.search(text)
    if m_doc:
        scan_start = m_doc.end()
    else:
        brace_idx = text.find("{")
        if brace_idx == -1:
            return {}
        scan_start = brace_idx + 1
    compact: dict[str, tuple[float, float, float | None, float | None, float | None]] = {}
    intern_tup: dict[
        tuple[float, float, float | None, float | None, float | None],
        tuple[float, float, float | None, float | None, float | None],
    ] = {}
    depth = 1
    current_key: str | None = None
    in_rate = 0.0
    out_rate = 0.0
    cr_rate: float | None = None
    cw_rate: float | None = None
    cw1h_rate: float | None = None
    text_len = len(text)

    for m in _JSON_SCAN_RE.finditer(text, scan_start):
        tok = m.group(0)
        if tok == "{":
            if depth == 1:
                in_rate = 0.0
                out_rate = 0.0
                cr_rate = None
                cw_rate = None
                cw1h_rate = None
            depth += 1
        elif tok == "}":
            depth -= 1
            if depth == 1 and current_key is not None:
                if in_rate != 0.0 or out_rate != 0.0:
                    tup = (in_rate, out_rate, cr_rate, cw_rate, cw1h_rate)
                    compact[current_key.lower()] = intern_tup.setdefault(tup, tup)
                current_key = None
            elif depth <= 0:
                break
        elif depth == 1:
            j = m.end()
            while j < text_len and text[j] in " \t\r\n":
                j += 1
            if j < text_len and text[j] == ":":
                current_key = json.loads(tok) if "\\" in tok else tok[1:-1]
        elif depth == 2 and tok in _TARGET_RATE_TOKENS:
            j = m.end()
            while j < text_len and text[j] in " \t\r\n":
                j += 1
            if j < text_len and text[j] == ":":
                m_num = _NUM_AFTER_COLON_RE.match(text, j + 1)
                if m_num:
                    val = float(m_num.group(1))
                    if tok == '"input_cost_per_token"':
                        in_rate = val
                    elif tok == '"output_cost_per_token"':
                        out_rate = val
                    elif tok == '"cache_read_input_token_cost"':
                        cr_rate = val
                    elif tok == '"cache_creation_input_token_cost"':
                        cw_rate = val
                    elif tok == '"cache_creation_input_token_cost_above_1hr"':
                        cw1h_rate = val

    return compact


def _parse_compact_rates_file(
    path: Path,
) -> dict[str, tuple[float, float, float | None, float | None, float | None]]:
    """Stream-parse large LiteLLM rates JSON in 64KB chunks with zero whole-file string peak."""
    compact: dict[str, tuple[float, float, float | None, float | None, float | None]] = {}
    intern_tup: dict[
        tuple[float, float, float | None, float | None, float | None],
        tuple[float, float, float | None, float | None, float | None],
    ] = {}
    with open(path, "r", encoding="utf-8") as fh:
        buf = fh.read(_STREAM_CHUNK_CHARS)
        eof = len(buf) < _STREAM_CHUNK_CHARS
        m_doc = _DOC_OPEN_RE.search(buf)
        if m_doc:
            pos = m_doc.end()
        else:
            brace_idx = buf.find("{")
            if brace_idx == -1:
                return {}
            pos = brace_idx + 1

        depth = 1
        current_key: str | None = None
        in_rate = 0.0
        out_rate = 0.0
        cr_rate: float | None = None
        cw_rate: float | None = None
        cw1h_rate: float | None = None

        while depth > 0:
            need_refill = False
            buf_len = len(buf)
            for m in _JSON_CHUNK_SCAN_RE.finditer(buf, pos):
                tok = m.group(0)
                if tok == '"':
                    if eof:
                        depth = 0
                        break
                    buf = buf[m.start() :]
                    while True:
                        more = fh.read(_STREAM_CHUNK_CHARS)
                        if not more:
                            eof = True
                            break
                        buf += more
                        if _JSON_STRING_RE.match(buf) is not None:
                            break
                    pos = 0
                    need_refill = True
                    break

                if not eof and (buf_len - m.end()) < 256:
                    buf = buf[m.start() :]
                    more = fh.read(_STREAM_CHUNK_CHARS)
                    if not more:
                        eof = True
                    else:
                        buf += more
                    pos = 0
                    need_refill = True
                    break

                if tok == "{":
                    if depth == 1:
                        in_rate = 0.0
                        out_rate = 0.0
                        cr_rate = None
                        cw_rate = None
                        cw1h_rate = None
                    depth += 1
                elif tok == "}":
                    depth -= 1
                    if depth == 1 and current_key is not None:
                        if in_rate != 0.0 or out_rate != 0.0:
                            tup = (in_rate, out_rate, cr_rate, cw_rate, cw1h_rate)
                            compact[current_key.lower()] = intern_tup.setdefault(tup, tup)
                        current_key = None
                    elif depth <= 0:
                        break
                elif depth == 1:
                    j = m.end()
                    while j < buf_len and buf[j] in " \t\r\n":
                        j += 1
                    if j < buf_len and buf[j] == ":":
                        current_key = json.loads(tok) if "\\" in tok else tok[1:-1]
                elif depth == 2 and tok in _TARGET_RATE_TOKENS:
                    j = m.end()
                    while j < buf_len and buf[j] in " \t\r\n":
                        j += 1
                    if j < buf_len and buf[j] == ":":
                        m_num = _NUM_AFTER_COLON_RE.match(buf, j + 1)
                        if m_num:
                            val = float(m_num.group(1))
                            if tok == '"input_cost_per_token"':
                                in_rate = val
                            elif tok == '"output_cost_per_token"':
                                out_rate = val
                            elif tok == '"cache_read_input_token_cost"':
                                cr_rate = val
                            elif tok == '"cache_creation_input_token_cost"':
                                cw_rate = val
                            elif tok == '"cache_creation_input_token_cost_above_1hr"':
                                cw1h_rate = val

            if need_refill:
                continue
            if depth <= 0 or eof:
                break
            more = fh.read(_STREAM_CHUNK_CHARS)
            if not more:
                break
            buf = more
            pos = 0

    return compact


def normalize_lab(model: str | None, provider: str | None = None) -> str:
    """Map raw model or provider strings into canonical board lab identifiers."""
    m = (model or "").strip().lower()
    p = (provider or "").strip().lower()
    combined = f"{m} {p}".strip()

    if any(k in combined for k in ("gemini", "agy", "antigravity", "google")):
        return "google"
    if any(k in combined for k in ("claude", "anthropic")):
        return "anthropic"
    if any(k in combined for k in ("gpt", "codex", "openai")) or re.search(
        r"\bo[134](?:-|$)", m
    ):
        return "openai"
    if any(k in combined for k in ("grok", "xai")):
        return "xai"
    if p in ("t3", "t3-code") or m in ("t3", "t3-root"):
        return "t3"
    return "other"


def normalize_state(raw: str | None) -> str:
    """Normalize harness-specific states into the canonical 8-state enum."""
    s = (raw or "").strip().lower()
    if s in VALID_STATES:
        return s
    mapping = {
        "live": "running",
        "working": "running",
        "active": "running",
        "starting": "running",
        "preparing": "running",
        "completed": "done",
        "complete": "done",
        "success": "done",
        "succeeded": "done",
        "settled": "done",
        "idle": "done",
        "failed": "error",
        "cancelled": "interrupted",
        "canceled": "interrupted",
        "aborted": "interrupted",
        "timed_out": "error",
        "timeout": "error",
        "pending": "queued",
        "waiting_for_children": "running",
        "waiting_for_user": "waiting",
        "approval_required": "waiting",
    }
    return mapping.get(s, "done")


def parse_iso_ts(value: str | int | float | None) -> float | None:
    """Parse ISO-8601 UTC strings, local wall-clock strings, or epoch numbers to epoch seconds."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if not math.isfinite(v):
            return None
        # Heuristic: values > 1e11 are epoch milliseconds.
        return v / 1000.0 if v > 1e11 else v
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if dt.tzinfo is None:
        # Assume local wall-clock when timezone offset is absent (e.g. board.jsonl).
        dt = dt.astimezone()
    return dt.timestamp()


def to_iso_utc(ts: float | None) -> str | None:
    """Format epoch seconds as ISO-8601 UTC string."""
    if ts is None:
        return None
    return (
        datetime.fromtimestamp(ts, tz=timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def normalize_effort(raw: Any) -> str | None:
    """Normalize reasoning effort values into canonical {low, medium, high, xhigh, max} or None."""
    if not isinstance(raw, str):
        return None
    s = raw.strip().lower()
    if not s:
        return None
    s = _EFFORT_ALIAS_MAP.get(s, s)
    return s if s in _VALID_EFFORTS else None


def extract_effort_from_options(options_raw: Any) -> str | None:
    """Extract normalized reasoning effort from T3 modelSelection.options list or dict."""
    opts = options_raw
    if isinstance(opts, str):
        s = opts.strip()
        if not s:
            return None
        try:
            opts = json.loads(s)
        except ValueError:
            return None
    if isinstance(opts, list):
        for item in opts:
            if not isinstance(item, dict):
                continue
            oid = str(item.get("id") or item.get("name") or "").strip().lower()
            if oid in _EFFORT_OPTION_KEYS:
                eff = normalize_effort(item.get("value"))
                if eff is not None:
                    return eff
        return None
    if isinstance(opts, dict):
        for k, v in opts.items():
            if str(k).strip().lower() in _EFFORT_OPTION_KEYS:
                eff = normalize_effort(v)
                if eff is not None:
                    return eff
    return None


def extract_effort_from_model(model: str | None) -> str | None:
    """Extract effort suffix encoded inside a model slug (e.g. gemini-4-neon-high -> high)."""
    if not isinstance(model, str):
        return None
    slug = model.strip()
    if not slug or _NON_EFFORT_MODEL_SUFFIX_RE.search(slug):
        return None
    m = _EFFORT_MODEL_SUFFIX_RE.search(slug)
    if not m:
        return None
    return normalize_effort(m.group(1))


def resolve_effort(
    config_effort: Any = None,
    *,
    model: str | None = None,
    options_raw: Any = None,
) -> tuple[str | None, str]:
    """Resolve (effort, effortSource) strictly from config, modelSelection options, or model suffix."""
    eff = normalize_effort(config_effort)
    if eff is not None:
        return eff, "config"
    eff = extract_effort_from_options(options_raw)
    if eff is not None:
        return eff, "config"
    eff = extract_effort_from_model(model)
    if eff is not None:
        return eff, "model_suffix"
    return None, "unavailable"


def bound_brief(text: Any, limit: int = 300) -> str | None:
    """Return a whitespace-normalized, secret-scrubbed brief bounded to at most `limit` chars."""
    if not isinstance(text, str):
        return None
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return None
    cleaned = _BRIEF_SECRET_ASSIGN_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _BRIEF_SECRET_TOKEN_RE.sub("[REDACTED]", cleaned)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


def classify_agent_span(
    started_at: Any,
    ended_at: Any,
    dur_s: Any,
    state: str | None,
    last_activity_at: Any = None,
) -> tuple[str, bool]:
    """Classify an agent's timing span as (spanQuality, spanInferred)."""
    norm_state = normalize_state(state)
    t0 = parse_iso_ts(started_at)
    has_start = t0 is not None
    has_end = parse_iso_ts(ended_at) is not None
    last_act_ts = parse_iso_ts(last_activity_at)
    has_dur = (
        isinstance(dur_s, (int, float))
        and not isinstance(dur_s, bool)
        and math.isfinite(float(dur_s))
        and float(dur_s) >= 0.0
    )
    if has_start and has_end:
        return "measured", False
    if has_start and norm_state in ("running", "waiting", "queued"):
        return "open_live", False
    if has_start and norm_state == "stale":
        if last_act_ts is not None and t0 is not None and last_act_ts >= t0:
            return "start_only", True
        return "start_only", True
    if has_start and has_dur:
        return "measured", False
    if has_start:
        return "start_only", True
    if has_end and has_dur:
        return "inferred", True
    return "none", True


def build_agent_telemetry_quality(
    agent: dict[str, Any],
    *,
    harness: str = "",
    timeline_segments: str | None = None,
    usage_series: str | None = None,
    tokens_estimated: bool = False,
) -> dict[str, str]:
    """Build explicit per-channel telemetryQuality contract for an Agent."""
    tok = agent.get("tokens")
    if tok is not None:
        tok_q = "estimated" if tokens_estimated else "measured"
    else:
        tok_q = "unavailable"

    cc = agent.get("costClass")
    if cc not in ("measured", "priced", "none"):
        if agent.get("costUsd") is None:
            cc = "none"
        elif agent.get("costEstimated") is False:
            cc = "measured"
        else:
            cc = "priced"
    cost_q = "measured" if cc == "measured" else ("estimated" if cc == "priced" else "unavailable")

    sq = agent.get("spanQuality")
    if sq not in ("measured", "open_live", "start_only", "inferred", "none"):
        sq, _ = classify_agent_span(
            agent.get("startedAt"),
            agent.get("endedAt"),
            agent.get("durS"),
            agent.get("state"),
            agent.get("lastActivityAt"),
        )
    timing_q = (
        "measured"
        if sq in ("measured", "open_live")
        else ("estimated" if sq in ("start_only", "inferred") else "unavailable")
    )

    esrc = agent.get("effortSource")
    reason_q = (
        "measured"
        if esrc == "config"
        else ("estimated" if esrc == "model_suffix" else "unavailable")
    )

    h = (harness or "").strip().lower()
    if timeline_segments is not None:
        seg_q = timeline_segments
    elif sq == "none":
        seg_q = "unavailable"
    elif h in ("t3", "grok"):
        seg_q = "measured"
    elif h in ("agy", "claude"):
        seg_q = "derived"
    else:
        seg_q = "coarse_only"

    if usage_series is not None:
        us_q = usage_series
    elif h in ("t3", "agy", "claude"):
        us_q = "measured" if tok is not None else "unavailable"
    else:
        us_q = "spread_estimated" if (tok is not None or agent.get("costUsd") is not None) else "unavailable"

    return {
        "tokens": tok_q,
        "cost": cost_q,
        "timing": timing_q,
        "reasoning": reason_q,
        "timelineSegments": seg_q,
        "usageSeries": us_q,
    }


def build_flow_telemetry_quality(flow: dict[str, Any]) -> dict[str, str]:
    """Aggregate per-agent telemetryQuality cleanly onto the Flow level."""
    harness = str(flow.get("harness") or "")
    agents = [a for a in (flow.get("agents") or ()) if isinstance(a, dict)]
    if not agents:
        return {
            "tokens": "unavailable",
            "cost": "unavailable",
            "timing": "unavailable",
            "reasoning": "unavailable",
            "timelineSegments": "unavailable",
            "usageSeries": "unavailable",
        }
    per_agent = [
        a.get("telemetryQuality")
        if isinstance(a.get("telemetryQuality"), dict)
        else build_agent_telemetry_quality(a, harness=harness)
        for a in agents
    ]

    def _agg_basic(key: str) -> str:
        vals = {q.get(key) for q in per_agent if q.get(key) and q.get(key) != "unavailable"}
        if not vals:
            return "unavailable"
        if vals == {"measured"}:
            return "measured"
        return "estimated"

    seg_vals = {
        q.get("timelineSegments")
        for q in per_agent
        if q.get("timelineSegments") and q.get("timelineSegments") != "unavailable"
    }
    if not seg_vals:
        seg_out = "unavailable"
    elif "measured" in seg_vals:
        seg_out = "measured"
    elif "derived" in seg_vals:
        seg_out = "derived"
    else:
        seg_out = "coarse_only"

    us_vals = {
        q.get("usageSeries")
        for q in per_agent
        if q.get("usageSeries") and q.get("usageSeries") != "unavailable"
    }
    if not us_vals:
        us_out = "unavailable"
    elif us_vals == {"measured"}:
        us_out = "measured"
    else:
        us_out = "spread_estimated"

    return {
        "tokens": _agg_basic("tokens"),
        "cost": _agg_basic("cost"),
        "timing": _agg_basic("timing"),
        "reasoning": _agg_basic("reasoning"),
        "timelineSegments": seg_out,
        "usageSeries": us_out,
    }


def union_duration(intervals: list[tuple[float, float]]) -> float:
    """Compute exact union duration in seconds over a list of [start, end] intervals."""
    if not intervals:
        return 0.0
    valid = [(float(a), float(b)) for a, b in intervals if b > a]
    if not valid:
        return 0.0
    valid.sort()
    total = 0.0
    lo, hi = valid[0]
    for a, b in valid[1:]:
        if a <= hi:
            if b > hi:
                hi = b
        else:
            total += hi - lo
            lo, hi = a, b
    return total + (hi - lo)


def _agent_verified_session_keys(agent: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for lk in agent.get("links") or ():
        if not isinstance(lk, dict):
            continue
        if lk.get("kind") in ("session", "resume"):
            sid = lk.get("id")
            if isinstance(sid, str) and sid.strip():
                out.append(sid.strip())
    return out


def _agent_rollup_interval(
    agent: dict[str, Any],
    now: float,
) -> tuple[tuple[float, float] | None, tuple[float, float] | None, str, bool]:
    """Return (active_interval, span_interval, span_quality, span_inferred) without inventing 1s stubs."""
    t0 = parse_iso_ts(agent.get("startedAt"))
    end_ts = parse_iso_ts(agent.get("endedAt"))
    last_act_ts = parse_iso_ts(agent.get("lastActivityAt"))
    d_raw = agent.get("durS")
    d = (
        float(d_raw)
        if isinstance(d_raw, (int, float))
        and not isinstance(d_raw, bool)
        and math.isfinite(float(d_raw))
        and float(d_raw) >= 0.0
        else None
    )
    state = normalize_state(agent.get("state"))

    if t0 is not None and end_ts is not None:
        raw_span = max(0.0, end_ts - t0)
        if d is not None:
            if d <= raw_span + 1e-6:
                lo = max(t0, end_ts - d) if end_ts >= t0 else t0
                active_iv = (lo, lo + d)
                span_iv = (t0, max(end_ts, lo + d))
            else:
                active_iv = (t0, t0 + d)
                span_iv = (t0, max(end_ts, t0 + d))
        else:
            hi = max(t0, end_ts)
            active_iv = (t0, hi)
            span_iv = (t0, hi)
        return active_iv, span_iv, "measured", False

    if t0 is not None and state in ("running", "waiting", "queued"):
        hi = max(t0, now)
        iv = (t0, hi)
        return iv, iv, "open_live", False

    if t0 is not None and state == "stale":
        if last_act_ts is not None and last_act_ts >= t0:
            iv = (t0, last_act_ts)
            return iv, iv, "start_only", True
        return None, None, "start_only", True

    if t0 is not None and d is not None:
        iv = (t0, t0 + d)
        return iv, iv, "measured", False

    if t0 is not None and last_act_ts is not None and last_act_ts >= t0:
        iv = (t0, last_act_ts)
        return iv, iv, "start_only", True

    if t0 is None and end_ts is not None and d is not None:
        iv = (end_ts - d, end_ts)
        return iv, iv, "inferred", True

    if t0 is not None:
        return None, None, "start_only", True

    return None, None, "none", True


def _rollup_tool_calls(agent: dict[str, Any]) -> int:
    total = 0
    for item in agent.get("trace") or ():
        if (
            isinstance(item, (list, tuple))
            and len(item) >= 2
            and isinstance(item[1], (int, float))
            and not isinstance(item[1], bool)
        ):
            total += max(0, int(item[1]))
    return total


def compute_flow_rollups(
    flow: dict[str, Any],
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Compute exact zero-double-counting hierarchical rollups on flow and every agent."""
    now = float(now_ts) if now_ts is not None else time.time()
    agents = [a for a in (flow.get("agents") or ()) if isinstance(a, dict)]
    if not agents:
        empty_bucket = {
            "tokens": {"in": 0, "cache": 0, "cacheRead": 0, "out": 0},
            "costUsd": 0.0,
            "costClass": "none",
            "toolCalls": 0,
            "agentCount": 0,
            "ratedCount": 0,
            "tokenRatedCount": 0,
            "timedCount": 0,
            "dedupedCount": 0,
            "runningCount": 0,
            "waitingCount": 0,
            "queuedCount": 0,
            "staleCount": 0,
            "doneCount": 0,
            "errorCount": 0,
            "unackedErrorCount": 0,
            "agentTimeS": 0.0,
            "activeWallS": 0.0,
            "spanS": 0.0,
            "parallelism": 1.0,
            "billedElsewhereCount": 0,
            "billedElsewhereOwners": [],
            "isPartialCost": False,
            "isPartialTime": False,
            "maxDepth": 0,
        }
        flow["rollup"] = empty_bucket
        return empty_bucket

    by_id: dict[str, dict[str, Any]] = {}
    order_ids: list[str] = []
    for idx, ag in enumerate(agents):
        aid = str(ag.get("id") or f"__anon_{idx}")
        if aid not in by_id:
            by_id[aid] = ag
            order_ids.append(aid)

    # 1. Build cycle-free tree adjacency and BFS depths.
    children_by_id: dict[str, list[str]] = {aid: [] for aid in order_ids}
    parent_by_id: dict[str, str | None] = {}
    roots: list[str] = []
    for aid in order_ids:
        ag = by_id[aid]
        raw_p = ag.get("parent")
        p = str(raw_p) if raw_p is not None and str(raw_p) in by_id and str(raw_p) != aid else None
        parent_by_id[aid] = p
        if p is not None:
            children_by_id[p].append(aid)
        else:
            roots.append(aid)

    # Break any cycles defensively so post-order traversal always terminates and covers all nodes.
    depths: dict[str, int] = {}
    queue: list[str] = list(roots)
    for r in roots:
        depths[r] = 0
    q_idx = 0
    while q_idx < len(queue):
        cur = queue[q_idx]
        q_idx += 1
        d = depths[cur]
        for ch in children_by_id[cur]:
            if ch not in depths:
                depths[ch] = d + 1
                queue.append(ch)
    for aid in order_ids:
        if aid not in depths:
            # Break cycle by promoting unreachable node to root.
            old_p = parent_by_id[aid]
            if old_p is not None and aid in children_by_id.get(old_p, ()):
                children_by_id[old_p].remove(aid)
            parent_by_id[aid] = None
            roots.append(aid)
            depths[aid] = 0
            sub_q = [aid]
            si = 0
            while si < len(sub_q):
                c_cur = sub_q[si]
                si += 1
                cd = depths[c_cur]
                for ch in children_by_id[c_cur]:
                    if ch not in depths:
                        depths[ch] = cd + 1
                        sub_q.append(ch)

    # 2. Pre-attribute every canonical session ID to ONE billable owner node.
    claimed_session_owner: dict[str, str] = {}
    claimed_tok_owner: dict[tuple[Any, ...], str] = {}
    billable_owner: dict[str, str | None] = {}
    is_billable: dict[str, bool] = {}

    def _priority_key(aid: str) -> tuple[int, float, str]:
        ag = by_id[aid]
        st = parse_iso_ts(ag.get("startedAt"))
        return (depths.get(aid, 0), st if st is not None else float("inf"), aid)

    non_deduped_with_usage = [
        aid
        for aid in sorted(order_ids, key=_priority_key)
        if not by_id[aid].get("usageDeduped")
        and (by_id[aid].get("tokens") is not None or by_id[aid].get("costUsd") is not None)
    ]
    for aid in non_deduped_with_usage:
        ag = by_id[aid]
        skeys = _agent_verified_session_keys(ag)
        tok = ag.get("tokens") if isinstance(ag.get("tokens"), dict) else None
        cost = ag.get("costUsd")
        tok_key = (
            (tuple(sorted((str(k), int(v or 0)) for k, v in tok.items())), cost)
            if tok is not None
            else None
        )
        owner: str | None = None
        for sk in skeys:
            if sk in claimed_session_owner:
                owner = claimed_session_owner[sk]
                break
        if owner is None and not skeys and aid.startswith("node:") and tok_key is not None:
            owner = claimed_tok_owner.get(tok_key)

        if owner is None:
            is_billable[aid] = True
            billable_owner[aid] = aid
            for sk in skeys:
                claimed_session_owner.setdefault(sk, aid)
            if tok_key is not None:
                claimed_tok_owner.setdefault(tok_key, aid)
        else:
            is_billable[aid] = False
            billable_owner[aid] = owner

    for aid in order_ids:
        if aid in is_billable:
            continue
        ag = by_id[aid]
        is_billable[aid] = False
        if ag.get("usageDeduped"):
            explicit_owner = ag.get("usageIncludedIn")
            if isinstance(explicit_owner, str) and explicit_owner in by_id:
                billable_owner[aid] = explicit_owner
                continue
            skeys = _agent_verified_session_keys(ag)
            found_owner = next((claimed_session_owner[sk] for sk in skeys if sk in claimed_session_owner), None)
            if found_owner is None and ag.get("parent") and str(ag["parent"]) in by_id:
                # Try climbing to nearest billable ancestor when deduped without explicit owner link.
                cur_p: str | None = str(ag["parent"])
                seen_p: set[str] = set()
                while cur_p and cur_p not in seen_p:
                    seen_p.add(cur_p)
                    if is_billable.get(cur_p):
                        found_owner = cur_p
                        break
                    cur_p = parent_by_id.get(cur_p)
            billable_owner[aid] = found_owner
        else:
            billable_owner[aid] = None

    # 3. Extract exact per-node additive scalars + intervals.
    # Use integer 1e-4 USD and integer centiseconds (1e-2 s) for exact disjoint addition.
    harness = str(flow.get("harness") or "")
    node_self: dict[str, dict[str, Any]] = {}
    for aid in order_ids:
        ag = by_id[aid]
        active_iv, span_iv, sq, si = _agent_rollup_interval(ag, now)
        if not isinstance(ag.get("spanQuality"), str):
            ag["spanQuality"] = sq
        if not isinstance(ag.get("spanInferred"), bool):
            ag["spanInferred"] = si

        state = normalize_state(ag.get("state"))
        dur_cs = round(max(0.0, active_iv[1] - active_iv[0]) * 100) if active_iv is not None else 0
        timed = active_iv is not None

        billable = is_billable.get(aid, False)
        tok = ag.get("tokens") if (billable and isinstance(ag.get("tokens"), dict)) else None
        in_tok = int(tok.get("in", 0) or 0) if tok else 0
        cache_tok = int(tok.get("cache", 0) or 0) if tok else 0
        out_tok = int(tok.get("out", 0) or 0) if tok else 0
        if tok:
            cr_raw = ag.get("cacheRead")
            cr_tok = (
                min(cache_tok, max(0, int(cr_raw)))
                if isinstance(cr_raw, (int, float)) and not isinstance(cr_raw, bool)
                else cache_tok
            )
        else:
            cr_tok = 0

        cost_raw = ag.get("costUsd") if billable else None
        has_cost = isinstance(cost_raw, (int, float)) and not isinstance(cost_raw, bool) and math.isfinite(float(cost_raw))
        cost_10k = round(float(cost_raw) * 10000) if has_cost else 0
        cc = ag.get("costClass")
        if cc not in ("measured", "priced", "none"):
            if not has_cost:
                cc = "none"
            elif ag.get("costEstimated") is False or (harness == "grok" and ag.get("costEstimated") is not True):
                cc = "measured"
            else:
                cc = "priced"
        measured_rated = 1 if (has_cost and cc == "measured") else 0
        deduped_flag = 1 if (bool(ag.get("usageDeduped")) or (not billable and (ag.get("tokens") is not None or ag.get("costUsd") is not None))) else 0
        t_calls = _rollup_tool_calls(ag) if billable else 0
        errs = ag.get("errors")
        unacked_err = 1 if (state == "error" or (isinstance(errs, list) and len(errs) > 0)) else 0

        node_self[aid] = {
            "in": in_tok,
            "cache": cache_tok,
            "cacheRead": cr_tok,
            "out": out_tok,
            "cost10k": cost_10k,
            "measuredRated": measured_rated,
            "toolCalls": t_calls,
            "agentCount": 1,
            "ratedCount": 1 if has_cost else 0,
            "tokenRatedCount": 1 if tok is not None else 0,
            "timedCount": 1 if timed else 0,
            "dedupedCount": deduped_flag,
            "runningCount": 1 if state == "running" else 0,
            "waitingCount": 1 if state == "waiting" else 0,
            "queuedCount": 1 if state == "queued" else 0,
            "staleCount": 1 if state == "stale" else 0,
            "doneCount": 1 if state == "done" else 0,
            "errorCount": 1 if state == "error" else 0,
            "unackedErrorCount": unacked_err,
            "durCs": dur_cs,
            "intervals": [active_iv] if active_iv is not None else [],
            "spanIntervals": [span_iv] if span_iv is not None else [],
            "memberIds": {aid},
            "owners": ({billable_owner[aid]} if billable_owner.get(aid) is not None else set()),
        }

    def _empty_acc() -> dict[str, Any]:
        return {
            "in": 0,
            "cache": 0,
            "cacheRead": 0,
            "out": 0,
            "cost10k": 0,
            "measuredRated": 0,
            "toolCalls": 0,
            "agentCount": 0,
            "ratedCount": 0,
            "tokenRatedCount": 0,
            "timedCount": 0,
            "dedupedCount": 0,
            "runningCount": 0,
            "waitingCount": 0,
            "queuedCount": 0,
            "staleCount": 0,
            "doneCount": 0,
            "errorCount": 0,
            "unackedErrorCount": 0,
            "durCs": 0,
            "intervals": [],
            "spanIntervals": [],
            "memberIds": set(),
            "owners": set(),
        }

    def _merge_acc(dst: dict[str, Any], src: dict[str, Any]) -> None:
        for k in (
            "in",
            "cache",
            "cacheRead",
            "out",
            "cost10k",
            "measuredRated",
            "toolCalls",
            "agentCount",
            "ratedCount",
            "tokenRatedCount",
            "timedCount",
            "dedupedCount",
            "runningCount",
            "waitingCount",
            "queuedCount",
            "staleCount",
            "doneCount",
            "errorCount",
            "unackedErrorCount",
            "durCs",
        ):
            dst[k] += src[k]
        if src["intervals"]:
            dst["intervals"].extend(src["intervals"])
        if src["spanIntervals"]:
            dst["spanIntervals"].extend(src["spanIntervals"])
        dst["memberIds"].update(src["memberIds"])
        dst["owners"].update(src["owners"])

    def _finalize_bucket(acc: dict[str, Any]) -> dict[str, Any]:
        active_wall = union_duration(acc["intervals"])
        agent_time = acc["durCs"] / 100.0
        span_ivs = acc["spanIntervals"] or acc["intervals"]
        if span_ivs:
            span_lo = min(a for a, _ in span_ivs)
            span_hi = max(b for _, b in span_ivs)
            span_s = max(active_wall, span_hi - span_lo)
        else:
            span_s = 0.0
        parallelism = round(max(1.0, agent_time / active_wall), 2) if active_wall > 0.0 else 1.0

        outside_owners = sorted(o for o in acc["owners"] if o not in acc["memberIds"])
        billed_elsewhere_cnt = 0
        if outside_owners:
            outside_set = set(outside_owners)
            billed_elsewhere_cnt = sum(
                1
                for mid in acc["memberIds"]
                if billable_owner.get(mid) in outside_set
            )

        rated = acc["ratedCount"]
        if rated == 0:
            cost_cls = "none"
        elif acc["measuredRated"] == rated:
            cost_cls = "measured"
        else:
            cost_cls = "priced"

        billable_expected = max(0, acc["agentCount"] - acc["dedupedCount"])
        is_partial_cost = bool(rated < billable_expected or billed_elsewhere_cnt > 0)
        is_partial_time = bool(acc["timedCount"] < acc["agentCount"])

        return {
            "tokens": {
                "in": acc["in"],
                "cache": acc["cache"],
                "cacheRead": acc["cacheRead"],
                "out": acc["out"],
            },
            "costUsd": round(acc["cost10k"] / 10000.0, 4),
            "costClass": cost_cls,
            "toolCalls": acc["toolCalls"],
            "agentCount": acc["agentCount"],
            "ratedCount": rated,
            "tokenRatedCount": acc["tokenRatedCount"],
            "timedCount": acc["timedCount"],
            "dedupedCount": acc["dedupedCount"],
            "runningCount": acc["runningCount"],
            "waitingCount": acc["waitingCount"],
            "queuedCount": acc["queuedCount"],
            "staleCount": acc["staleCount"],
            "doneCount": acc["doneCount"],
            "errorCount": acc["errorCount"],
            "unackedErrorCount": acc["unackedErrorCount"],
            "agentTimeS": round(agent_time, 2),
            "activeWallS": round(active_wall, 2),
            "spanS": round(span_s, 2),
            "parallelism": parallelism,
            "billedElsewhereCount": billed_elsewhere_cnt,
            "billedElsewhereOwners": outside_owners,
            "isPartialCost": is_partial_cost,
            "isPartialTime": is_partial_time,
        }

    # 4. Iterative post-order traversal across all roots.
    post_order: list[str] = []
    stack: list[tuple[str, bool]] = [(r, False) for r in reversed(roots)]
    visited_post: set[str] = set()
    while stack:
        nid, expanded = stack.pop()
        if expanded:
            post_order.append(nid)
            continue
        if nid in visited_post:
            continue
        visited_post.add(nid)
        stack.append((nid, True))
        for ch in reversed(children_by_id.get(nid, ())):
            if ch not in visited_post:
                stack.append((ch, False))

    subtree_acc_by_id: dict[str, dict[str, Any]] = {}
    for nid in post_order:
        s_acc = node_self[nid]
        dc_acc = _empty_acc()
        deep_acc = _empty_acc()
        sub_acc = _empty_acc()
        _merge_acc(sub_acc, s_acc)

        for ch in children_by_id.get(nid, ()):
            ch_self = node_self[ch]
            ch_sub = subtree_acc_by_id[ch]
            _merge_acc(dc_acc, ch_self)
            _merge_acc(sub_acc, ch_sub)
            for grand in children_by_id.get(ch, ()):
                _merge_acc(deep_acc, subtree_acc_by_id[grand])

        subtree_acc_by_id[nid] = sub_acc
        by_id[nid]["rollup"] = {
            "self": _finalize_bucket(s_acc),
            "directChildren": _finalize_bucket(dc_acc),
            "deeper": _finalize_bucket(deep_acc),
            "subtree": _finalize_bucket(sub_acc),
        }

    flow_acc = _empty_acc()
    for r in roots:
        _merge_acc(flow_acc, subtree_acc_by_id[r])
    flow_bucket = _finalize_bucket(flow_acc)
    flow_bucket["maxDepth"] = max(depths.values(), default=0)
    flow["rollup"] = flow_bucket
    return flow_bucket


def compute_dur_s(
    started_at: str | int | float | None,
    ended_at: str | int | float | None,
    is_running: bool = False,
    now_ts: float | None = None,
) -> float | None:
    """Compute elapsed seconds between started_at and ended_at (or now if running)."""
    start_ts = parse_iso_ts(started_at)
    if start_ts is None:
        return None
    end_ts = parse_iso_ts(ended_at)
    if end_ts is None:
        if not is_running:
            return None
        end_ts = now_ts if now_ts is not None else datetime.now(tz=timezone.utc).timestamp()
    return round(max(0.0, end_ts - start_ts), 2)


def make_session_link(cli: str | None, session_id: str | None) -> dict[str, Any] | None:
    """Create a verified CLI session link without inventing unverified resume commands."""
    sid = (session_id or "").strip()
    if not sid:
        return None
    kind_cli = (cli or "").strip().lower()
    if kind_cli in ("claude", "claudeagent"):
        if sid.lower().startswith("agent-"):
            return {
                "kind": "session",
                "label": "Copy subagent ID",
                "href": None,
                "cmd": None,
                "id": sid,
            }
        return {
            "kind": "resume",
            "label": "Resume in Claude",
            "href": None,
            "cmd": f"claude --resume {sid}",
            "id": sid,
        }
    if kind_cli == "codex":
        return {
            "kind": "resume",
            "label": "Resume in Codex",
            "href": None,
            "cmd": f"codex resume {sid}",
            "id": sid,
        }
    # Per spec: never invent unverified resume commands for agy, grok, cursor, muse, etc.
    return {
        "kind": "session",
        "label": "Copy session ID",
        "href": None,
        "cmd": None,
        "id": sid,
    }


def make_link(
    kind: str,
    label: str,
    *,
    href: str | None = None,
    cmd: str | None = None,
    link_id: str | None = None,
) -> dict[str, Any]:
    """Construct a normalized Link object."""
    k = kind if kind in VALID_LINK_KINDS else "session"
    return {
        "kind": k,
        "label": label,
        "href": href,
        "cmd": cmd,
        "id": link_id,
    }


def make_output(
    out_id: str,
    kind: str,
    title: str,
    *,
    path: str | None = None,
    size: int | None = None,
    by: str = "root",
    at: str | None = None,
    body: str | None = None,
    src: str | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct a normalized Output object."""
    return {
        "id": out_id,
        "kind": kind,
        "title": title,
        "path": path,
        "size": size,
        "by": by,
        "at": at,
        "body": body,
        "src": src,
        "meta": meta or {},
    }


def make_post(
    post_id: int | str,
    author: str,
    at: str | None,
    text: str,
    mentions: list[str] | None = None,
) -> dict[str, Any]:
    """Construct a normalized Post object."""
    return {
        "id": post_id,
        "author": author,
        "at": at,
        "mentions": mentions or [],
        "text": text,
    }


def make_agent(
    agent_id: str,
    name: str,
    *,
    parent: str | None = None,
    role: str = "worker",
    workstream: str | None = None,
    lab: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    state: str = "done",
    started_at: str | None = None,
    ended_at: str | None = None,
    dur_s: float | None = None,
    tokens: dict[str, int] | None = None,
    cost_usd: float | None = None,
    errors: list[dict[str, Any]] | None = None,
    trace: list[list[Any]] | None = None,
    last: str | None = None,
    result: str | None = None,
    weight: float | None = None,
    verdict: str | None = None,
    links: list[dict[str, Any]] | None = None,
    output_ids: list[str] | None = None,
    label: str | None = None,
    task: str | None = None,
    effort: str | None = None,
    effort_source: str | None = None,
    cost_estimated: bool | None = None,
    cost_class: str | None = None,
    usage_included_in: str | None = None,
    last_activity_at: str | None = None,
    span_inferred: bool | None = None,
    span_quality: str | None = None,
    brief: str | None = None,
    after: list[str] | None = None,
    aliases: list[str] | None = None,
    phase: str | None = None,
    telemetry_quality: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Construct a normalized Agent object."""
    norm_state = normalize_state(state)
    norm_lab = lab if lab in {"google", "anthropic", "openai", "xai", "t3", "other"} else normalize_lab(model, provider)
    computed_dur = (
        dur_s
        if dur_s is not None
        else compute_dur_s(started_at, ended_at, is_running=(norm_state == "running"))
    )
    tok = None
    if tokens is not None:
        tok = {
            "in": int(tokens.get("in", 0) or 0),
            "cache": int(tokens.get("cache", 0) or 0),
            "out": int(tokens.get("out", 0) or 0),
        }
    rounded_cost = round(float(cost_usd), 4) if cost_usd is not None else None

    if effort is not None:
        norm_effort = normalize_effort(effort)
        if norm_effort is not None:
            norm_effort_src = effort_source if effort_source in ("config", "model_suffix", "unavailable") else "config"
        else:
            norm_effort_src = "unavailable"
    elif effort_source == "unavailable":
        norm_effort = None
        norm_effort_src = "unavailable"
    else:
        model_eff = extract_effort_from_model(model)
        if model_eff is not None:
            norm_effort = model_eff
            norm_effort_src = "model_suffix"
        else:
            norm_effort = None
            norm_effort_src = "unavailable"

    if cost_class in ("measured", "priced", "none"):
        norm_cost_class = cost_class
    elif rounded_cost is None:
        norm_cost_class = "none"
    elif cost_estimated is False:
        norm_cost_class = "measured"
    else:
        norm_cost_class = "priced"

    if cost_estimated is not None:
        norm_cost_est: bool | None = bool(cost_estimated)
    elif norm_cost_class == "measured":
        norm_cost_est = False
    elif norm_cost_class == "priced":
        norm_cost_est = True
    else:
        norm_cost_est = None

    auto_sq, auto_si = classify_agent_span(
        started_at,
        ended_at,
        computed_dur,
        norm_state,
        last_activity_at=last_activity_at,
    )
    norm_sq = (
        span_quality
        if span_quality in ("measured", "open_live", "start_only", "inferred", "none")
        else auto_sq
    )
    norm_si = bool(span_inferred) if span_inferred is not None else auto_si
    norm_after = [str(x).strip() for x in (after or ()) if str(x).strip()]

    agent: dict[str, Any] = {
        "id": agent_id,
        "parent": parent,
        "name": name,
        "label": label,
        "task": task,
        "role": role,
        "workstream": workstream,
        "lab": norm_lab,
        "model": model,
        "state": norm_state,
        "startedAt": started_at,
        "endedAt": ended_at,
        "durS": computed_dur,
        "tokens": tok,
        "costUsd": rounded_cost,
        "costClass": norm_cost_class,
        "effort": norm_effort,
        "effortSource": norm_effort_src,
        "usageIncludedIn": usage_included_in,
        "lastActivityAt": last_activity_at,
        "spanInferred": norm_si,
        "spanQuality": norm_sq,
        "brief": bound_brief(brief, 300),
        "after": norm_after,
        "phase": phase,
        "errors": errors or [],
        "trace": trace or [],
        "last": last,
        "result": result,
        "weight": weight,
        "verdict": verdict,
        "links": links or [],
        "outputIds": output_ids or [],
    }
    if norm_cost_est is not None:
        agent["costEstimated"] = norm_cost_est
    if aliases:
        clean_aliases = [str(x) for x in aliases if x]
        if clean_aliases:
            agent["aliases"] = clean_aliases
    agent["telemetryQuality"] = (
        dict(telemetry_quality)
        if isinstance(telemetry_quality, dict)
        else build_agent_telemetry_quality(agent)
    )
    return agent


def make_flow(
    flow_id: str,
    title: str,
    *,
    project: str = "",
    project_root: str | None = None,
    harness: str = "t3",
    kind: str = "flat",
    started_at: str | None = None,
    updated_at: str | None = None,
    goal: str | None = None,
    decision: dict[str, Any] | None = None,
    workstreams: list[dict[str, str]] | None = None,
    agents: list[dict[str, Any]] | None = None,
    posts: list[dict[str, Any]] | None = None,
    outputs: list[dict[str, Any]] | None = None,
    links: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Construct a normalized Flow object."""
    return {
        "id": flow_id,
        "title": title,
        "project": project or (Path(project_root).name if project_root else ""),
        "projectRoot": project_root,
        "harness": harness,
        "kind": kind,
        "startedAt": started_at,
        "updatedAt": updated_at or started_at,
        "goal": goal,
        "decision": decision,
        "workstreams": workstreams or [],
        "agents": agents or [],
        "posts": posts or [],
        "outputs": outputs or [],
        "links": links or [],
    }


class RateTable:
    """Mtime-cached read-only lookup for LiteLLM and layered override model pricing rates."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        override_paths: list[str | Path] | None = None,
        fallback_path: str | Path | None = None,
        stat_ttl_s: float | None = None,
    ) -> None:
        self._explicit_path = path is not None
        self.path = Path(path) if path else default_t3_userdata_dir() / "usage-model-rates.json"
        if fallback_path is not None:
            self.fallback_path: Path | None = Path(fallback_path)
        elif self._explicit_path:
            self.fallback_path = None
        else:
            self.fallback_path = Path.home() / ".config" / "swarm-board" / "litellm-rates.json"
        self._explicit_override_paths = (
            [Path(p) for p in override_paths] if override_paths is not None else None
        )
        has_explicit = (path is not None) or (override_paths is not None) or (fallback_path is not None)
        self._stat_ttl_s: float = (
            max(0.0, float(stat_ttl_s))
            if stat_ttl_s is not None
            else (0.0 if has_explicit else 1.0)
        )
        self._mtime: float = -1.0
        self._sig: tuple[Any, ...] | None = None
        self._cached_sig: tuple[Any, ...] | None = None
        self._sig_checked_mono: float = -1e9
        self._has_base_rates: bool = False
        self._has_override_rates: bool = False
        self._lock = threading.RLock()
        self._rates: dict[str, tuple[float, float, float | None, float | None, float | None]] = {}
        self._override_rates: dict[str, tuple[float, float, float | None, float | None, float | None]] = {}
        self._lookup_cache: dict[str, dict[str, Any] | None] = {}

    def _resolve_override_paths(self) -> list[Path]:
        if self._explicit_override_paths is not None:
            return self._explicit_override_paths
        paths: list[Path] = []
        env_ov = os.environ.get("SWARM_BOARD_RATES_OVERRIDE", "").strip()
        if env_ov:
            paths.append(Path(env_ov).expanduser())
        paths.append(Path.home() / ".config" / "swarm-board" / "rates_override.json")
        paths.append(REPO_RATES_OVERRIDE_PATH)
        return paths

    def _active_base_path(self) -> Path:
        if self.path.is_file():
            return self.path
        if self.fallback_path is not None and self.fallback_path.is_file():
            return self.fallback_path
        return self.path

    def cache_signature(self, *, force: bool = False) -> tuple[Any, ...]:
        """Return a stat signature tuple across active base catalog and override layers."""
        with self._lock:
            now_mono = time.monotonic()
            if (
                not force
                and self._stat_ttl_s > 0.0
                and self._cached_sig is not None
                and (now_mono - self._sig_checked_mono) < self._stat_ttl_s
            ):
                return self._cached_sig
            sig = (
                _file_sig(self._active_base_path()),
                tuple(_file_sig(p) for p in self._resolve_override_paths()),
            )
            self._cached_sig = sig
            self._sig_checked_mono = now_mono
            return sig

    def _ensure_loaded(self, *, force: bool = False) -> None:
        with self._lock:
            sig = self.cache_signature(force=force or (self._stat_ttl_s == 0.0))
            if sig == self._sig:
                return

            base_path = self._active_base_path()
            base_rates: dict[str, tuple[float, float, float | None, float | None, float | None]] = {}
            max_mtime = -1.0
            try:
                st = base_path.stat()
                max_mtime = max(max_mtime, st.st_mtime)
            except OSError:
                st = None

            if st is not None:
                try:
                    cache_key = os.path.realpath(base_path)
                except OSError:
                    cache_key = str(base_path)
                file_sig = (st.st_mtime_ns, st.st_size)
                with _RATES_CACHE_LOCK:
                    shared = _RATES_FILE_CACHE.get(cache_key)
                    if shared is not None and shared[0] == file_sig:
                        _RATES_FILE_CACHE.move_to_end(cache_key)
                        base_rates = shared[1]
                    else:
                        shared = None
                if shared is None:
                    try:
                        if st.st_size >= _STREAM_RATES_MIN_BYTES:
                            compact = _parse_compact_rates_file(base_path)
                        else:
                            text = base_path.read_text(encoding="utf-8")
                            raw = json.loads(text)
                            del text
                            doc = raw.get("document") if isinstance(raw, dict) else None
                            if not isinstance(doc, dict) and isinstance(raw, dict):
                                doc = raw
                            compact = {}
                            intern_tup: dict[
                                tuple[float, float, float | None, float | None, float | None],
                                tuple[float, float, float | None, float | None, float | None],
                            ] = {}
                            if isinstance(doc, dict):
                                for key, val in doc.items():
                                    tup = _extract_rate_tuple(val)
                                    if tup is not None:
                                        compact[str(key).lower()] = intern_tup.setdefault(tup, tup)
                            del raw, doc, intern_tup
                        base_rates = compact
                        with _RATES_CACHE_LOCK:
                            _RATES_FILE_CACHE[cache_key] = (file_sig, compact)
                            _RATES_FILE_CACHE.move_to_end(cache_key)
                            while len(_RATES_FILE_CACHE) > _RATES_FILE_CACHE_MAX:
                                _RATES_FILE_CACHE.popitem(last=False)
                    except (OSError, ValueError, TypeError):
                        base_rates = {}

            override_rates: dict[str, tuple[float, float, float | None, float | None, float | None]] = {}
            for ov_path in reversed(self._resolve_override_paths()):
                try:
                    ov_st = ov_path.stat()
                    max_mtime = max(max_mtime, ov_st.st_mtime)
                except OSError:
                    continue
                parsed = _parse_override_file(ov_path)
                if parsed:
                    override_rates.update(parsed)

            self._rates = base_rates
            self._override_rates = override_rates
            self._has_base_rates = bool(base_rates)
            self._has_override_rates = bool(override_rates)
            self._lookup_cache.clear()
            self._sig = sig
            self._mtime = max_mtime if max_mtime >= 0.0 else -1.0

    def rate_meta(self) -> dict[str, Any]:
        """Return provenance metadata (source label + latest rate file UTC date/timestamp)."""
        with self._lock:
            self._ensure_loaded()
            if self._has_base_rates and self._has_override_rates:
                src = "LiteLLM + local override"
            elif self._has_base_rates:
                src = "LiteLLM"
            elif self._has_override_rates:
                src = "local override"
            else:
                src = "unavailable"
            updated_at = to_iso_utc(self._mtime) if self._mtime > 0.0 else None
            return {"source": src, "updatedAt": updated_at}

    def _tuple_to_dict(
        self, tup: tuple[float, float, float | None, float | None, float | None]
    ) -> dict[str, Any]:
        return {
            "input_cost_per_token": tup[0],
            "output_cost_per_token": tup[1],
            "cache_read_input_token_cost": tup[2],
            "cache_creation_input_token_cost": tup[3],
            "cache_creation_input_token_cost_above_1hr": tup[4],
        }

    @staticmethod
    def _find_in_table(
        table: dict[str, tuple[float, float, float | None, float | None, float | None]],
        stripped: str,
        candidates: list[str],
    ) -> tuple[float, float, float | None, float | None, float | None] | None:
        if not table:
            return None
        for key in candidates:
            tup = table.get(key)
            if tup is not None:
                return tup
        suffix = f"/{stripped}"
        dot_suffix = f".{stripped}"
        for key, tup in table.items():
            if key.endswith(suffix) or key.endswith(dot_suffix):
                return tup
        return None

    def lookup(self, model: str | None) -> dict[str, Any] | None:
        """Find the best matching rate entry for a model slug (overrides checked first)."""
        if not model:
            return None
        m_raw = model.strip().lower()
        if not m_raw:
            return None
        with self._lock:
            self._ensure_loaded()
            if not self._rates and not self._override_rates:
                return None
            if m_raw in self._lookup_cache:
                return self._lookup_cache[m_raw]

            m = _MODEL_COST_ALIASES.get(m_raw, m_raw)
            stripped = _EFFORT_SUFFIX_RE.sub("", m)
            stripped_raw = _EFFORT_SUFFIX_RE.sub("", m_raw)
            candidates = [
                m,
                stripped,
                f"gemini/{stripped}",
                f"vertex_ai/{stripped}",
                f"anthropic.{stripped}",
                f"global.anthropic.{stripped}",
                f"xai/{stripped}",
                f"openai/{stripped}",
                f"azure_ai/{stripped}",
                f"perplexity/google/{stripped}",
                f"perplexity/openai/{stripped}",
                f"perplexity/xai/{stripped}",
            ]
            found_tup: tuple[float, float, float | None, float | None, float | None] | None = None
            if self._override_rates:
                ov_candidates = [m_raw, stripped_raw] + candidates if m_raw != m else candidates
                found_tup = self._find_in_table(self._override_rates, stripped_raw, ov_candidates)
            if found_tup is None:
                found_tup = self._find_in_table(self._rates, stripped, candidates)

            result = self._tuple_to_dict(found_tup) if found_tup is not None else None
            if len(self._lookup_cache) >= _LOOKUP_CACHE_MAX:
                self._lookup_cache.clear()
            self._lookup_cache[m_raw] = result
            return result

    def cost_breakdown(
        self,
        model: str | None,
        tokens: dict[str, int] | None,
        cost_usd: float | None = None,
    ) -> tuple[dict[str, float] | None, float | None]:
        """Split cost into {cached, uncached, output} and compute cache savings USD."""
        if not tokens:
            return None, None
        entry = self.lookup(model)
        if not entry:
            return None, None

        in_tok = max(0, int(tokens.get("in", 0) or 0))
        cache_tok = max(0, int(tokens.get("cache", 0) or 0))
        out_tok = max(0, int(tokens.get("out", 0) or 0))

        ir = float(entry.get("input_cost_per_token") or 0.0)
        orr = float(entry.get("output_cost_per_token") or 0.0)
        if ir == 0.0 and orr == 0.0:
            return None, None

        cr_raw = entry.get("cache_read_input_token_cost")
        cr = float(cr_raw) if isinstance(cr_raw, (int, float)) else (ir * 0.1)

        parts = [cache_tok * cr, in_tok * ir, out_tok * orr]
        total_est = sum(parts)
        if cost_usd is not None and total_est > 0.0:
            scale = float(cost_usd) / total_est
            parts = [x * scale for x in parts]

        cost_split = {
            "cached": round(parts[0], 4),
            "uncached": round(parts[1], 4),
            "output": round(parts[2], 4),
        }
        cache_savings = round(cache_tok * max(0.0, ir - cr), 4)
        return cost_split, cache_savings

    def estimate_cost_usd(
        self,
        model: str | None,
        tokens: dict[str, int] | None,
        *,
        cache_read: int | None = None,
        cache_write: int | None = None,
        cache_write_1h: int | None = None,
    ) -> float | None:
        """Estimate USD cost for normalized token counts using local rate metadata."""
        if not tokens:
            return None
        entry = self.lookup(model)
        if not entry:
            return None
        in_tok = max(0, int(tokens.get("in", 0) or 0))
        out_tok = max(0, int(tokens.get("out", 0) or 0))
        if cache_read is not None or cache_write is not None:
            cr = max(0, int(cache_read or 0))
            cw = max(0, int(cache_write or 0))
        else:
            cr = max(0, int(tokens.get("cache", 0) or 0))
            cw = 0

        in_rate = float(entry.get("input_cost_per_token") or 0.0)
        out_rate = float(entry.get("output_cost_per_token") or 0.0)
        cr_raw = entry.get("cache_read_input_token_cost")
        cw_raw = entry.get("cache_creation_input_token_cost")
        cr_rate = float(cr_raw) if isinstance(cr_raw, (int, float)) else (in_rate * 0.1)
        cw_rate = float(cw_raw) if isinstance(cw_raw, (int, float)) else (in_rate * 1.25)

        if in_rate == 0.0 and out_rate == 0.0:
            return None
        if cache_write_1h is not None and cache_write_1h > 0 and cw > 0:
            cw_1h = min(cw, max(0, int(cache_write_1h)))
            cw_5m = max(0, cw - cw_1h)
            cw1h_raw = entry.get("cache_creation_input_token_cost_above_1hr")
            cw1h_rate = float(cw1h_raw) if isinstance(cw1h_raw, (int, float)) else cw_rate
            cw_cost = cw_5m * cw_rate + cw_1h * cw1h_rate
        else:
            cw_cost = cw * cw_rate
        total = in_tok * in_rate + out_tok * out_rate + cr * cr_rate + cw_cost
        return round(total, 4)


def default_usage_cache_path() -> Path:
    """Resolve the highest-versioned usage-scan-cache-v*.json in T3 userdata (TTL-cached 5s)."""
    global _USAGE_PATH_CACHE
    t3_dir = default_t3_userdata_dir()
    t3_str = str(t3_dir)
    now = time.monotonic()
    with _USAGE_CACHE_LOCK:
        if _USAGE_PATH_CACHE is not None and _USAGE_PATH_CACHE[1] == t3_str and (now - _USAGE_PATH_CACHE[0]) < 5.0:
            return _USAGE_PATH_CACHE[2]
    best_ver = -1
    best_path: Path | None = None
    try:
        with os.scandir(t3_dir) as it:
            for entry in it:
                if not entry.is_file():
                    continue
                m = _USAGE_CACHE_SCAN_RE.match(entry.name)
                if m:
                    ver = int(m.group(1))
                    if ver > best_ver:
                        best_ver = ver
                        best_path = Path(entry.path)
    except OSError:
        pass
    resolved = best_path if best_path is not None else (t3_dir / "usage-scan-cache-v17.json")
    with _USAGE_CACHE_LOCK:
        _USAGE_PATH_CACHE = (now, t3_str, resolved)
    return resolved


def _resolve_model_candidate(cand: Any, models_table: list[str] | None) -> str | None:
    if cand is None:
        return None
    if isinstance(cand, str):
        return cand or None
    if isinstance(cand, int):
        if models_table is not None and 0 <= cand < len(models_table) and models_table[cand]:
            return models_table[cand]
        return None
    if isinstance(cand, tuple):
        if models_table is None:
            return None
        best: tuple[int, str, int] | None = None
        for idx, weight in cand:
            if 0 <= idx < len(models_table) and models_table[idx]:
                key = (weight, models_table[idx], idx)
                if best is None or key > best:
                    best = key
        return best[1] if best is not None else None
    if isinstance(cand, list):
        for item in cand:
            res = _resolve_model_candidate(item, models_table)
            if res is not None:
                return res
        return None
    return None


def _read_json_array_from_stream(
    fh: Any,
    buf: str,
    start_pos: int,
    eof: bool,
) -> tuple[list[Any] | None, str, int, bool]:
    """Read a balanced JSON array starting at `buf[start_pos] == '['` across stream chunks."""
    buf = buf[start_pos:]
    scan = 1
    adepth = 1
    while adepth > 0:
        if scan >= len(buf):
            if eof:
                return None, buf, len(buf), eof
            more = fh.read(_STREAM_CHUNK_CHARS)
            if not more:
                return None, buf, len(buf), True
            buf += more
        restart = False
        for m_e in _USAGE_TOK_RE.finditer(buf, scan):
            t = m_e.group(0)
            if t == '"':
                if eof:
                    return None, buf, len(buf), eof
                str_start = m_e.start()
                while True:
                    more = fh.read(_STREAM_CHUNK_CHARS)
                    if not more:
                        return None, buf, len(buf), True
                    buf += more
                    m_str = _JSON_STRING_RE.match(buf, str_start)
                    if m_str is not None:
                        scan = m_str.end()
                        restart = True
                        break
                break
            if t == "[":
                adepth += 1
            elif t == "]":
                adepth -= 1
                if adepth == 0:
                    arr_str = buf[: m_e.end()]
                    rem = buf[m_e.end() :]
                    try:
                        parsed = json.loads(arr_str)
                    except ValueError:
                        return None, rem, 0, eof
                    return (parsed if isinstance(parsed, list) else None), rem, 0, eof
        if restart:
            continue
        if adepth > 0:
            if eof:
                return None, buf, len(buf), eof
            scan = len(buf)
            more = fh.read(_STREAM_CHUNK_CHARS)
            if not more:
                return None, buf, len(buf), True
            buf += more
    return None, buf, 0, eof


def _safe_pos_float(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    try:
        f = float(val)
    except OverflowError:
        return None
    if not math.isfinite(f) or f <= 0:
        return None
    return f


def _parse_usage_entry(
    file_path: str,
    entry: Any,
    models_table: list[str] | None = None,
) -> tuple[str, tuple[int, int, int, int, int, int, Any, float | None, int | None]] | None:
    if not isinstance(entry, dict):
        return None
    cs = entry.get("cs") if isinstance(entry.get("cs"), dict) else None
    p = Path(file_path)
    if p.parent.name == "subagents":
        m_sub = _CLAUDE_SUBAGENT_FILE_RE.match(p.name)
        sid = m_sub.group(1) if m_sub else None
    else:
        raw_sid = cs.get("sessionId") if cs else None
        sid = raw_sid if isinstance(raw_sid, str) and raw_sid else None
        if not sid:
            m = _UUID_RE.search(p.name) or _UUID_RE.search(p.parent.name)
            if m:
                sid = m.group(1)
    if not sid:
        return None
    rows = entry.get("r") if isinstance(entry.get("r"), list) else ()
    in_sum = 0
    cr_sum = 0
    cw_sum = 0
    cw1h_sum = 0
    out_sum = 0
    cost_sum = 0.0
    has_cost = False
    model_weights: dict[int, int] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) < 7:
            continue
        r_in = _safe_nonneg_int(row[3])
        r_cr = _safe_nonneg_int(row[4])
        r_cw = _safe_nonneg_int(row[5])
        r_out = _safe_nonneg_int(row[6])
        if r_in is None or r_cr is None or r_cw is None or r_out is None:
            continue
        in_sum += r_in
        cr_sum += r_cr
        cw_sum += r_cw
        out_sum += r_out
        if len(row) > 13:
            r_cw1h = _safe_nonneg_int(row[13])
            if r_cw1h is not None and r_cw1h > 0:
                cw1h_sum += r_cw1h
        m_idx = row[1]
        if isinstance(m_idx, int) and not isinstance(m_idx, bool) and m_idx >= 0:
            model_weights[m_idx] = model_weights.get(m_idx, 0) + r_in + r_cr + r_cw + r_out + 1
        r_cost = _safe_pos_float(row[9]) if len(row) > 9 else None
        if r_cost is not None:
            cost_sum += r_cost
            has_cost = True
    if cs and isinstance(cs.get("lastCumulativeUsage"), dict) and in_sum == 0 and out_sum == 0:
        cu = cs["lastCumulativeUsage"]
        cu_cr = _safe_nonneg_int(cu.get("cached_input_tokens"))
        cu_cw = _safe_nonneg_int(cu.get("cache_write_input_tokens"))
        cu_tot = _safe_nonneg_int(cu.get("input_tokens"))
        cu_out = _safe_nonneg_int(cu.get("output_tokens"))
        if cu_cr is not None and cu_cw is not None and cu_tot is not None and cu_out is not None:
            cr_sum = cu_cr
            cw_sum = cu_cw
            in_sum = max(0, cu_tot - cr_sum)
            out_sum = cu_out
    if not (in_sum or cr_sum or cw_sum or out_sum):
        return None

    model_raw = cs.get("model") if cs else None
    model_or_idx: Any = str(model_raw) if isinstance(model_raw, str) and model_raw else None
    if model_or_idx is None and model_weights:
        if models_table is not None:
            model_or_idx = _resolve_model_candidate(tuple(model_weights.items()), models_table)
        elif len(model_weights) == 1:
            model_or_idx = next(iter(model_weights))
        else:
            model_or_idx = tuple(sorted(model_weights.items()))

    s_raw = entry.get("s")
    file_size: int | None
    if isinstance(s_raw, bool):
        file_size = None
    elif isinstance(s_raw, int):
        file_size = s_raw if s_raw >= 0 else None
    elif isinstance(s_raw, float):
        file_size = int(s_raw) if math.isfinite(s_raw) and s_raw >= 0 else None
    else:
        file_size = None
    if has_cost:
        if math.isfinite(cost_sum):
            rounded_c = round(cost_sum, 4)
            cost_usd: float | None = rounded_c if math.isfinite(rounded_c) else math.inf
        else:
            cost_usd = math.inf
    else:
        cost_usd = None
    cache_total = cr_sum + cw_sum
    return sid, (in_sum, cache_total, cr_sum, cw_sum, cw1h_sum, out_sum, model_or_idx, cost_usd, file_size)


def _merge_usage_record(
    index: dict[str, tuple[int, int, int, int, int, int, Any, float | None, int | None]],
    sid: str,
    rec: tuple[int, int, int, int, int, int, Any, float | None, int | None],
) -> None:
    prev = index.get(sid)
    if prev is None:
        index[sid] = rec
        return
    in_sum, cache_total, cr_sum, cw_sum, cw1h_sum, out_sum, model_or_idx, cost_usd, _ = rec
    if cost_usd is not None:
        if (prev[7] is not None and not math.isfinite(prev[7])) or not math.isfinite(cost_usd):
            merged_cost: float | None = math.inf
        else:
            raw_merged = (prev[7] or 0.0) + cost_usd
            if math.isfinite(raw_merged):
                rounded_m = round(raw_merged, 4)
                merged_cost = rounded_m if math.isfinite(rounded_m) else math.inf
            else:
                merged_cost = math.inf
    else:
        merged_cost = prev[7]
    prev_m = prev[6]
    if isinstance(prev_m, str):
        prev_model: Any = prev_m
    elif prev_m is None:
        prev_model = model_or_idx
    elif model_or_idx is None:
        prev_model = prev_m
    elif isinstance(prev_m, list):
        if not (prev_m and isinstance(prev_m[-1], str)):
            prev_m.append(model_or_idx)
        prev_model = prev_m
    else:
        prev_model = [prev_m, model_or_idx]
    index[sid] = (
        prev[0] + in_sum,
        prev[1] + cache_total,
        prev[2] + cr_sum,
        prev[3] + cw_sum,
        prev[4] + cw1h_sum,
        prev[5] + out_sum,
        prev_model,
        merged_cost,
        None,
    )


def _accumulate_usage_entry(
    index: dict[str, tuple[int, int, int, int, int, int, Any, float | None, int | None]],
    file_path: str,
    entry: Any,
    models_table: list[str] | None = None,
) -> None:
    parsed = _parse_usage_entry(file_path, entry, models_table=models_table)
    if parsed is not None:
        _merge_usage_record(index, parsed[0], parsed[1])


def _decode_json_top_key(tok: str) -> str | None:
    if len(tok) < 2 or len(tok) > 40 or not tok.startswith('"') or not tok.endswith('"'):
        return None
    if "\\" not in tok:
        return tok[1:-1]
    try:
        val = json.loads(tok)
    except ValueError:
        return None
    return val if isinstance(val, str) else None


def _parse_files_object_from_stream(
    fh: Any,
    buf: str,
    pos: int,
    eof: bool,
) -> tuple[
    dict[str, tuple[int, int, int, int, int, int, Any, float | None, int | None]],
    str,
    int,
    bool,
] | None:
    """Stream-parse one `"files": { ... }` object starting immediately after its opening `{`."""
    per_file: dict[
        str,
        tuple[str, tuple[int, int, int, int, int, int, Any, float | None, int | None]] | None,
    ] = {}
    while True:
        while True:
            while pos < len(buf) and buf[pos] in " \t\r\n,":
                pos += 1
            if pos < len(buf):
                break
            if eof:
                return None
            more = fh.read(_STREAM_CHUNK_CHARS)
            if not more:
                eof = True
                return None
            buf = more
            pos = 0

        if buf[pos] == "}":
            raw_index: dict[str, tuple[int, int, int, int, int, int, Any, float | None, int | None]] = {}
            for parsed in per_file.values():
                if parsed is not None:
                    _merge_usage_record(raw_index, parsed[0], parsed[1])
            return raw_index, buf, pos + 1, eof

        if buf[pos] != '"':
            return None

        m_key = _JSON_STRING_RE.match(buf, pos)
        if m_key is None:
            if eof:
                return None
            buf = buf[pos:]
            while True:
                more = fh.read(_STREAM_CHUNK_CHARS)
                if not more:
                    return None
                buf += more
                m_key = _JSON_STRING_RE.match(buf, 0)
                if m_key is not None:
                    break
            pos = 0

        key_tok = m_key.group(0)
        pos = m_key.end()
        file_path = json.loads(key_tok) if "\\" in key_tok else key_tok[1:-1]

        # Expect `:` then `{`
        for expected in (":", "{"):
            while True:
                while pos < len(buf) and buf[pos] in " \t\r\n":
                    pos += 1
                if pos < len(buf):
                    break
                if eof:
                    return None
                more = fh.read(_STREAM_CHUNK_CHARS)
                if not more:
                    return None
                buf = more
                pos = 0
            if buf[pos] != expected:
                return None
            if expected == ":":
                pos += 1

        # Capture balanced `{ ... }` for this single file entry only.
        buf = buf[pos:]
        pos = 0
        scan = 1
        edepth = 1
        entry_str: str | None = None
        while edepth > 0:
            if scan >= len(buf):
                if eof:
                    return None
                more = fh.read(_STREAM_CHUNK_CHARS)
                if not more:
                    return None
                buf += more

            restart_scan = False
            for m_e in _JSON_CHUNK_SCAN_RE.finditer(buf, scan):
                t = m_e.group(0)
                if t == '"':
                    if eof:
                        return None
                    str_start = m_e.start()
                    while True:
                        more = fh.read(_STREAM_CHUNK_CHARS)
                        if not more:
                            return None
                        buf += more
                        m_str = _JSON_STRING_RE.match(buf, str_start)
                        if m_str is not None:
                            scan = m_str.end()
                            restart_scan = True
                            break
                    break
                if t == "{":
                    edepth += 1
                elif t == "}":
                    edepth -= 1
                    if edepth == 0:
                        entry_str = buf[: m_e.end()]
                        buf = buf[m_e.end() :]
                        pos = 0
                        break

            if entry_str is not None:
                break
            if restart_scan:
                continue
            if eof:
                return None
            scan = len(buf)
            more = fh.read(_STREAM_CHUNK_CHARS)
            if not more:
                return None
            buf += more

        entry = json.loads(entry_str)  # type: ignore[arg-type]
        del entry_str
        # Keep last-key-wins per file path and defer model resolution until EOF.
        per_file[file_path] = _parse_usage_entry(file_path, entry, models_table=None)
        del entry


def _parse_usage_file_streaming(
    path: Path,
) -> dict[str, tuple[int, int, int, int, int, int, str | None, float | None, int | None]] | None:
    """Stream-parse usage-scan-cache JSON per file entry into compact 9-tuples (low peak & steady RSS)."""
    raw_index: dict[str, tuple[int, int, int, int, int, int, Any, float | None, int | None]] = {}
    models_table: list[str] | None = None
    with open(path, "r", encoding="utf-8") as fh:
        buf = fh.read(_STREAM_CHUNK_CHARS)
        eof = len(buf) < _STREAM_CHUNK_CHARS
        pos = 0
        started_root = False
        depth = 0
        bracket_depth = 0
        expect_colon_for: str | None = None
        expect_val_for: str | None = None

        while True:
            need_refill = False
            for m in _USAGE_TOK_RE.finditer(buf, pos):
                tok = m.group(0)
                if tok == '"':
                    if eof:
                        return None
                    buf = buf[m.start() :]
                    while True:
                        more = fh.read(_STREAM_CHUNK_CHARS)
                        if not more:
                            return None
                        buf += more
                        if _JSON_STRING_RE.match(buf) is not None:
                            break
                    pos = 0
                    need_refill = True
                    break

                if not started_root:
                    if tok == "{":
                        started_root = True
                        depth = 1
                        continue
                    return {}

                if expect_colon_for is not None:
                    if tok == ":":
                        expect_val_for = expect_colon_for
                        expect_colon_for = None
                        continue
                    expect_colon_for = None

                if expect_val_for is not None:
                    target = expect_val_for
                    expect_val_for = None
                    if target == "files":
                        if tok == "{":
                            parsed_files = _parse_files_object_from_stream(fh, buf, m.end(), eof)
                            if parsed_files is None:
                                return None
                            raw_index, buf, pos, eof = parsed_files
                            need_refill = True
                            break
                        raw_index = {}
                    elif target == "models":
                        if tok == "[":
                            arr, buf, pos, eof = _read_json_array_from_stream(fh, buf, m.start(), eof)
                            if arr is None:
                                return None
                            models_table = [str(x) if isinstance(x, str) else "" for x in arr]
                            need_refill = True
                            break
                        models_table = None

                if tok == "{":
                    depth += 1
                elif tok == "}":
                    depth -= 1
                    if depth <= 0:
                        break
                elif tok == "[":
                    bracket_depth += 1
                elif tok == "]":
                    bracket_depth = max(0, bracket_depth - 1)
                elif depth == 1 and bracket_depth == 0 and tok.startswith('"'):
                    key_name = _decode_json_top_key(tok)
                    if key_name == "files":
                        expect_colon_for = "files"
                    elif key_name == "models":
                        expect_colon_for = "models"

            if started_root and depth <= 0:
                break
            if need_refill:
                continue
            if eof:
                break
            more = fh.read(_STREAM_CHUNK_CHARS)
            if not more:
                break
            buf = more
            pos = 0

    if not started_root:
        return {}
    if depth > 0:
        return None

    resolved_index: dict[
        str, tuple[int, int, int, int, int, int, str | None, float | None, int | None]
    ] = {}
    for sid, tup in raw_index.items():
        m_str = _resolve_model_candidate(tup[6], models_table)
        c_val = tup[7] if (tup[7] is not None and math.isfinite(tup[7])) else None
        resolved_index[sid] = (tup[0], tup[1], tup[2], tup[3], tup[4], tup[5], m_str, c_val, tup[8])
    return resolved_index


class UsageIndex:
    """Mtime-cached read-only index of CLI session usage from usage-scan-cache-v*.json."""

    def __init__(self, path: str | Path | None = None, *, stat_ttl_s: float | None = None) -> None:
        self._explicit_path = path is not None
        self._path = Path(path) if path else default_usage_cache_path()
        self._stat_ttl_s: float = (
            max(0.0, float(stat_ttl_s))
            if stat_ttl_s is not None
            else (0.0 if self._explicit_path else 1.0)
        )
        self._lock = threading.RLock()
        self._mtime: float = -1.0
        self._file_sig: tuple[int, int] | None = None
        self._sig_checked_mono: float = -1e9
        self._by_session: dict[
            str, tuple[int, int, int, int, int, int, str | None, float | None, int | None]
        ] = {}

    @property
    def path(self) -> Path:
        if not self._explicit_path:
            self._path = default_usage_cache_path()
        return self._path

    @path.setter
    def path(self, value: Path) -> None:
        self._path = Path(value)
        self._explicit_path = True

    def _ensure_loaded(self, *, force: bool = False) -> None:
        with self._lock:
            now_mono = time.monotonic()
            if (
                not force
                and self._stat_ttl_s > 0.0
                and self._file_sig is not None
                and (now_mono - self._sig_checked_mono) < self._stat_ttl_s
            ):
                return
            self._sig_checked_mono = now_mono
            cur_path = self.path
            try:
                st = cur_path.stat()
            except OSError:
                self._by_session = {}
                self._file_sig = None
                self._mtime = -1.0
                return
            file_sig = (st.st_mtime_ns, st.st_size)
            if file_sig == self._file_sig:
                return
            try:
                cache_key = os.path.realpath(cur_path)
            except OSError:
                cache_key = str(cur_path)
            with _USAGE_CACHE_LOCK:
                shared = _USAGE_FILE_CACHE.get(cache_key)
                if shared is not None and shared[0] == file_sig:
                    _USAGE_FILE_CACHE.move_to_end(cache_key)
                    self._by_session = shared[1]
                    self._file_sig = file_sig
                    self._mtime = st.st_mtime
                    return

            index: dict[str, tuple[int, int, int, int, int, int, str | None, float | None, int | None]] = {}
            try:
                parsed: (
                    dict[str, tuple[int, int, int, int, int, int, str | None, float | None, int | None]] | None
                ) = None
                if st.st_size >= _STREAM_USAGE_MIN_BYTES:
                    parsed = _parse_usage_file_streaming(cur_path)
                if parsed is None:
                    raw = json.loads(cur_path.read_text(encoding="utf-8"))
                    models_raw = raw.get("models") if isinstance(raw, dict) else None
                    models_tbl = (
                        [str(x) if isinstance(x, str) else "" for x in models_raw]
                        if isinstance(models_raw, list)
                        else []
                    )
                    files = raw.get("files") if isinstance(raw, dict) else None
                    raw_index: dict[
                        str, tuple[int, int, int, int, int, int, Any, float | None, int | None]
                    ] = {}
                    if isinstance(files, dict):
                        for file_path, entry in files.items():
                            _accumulate_usage_entry(
                                raw_index, str(file_path), entry, models_table=models_tbl
                            )
                    for sid, tup in raw_index.items():
                        m_val = tup[6]
                        c_val = tup[7] if (tup[7] is not None and math.isfinite(tup[7])) else None
                        index[sid] = (
                            tup[0],
                            tup[1],
                            tup[2],
                            tup[3],
                            tup[4],
                            tup[5],
                            m_val if isinstance(m_val, str) else None,
                            c_val,
                            tup[8],
                        )
                    del raw, files, models_raw, models_tbl, raw_index
                else:
                    index = parsed
                self._by_session = index
                self._file_sig = file_sig
                self._mtime = st.st_mtime
                with _USAGE_CACHE_LOCK:
                    _USAGE_FILE_CACHE[cache_key] = (file_sig, index)
                    _USAGE_FILE_CACHE.move_to_end(cache_key)
                    while len(_USAGE_FILE_CACHE) > _USAGE_FILE_CACHE_MAX:
                        _USAGE_FILE_CACHE.popitem(last=False)
            except (OSError, ValueError, TypeError):
                self._by_session = {}
                self._file_sig = file_sig
                self._mtime = st.st_mtime

    def get(self, session_id: str | None) -> dict[str, Any] | None:
        """Return aggregated token/cost record for a CLI session ID, if known."""
        if not session_id:
            return None
        sid = session_id.strip()
        if not sid:
            return None
        with self._lock:
            self._ensure_loaded()
            tup = self._by_session.get(sid)
        if tup is None:
            return None
        return {
            "in": tup[0],
            "cache": tup[1],
            "cacheRead": tup[2],
            "cacheWrite": tup[3],
            "cacheWrite1h": tup[4],
            "out": tup[5],
            "model": tup[6],
            "costUsd": tup[7],
            "fileSize": tup[8],
        }


def default_claude_root() -> Path:
    """Return the default Claude Code home directory (~/.claude)."""
    return Path.home() / ".claude"


def _dir_stat_sig(path: str | Path) -> tuple[int, int, int] | None:
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_nlink, st.st_size)
    except OSError:
        return None


def get_claude_jsonl_map(claude_root: Path | None = None) -> dict[str, Path]:
    """Map Claude session UUID / agent-<id> -> JSONL path across ~/.claude/projects (dir-sig cached)."""
    root = Path(claude_root) if claude_root is not None else default_claude_root()
    projects_dir = root / "projects"
    if not projects_dir.is_dir():
        return {}
    key = str(projects_dir)
    with _CLAUDE_CACHE_LOCK:
        cached = _CLAUDE_JSONL_INDEX_CACHE.get(key)
        if cached is not None:
            cached_dir_sigs, cached_map = cached
            if all(_dir_stat_sig(d) == sig for d, sig in cached_dir_sigs):
                _CLAUDE_JSONL_INDEX_CACHE.move_to_end(key)
                return cached_map

    try:
        real_projects = os.path.realpath(projects_dir)
    except OSError:
        return {}
    projects_prefix = real_projects + os.sep

    def _contained_real(path_str: str) -> str | None:
        try:
            real_p = os.path.realpath(path_str)
        except OSError:
            return None
        if real_p == real_projects or real_p.startswith(projects_prefix):
            return real_p
        return None

    mapping: dict[str, Path] = {}
    best_mtimes: dict[str, int] = {}
    watched_dirs: list[str] = [str(projects_dir)]

    def _record(stem: str, real_path_str: str, mtime_ns: int) -> None:
        prev_mt = best_mtimes.get(stem)
        if prev_mt is None or mtime_ns > prev_mt:
            best_mtimes[stem] = mtime_ns
            mapping[stem] = Path(real_path_str)

    try:
        with os.scandir(projects_dir) as proj_it:
            proj_entries = [e for e in proj_it if e.is_dir()]
    except OSError:
        return {}

    for p_entry in proj_entries:
        if _contained_real(p_entry.path) is None:
            continue
        watched_dirs.append(p_entry.path)
        try:
            with os.scandir(p_entry.path) as item_it:
                items = list(item_it)
        except OSError:
            continue
        for item in items:
            try:
                if item.name.endswith(".jsonl") and item.is_file():
                    stem = item.name[:-6]
                    if stem:
                        real_f = _contained_real(item.path)
                        if real_f is not None:
                            _record(stem, real_f, item.stat().st_mtime_ns)
                elif item.is_dir():
                    if _contained_real(item.path) is None:
                        continue
                    watched_dirs.append(item.path)
                    sub_dir = item.path if item.name == "subagents" else os.path.join(item.path, "subagents")
                    if os.path.isdir(sub_dir) and _contained_real(sub_dir) is not None:
                        if sub_dir != item.path:
                            watched_dirs.append(sub_dir)
                        with os.scandir(sub_dir) as sub_it:
                            for sf in sub_it:
                                if sf.name.startswith("agent-") and sf.name.endswith(".jsonl") and sf.is_file():
                                    real_sf = _contained_real(sf.path)
                                    if real_sf is not None:
                                        _record(sf.name[:-6], real_sf, sf.stat().st_mtime_ns)
            except OSError:
                continue

    dir_sigs = tuple((d, _dir_stat_sig(d)) for d in watched_dirs)
    with _CLAUDE_CACHE_LOCK:
        _CLAUDE_JSONL_INDEX_CACHE[key] = (dir_sigs, mapping)
        _CLAUDE_JSONL_INDEX_CACHE.move_to_end(key)
        while len(_CLAUDE_JSONL_INDEX_CACHE) > _CLAUDE_JSONL_INDEX_CACHE_MAX:
            _CLAUDE_JSONL_INDEX_CACHE.popitem(last=False)
    return mapping


def parse_claude_jsonl_usage(path: Path) -> dict[str, Any] | None:
    """Fast binary-mode parse of a Claude session/subagent JSONL with streaming deduplication."""
    key = str(path)
    try:
        st = os.stat(key)
    except OSError:
        return None
    sig = (st.st_mtime_ns, st.st_size)
    with _CLAUDE_CACHE_LOCK:
        cached = _CLAUDE_JSONL_USAGE_CACHE.get(key)
        if cached is not None and cached[0] == sig:
            _CLAUDE_JSONL_USAGE_CACHE.move_to_end(key)
            return cached[1]

    seen_usage: dict[
        str,
        tuple[
            tuple[int, int, int, int, int, str | None],
            tuple[int, int, int, int, int, str | None] | None,
        ],
    ] = {}
    bare_usage: dict[
        str,
        tuple[
            tuple[int, int, int, int, int, str | None],
            tuple[int, int, int, int, int, str | None] | None,
        ],
    ] = {}
    mid_to_rids: dict[str, set[str]] = {}
    no_key_idx = 0
    tool_counts: Counter[str] = Counter()
    seen_tool_ids: set[str] = set()

    def _rec_rank(
        rec: tuple[int, int, int, int, int, str | None],
    ) -> tuple[int, int, int, int, int, int, str]:
        return (rec[4], rec[0] + rec[1] + rec[2], rec[2], rec[3], rec[1], rec[0], rec[5] or "")

    def _merge_pair(
        prev: tuple[
            tuple[int, int, int, int, int, str | None],
            tuple[int, int, int, int, int, str | None] | None,
        ],
        cur: tuple[
            tuple[int, int, int, int, int, str | None],
            tuple[int, int, int, int, int, str | None] | None,
        ],
    ) -> tuple[
        tuple[int, int, int, int, int, str | None],
        tuple[int, int, int, int, int, str | None] | None,
    ]:
        best_u = cur[0] if _rec_rank(cur[0]) > _rec_rank(prev[0]) else prev[0]
        pm, cm = prev[1], cur[1]
        if pm is None:
            best_m = cm
        elif cm is None:
            best_m = pm
        else:
            best_m = cm if _rec_rank(cm) > _rec_rank(pm) else pm
        return (best_u, best_m)

    try:
        with open(key, "rb") as fh:
            for line in fh:
                has_usage_hint = b'"usage"' in line and (
                    b'"input_tokens"' in line or b'"output_tokens"' in line
                )
                has_tool_hint = b'"tool_use"' in line
                if not has_usage_hint and not has_tool_hint:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                otype = obj.get("type")
                if otype is not None and otype != "assistant":
                    continue
                msg = obj.get("message")
                if not isinstance(msg, dict):
                    continue

                raw_model = msg.get("model")
                m_str: str | None = None
                if isinstance(raw_model, str):
                    cleaned_m = raw_model.strip()
                    if cleaned_m and not cleaned_m.startswith("<"):
                        m_str = cleaned_m

                usage = msg.get("usage")
                if isinstance(usage, dict):
                    u_in = _safe_nonneg_int(usage.get("input_tokens"))
                    u_cr = _safe_nonneg_int(usage.get("cache_read_input_tokens"))
                    u_cw = _safe_nonneg_int(usage.get("cache_creation_input_tokens"))
                    u_out = _safe_nonneg_int(usage.get("output_tokens"))
                    cc = usage.get("cache_creation")
                    if isinstance(cc, dict):
                        u_cw1h = _safe_nonneg_int(cc.get("ephemeral_1h_input_tokens"))
                    else:
                        u_cw1h = 0
                    if u_in is not None and u_cr is not None and u_cw is not None and u_out is not None and u_cw1h is not None:
                        new_rec = (u_in, u_cr, u_cw, u_cw1h, u_out, m_str)
                        new_pair = (new_rec, new_rec if m_str is not None else None)
                        mid = msg.get("id")
                        rid = obj.get("requestId")
                        if isinstance(mid, str) and mid and isinstance(rid, str) and rid:
                            dk = f"{mid}:{rid}"
                            mid_to_rids.setdefault(mid, set()).add(rid)
                            prev_u = seen_usage.get(dk)
                            seen_usage[dk] = new_pair if prev_u is None else _merge_pair(prev_u, new_pair)
                        elif isinstance(mid, str) and mid:
                            prev_b = bare_usage.get(mid)
                            bare_usage[mid] = new_pair if prev_b is None else _merge_pair(prev_b, new_pair)
                        else:
                            no_key_idx += 1
                            seen_usage[f"__anon_{no_key_idx}"] = new_pair

                content = msg.get("content")
                if isinstance(content, list):
                    for part in content:
                        if not isinstance(part, dict) or part.get("type") != "tool_use":
                            continue
                        tname = part.get("name")
                        if not isinstance(tname, str) or not tname.strip():
                            continue
                        tid = part.get("id")
                        if isinstance(tid, str) and tid:
                            if tid in seen_tool_ids:
                                continue
                            seen_tool_ids.add(tid)
                        tool_counts[tname.strip()] += 1
    except OSError:
        return None

    for mid, bare_pair in bare_usage.items():
        rids = mid_to_rids.get(mid)
        if rids and len(rids) == 1:
            dk = f"{mid}:{next(iter(rids))}"
            seen_usage[dk] = _merge_pair(seen_usage[dk], bare_pair)
        else:
            seen_usage[f"__bare_{mid}"] = bare_pair

    in_sum = cr_sum = cw_sum = cw1h_sum = out_sum = 0
    model_weights: dict[str, int] = {}
    for best_u, best_m in seen_usage.values():
        u_in, u_cr, u_cw, u_cw1h, u_out, u_model = best_u
        m_str = u_model if u_model is not None else (best_m[5] if best_m is not None else None)
        in_sum += u_in
        cr_sum += u_cr
        cw_sum += u_cw
        cw1h_sum += u_cw1h
        out_sum += u_out
        if m_str:
            model_weights[m_str] = model_weights.get(m_str, 0) + u_in + u_cr + u_cw + u_out + 1

    dom_model = max(model_weights.items(), key=lambda kv: (kv[1], kv[0]))[0] if model_weights else None
    trace = [[name, cnt] for name, cnt in tool_counts.most_common()]
    rec = {
        "in": in_sum,
        "cache": cr_sum + cw_sum,
        "cacheRead": cr_sum,
        "cacheWrite": cw_sum,
        "cacheWrite1h": cw1h_sum,
        "out": out_sum,
        "model": dom_model,
        "costUsd": None,
        "trace": trace,
        "fileSize": st.st_size,
    }
    with _CLAUDE_CACHE_LOCK:
        _CLAUDE_JSONL_USAGE_CACHE[key] = (sig, rec)
        _CLAUDE_JSONL_USAGE_CACHE.move_to_end(key)
        while len(_CLAUDE_JSONL_USAGE_CACHE) > _CLAUDE_JSONL_USAGE_CACHE_MAX:
            _CLAUDE_JSONL_USAGE_CACHE.popitem(last=False)
    return rec


def resolve_claude_usage(
    session_key: str | None,
    *,
    usage_index: UsageIndex | None,
    claude_map: dict[str, Path] | None = None,
    explicit_path: Path | None = None,
) -> tuple[dict[str, Any] | None, Path | None]:
    """Resolve Claude usage via UsageIndex (0 disk reads when up-to-date) or direct JSONL parse."""
    key_clean = session_key.strip() if isinstance(session_key, str) else ""
    u_rec = usage_index.get(key_clean) if (usage_index is not None and key_clean) else None
    j_path = explicit_path or (claude_map.get(key_clean) if (claude_map and key_clean) else None)
    if j_path is not None:
        try:
            j_size = os.stat(j_path).st_size
        except OSError:
            j_path = None
            j_size = None
        if j_path is not None and (
            u_rec is None
            or u_rec.get("fileSize") is None
            or j_size != u_rec["fileSize"]
        ):
            parsed = parse_claude_jsonl_usage(j_path)
            if parsed is not None and (parsed["in"] + parsed["cache"] + parsed["out"]) > 0:
                return parsed, j_path
    return u_rec, j_path
