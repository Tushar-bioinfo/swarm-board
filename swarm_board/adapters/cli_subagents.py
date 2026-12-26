"""Read-only adapter for Grok headless sessions, Codex subagents, Claude teams/subagents, and drop-in JSON runs."""

from __future__ import annotations

from collections import Counter, OrderedDict
import itertools
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any

from swarm_board.schema import (
    RateTable,
    UsageIndex,
    _UUID_RE,
    _safe_nonneg_int,
    bound_brief,
    build_agent_telemetry_quality,
    compute_dur_s,
    get_claude_jsonl_map,
    make_agent,
    make_flow,
    make_link,
    make_output,
    make_post,
    make_session_link,
    normalize_lab,
    normalize_state,
    parse_iso_ts,
    resolve_claude_usage,
    resolve_effort,
    to_iso_utc,
)

GROK_CLUSTER_WINDOW_S = 7200.0
GROK_STALE_THRESHOLD_S = 600.0
CLAUDE_STALE_THRESHOLD_S = 600.0
GROK_COST_TICKS_PER_USD = 1e10
TAIL_READ_BYTES = 24_576
_MISSING = object()
_LRU_CACHE_MAX = 256
_FLOWS_CACHE_MAX = 32
_CACHE_LOCK = threading.RLock()

_DEFAULT_RATE_TABLE = RateTable()
_DEFAULT_USAGE_INDEX = UsageIndex()
_CLAUDE_HEAD_CACHE: OrderedDict[str, tuple[int, int, str | None]] = OrderedDict()
_GROK_EVENTS_TRACE_CACHE: OrderedDict[str, tuple[int, int, list[list[Any]]]] = OrderedDict()
_GROK_EVENTS_DETAIL_CACHE: OrderedDict[str, tuple[int, int, tuple[list[list[Any]], list[dict[str, Any]], str | None]]] = OrderedDict()
_CLAUDE_TRACE_CACHE: OrderedDict[str, tuple[int, int, list[list[Any]]]] = OrderedDict()
_CLAUDE_SUB_DETAIL_CACHE: OrderedDict[str, tuple[int, int, tuple[list[list[Any]], list[dict[str, Any]]]]] = OrderedDict()
_GROK_SESSION_CACHE: OrderedDict[tuple[Any, ...], tuple[Any, ...]] = OrderedDict()
_GROK_FLOWS_CACHE: OrderedDict[tuple[Any, ...], tuple[Any, ...]] = OrderedDict()
_CODEX_FLOWS_CACHE: OrderedDict[tuple[str, str], tuple[Any, ...]] = OrderedDict()
_CLAUDE_FLOWS_CACHE: OrderedDict[tuple[Any, ...], tuple[Any, ...]] = OrderedDict()
_DROPIN_FLOWS_CACHE: OrderedDict[str, tuple[Any, ...]] = OrderedDict()
_TRUNCATED_CONTENT_RE = re.compile(r'"content"\s*:\s*"((?:\\.|[^"\\]){1,1024})')


def _lru_get(cache: OrderedDict[Any, Any], key: Any) -> Any:
    with _CACHE_LOCK:
        val = cache.get(key, _MISSING)
        if val is not _MISSING:
            cache.move_to_end(key)
        return val


def _lru_set(cache: OrderedDict[Any, Any], key: Any, val: Any, max_size: int) -> None:
    with _CACHE_LOCK:
        if key in cache:
            cache.move_to_end(key)
        cache[key] = val
        while len(cache) > max_size:
            cache.popitem(last=False)


def _stat_sig(path: Path | str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _stat_ino_sig(path: Path | str) -> tuple[int, int, int] | None:
    try:
        st = os.stat(path)
        return (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _safe_mtime(path: Path | str) -> float | None:
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


def _refresh_running_durations(
    flows: list[dict[str, Any]],
    now_ts: float,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in flows:
        agents = f.get("agents") or ()
        if not any(isinstance(a, dict) and a.get("state") == "running" for a in agents):
            out.append(f)
            continue
        new_agents = []
        for a in agents:
            if isinstance(a, dict) and a.get("state") == "running":
                a_copy = dict(a)
                a_copy["durS"] = compute_dur_s(a.get("startedAt"), None, is_running=True, now_ts=now_ts)
                new_agents.append(a_copy)
            else:
                new_agents.append(a)
        f_copy = dict(f)
        f_copy["agents"] = new_agents
        out.append(f_copy)
    return out


def _parse_grok_events_details(
    path: Path,
) -> tuple[list[list[Any]], list[dict[str, Any]], str | None]:
    """Parse tool counts, error events, and pending-approval phase from Grok events.jsonl."""
    key = str(path)
    try:
        st = path.stat()
    except OSError:
        return [], [], None
    cached = _lru_get(_GROK_EVENTS_DETAIL_CACHE, key)
    if cached is not _MISSING and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]

    counts: Counter[str] = Counter()
    error_buckets: dict[tuple[str, str], dict[str, Any]] = {}
    pending_perm = False
    turn_ended = False
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if (
                    '"tool_started"' not in line
                    and '"mcp_tool_call_started"' not in line
                    and 'error"' not in line
                    and '"failed"' not in line
                    and '"permission_' not in line
                    and '"turn_ended"' not in line
                ):
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                etype = str(obj.get("type") or "")
                if etype in ("tool_started", "mcp_tool_call_started"):
                    tname = obj.get("tool_name")
                    pending_perm = False  # it works again, so the question was answered
                    if isinstance(tname, str) and tname.strip():
                        counts[tname.strip()] += 1
                elif etype == "permission_requested":
                    pending_perm = True
                    turn_ended = False
                elif etype == "turn_ended" or etype.startswith("permission_"):
                    pending_perm = False
                    if etype == "turn_ended":
                        turn_ended = True

                err_val = obj.get("error")
                outcome = str(obj.get("outcome") or "").lower()
                if (
                    "error" in etype.lower()
                    or outcome == "failed"
                    or (isinstance(err_val, str) and err_val.strip())
                ):
                    raw_msg = (
                        err_val.strip()
                        if isinstance(err_val, str) and err_val.strip()
                        else str(obj.get("message") or obj.get("reason") or etype or "error")
                    )
                    short_msg = _truncate(raw_msg, 160) or "error"
                    ekind = etype or ("turn_failed" if outcome == "failed" else "error")
                    at_iso = to_iso_utc(parse_iso_ts(obj.get("ts") or obj.get("timestamp")))
                    bkey = (ekind, short_msg)
                    bucket = error_buckets.get(bkey)
                    if bucket is None:
                        error_buckets[bkey] = {
                            "kind": ekind,
                            "count": 1,
                            "msg": short_msg,
                            "message": short_msg,
                            "at": at_iso,
                        }
                    else:
                        bucket["count"] += 1
                        if at_iso:
                            bucket["at"] = at_iso
    except OSError:
        return [], [], None

    trace = [[name, count] for name, count in counts.most_common()]
    errors = sorted(error_buckets.values(), key=lambda e: (-e["count"], e["kind"]))
    phase = "waiting_approval" if (pending_perm and not turn_ended) else None
    result = (trace, errors, phase)
    _lru_set(_GROK_EVENTS_DETAIL_CACHE, key, (st.st_mtime_ns, st.st_size, result), _LRU_CACHE_MAX)
    return result


def _parse_grok_events_trace(path: Path) -> list[list[Any]]:
    """Parse tool call counts from a Grok session events.jsonl, cached by (mtime_ns, size)."""
    trace, _, _ = _parse_grok_events_details(path)
    return trace


def _parse_claude_subagent_details(path: Path) -> tuple[list[list[Any]], list[dict[str, Any]]]:
    """Parse tool_use counts and is_error tool_result entries from a Claude subagent JSONL."""
    key = str(path)
    try:
        st = path.stat()
    except OSError:
        return [], []
    cached = _lru_get(_CLAUDE_SUB_DETAIL_CACHE, key)
    if cached is not _MISSING and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]

    counts: Counter[str] = Counter()
    seen_tool_ids: set[str] = set()
    error_buckets: dict[str, dict[str, Any]] = {}
    try:
        with path.open("rb") as fh:
            for raw_line in fh:
                has_tu = b'"tool_use"' in raw_line
                has_err = b'"is_error"' in raw_line
                if not has_tu and not has_err:
                    continue
                try:
                    obj = json.loads(raw_line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                at_iso = to_iso_utc(parse_iso_ts(obj.get("timestamp") or obj.get("ts")))
                msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
                content = msg.get("content")
                if isinstance(content, list):
                    for part in content:
                        if not isinstance(part, dict):
                            continue
                        ptype = part.get("type")
                        if (
                            ptype == "tool_use"
                            and isinstance(part.get("name"), str)
                            and part["name"].strip()
                        ):
                            tid = part.get("id")
                            if isinstance(tid, str) and tid:
                                if tid in seen_tool_ids:
                                    continue
                                seen_tool_ids.add(tid)
                            counts[part["name"].strip()] += 1
                        elif ptype == "tool_result" and part.get("is_error") is True:
                            raw_c = part.get("content")
                            if isinstance(raw_c, list):
                                txt_parts = [
                                    str(x.get("text") or "")
                                    for x in raw_c
                                    if isinstance(x, dict) and x.get("text")
                                ]
                                err_txt = " ".join(txt_parts)
                            else:
                                err_txt = str(raw_c or "")
                            short_msg = _truncate(err_txt, 160) or "tool_error"
                            b = error_buckets.get(short_msg)
                            if b is None:
                                error_buckets[short_msg] = {
                                    "kind": "tool_error",
                                    "count": 1,
                                    "msg": short_msg,
                                    "message": short_msg,
                                    "at": at_iso,
                                }
                            else:
                                b["count"] += 1
                                if at_iso:
                                    b["at"] = at_iso
    except OSError:
        return [], []

    trace = [[name, count] for name, count in counts.most_common()]
    errors = sorted(error_buckets.values(), key=lambda e: (-e["count"], e["msg"]))
    res = (trace, errors)
    _lru_set(_CLAUDE_SUB_DETAIL_CACHE, key, (st.st_mtime_ns, st.st_size, res), _LRU_CACHE_MAX)
    return res


def _parse_claude_subagent_trace(path: Path) -> list[list[Any]]:
    """Parse tool_use counts from a Claude subagent JSONL, cached by (mtime_ns, size)."""
    trace, _ = _parse_claude_subagent_details(path)
    return trace


def load_grok_events_segments(events_path: str | Path) -> list[dict[str, Any]]:
    """Lazily extract event-sourced sub-turn execution segments from a Grok events.jsonl."""
    p = Path(events_path)
    if not p.is_file():
        return []
    segments: list[dict[str, Any]] = []
    cur_kind: str | None = None
    cur_start: float | None = None
    cur_tool: str | None = None

    def _close(end_ts: float) -> None:
        nonlocal cur_kind, cur_start, cur_tool
        if cur_kind is not None and cur_start is not None and end_ts > cur_start:
            seg: dict[str, Any] = {
                "kind": cur_kind,
                "startTs": round(cur_start, 3),
                "endTs": round(end_ts, 3),
                "source": "event",
            }
            if cur_tool:
                seg["label"] = cur_tool
            segments.append(seg)
        cur_kind = None
        cur_start = None
        cur_tool = None

    try:
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                ts = parse_iso_ts(obj.get("ts") or obj.get("timestamp"))
                if ts is None:
                    continue
                etype = str(obj.get("type") or "")
                if etype == "phase_changed":
                    phase = str(obj.get("phase") or "").lower()
                    new_kind = "model" if "model" in phase else ("tool" if "tool" in phase else "waiting")
                    _close(ts)
                    cur_kind = new_kind
                    cur_start = ts
                elif etype in ("tool_started", "mcp_tool_call_started"):
                    _close(ts)
                    cur_kind = "tool"
                    cur_start = ts
                    tn = obj.get("tool_name")
                    cur_tool = str(tn).strip() if isinstance(tn, str) and tn.strip() else None
                elif etype in ("tool_completed", "mcp_tool_call_completed"):
                    if cur_kind == "tool":
                        _close(ts)
                elif etype == "permission_requested":
                    _close(ts)
                    cur_kind = "waiting"
                    cur_start = ts
                elif etype == "permission_resolved":
                    if cur_kind == "waiting":
                        _close(ts)
                elif etype == "turn_ended":
                    _close(ts)
    except OSError:
        return []
    return segments


def load_claude_jsonl_segments(
    jsonl_path: str | Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Lazily extract derived sub-turn execution segments and per-message usage series from a Claude JSONL."""
    p = Path(jsonl_path)
    if not p.is_file():
        return [], []
    events: list[tuple[float, str, bool]] = []
    usage_by_msg: OrderedDict[str, tuple[float, int, int, int]] = OrderedDict()
    anon_idx = 0
    try:
        with p.open("rb") as fh:
            for raw_line in fh:
                try:
                    obj = json.loads(raw_line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                ts = parse_iso_ts(obj.get("timestamp") or obj.get("ts"))
                if ts is None:
                    continue
                otype = str(obj.get("type") or "")
                msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
                role = str(msg.get("role") or otype or "")
                content = msg.get("content")
                has_tool_use = isinstance(content, list) and any(
                    isinstance(part, dict) and part.get("type") == "tool_use"
                    for part in content
                )
                has_tool_res = isinstance(content, list) and any(
                    isinstance(part, dict) and part.get("type") == "tool_result"
                    for part in content
                )
                events.append((ts, role, has_tool_use or has_tool_res))

                usage = msg.get("usage")
                if isinstance(usage, dict):
                    u_in = _safe_nonneg_int(usage.get("input_tokens")) or 0
                    u_cr = _safe_nonneg_int(usage.get("cache_read_input_tokens")) or 0
                    u_cw = _safe_nonneg_int(usage.get("cache_creation_input_tokens")) or 0
                    u_out = _safe_nonneg_int(usage.get("output_tokens")) or 0
                    if u_in or u_cr or u_cw or u_out:
                        mid = msg.get("id")
                        rid = obj.get("requestId")
                        if isinstance(mid, str) and mid:
                            key = f"{mid}:{rid}" if isinstance(rid, str) and rid else mid
                        else:
                            anon_idx += 1
                            key = f"anon:{anon_idx}"
                        prev = usage_by_msg.get(key)
                        tup = (ts, u_in, u_cr + u_cw, u_out)
                        if prev is None or (u_in + u_cr + u_cw + u_out) >= (prev[1] + prev[2] + prev[3]):
                            usage_by_msg[key] = tup
    except OSError:
        return [], []

    usage_series = [
        {
            "at": to_iso_utc(ts),
            "ts": round(ts, 3),
            "in": u_in,
            "cache": u_ca,
            "out": u_out,
        }
        for ts, u_in, u_ca, u_out in sorted(usage_by_msg.values(), key=lambda x: x[0])
    ]

    if len(events) < 2:
        return [], usage_series

    events.sort(key=lambda e: e[0])
    segments: list[dict[str, Any]] = []
    for (t0, role0, has_tool0), (t1, role1, _) in zip(events, events[1:]):
        if t1 <= t0:
            continue
        dt = t1 - t0
        if role0 == "user" and has_tool0:
            kind = "model" if role1 == "assistant" else ("waiting" if dt > 5.0 else "tool")
        elif role0 == "assistant" and has_tool0:
            kind = "tool"
        elif role0 == "user":
            kind = "model" if role1 == "assistant" else ("waiting" if dt > 5.0 else "model")
        else:
            kind = "waiting" if dt > 5.0 else "model"
        if segments and segments[-1]["kind"] == kind and abs(segments[-1]["endTs"] - t0) < 0.05:
            segments[-1]["endTs"] = round(t1, 3)
        else:
            segments.append(
                {
                    "kind": kind,
                    "startTs": round(t0, 3),
                    "endTs": round(t1, 3),
                    "source": "gap",
                }
            )
    return segments, usage_series


def _bound_hint(text: Any, limit: int = 400) -> str | None:
    """Strip outer whitespace and bound a label hint string to `limit` chars."""
    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    if not cleaned:
        return None
    return cleaned[:limit]


def _read_head_ts(path: Path, max_lines: int = 6) -> float | None:
    """Timestamp of the first dated line: when the session really started."""
    try:
        with path.open("rb") as fh:
            for raw in itertools.islice(fh, max_lines):
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                ts = parse_iso_ts(obj.get("timestamp") or obj.get("ts")) if isinstance(obj, dict) else None
                if ts is not None:
                    return ts
    except OSError:
        pass
    return None


def _read_head_user_prompt(
    path: Path,
    *,
    max_bytes: int = 32_768,
    max_lines: int = 6,
    limit: int = 360,
) -> str | None:
    """Read a bounded head snippet of the first user prompt in a Claude subagent JSONL."""
    key = str(path)
    try:
        st = path.stat()
    except OSError:
        return None
    cached = _lru_get(_CLAUDE_HEAD_CACHE, key)
    if cached is not _MISSING and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]

    result: str | None = None
    try:
        with path.open("rb") as fh:
            raw = fh.read(max_bytes)
        for line_bytes in raw.splitlines()[:max_lines]:
            line_str = line_bytes.decode("utf-8", errors="replace").strip()
            if not line_str:
                continue
            try:
                obj = json.loads(line_str)
            except ValueError:
                if '"user"' in line_str[:256]:
                    m = _TRUNCATED_CONTENT_RE.search(line_str[:2048])
                    if m:
                        try:
                            extracted = json.loads(f'"{m.group(1)}"')
                        except ValueError:
                            extracted = m.group(1)
                        result = _bound_hint(extracted, limit)
                        if result:
                            break
                continue
            if not isinstance(obj, dict):
                continue
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            if obj.get("type") == "user" or msg.get("role") == "user":
                content = msg.get("content")
                if isinstance(content, str):
                    result = _bound_hint(content, limit)
                    if result:
                        break
                elif isinstance(content, list):
                    for part in content:
                        if (
                            isinstance(part, dict)
                            and part.get("type") == "text"
                            and isinstance(part.get("text"), str)
                        ):
                            result = _bound_hint(part["text"], limit)
                            if result:
                                break
                    if result:
                        break
    except OSError:
        return None

    _lru_set(_CLAUDE_HEAD_CACHE, key, (st.st_mtime_ns, st.st_size, result), _LRU_CACHE_MAX)
    return result


def _safe_json_load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None


def _truncate(text: str | None, limit: int = 160) -> str | None:
    if not text:
        return None
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return None
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def _read_tail_jsonl(path: Path, *, max_bytes: int = TAIL_READ_BYTES, max_lines: int = 40) -> list[dict[str, Any]]:
    """Read the last JSONL objects from a file without loading multi-MB files into memory."""
    try:
        st = path.stat()
        if st.st_size <= 0:
            return []
        with path.open("rb") as fh:
            if st.st_size > max_bytes:
                fh.seek(st.st_size - max_bytes)
                raw = fh.read()
                # Drop partial first line after seek.
                nl = raw.find(b"\n")
                if nl != -1:
                    raw = raw[nl + 1 :]
            else:
                raw = fh.read()
    except OSError:
        return []

    out: list[dict[str, Any]] = []
    for line in raw.decode("utf-8", errors="replace").splitlines()[-max_lines:]:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def load_grok_chat_history(path: str | Path, limit: int = 50) -> list[dict[str, Any]]:
    """Lazily read the latest chat messages from a Grok chat_history.jsonl file."""
    p = Path(path)
    if not p.is_file():
        return []
    messages: list[dict[str, Any]] = []
    try:
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                role = str(obj.get("type") or obj.get("role") or "unknown")
                content = obj.get("content")
                if not isinstance(content, str):
                    content = json.dumps(content, ensure_ascii=False) if content is not None else ""
                messages.append(
                    {
                        "role": role,
                        "content": content[:8192],
                        "at": to_iso_utc(parse_iso_ts(obj.get("ts") or obj.get("timestamp"))),
                    }
                )
    except OSError:
        return []
    return messages[-max(1, int(limit)) :]


# ---------------------------------------------------------------------------
# 1. Grok Headless Sessions
# ---------------------------------------------------------------------------


def _parse_grok_session(
    session_dir: Path,
    *,
    rate_table: RateTable,
    now_ts: float,
    use_cache: bool = True,
) -> dict[str, Any] | None:
    summary_path = session_dir / "summary.json"
    usage_path = session_dir / "usage.json"
    events_path = session_dir / "events.jsonl"
    chat_path = session_dir / "chat_history.jsonl"
    sess_sig = (
        _stat_sig(summary_path),
        _stat_sig(usage_path),
        _stat_sig(events_path),
        _stat_sig(chat_path),
    )
    sess_key = (str(session_dir), rate_table.cache_signature())
    if use_cache:
        cached = _lru_get(_GROK_SESSION_CACHE, sess_key)
        if cached is not _MISSING:
            c_sig, c_parsed = cached
            if c_sig == sess_sig:
                if c_parsed is None:
                    return None
                c_state = c_parsed["state"]
                c_ref = c_parsed.get("ref_mtime")
                if c_state not in ("running", "waiting", "queued") or (
                    c_ref is not None and (now_ts - c_ref) <= GROK_STALE_THRESHOLD_S
                ):
                    return c_parsed

    summary = _safe_json_load(summary_path)
    if not isinstance(summary, dict):
        if use_cache:
            _lru_set(_GROK_SESSION_CACHE, sess_key, (sess_sig, None), _LRU_CACHE_MAX)
        return None
    if summary.get("session_kind") != "headless":
        if use_cache:
            _lru_set(_GROK_SESSION_CACHE, sess_key, (sess_sig, None), _LRU_CACHE_MAX)
        return None

    info = summary.get("info") if isinstance(summary.get("info"), dict) else {}
    sid = str(info.get("id") or session_dir.name).strip()
    if not sid:
        if use_cache:
            _lru_set(_GROK_SESSION_CACHE, sess_key, (sess_sig, None), _LRU_CACHE_MAX)
        return None

    cwd = str(info.get("cwd") or summary.get("git_root_dir") or "").strip()
    title = str(
        summary.get("generated_title")
        or summary.get("session_summary")
        or f"Grok {sid[:8]}"
    ).strip()

    created_ts = parse_iso_ts(summary.get("created_at"))
    updated_ts = parse_iso_ts(summary.get("updated_at") or summary.get("last_active_at"))

    usage_doc = _safe_json_load(usage_path)
    usage_sess = (
        usage_doc.get("session")
        if isinstance(usage_doc, dict) and isinstance(usage_doc.get("session"), dict)
        else {}
    )

    model = str(
        usage_sess.get("primaryModelId")
        or summary.get("current_model_id")
        or "grok"
    ).strip()

    in_raw = int(usage_sess.get("inputTokens") or 0)
    out_tok = int(usage_sess.get("outputTokens") or 0)
    cache_read = int(usage_sess.get("cachedReadTokens") or 0)
    cache_write = int(usage_sess.get("cacheCreationTokens") or 0)
    non_cached_in = max(0, in_raw - cache_read - cache_write)

    tokens: dict[str, int] | None = None
    if in_raw or out_tok or cache_read or cache_write:
        tokens = {
            "in": non_cached_in,
            "cache": cache_read + cache_write,
            "out": out_tok,
        }

    cost_usd: float | None = None
    cost_estimated = True
    cost_ticks = usage_sess.get("costUsdTicks")
    if isinstance(cost_ticks, (int, float)) and cost_ticks > 0:
        cost_usd = round(float(cost_ticks) / GROK_COST_TICKS_PER_USD, 4)
        cost_estimated = False
    elif tokens is not None:
        cost_usd = rate_table.estimate_cost_usd(
            model,
            tokens,
            cache_read=cache_read,
            cache_write=cache_write,
        )

    # Tail-inspect events.jsonl and chat_history.jsonl (never read updates.jsonl).
    state = "done"
    tail_events = _read_tail_jsonl(events_path) if events_path.is_file() else []
    turn_outcome: str | None = None
    for ev in reversed(tail_events):
        if ev.get("type") == "turn_ended":
            turn_outcome = str(ev.get("outcome") or "").lower()
            break

    last_assistant: str | None = None
    tail_chat = _read_tail_jsonl(chat_path) if chat_path.is_file() else []
    for msg in reversed(tail_chat):
        if msg.get("type") == "assistant" and isinstance(msg.get("content"), str) and msg["content"].strip():
            last_assistant = msg["content"].strip()
            break

    ref_mtime = updated_ts
    for probe in (events_path, chat_path, summary_path):
        m = _safe_mtime(probe)
        if m is not None and (ref_mtime is None or m > ref_mtime):
            ref_mtime = m

    if turn_outcome:
        state = normalize_state(turn_outcome)
        if state in ("running", "waiting", "queued") and (
            ref_mtime is None or (now_ts - ref_mtime) > GROK_STALE_THRESHOLD_S
        ):
            state = "stale"
    else:
        if last_assistant:
            state = "done"
        elif ref_mtime is not None and (now_ts - ref_mtime) <= GROK_STALE_THRESHOLD_S:
            state = "running"
        else:
            state = "stale"

    chat_size: int | None = None
    try:
        if chat_path.is_file():
            chat_size = chat_path.stat().st_size
    except OSError:
        chat_size = None

    g_trace, g_errors, g_phase = (
        _parse_grok_events_details(events_path) if events_path.is_file() else ([], [], None)
    )
    if g_phase == "waiting_approval":
        asked = _safe_mtime(events_path)  # not ref_mtime: another file may be newer than the question
        if asked is not None and (now_ts - asked) <= GROK_STALE_THRESHOLD_S:
            state = "waiting"  # asked for permission after its last finished turn
        else:
            g_phase = None

    parsed = {
        "sid": sid,
        "cwd": cwd,
        "title": title,
        "generated_title": _bound_hint(summary.get("generated_title"), 400),
        "session_summary": _bound_hint(summary.get("session_summary"), 360),
        "model": model,
        "reasoning_effort": summary.get("reasoning_effort"),
        "created_ts": created_ts,
        "updated_ts": updated_ts,
        "ref_mtime": ref_mtime,
        "state": state,
        "tokens": tokens,
        "cache_read": cache_read,
        "cost_usd": cost_usd,
        "cost_estimated": cost_estimated,
        "model_calls": usage_sess.get("modelCalls"),
        "trace": g_trace,
        "errors": g_errors,
        "phase": g_phase,
        "last": _truncate(summary.get("last_turn_summary") or last_assistant, 160),
        "result": _truncate(last_assistant or summary.get("last_turn_summary"), 400),
        "chat_path": str(chat_path) if chat_path.is_file() else None,
        "chat_size": chat_size,
    }
    if use_cache:
        _lru_set(_GROK_SESSION_CACHE, sess_key, (sess_sig, parsed), _LRU_CACHE_MAX)
    return parsed


def _discover_grok_flows(
    grok_sessions_root: Path,
    *,
    rate_table: RateTable,
    now_ts: float,
    use_cache: bool = True,
) -> list[dict[str, Any]]:
    if not grok_sessions_root.is_dir():
        return []

    sess_dirs: list[tuple[str, Path]] = []
    tree_sigs: list[Any] = []
    try:
        with os.scandir(grok_sessions_root) as proj_it:
            proj_entries = sorted(
                (e for e in proj_it if e.is_dir()),
                key=lambda e: e.name,
            )
    except OSError:
        return []

    for p_entry in proj_entries:
        pdir = Path(p_entry.path)
        try:
            with os.scandir(pdir) as sess_it:
                s_entries = sorted(
                    (e for e in sess_it if e.is_dir()),
                    key=lambda e: e.name,
                )
        except OSError:
            continue
        s_sigs: list[Any] = []
        for s_entry in s_entries:
            sdir = Path(s_entry.path)
            sess_dirs.append((p_entry.name, sdir))
            if use_cache:
                s_sigs.append(
                    (
                        s_entry.name,
                        _stat_sig(sdir / "summary.json"),
                        _stat_sig(sdir / "usage.json"),
                        _stat_sig(sdir / "events.jsonl"),
                        _stat_sig(sdir / "chat_history.jsonl"),
                    )
                )
        if use_cache:
            tree_sigs.append((p_entry.name, tuple(s_sigs)))

    rt_sig = rate_table.cache_signature()
    cache_key = (str(grok_sessions_root), rt_sig)
    sig = tuple(tree_sigs) if use_cache else None
    if use_cache and sig is not None:
        cached = _lru_get(_GROK_FLOWS_CACHE, cache_key)
        if cached is not _MISSING:
            c_sig, c_running_mtimes, c_flows = cached
            if c_sig == sig and not any(
                rm is None or (now_ts - rm) > GROK_STALE_THRESHOLD_S
                for rm in c_running_mtimes
            ):
                return _refresh_running_durations(c_flows, now_ts)

    sessions_by_cwd: dict[str, list[dict[str, Any]]] = {}
    running_ref_mtimes: list[float | None] = []
    for proj_name, sdir in sess_dirs:
        parsed = _parse_grok_session(
            sdir,
            rate_table=rate_table,
            now_ts=now_ts,
            use_cache=use_cache,
        )
        if parsed is None:
            continue
        if parsed["state"] in ("running", "waiting", "queued"):
            running_ref_mtimes.append(parsed.get("ref_mtime"))
        cwd_key = parsed["cwd"] or proj_name
        sessions_by_cwd.setdefault(cwd_key, []).append(parsed)

    flows: list[dict[str, Any]] = []
    for cwd_key, items in sessions_by_cwd.items():
        items.sort(key=lambda s: s["created_ts"] or 0.0)
        # Cluster sessions sharing the same cwd within a 2-hour window.
        clusters: list[list[dict[str, Any]]] = []
        for item in items:
            ts = item["created_ts"] or 0.0
            if not clusters:
                clusters.append([item])
                continue
            prev_ts = clusters[-1][-1]["created_ts"] or 0.0
            if abs(ts - prev_ts) <= GROK_CLUSTER_WINDOW_S:
                clusters[-1].append(item)
            else:
                clusters.append([item])

        for cluster in clusters:
            first = cluster[0]
            cwd = first["cwd"] or None
            project_name = Path(cwd).name if cwd else cwd_key
            starts = [s["created_ts"] for s in cluster if s["created_ts"] is not None]
            ends = [
                s["updated_ts"] or s["created_ts"]
                for s in cluster
                if (s["updated_ts"] or s["created_ts"]) is not None
            ]
            flow_start = to_iso_utc(min(starts)) if starts else None
            flow_updated = to_iso_utc(max(ends)) if ends else flow_start

            agents: list[dict[str, Any]] = []
            outputs: list[dict[str, Any]] = []
            for s in cluster:
                s_start = to_iso_utc(s["created_ts"])
                s_end = to_iso_utc(s["updated_ts"]) if s["state"] != "running" else None
                dur_s = compute_dur_s(
                    s_start,
                    s_end,
                    is_running=(s["state"] == "running"),
                    now_ts=now_ts,
                )
                out_ids: list[str] = []
                if s["chat_path"]:
                    out_id = f"grok-chat-{s['sid'][:8]}"
                    outputs.append(
                        make_output(
                            out_id,
                            "transcript",
                            f"{s['title']} (chat history)",
                            path=s["chat_path"],
                            size=s["chat_size"],
                            by=s["sid"],
                            at=s_end or s_start,
                            body=None,
                            meta={
                                "sessionId": s["sid"],
                                "reasoningEffort": s["reasoning_effort"],
                                "modelCalls": s["model_calls"],
                            },
                        )
                    )
                    out_ids.append(out_id)

                links = []
                slink = make_session_link("grok", s["sid"])
                if slink:
                    links.append(slink)

                effort, effort_src = resolve_effort(s.get("reasoning_effort"), model=s["model"])
                last_act_iso = to_iso_utc(s.get("updated_ts") or s.get("ref_mtime"))
                agent = make_agent(
                    s["sid"],
                    s["title"],
                    parent=None,
                    role="worker",
                    lab="xai",
                    model=s["model"],
                    provider="xai",
                    state=s["state"],
                    started_at=s_start,
                    ended_at=s_end,
                    dur_s=dur_s,
                    tokens=s["tokens"],
                    cost_usd=s["cost_usd"],
                    errors=s.get("errors") or [],
                    trace=s.get("trace") or [],
                    last=s["last"],
                    result=s["result"],
                    links=links,
                    output_ids=out_ids,
                    effort=effort,
                    effort_source=effort_src,
                    cost_estimated=bool(s.get("cost_estimated", True)),
                    last_activity_at=last_act_iso,
                    brief=bound_brief(s.get("session_summary"), 300),
                    phase=s.get("phase"),
                )
                if s["tokens"] is not None:
                    agent["cacheRead"] = s["cache_read"]
                agent["telemetryQuality"] = build_agent_telemetry_quality(agent, harness="grok")
                raw_title = s["generated_title"] or (
                    _bound_hint(s["title"], 400)
                    if s["title"] != s["session_summary"]
                    else None
                )
                agent["_labelHint"] = {
                    "prompt": s["session_summary"],
                    "slug": None,
                    "planTask": None,
                    "rawTitle": raw_title,
                }
                agents.append(agent)

            agents.sort(
                key=lambda a: (parse_iso_ts(a.get("startedAt")) or 0.0, str(a.get("id") or ""))
            )

            if len(cluster) == 1:
                flow_title = first["title"]
            else:
                flow_title = f"Grok headless ({len(cluster)} runs) — {project_name}"

            flows.append(
                make_flow(
                    f"grok:{first['sid'][:12]}",
                    flow_title,
                    project=project_name,
                    project_root=cwd,
                    harness="grok",
                    kind="flat",
                    started_at=flow_start,
                    updated_at=flow_updated,
                    agents=agents,
                    outputs=outputs,
                )
            )

    if use_cache and sig is not None:
        _lru_set(_GROK_FLOWS_CACHE, cache_key, (sig, running_ref_mtimes, flows), _FLOWS_CACHE_MAX)

    return flows


# ---------------------------------------------------------------------------
# 2. Codex Subagents (read-only SQLite)
# ---------------------------------------------------------------------------


def _discover_codex_flows(
    codex_db_path: Path,
    *,
    rate_table: RateTable,
    usage_index: UsageIndex,
    now_ts: float,
    use_cache: bool = True,
) -> list[dict[str, Any]]:
    if not codex_db_path.is_file():
        return []

    db_sig = _stat_ino_sig(codex_db_path)
    wal_sig = _stat_ino_sig(f"{codex_db_path}-wal")
    rt_sig = rate_table.cache_signature()
    ui_sig = _stat_ino_sig(usage_index.path)
    fast_sig = (db_sig, wal_sig, rt_sig, ui_sig)
    meta_sig = (db_sig[0] if db_sig else None, rt_sig, ui_sig)
    cache_key = (str(codex_db_path), str(usage_index.path))

    cached = _lru_get(_CODEX_FLOWS_CACHE, cache_key) if use_cache else _MISSING
    if cached is not _MISSING:
        c_fast_sig, c_meta_sig, c_watermark, c_flows = cached
        if c_fast_sig == fast_sig:
            return c_flows

    rows: list[dict[str, Any]] = []
    parents: dict[str, dict[str, Any]] = {}
    con: sqlite3.Connection | None = None
    watermark: tuple[int, str] = (0, "")
    try:
        uri = f"file:{codex_db_path}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=1.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only = ON;")
        con.execute("PRAGMA busy_timeout = 1000;")

        cols = {r[1] for r in con.execute("PRAGMA table_info(threads)")}
        if not cols:
            return []

        upd_col = "updated_at_ms" if "updated_at_ms" in cols else ("updated_at" if "updated_at" in cols else None)
        upd_expr = f"COALESCE(MAX({upd_col}), '')" if upd_col else "''"
        wm_row = con.execute(f"SELECT COUNT(*), {upd_expr} FROM threads").fetchone()
        watermark = (int(wm_row[0] or 0), str(wm_row[1] or "")) if wm_row else (0, "")

        if cached is not _MISSING:
            _, c_meta_sig, c_watermark, c_flows = cached
            if c_meta_sig == meta_sig and c_watermark == watermark:
                _lru_set(_CODEX_FLOWS_CACHE, cache_key, (fast_sig, meta_sig, watermark, c_flows), _FLOWS_CACHE_MAX)
                return c_flows

        where_parts: list[str] = []
        if "agent_nickname" in cols:
            where_parts.append("agent_nickname IS NOT NULL")
        if "attached_thread_parent_id" in cols:
            where_parts.append("attached_thread_parent_id IS NOT NULL")
        if "source" in cols:
            where_parts.append("source LIKE '%subagent%'")
        if not where_parts:
            if use_cache:
                _lru_set(_CODEX_FLOWS_CACHE, cache_key, (fast_sig, meta_sig, watermark, []), _FLOWS_CACHE_MAX)
            return []

        query = f"SELECT * FROM threads WHERE {' OR '.join(where_parts)}"
        rows = [dict(r) for r in con.execute(query).fetchall()]
        if not rows:
            if use_cache:
                _lru_set(_CODEX_FLOWS_CACHE, cache_key, (fast_sig, meta_sig, watermark, []), _FLOWS_CACHE_MAX)
            return []

        parent_ids = {
            str(r["attached_thread_parent_id"])
            for r in rows
            if r.get("attached_thread_parent_id")
        }
        if parent_ids:
            placeholders = ",".join("?" for _ in parent_ids)
            for pr in con.execute(
                f"SELECT * FROM threads WHERE id IN ({placeholders})",
                tuple(parent_ids),
            ).fetchall():
                d = dict(pr)
                parents[str(d["id"])] = d
    except sqlite3.Error:
        return []
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass

    # Group subagents by parent/root thread id.
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        pid = str(r.get("attached_thread_parent_id") or r.get("id"))
        groups.setdefault(pid, []).append(r)

    flows: list[dict[str, Any]] = []
    for root_id, members in groups.items():
        parent_row = parents.get(root_id)
        all_rows = ([parent_row] if parent_row else []) + members
        cwd = str(
            (parent_row or members[0]).get("cwd") or ""
        ).strip() or None

        agents: list[dict[str, Any]] = []
        starts: list[float] = []
        ends: list[float] = []

        seen_ids: set[str] = set()
        for r in all_rows:
            tid = str(r.get("id") or "").strip()
            if not tid or tid in seen_ids:
                continue
            seen_ids.add(tid)

            is_parent = parent_row is not None and tid == str(parent_row.get("id"))
            c_ts = parse_iso_ts(r.get("created_at_ms") or r.get("created_at"))
            u_ts = parse_iso_ts(r.get("updated_at_ms") or r.get("updated_at"))
            if c_ts is not None:
                starts.append(c_ts)
            if u_ts is not None:
                ends.append(u_ts)

            u_rec = usage_index.get(tid)
            model = str(r.get("model") or (u_rec or {}).get("model") or "codex").strip()
            tokens: dict[str, int] | None = None
            cost_usd: float | None = None
            cost_estimated = True
            tokens_estimated = False
            if u_rec:
                tokens = {"in": u_rec["in"], "cache": u_rec["cache"], "out": u_rec["out"]}
                cost_usd = u_rec.get("costUsd")
                if cost_usd is not None:
                    cost_estimated = False
                else:
                    cost_usd = rate_table.estimate_cost_usd(
                        model,
                        tokens,
                        cache_read=u_rec.get("cacheRead"),
                        cache_write=u_rec.get("cacheWrite"),
                    )
            elif r.get("tokens_used"):
                tokens = {"in": int(r["tokens_used"]), "cache": 0, "out": 0}
                tokens_estimated = True
                cost_usd = rate_table.estimate_cost_usd(model, tokens)

            links = []
            slink = make_session_link("codex", tid)
            if slink:
                links.append(slink)

            name = str(
                r.get("agent_nickname")
                or r.get("name")
                or r.get("title")
                or tid[:8]
            ).strip()
            role = "coordinator" if is_parent else str(r.get("agent_role") or "worker")
            parent_ref = None if is_parent else (str(parent_row["id"]) if parent_row else None)

            s_iso = to_iso_utc(c_ts)
            e_iso = to_iso_utc(u_ts)
            effort, effort_src = resolve_effort(r.get("reasoning_effort"), model=model)
            codex_brief = bound_brief(r.get("first_user_message") or r.get("preview"), 300)
            agent = make_agent(
                tid,
                name,
                parent=parent_ref,
                role=role,
                lab="openai",
                model=model,
                provider="openai",
                state="done",
                started_at=s_iso,
                ended_at=e_iso,
                dur_s=compute_dur_s(s_iso, e_iso, is_running=False, now_ts=now_ts),
                tokens=tokens,
                cost_usd=cost_usd,
                last=_truncate(r.get("preview") or r.get("first_user_message"), 160),
                links=links,
                effort=effort,
                effort_source=effort_src,
                cost_estimated=cost_estimated,
                last_activity_at=e_iso,
                brief=codex_brief,
            )
            if u_rec and tokens is not None and u_rec.get("cacheRead") is not None:
                agent["cacheRead"] = u_rec["cacheRead"]
            agent["telemetryQuality"] = build_agent_telemetry_quality(
                agent, harness="codex", tokens_estimated=tokens_estimated
            )
            agent["_labelHint"] = {
                "prompt": _bound_hint(
                    r.get("first_user_message") or r.get("preview"),
                    360,
                ),
                "slug": _bound_hint(r.get("agent_nickname"), 400),
                "planTask": None,
                "rawTitle": _bound_hint(r.get("title") or r.get("name") or name, 400),
            }
            agents.append(agent)

        agents.sort(
            key=lambda a: (
                0 if a.get("parent") is None else 1,
                parse_iso_ts(a.get("startedAt")) or 0.0,
                str(a.get("id") or ""),
            )
        )

        flow_title = str(
            (parent_row or members[0]).get("title")
            or (parent_row or members[0]).get("name")
            or f"Codex subagents {root_id[:8]}"
        ).strip()
        flow_links = []
        rlink = make_session_link("codex", root_id)
        if rlink:
            flow_links.append(rlink)

        flows.append(
            make_flow(
                f"codex:{root_id}",
                flow_title,
                project_root=cwd,
                harness="codex",
                kind="tree" if parent_row else "flat",
                started_at=to_iso_utc(min(starts)) if starts else None,
                updated_at=to_iso_utc(max(ends)) if ends else None,
                agents=agents,
                links=flow_links,
            )
        )

    if use_cache:
        _lru_set(_CODEX_FLOWS_CACHE, cache_key, (fast_sig, meta_sig, watermark, flows), _FLOWS_CACHE_MAX)

    return flows


# ---------------------------------------------------------------------------
# 3. Claude Code Teams & Subagents
# ---------------------------------------------------------------------------


def _scan_claude_subagent_files(projects_dir: Path) -> list[Path]:
    """Scan ~/.claude/projects/*/subagents/agent-*.jsonl and */*/subagents/agent-*.jsonl via os.scandir."""
    out: list[Path] = []
    if not projects_dir.is_dir():
        return out
    try:
        real_projects = os.path.realpath(projects_dir)
    except OSError:
        return out
    projects_prefix = real_projects + os.sep

    def _contained(path_str: str) -> str | None:
        try:
            real_p = os.path.realpath(path_str)
        except OSError:
            return None
        if real_p == real_projects or real_p.startswith(projects_prefix):
            return real_p
        return None

    try:
        with os.scandir(projects_dir) as proj_it:
            proj_entries = [e for e in proj_it if e.is_dir()]
    except OSError:
        return out

    for p_entry in proj_entries:
        if _contained(p_entry.path) is None:
            continue
        sub_dir = os.path.join(p_entry.path, "subagents")
        if os.path.isdir(sub_dir) and _contained(sub_dir) is not None:
            try:
                with os.scandir(sub_dir) as sub_it:
                    for sf in sub_it:
                        if sf.name.startswith("agent-") and sf.name.endswith(".jsonl") and sf.is_file():
                            real_sf = _contained(sf.path)
                            if real_sf is not None:
                                out.append(Path(sf.path))
            except OSError:
                pass
        try:
            with os.scandir(p_entry.path) as child_it:
                child_dirs = [e for e in child_it if e.is_dir() and e.name != "subagents"]
        except OSError:
            continue
        for c_entry in child_dirs:
            if _contained(c_entry.path) is None:
                continue
            sub_dir2 = os.path.join(c_entry.path, "subagents")
            if not os.path.isdir(sub_dir2) or _contained(sub_dir2) is None:
                continue
            try:
                with os.scandir(sub_dir2) as sub_it2:
                    for sf in sub_it2:
                        if sf.name.startswith("agent-") and sf.name.endswith(".jsonl") and sf.is_file():
                            real_sf = _contained(sf.path)
                            if real_sf is not None:
                                out.append(Path(sf.path))
            except OSError:
                continue
    out.sort()
    return out


def _discover_claude_flows(
    claude_root: Path,
    *,
    rate_table: RateTable,
    usage_index: UsageIndex,
    now_ts: float,
    use_cache: bool = True,
) -> list[dict[str, Any]]:
    if not claude_root.is_dir():
        return []

    teams_dir = claude_root / "teams"
    tasks_root = claude_root / "tasks"
    projects_dir = claude_root / "projects"

    team_configs: list[Path] = []
    team_sigs: list[Any] = []
    if teams_dir.is_dir():
        try:
            with os.scandir(teams_dir) as t_it:
                t_entries = sorted((e for e in t_it if e.is_dir()), key=lambda e: e.name)
            for t_entry in t_entries:
                cfg_path = Path(t_entry.path) / "config.json"
                if cfg_path.is_file():
                    team_configs.append(cfg_path)
                    if use_cache:
                        tdir = tasks_root / t_entry.name
                        t_task_sigs: list[Any] = []
                        if tdir.is_dir():
                            try:
                                with os.scandir(tdir) as tf_it:
                                    t_task_sigs = sorted(
                                        (tf.name, _stat_sig(tf.path))
                                        for tf in tf_it
                                        if tf.name.endswith(".json") and tf.is_file()
                                    )
                            except OSError:
                                t_task_sigs = []
                        team_sigs.append((t_entry.name, _stat_sig(cfg_path), tuple(t_task_sigs)))
        except OSError:
            team_configs = []

    subagent_files = _scan_claude_subagent_files(projects_dir)
    claude_map = get_claude_jsonl_map(claude_root) if claude_root.is_dir() else {}
    rt_sig = rate_table.cache_signature()
    ui_sig = _stat_ino_sig(usage_index.path)
    cache_key = (str(claude_root), rt_sig, str(usage_index.path))
    if use_cache:
        sub_sigs = tuple((str(sf), _stat_sig(sf)) for sf in subagent_files)
        parent_jsonl_sigs = tuple(
            (str(claude_map[pk]), _stat_sig(claude_map[pk]))
            for pk in sorted({sf.parent.parent.name for sf in subagent_files})
            if pk in claude_map
        )
        claude_sig = (tuple(team_sigs), sub_sigs, parent_jsonl_sigs, rt_sig, ui_sig)
        cached = _lru_get(_CLAUDE_FLOWS_CACHE, cache_key)
        if cached is not _MISSING:
            c_sig, c_claude_res, c_local_parent_sigs, c_running_mtimes, c_flows = cached
            claude_res_ok = all(
                (str(claude_map[sid]) if sid in claude_map else None) == c_path
                and (_stat_sig(claude_map[sid]) if sid in claude_map else None) == c_stat
                for sid, c_path, c_stat in c_claude_res
            )
            local_parents_ok = all(_stat_sig(Path(p)) == st for p, st in c_local_parent_sigs)
            if (
                c_sig == claude_sig
                and claude_res_ok
                and local_parents_ok
                and not any(
                    rm is None or (now_ts - rm) > CLAUDE_STALE_THRESHOLD_S
                    for rm in c_running_mtimes
                )
            ):
                return _refresh_running_durations(c_flows, now_ts)
    else:
        claude_sig = None

    flows: list[dict[str, Any]] = []
    running_team_mtimes: list[float | None] = []
    tracked_claude_sids: set[str] = set()
    tracked_local_parents: set[str] = set()

    # 3a. Claude teams: ~/.claude/teams/*/config.json + ~/.claude/tasks/*/*.json
    for cfg_path in team_configs:
        cfg = _safe_json_load(cfg_path)
        if not isinstance(cfg, dict):
            continue
        team_name = str(cfg.get("name") or cfg_path.parent.name).strip()
        members = cfg.get("members") if isinstance(cfg.get("members"), list) else []

        cfg_mtime = _safe_mtime(cfg_path)
        team_mtimes: list[float] = [cfg_mtime] if cfg_mtime is not None else []

        # Load optional tasks for this team.
        team_tasks: list[dict[str, Any]] = []
        tdir = tasks_root / team_name
        if tdir.is_dir():
            try:
                with os.scandir(tdir) as tf_it:
                    tfiles = sorted(
                        (Path(tf.path) for tf in tf_it if tf.name.endswith(".json") and tf.is_file()),
                        key=lambda p: p.name,
                    )
                for tf in tfiles:
                    tm = _safe_mtime(tf)
                    if tm is not None:
                        team_mtimes.append(tm)
                    td = _safe_json_load(tf)
                    if isinstance(td, dict):
                        team_tasks.append(td)
            except OSError:
                pass

        team_latest_mtime = max(team_mtimes) if team_mtimes else None

        agents: list[dict[str, Any]] = []
        starts: list[float] = []
        cwd = str(cfg.get("cwd") or "").strip() or None
        member_ids = {
            str(m.get("agentId") or m.get("name") or "").strip()
            for m in members
            if isinstance(m, dict)
        }
        member_ids.discard("")
        lead_id = str(cfg.get("leadAgentId") or "").strip() or None
        for m in members:
            if not isinstance(m, dict):
                continue
            m_id = str(m.get("agentId") or m.get("name") or "").strip()
            if not m_id:
                continue
            m_name = str(m.get("name") or m_id)
            m_model = str(m.get("model") or "claude").strip()
            sid = str(m.get("sessionId") or m_id).strip()
            if sid:
                tracked_claude_sids.add(sid)
            joined_ts = parse_iso_ts(m.get("joinedAt") or cfg.get("createdAt"))
            if joined_ts is not None:
                starts.append(joined_ts)

            u_rec, _ = resolve_claude_usage(sid, usage_index=usage_index, claude_map=claude_map)
            tokens = (
                {"in": u_rec["in"], "cache": u_rec["cache"], "out": u_rec["out"]}
                if u_rec
                else None
            )
            rec_model = u_rec.get("model") if u_rec else None
            if rec_model and (not m_model or m_model.lower() == "claude"):
                m_model = rec_model
            cost_usd = u_rec.get("costUsd") if u_rec else None
            cost_estimated = False if cost_usd is not None else True
            if cost_usd is None and tokens is not None:
                cost_usd = rate_table.estimate_cost_usd(
                    m_model,
                    tokens,
                    cache_read=u_rec.get("cacheRead") if u_rec else None,
                    cache_write=u_rec.get("cacheWrite") if u_rec else None,
                    cache_write_1h=u_rec.get("cacheWrite1h") if u_rec else None,
                )
                if cost_usd is None and rec_model and rec_model != m_model:
                    cost_usd = rate_table.estimate_cost_usd(
                        rec_model,
                        tokens,
                        cache_read=u_rec.get("cacheRead") if u_rec else None,
                        cache_write=u_rec.get("cacheWrite") if u_rec else None,
                        cache_write_1h=u_rec.get("cacheWrite1h") if u_rec else None,
                    )

            links = []
            slink = make_session_link("claude", sid)
            if slink:
                links.append(slink)

            m_tasks = [t for t in team_tasks if t.get("owner") == m_name]
            raw_last_task = m_tasks[-1].get("subject") if m_tasks else None
            raw_task_desc = m_tasks[-1].get("description") if m_tasks else None
            last_task = _truncate(raw_last_task, 160)
            parent_id = (
                lead_id
                if (
                    m.get("agentType") != "team-lead"
                    and lead_id
                    and lead_id in member_ids
                    and lead_id != m_id
                )
                else None
            )

            m_state = normalize_state(m.get("status") or "done")
            if m_state in ("running", "waiting", "queued") and (
                team_latest_mtime is None or (now_ts - team_latest_mtime) > CLAUDE_STALE_THRESHOLD_S
            ):
                m_state = "stale"
            if m_state in ("running", "waiting", "queued"):
                running_team_mtimes.append(team_latest_mtime)

            s_iso = to_iso_utc(joined_ts)
            team_end_iso = to_iso_utc(team_latest_mtime)
            dur_s = compute_dur_s(
                s_iso,
                None if m_state == "running" else team_end_iso,
                is_running=(m_state == "running"),
                now_ts=now_ts,
            )
            m_effort, m_effort_src = resolve_effort(
                m.get("effort") or m.get("reasoningEffort"),
                model=m_model,
            )

            agent = make_agent(
                m_id,
                m_name,
                parent=parent_id,
                role=str(m.get("agentType") or "worker"),
                lab="anthropic",
                model=m_model,
                provider="anthropic",
                state=m_state,
                started_at=s_iso,
                ended_at=None if m_state == "running" else team_end_iso,
                dur_s=dur_s,
                tokens=tokens,
                cost_usd=cost_usd,
                last=last_task,
                links=links,
                effort=m_effort,
                effort_source=m_effort_src,
                cost_estimated=cost_estimated,
                last_activity_at=team_end_iso,
                brief=bound_brief(raw_task_desc or raw_last_task, 300),
            )
            if u_rec and tokens is not None and u_rec.get("cacheRead") is not None:
                agent["cacheRead"] = u_rec["cacheRead"]
            agent["telemetryQuality"] = build_agent_telemetry_quality(agent, harness="claude")
            agent["_labelHint"] = {
                "prompt": _bound_hint(raw_task_desc, 360),
                "slug": _bound_hint(m.get("agentType"), 400),
                "planTask": _bound_hint(raw_last_task, 400),
                "rawTitle": _bound_hint(m_name, 400),
            }
            agents.append(agent)

        agents.sort(
            key=lambda a: (
                0 if a.get("parent") is None else 1,
                parse_iso_ts(a.get("startedAt")) or 0.0,
                str(a.get("id") or ""),
            )
        )

        flows.append(
            make_flow(
                f"claude-team:{team_name}",
                str(cfg.get("description") or team_name),
                project_root=cwd,
                harness="claude",
                kind="swarm",
                started_at=to_iso_utc(min(starts)) if starts else to_iso_utc(cfg_mtime),
                updated_at=to_iso_utc(team_latest_mtime or cfg_mtime),
                goal=str(cfg.get("description") or "") or None,
                agents=agents,
            )
        )

    # 3b. Claude subagent JSONLs: ~/.claude/projects/**/subagents/agent-*.jsonl
    if subagent_files:
        try:
            real_projects_str: str | None = os.path.realpath(projects_dir)
        except OSError:
            real_projects_str = None
        real_projects_prefix = (real_projects_str + os.sep) if real_projects_str else None

        def _contained_read_path(p: Path) -> Path | None:
            if not real_projects_str or not real_projects_prefix:
                return None
            try:
                rp = os.path.realpath(p)
            except OSError:
                return None
            if rp == real_projects_str or rp.startswith(real_projects_prefix):
                return Path(rp)
            return None

        grouped: dict[str, list[Path]] = {}
        for sf in subagent_files:
            parent_key = sf.parent.parent.name
            grouped.setdefault(parent_key, []).append(sf)

        for parent_key, files in grouped.items():
            agents = []
            outputs = []
            starts = []
            ends = []
            cwd = None
            first_parent_sid: str | None = None

            for sf in files:
                read_path = _contained_read_path(sf)
                if read_path is None:
                    continue
                tail = _read_tail_jsonl(read_path, max_lines=30)
                sub_key = sf.stem
                model = "claude"
                in_tok = cache_tok = cache_read_tok = cache_write_tok = cache_write_1h_tok = out_tok = 0
                last_msg: str | None = None
                first_ts: float | None = None
                last_ts: float | None = None

                for entry in tail:
                    ts = parse_iso_ts(entry.get("timestamp") or entry.get("ts"))
                    if ts is not None:
                        if first_ts is None or ts < first_ts:
                            first_ts = ts
                        if last_ts is None or ts > last_ts:
                            last_ts = ts
                    if not cwd and isinstance(entry.get("cwd"), str):
                        cwd = entry["cwd"]
                    if not first_parent_sid and isinstance(entry.get("sessionId"), str) and entry["sessionId"].strip():
                        first_parent_sid = entry["sessionId"].strip()
                    msg = entry.get("message") if isinstance(entry.get("message"), dict) else {}
                    if isinstance(msg.get("model"), str):
                        raw_m = msg["model"].strip()
                        if raw_m and not raw_m.startswith("<"):
                            model = raw_m
                    usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
                    u_in = _safe_nonneg_int(usage.get("input_tokens"))
                    u_cr = _safe_nonneg_int(usage.get("cache_read_input_tokens"))
                    u_cw_tot = _safe_nonneg_int(usage.get("cache_creation_input_tokens"))
                    u_out = _safe_nonneg_int(usage.get("output_tokens"))
                    cw_obj = usage.get("cache_creation")
                    if isinstance(cw_obj, dict):
                        u_cw_1h = _safe_nonneg_int(cw_obj.get("ephemeral_1h_input_tokens"))
                        u_cw_5m = _safe_nonneg_int(cw_obj.get("ephemeral_5m_input_tokens"))
                    else:
                        u_cw_1h = 0
                        u_cw_5m = 0
                    if (
                        u_in is not None
                        and u_cr is not None
                        and u_cw_tot is not None
                        and u_out is not None
                        and u_cw_1h is not None
                        and u_cw_5m is not None
                    ):
                        cw_tot = max(u_cw_tot, u_cw_5m + u_cw_1h)
                        in_tok += u_in
                        cache_read_tok += u_cr
                        cache_write_tok += cw_tot
                        cache_write_1h_tok += u_cw_1h
                        cache_tok += u_cr + cw_tot
                        out_tok += u_out
                    content = msg.get("content")
                    if isinstance(content, str) and content.strip():
                        last_msg = content.strip()

                try:
                    st = read_path.stat()
                    if last_ts is None:
                        last_ts = st.st_mtime
                    fsize = st.st_size
                except OSError:
                    fsize = None

                first_ts = _read_head_ts(read_path) or first_ts  # `tail` holds only the last 30 lines
                if first_ts is not None:
                    starts.append(first_ts)
                if last_ts is not None:
                    ends.append(last_ts)

                u_rec, _ = resolve_claude_usage(
                    sub_key,
                    usage_index=usage_index,
                    explicit_path=read_path,
                )
                tokens: dict[str, int] | None = None
                cache_read_val: int | None = None
                cache_write_val: int | None = None
                cache_write_1h_val: int | None = None
                cost_usd: float | None = None
                cost_estimated = True
                rec_model: str | None = None
                sub_trace: list[list[Any]] = []
                if u_rec is not None and (u_rec.get("in", 0) + u_rec.get("cache", 0) + u_rec.get("out", 0)) > 0:
                    tokens = {"in": int(u_rec["in"]), "cache": int(u_rec["cache"]), "out": int(u_rec["out"])}
                    cache_read_val = u_rec.get("cacheRead")
                    cache_write_val = u_rec.get("cacheWrite")
                    cache_write_1h_val = u_rec.get("cacheWrite1h")
                    cost_usd = u_rec.get("costUsd")
                    if cost_usd is not None:
                        cost_estimated = False
                    rec_model = u_rec.get("model")
                    if rec_model and (not model or model.strip().lower() == "claude"):
                        model = rec_model
                    if u_rec.get("trace"):
                        sub_trace = list(u_rec["trace"])
                elif in_tok or cache_tok or out_tok:
                    tokens = {"in": in_tok, "cache": cache_tok, "out": out_tok}
                    cache_read_val = cache_read_tok
                    cache_write_val = cache_write_tok
                    cache_write_1h_val = cache_write_1h_tok
                if cost_usd is None and tokens is not None:
                    cost_usd = rate_table.estimate_cost_usd(
                        model,
                        tokens,
                        cache_read=cache_read_val,
                        cache_write=cache_write_val,
                        cache_write_1h=cache_write_1h_val,
                    )
                    if cost_usd is None and rec_model and rec_model != model:
                        cost_usd = rate_table.estimate_cost_usd(
                            rec_model,
                            tokens,
                            cache_read=cache_read_val,
                            cache_write=cache_write_val,
                            cache_write_1h=cache_write_1h_val,
                        )
                parsed_sub_trace, sub_errors = _parse_claude_subagent_details(read_path)
                if not sub_trace:
                    sub_trace = parsed_sub_trace

                out_id = f"claude-sub-{sf.stem}"
                outputs.append(
                    make_output(
                        out_id,
                        "transcript",
                        sf.name,
                        path=str(read_path),
                        size=fsize,
                        by=sf.stem,
                        at=to_iso_utc(last_ts),
                        body=None,
                    )
                )
                links = []
                slink = make_session_link("claude", sub_key)
                if slink:
                    links.append(slink)

                s_iso = to_iso_utc(first_ts or last_ts)
                e_iso = to_iso_utc(last_ts)
                head_prompt = _read_head_user_prompt(read_path)
                sub_effort, sub_effort_src = resolve_effort(None, model=model)
                agent = make_agent(
                    sf.stem,
                    sf.stem,
                    parent=parent_key,
                    role="subagent",
                    lab="anthropic",
                    model=model,
                    provider="anthropic",
                    state="done",
                    started_at=s_iso,
                    ended_at=e_iso,
                    dur_s=compute_dur_s(s_iso, e_iso, is_running=False, now_ts=now_ts),
                    tokens=tokens,
                    cost_usd=cost_usd,
                    errors=sub_errors,
                    trace=sub_trace,
                    last=_truncate(last_msg, 160),
                    links=links,
                    output_ids=[out_id],
                    effort=sub_effort,
                    effort_source=sub_effort_src,
                    cost_estimated=cost_estimated,
                    last_activity_at=e_iso,
                    brief=bound_brief(head_prompt, 300),
                )
                if tokens is not None and cache_read_val is not None:
                    agent["cacheRead"] = cache_read_val
                agent["telemetryQuality"] = build_agent_telemetry_quality(agent, harness="claude")
                agent["_labelHint"] = {
                    "prompt": head_prompt,
                    "slug": _bound_hint(sf.stem, 400),
                    "planTask": None,
                    "rawTitle": _bound_hint(sf.stem, 400),
                }
                agents.append(agent)

            if agents:
                agents.sort(
                    key=lambda a: (parse_iso_ts(a.get("startedAt")) or 0.0, str(a.get("id") or ""))
                )
                sub_count = len(agents)
                f_start = to_iso_utc(min(starts)) if starts else None
                f_end = to_iso_utc(max(ends)) if ends else None
                root_sid = parent_key if _UUID_RE.fullmatch(parent_key) else (first_parent_sid or parent_key)
                if root_sid:
                    tracked_claude_sids.add(root_sid)
                local_parent_raw = files[0].parent.parent.parent / f"{root_sid}.jsonl"
                tracked_local_parents.add(str(local_parent_raw))
                cand_parent = _contained_read_path(local_parent_raw)
                parent_jsonl = cand_parent if (cand_parent is not None and cand_parent.is_file()) else claude_map.get(root_sid)
                if parent_jsonl is not None:
                    tracked_local_parents.add(str(parent_jsonl))
                root_u_rec, root_jpath = resolve_claude_usage(
                    root_sid,
                    usage_index=usage_index,
                    claude_map=claude_map,
                    explicit_path=parent_jsonl if (parent_jsonl is not None and parent_jsonl.is_file()) else None,
                )
                root_tokens = None
                root_cache_read = None
                root_cost_usd = None
                root_cost_est = True
                root_model = None
                if root_u_rec is not None and (root_u_rec.get("in", 0) + root_u_rec.get("cache", 0) + root_u_rec.get("out", 0)) > 0:
                    root_tokens = {
                        "in": int(root_u_rec["in"]),
                        "cache": int(root_u_rec["cache"]),
                        "out": int(root_u_rec["out"]),
                    }
                    root_cache_read = root_u_rec.get("cacheRead")
                    root_model = root_u_rec.get("model")
                    root_cost_usd = root_u_rec.get("costUsd")
                    if root_cost_usd is not None:
                        root_cost_est = False
                    else:
                        root_cost_usd = rate_table.estimate_cost_usd(
                            root_model,
                            root_tokens,
                            cache_read=root_u_rec.get("cacheRead"),
                            cache_write=root_u_rec.get("cacheWrite"),
                            cache_write_1h=root_u_rec.get("cacheWrite1h"),
                        )
                root_links = []
                if _UUID_RE.fullmatch(root_sid) or root_jpath is not None or root_u_rec is not None:
                    root_slink = make_session_link("claude", root_sid)
                    if root_slink:
                        root_links.append(root_slink)
                root_out_ids = []
                if root_jpath is not None and root_jpath.is_file():
                    try:
                        root_fsize = root_jpath.stat().st_size
                    except OSError:
                        root_fsize = None
                    root_out_id = f"claude-root-{parent_key}"
                    outputs.insert(
                        0,
                        make_output(
                            root_out_id,
                            "transcript",
                            root_jpath.name,
                            path=str(root_jpath),
                            size=root_fsize,
                            by=parent_key,
                            at=f_end,
                            body=None,
                        ),
                    )
                    root_out_ids.append(root_out_id)
                root_effort, root_effort_src = resolve_effort(None, model=root_model)
                root_agent = make_agent(
                    parent_key,
                    f"Session {parent_key[:8]}",
                    parent=None,
                    role="root",
                    lab="anthropic",
                    model=root_model,
                    provider="anthropic",
                    state="done",
                    started_at=f_start,
                    ended_at=f_end,
                    dur_s=compute_dur_s(f_start, f_end, is_running=False, now_ts=now_ts),
                    tokens=root_tokens,
                    cost_usd=root_cost_usd,
                    links=root_links,
                    output_ids=root_out_ids,
                    effort=root_effort,
                    effort_source=root_effort_src,
                    cost_estimated=root_cost_est,
                    last_activity_at=f_end,
                )
                if root_tokens is not None and root_cache_read is not None:
                    root_agent["cacheRead"] = root_cache_read
                root_agent["telemetryQuality"] = build_agent_telemetry_quality(root_agent, harness="claude")
                root_agent["_labelHint"] = {
                    "prompt": None,
                    "slug": None,
                    "planTask": None,
                    "rawTitle": _bound_hint(f"Session {parent_key[:8]}", 400),
                }
                flows.append(
                    make_flow(
                        f"claude-subagents:{parent_key}",
                        f"Claude subagents ({sub_count})",
                        project_root=cwd,
                        harness="claude",
                        kind="tree",
                        started_at=f_start,
                        updated_at=f_end,
                        agents=[root_agent] + agents,
                        outputs=outputs,
                    )
                )

    if use_cache and claude_sig is not None:
        claude_res = tuple(
            (
                sid,
                str(claude_map[sid]) if sid in claude_map else None,
                _stat_sig(claude_map[sid]) if sid in claude_map else None,
            )
            for sid in sorted(tracked_claude_sids)
        )
        local_parent_sigs = tuple(
            (p, _stat_sig(Path(p)))
            for p in sorted(tracked_local_parents)
        )
        _lru_set(
            _CLAUDE_FLOWS_CACHE,
            cache_key,
            (claude_sig, claude_res, local_parent_sigs, running_team_mtimes, flows),
            _FLOWS_CACHE_MAX,
        )

    return flows


# ---------------------------------------------------------------------------
# 4. Drop-in JSON Runs
# ---------------------------------------------------------------------------


def _normalize_dropin_flow(raw: dict[str, Any], path: Path) -> dict[str, Any] | None:
    flow_id = str(raw.get("id") or f"dropin:{path.stem}").strip()
    title = str(raw.get("title") or path.stem).strip()
    if not flow_id or not title:
        return None

    norm_agents: list[dict[str, Any]] = []
    for idx, a in enumerate(raw.get("agents") if isinstance(raw.get("agents"), list) else []):
        if not isinstance(a, dict):
            continue
        aid = str(a.get("id") or f"agent-{idx + 1}")
        aname = str(a.get("name") or aid)
        norm_links: list[dict[str, Any]] = []
        for lk in a.get("links") if isinstance(a.get("links"), list) else []:
            if isinstance(lk, dict):
                norm_links.append(
                    make_link(
                        str(lk.get("kind") or "session"),
                        str(lk.get("label") or "Link"),
                        href=lk.get("href"),
                        cmd=lk.get("cmd"),
                        link_id=lk.get("id"),
                    )
                )
        norm_agents.append(
            make_agent(
                aid,
                aname,
                parent=a.get("parent"),
                role=str(a.get("role") or "worker"),
                workstream=a.get("workstream"),
                lab=a.get("lab"),
                model=a.get("model"),
                provider=a.get("provider"),
                state=str(a.get("state") or "done"),
                started_at=a.get("startedAt") or a.get("started_at"),
                ended_at=a.get("endedAt") or a.get("ended_at"),
                dur_s=a.get("durS") if a.get("durS") is not None else a.get("dur_s"),
                tokens=a.get("tokens") if isinstance(a.get("tokens"), dict) else None,
                cost_usd=a.get("costUsd") if a.get("costUsd") is not None else a.get("cost_usd"),
                errors=a.get("errors") if isinstance(a.get("errors"), list) else None,
                trace=a.get("trace") if isinstance(a.get("trace"), list) else None,
                last=a.get("last"),
                result=a.get("result"),
                weight=a.get("weight"),
                verdict=a.get("verdict"),
                links=norm_links,
                output_ids=a.get("outputIds") if isinstance(a.get("outputIds"), list) else None,
                effort=a.get("effort"),
                effort_source=a.get("effortSource"),
                cost_estimated=a.get("costEstimated") if isinstance(a.get("costEstimated"), bool) else None,
                cost_class=a.get("costClass"),
                usage_included_in=a.get("usageIncludedIn"),
                last_activity_at=a.get("lastActivityAt") or a.get("last_activity_at"),
                brief=a.get("brief"),
                after=a.get("after") if isinstance(a.get("after"), list) else None,
                aliases=a.get("aliases") if isinstance(a.get("aliases"), list) else None,
                phase=a.get("phase"),
            )
        )

    norm_outputs: list[dict[str, Any]] = []
    for idx, o in enumerate(raw.get("outputs") if isinstance(raw.get("outputs"), list) else []):
        if not isinstance(o, dict):
            continue
        oid = str(o.get("id") or f"out-{idx + 1}")
        norm_outputs.append(
            make_output(
                oid,
                str(o.get("kind") or "file"),
                str(o.get("title") or oid),
                path=o.get("path"),
                size=o.get("size"),
                by=str(o.get("by") or "root"),
                at=o.get("at"),
                body=o.get("body"),
                src=o.get("src"),
                meta=o.get("meta") if isinstance(o.get("meta"), dict) else None,
            )
        )

    norm_posts: list[dict[str, Any]] = []
    for idx, p in enumerate(raw.get("posts") if isinstance(raw.get("posts"), list) else []):
        if not isinstance(p, dict):
            continue
        norm_posts.append(
            make_post(
                p.get("id", idx + 1),
                str(p.get("author") or "unknown"),
                p.get("at"),
                str(p.get("text") or ""),
                mentions=p.get("mentions") if isinstance(p.get("mentions"), list) else None,
            )
        )

    norm_flow_links: list[dict[str, Any]] = []
    for lk in raw.get("links") if isinstance(raw.get("links"), list) else []:
        if isinstance(lk, dict):
            norm_flow_links.append(
                make_link(
                    str(lk.get("kind") or "session"),
                    str(lk.get("label") or "Link"),
                    href=lk.get("href"),
                    cmd=lk.get("cmd"),
                    link_id=lk.get("id"),
                )
            )

    try:
        mtime_iso = to_iso_utc(path.stat().st_mtime)
    except OSError:
        mtime_iso = None

    return make_flow(
        flow_id,
        title,
        project=str(raw.get("project") or ""),
        project_root=raw.get("projectRoot") or raw.get("project_root"),
        harness=str(raw.get("harness") or "dropin"),
        kind=str(raw.get("kind") or "flat"),
        started_at=raw.get("startedAt") or raw.get("started_at") or mtime_iso,
        updated_at=raw.get("updatedAt") or raw.get("updated_at") or mtime_iso,
        goal=raw.get("goal"),
        decision=raw.get("decision") if isinstance(raw.get("decision"), dict) else None,
        workstreams=raw.get("workstreams") if isinstance(raw.get("workstreams"), list) else None,
        agents=norm_agents,
        posts=norm_posts,
        outputs=norm_outputs,
        links=norm_flow_links,
    )


def _discover_dropin_flows(
    dropin_dir: Path,
    *,
    now_ts: float,
    use_cache: bool = True,
) -> list[dict[str, Any]]:
    if not dropin_dir.is_dir():
        return []
    try:
        with os.scandir(dropin_dir) as it:
            entries = sorted(
                (e for e in it if e.name.endswith(".json") and e.is_file()),
                key=lambda e: e.name,
            )
    except OSError:
        return []

    dir_sig = tuple((e.name, _stat_ino_sig(e.path)) for e in entries) if use_cache else None
    cache_key = str(dropin_dir)
    if use_cache and dir_sig is not None:
        cached = _lru_get(_DROPIN_FLOWS_CACHE, cache_key)
        if cached is not _MISSING and cached[0] == dir_sig:
            return _refresh_running_durations(cached[1], now_ts)

    flows: list[dict[str, Any]] = []
    for entry in entries:
        jf = Path(entry.path)
        raw = _safe_json_load(jf)
        if not isinstance(raw, dict):
            continue
        flow = _normalize_dropin_flow(raw, jf)
        if flow is not None:
            flows.append(flow)
    if use_cache and dir_sig is not None:
        _lru_set(_DROPIN_FLOWS_CACHE, cache_key, (dir_sig, flows), _FLOWS_CACHE_MAX)
    return flows


# ---------------------------------------------------------------------------
# Public Entrypoint
# ---------------------------------------------------------------------------


def discover_cli_flows(
    *,
    grok_sessions_root: Path | None = None,
    codex_db_path: Path | None = None,
    claude_root: Path | None = None,
    dropin_dir: Path | None = None,
    rate_table: RateTable | None = None,
    usage_index: UsageIndex | None = None,
    now_ts: float | None = None,
) -> list[dict[str, Any]]:
    """Discover multi-agent CLI flows across Grok, Codex, Claude Code, and drop-in JSON runs."""
    home = Path.home()
    rt = rate_table if rate_table is not None else _DEFAULT_RATE_TABLE
    ui = usage_index if usage_index is not None else _DEFAULT_USAGE_INDEX
    use_cache = now_ts is None
    now = now_ts if now_ts is not None else time.time()

    g_root = grok_sessions_root if grok_sessions_root is not None else home / ".grok" / "sessions"
    c_db = codex_db_path if codex_db_path is not None else home / ".codex" / "state_5.sqlite"
    cl_root = claude_root if claude_root is not None else home / ".claude"
    if dropin_dir is not None:
        d_dir = dropin_dir
    else:
        env_dropin = os.environ.get("AGENT_BOARD_DROPIN_DIR", "").strip()
        d_dir = Path(env_dropin) if env_dropin else home / ".cache" / "agent-board" / "runs"

    flows: list[dict[str, Any]] = []
    flows.extend(_discover_grok_flows(g_root, rate_table=rt, now_ts=now, use_cache=use_cache))
    flows.extend(_discover_codex_flows(c_db, rate_table=rt, usage_index=ui, now_ts=now, use_cache=use_cache))
    flows.extend(_discover_claude_flows(cl_root, rate_table=rt, usage_index=ui, now_ts=now, use_cache=use_cache))
    flows.extend(_discover_dropin_flows(d_dir, now_ts=now, use_cache=use_cache))

    flows.sort(key=lambda f: parse_iso_ts(f.get("updatedAt")) or 0.0, reverse=True)
    return flows
