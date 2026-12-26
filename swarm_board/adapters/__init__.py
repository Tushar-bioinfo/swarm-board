"""Unified read-only adapter registry for the Multi-Agent Board."""

from __future__ import annotations

from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import importlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any

from ..safety import is_path_allowed, redact_if_secret_name, safe_read_citation_lines, safe_read_text
from ..schema import (
    RateTable,
    UsageIndex,
    build_agent_telemetry_quality,
    build_flow_telemetry_quality,
    classify_agent_span,
    compute_dur_s,
    compute_flow_rollups,
    default_t3_userdata_dir,
    parse_iso_ts,
    to_iso_utc,
)
from .harness_runs import (
    DEFAULT_COMMITTEE_DIR,
    DEFAULT_ORCHESTRATE_DIR,
    discover_harness_runs,
)

try:
    from ..labeler import (
        BackgroundLabeler,
        LabelCache,
        enrich_flow_labels,
        load_labeler_config,
    )
except ModuleNotFoundError as _exc:
    if _exc.name not in ("swarm_board.labeler", "labeler"):
        raise
    BackgroundLabeler = None  # type: ignore[assignment]
    LabelCache = None  # type: ignore[assignment]
    enrich_flow_labels = None  # type: ignore[assignment]
    load_labeler_config = None  # type: ignore[assignment]

_MAX_INLINE_OUTPUT_BYTES_IN_LIST = 16_384
_STATS_LABS = ("google", "anthropic", "openai", "xai", "t3", "other")
_STATE_TO_BUCKET = {
    "killed": "stopped",
    "error": "stopped",
    "waiting": "running",
    "stale": "done",
    "queued": "done",
}
_BUCKET_COLS = ("cost", "in", "cache", "out", "sav")
_BUCKET_STATES = ("running", "done", "stopped", "interrupted")
_HARNESS_PRIORITY = {
    "t3": 0,
    "agy": 1,
    "grok": 2,
    "codex": 3,
    "claude": 4,
    "committee": 5,
    "orchestrate": 6,
    "dropin": 7,
    "delegate": 8,
}
_NICE_STEPS = (60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600)
_TEST_ISOLATION_KEYS = (
    "statev2_db",
    "rates_path",
    "usage_cache_path",
    "dropin_dir",
    "committee_dir",
    "orchestrate_dir",
)
_LIVE_AGENT_STATES = frozenset({"running", "waiting", "queued"})


def _as_path_list(val: Any) -> list[Path] | None:
    if val is None:
        return None
    if isinstance(val, (str, Path)):
        return [Path(val)]
    if isinstance(val, (list, tuple, set)):
        return [Path(v) for v in val if v]
    return None


def _as_str_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, (str, Path)):
        return [str(val)]
    if isinstance(val, (list, tuple, set)):
        return [str(v) for v in val if v]
    return []


def _flow_has_running(flow: dict[str, Any]) -> bool:
    for agent in flow.get("agents") or ():
        if isinstance(agent, dict) and agent.get("state") == "running":
            return True
    return False


def _flow_live_rank(flow: dict[str, Any]) -> int:
    has_waiting_or_queued = False
    for agent in flow.get("agents") or ():
        if not isinstance(agent, dict):
            continue
        st = agent.get("state")
        if st == "running":
            return 0
        if st in ("waiting", "queued"):
            has_waiting_or_queued = True
    return 1 if has_waiting_or_queued else 2


def _flow_sort_key(flow: dict[str, Any]) -> tuple[int, float, str]:
    live_rank = _flow_live_rank(flow)
    updated_ts = parse_iso_ts(flow.get("updatedAt") or flow.get("startedAt")) or 0.0
    return (live_rank, -updated_ts, str(flow.get("id") or ""))


def _active_thread_sort_key(item: dict[str, Any]) -> tuple[int, int, float, str]:
    is_live = bool(item.get("isLive"))
    state = str(item.get("state") or "")
    updated_ts = parse_iso_ts(item.get("updatedAt") or item.get("startedAt")) or 0.0
    return (
        0 if is_live else 1,
        0 if state == "running" else 1,
        -updated_ts,
        str(item.get("id") or ""),
    )


def _live_flow_to_active_thread(
    flow: dict[str, Any],
    *,
    now_ts: float | None = None,
) -> dict[str, Any] | None:
    """Project a live non-T3 flow into the active-thread summary schema, or None if idle."""
    fid = str(flow.get("id") or "").strip()
    if not fid:
        return None
    agents = [a for a in (flow.get("agents") or ()) if isinstance(a, dict)]
    live_agents = [a for a in agents if a.get("state") in _LIVE_AGENT_STATES]
    if not live_agents:
        return None

    if any(a.get("state") == "running" for a in live_agents):
        state = "running"
    elif any(a.get("state") == "waiting" for a in live_agents):
        state = "waiting"
    else:
        state = "queued"

    rep_agent: dict[str, Any] | None = None
    for target_state in ("running", "waiting", "queued"):
        rep_agent = next(
            (a for a in live_agents if a.get("state") == target_state and a.get("model")),
            None,
        )
        if rep_agent is not None:
            break
    if rep_agent is None:
        rep_agent = next(
            (a for a in agents if a.get("role") in ("root", "coordinator") and a.get("model")),
            None,
        )
    if rep_agent is None:
        rep_agent = live_agents[0]

    model = rep_agent.get("model") or next((a.get("model") for a in agents if a.get("model")), None)
    lab = rep_agent.get("lab") or next((a.get("lab") for a in agents if a.get("lab")), None) or "other"

    started_at = flow.get("startedAt")
    updated_at = flow.get("updatedAt") or started_at
    dur_s = (
        compute_dur_s(started_at, None, is_running=True, now_ts=now_ts)
        if started_at
        else next(
            (
                a.get("durS")
                for a in (rep_agent, *live_agents)
                if isinstance(a.get("durS"), (int, float))
            ),
            None,
        )
    )

    has_head = any(a.get("role") in ("root", "coordinator") for a in agents)
    if has_head:
        children = [a for a in agents if a.get("role") not in ("root", "coordinator")]
    elif len(agents) > 1:
        children = agents
    else:
        children = []
    total_children = len(children)
    active_children = sum(1 for a in children if a.get("state") in _LIVE_AGENT_STATES)

    last_act: str | None = None
    for candidate_list in (
        [a for a in live_agents if a.get("state") == "running"],
        [a for a in live_agents if a.get("state") == "waiting"],
        live_agents,
        agents,
    ):
        for ag in candidate_list:
            val = ag.get("last")
            if isinstance(val, str) and val.strip():
                last_act = val.strip()
                break
        if last_act is not None:
            break
    if last_act is None:
        posts = flow.get("posts")
        if isinstance(posts, list) and posts:
            last_post = posts[-1]
            if isinstance(last_post, dict):
                txt = last_post.get("text")
                if isinstance(txt, str) and txt.strip():
                    last_act = txt.strip()[:160]

    links = [dict(lk) if isinstance(lk, dict) else lk for lk in (flow.get("links") or ())]
    href = next((lk.get("href") for lk in links if isinstance(lk, dict) and lk.get("href")), None)
    if href is None:
        for ag in agents:
            for lk in ag.get("links") or ():
                if isinstance(lk, dict) and lk.get("href"):
                    href = lk.get("href")
                    break
            if href is not None:
                break

    return {
        "id": fid,
        "flowId": fid,
        "rootThreadId": None,
        "parentThreadId": None,
        "title": flow.get("title") or fid,
        "project": flow.get("project") or "",
        "projectRoot": flow.get("projectRoot"),
        "harness": flow.get("harness") or "",
        "state": state,
        "isLive": True,
        "settled": False,
        "model": model,
        "lab": lab,
        "startedAt": started_at,
        "updatedAt": updated_at,
        "durS": dur_s,
        "activeChildren": active_children,
        "totalChildren": total_children,
        "last": last_act,
        "href": href,
        "links": links,
    }


def _flow_enrich_sig(flow: dict[str, Any], label_sig: tuple[Any, ...]) -> bytes:
    """Compute a compact content signature for a raw flow + labeler state."""
    h = hashlib.blake2b(digest_size=16)

    def _feed(val: Any) -> None:
        if val is None:
            h.update(b"\x00")
        elif isinstance(val, bool):
            h.update(b"\x01" if val else b"\x02")
        elif isinstance(val, (int, float)):
            h.update(f"n:{val}".encode("utf-8"))
        elif isinstance(val, str):
            h.update(val.encode("utf-8", errors="replace"))
        else:
            h.update(repr(val).encode("utf-8", errors="replace"))
        h.update(b"\x1f")

    for part in label_sig:
        _feed(part)
    for k in (
        "id",
        "title",
        "goal",
        "project",
        "projectRoot",
        "harness",
        "kind",
        "startedAt",
        "updatedAt",
        "decision",
    ):
        _feed(flow.get(k))

    posts = flow.get("posts") or ()
    _feed(len(posts))
    if isinstance(posts, list) and posts:
        lp = posts[-1]
        if isinstance(lp, dict):
            _feed(lp.get("id"))
            _feed(lp.get("at"))
            _feed(str(lp.get("text") or "")[:120])

    links = flow.get("links") or ()
    _feed(len(links))
    for lk in links:
        if isinstance(lk, dict):
            _feed(lk.get("kind"))
            _feed(lk.get("id"))
            _feed(lk.get("href"))

    outputs = flow.get("outputs") or ()
    _feed(len(outputs))
    for out in outputs:
        if isinstance(out, dict):
            _feed(out.get("id"))
            _feed(out.get("kind"))
            _feed(out.get("title"))
            _feed(out.get("by"))
            _feed(out.get("path"))
            _feed(out.get("size"))
            _feed(out.get("at"))
            body = out.get("body")
            if isinstance(body, str):
                _feed(len(body))
                _feed(hashlib.blake2b(body[:2048].encode("utf-8", errors="replace"), digest_size=8).digest())
            else:
                _feed(None)

    agents = flow.get("agents") or ()
    _feed(len(agents))
    for ag in agents:
        if not isinstance(ag, dict):
            _feed(ag)
            continue
        for k in (
            "id",
            "parent",
            "name",
            "role",
            "workstream",
            "lab",
            "model",
            "state",
            "startedAt",
            "endedAt",
            "costUsd",
            "costEstimated",
            "costClass",
            "effort",
            "effortSource",
            "usageIncludedIn",
            "lastActivityAt",
            "phase",
            "last",
            "verdict",
            "label",
            "task",
            "brief",
            "usageDeduped",
        ):
            _feed(ag.get(k))
        # Exclude ticking durS on live agents so live second-by-second polls don't bust label cache!
        _feed(None if ag.get("state") in _LIVE_AGENT_STATES else ag.get("durS"))
        _feed(ag.get("after"))
        _feed(len(ag.get("errors") or ()))
        tok = ag.get("tokens")
        _feed(tuple(sorted(tok.items())) if isinstance(tok, dict) else tok)
        res = ag.get("result")
        _feed(hashlib.blake2b(res.encode("utf-8", errors="replace"), digest_size=8).digest() if isinstance(res, str) else res)
        _feed(len(ag.get("trace") or ()))
        _feed(ag.get("outputIds"))
        hint = ag.get("_labelHint")
        if isinstance(hint, dict):
            _feed(hint.get("rawTitle"))
            _feed(hint.get("slug"))
            _feed(hint.get("planTask"))
            _feed(hint.get("prompt"))
        else:
            _feed(None)

    return h.digest()


def _lab_of(agent: dict[str, Any]) -> str:
    lab = agent.get("lab")
    return lab if lab in _STATS_LABS else "other"


def _mapped_state(state: str | None) -> str:
    s = _STATE_TO_BUCKET.get(str(state or ""), str(state or ""))
    return s if s in _BUCKET_STATES else "done"


def _agent_span(
    agent: dict[str, Any],
    now: float,
    flow: dict[str, Any] | None = None,
) -> tuple[float, float] | None:
    t0 = parse_iso_ts(agent.get("startedAt"))
    d_raw = agent.get("durS")
    d = float(d_raw) if isinstance(d_raw, (int, float)) and d_raw > 0 else None
    end_ts = parse_iso_ts(agent.get("endedAt"))

    if t0 is None and end_ts is None and flow is not None:
        t0 = parse_iso_ts(flow.get("startedAt"))
        if d is None:
            end_ts = parse_iso_ts(flow.get("updatedAt"))

    if t0 is None:
        if end_ts is None:
            return None
        if d is None:
            return None
        t0 = end_ts - max(1.0, d)
        return (t0, max(end_ts, t0 + 1.0))
    if d is not None:
        t1 = t0 + d
    else:
        if end_ts is not None:
            t1 = end_ts
        elif agent.get("state") in _LIVE_AGENT_STATES:
            t1 = now
        else:
            last_act_ts = parse_iso_ts(agent.get("lastActivityAt"))
            if last_act_ts is not None and last_act_ts >= t0:
                t1 = last_act_ts
            else:
                return None
    return (t0, max(t1, t0 + 1.0))


def _nice_step(sec: float) -> int:
    for s in _NICE_STEPS:
        if sec / s <= 40:
            return s
    return 43200


def _spread(
    buckets: dict[int, dict[str, dict[str, float]]],
    step: int,
    t0: float,
    t1: float,
    lab: str,
    vals: dict[str, float],
    state: str,
    *,
    clip_lo: float | None = None,
    clip_hi: float | None = None,
) -> None:
    """Distribute agent metrics pro rata across [step]-aligned buckets covering [t0, t1)."""
    span_len = t1 - t0
    if span_len <= 0.0:
        return
    eff_t0 = max(t0, clip_lo) if clip_lo is not None else t0
    eff_t1 = min(t1, clip_hi) if clip_hi is not None else t1
    if eff_t1 <= eff_t0:
        return
    k = int(eff_t0 // step) * step
    while k < eff_t1:
        f = (min(t1, k + step) - max(t0, k)) / span_len
        if f > 0.0:
            b = buckets.setdefault(k, {})
            lab_map = b.setdefault(lab, {})
            for col in _BUCKET_COLS:
                lab_map[col] = lab_map.get(col, 0.0) + vals[col] * f
            st_key = "_" + state
            lab_map[st_key] = lab_map.get(st_key, 0.0) + vals["dur"] * f
        k += step


def _pack_buckets(
    buckets: dict[int, dict[str, dict[str, float]]],
    step: int,
    *,
    fixed_t0: int | None = None,
) -> dict[str, Any]:
    t0 = fixed_t0 if fixed_t0 is not None else (min(buckets) if buckets else 0)
    packed_list: list[dict[str, Any]] = []
    for k in sorted(buckets):
        labs_out: dict[str, list[Any]] = {}
        for lab, v in buckets[k].items():
            row: list[Any] = [
                round(v.get("cost", 0.0), 3),
                round(v.get("in", 0.0)),
                round(v.get("cache", 0.0)),
                round(v.get("out", 0.0)),
                round(v.get("sav", 0.0), 2),
            ]
            for st in _BUCKET_STATES:
                row.append(round(v.get("_" + st, 0.0)))
            labs_out[lab] = row
        packed_list.append({"t": (k - t0) // step, "l": labs_out})
    return {
        "t0": t0,
        "step": step,
        "cols": list(_BUCKET_COLS),
        "states": list(_BUCKET_STATES),
        "b": packed_list,
    }


def _canonical_session_ids(agent: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for lk in agent.get("links") or ():
        if not isinstance(lk, dict):
            continue
        if lk.get("kind") in ("thread", "session", "resume"):
            sid = lk.get("id")
            if isinstance(sid, str) and sid.strip():
                out.append(sid.strip())
    return out


def _verified_session_ids(agent: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for lk in agent.get("links") or ():
        if not isinstance(lk, dict):
            continue
        if lk.get("kind") in ("session", "resume"):
            sid = lk.get("id")
            if isinstance(sid, str) and sid.strip():
                out.append(sid.strip())
    return out


def _agent_tool_calls(agent: dict[str, Any]) -> int:
    """Sum numeric tool-call counts from an agent's trace."""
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


def enrich_flow_telemetry(
    flow: dict[str, Any],
    rate_table: RateTable | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Attach per-agent costSplit/cacheSavingsUsd/costClass/telemetryQuality, rollups, and timeline buckets."""
    rt = rate_table if rate_table is not None else RateTable()
    now = float(now_ts) if now_ts is not None else time.time()
    harness = str(flow.get("harness") or "")
    spans: list[tuple[dict[str, Any], float, float]] = []

    for agent in flow.get("agents") or ():
        if not isinstance(agent, dict):
            continue
        tok = agent.get("tokens")
        cost = agent.get("costUsd")
        cost_split, sav = rt.cost_breakdown(agent.get("model"), tok, cost_usd=cost)
        agent["costSplit"] = cost_split
        agent["cacheSavingsUsd"] = sav
        if not isinstance(agent.get("costEstimated"), bool):
            agent["costEstimated"] = False if (harness == "grok" and cost is not None) else True
        if agent.get("costClass") not in ("measured", "priced", "none"):
            if cost is None:
                agent["costClass"] = "none"
            elif agent.get("costEstimated") is False:
                agent["costClass"] = "measured"
            else:
                agent["costClass"] = "priced"
        if not isinstance(agent.get("spanQuality"), str) or not isinstance(agent.get("spanInferred"), bool):
            sq, si = classify_agent_span(
                agent.get("startedAt"),
                agent.get("endedAt"),
                agent.get("durS"),
                agent.get("state"),
                last_activity_at=agent.get("lastActivityAt"),
            )
            agent.setdefault("spanQuality", sq)
            agent.setdefault("spanInferred", si)
        if not isinstance(agent.get("telemetryQuality"), dict):
            agent["telemetryQuality"] = build_agent_telemetry_quality(agent, harness=harness)

        sp = _agent_span(agent, now, flow=flow)
        if sp is not None:
            spans.append((agent, sp[0], sp[1]))

    flow["rateMeta"] = rt.rate_meta()
    flow["telemetryQuality"] = build_flow_telemetry_quality(flow)
    compute_flow_rollups(flow, now_ts=now)

    if not spans:
        flow["timeline"] = None
        return flow

    lo = min(s[1] for s in spans)
    hi = max(s[2] for s in spans)
    step = _nice_step(hi - lo)
    buckets: dict[int, dict[str, dict[str, float]]] = {}
    for agent, t0, t1 in spans:
        tok = agent.get("tokens") if isinstance(agent.get("tokens"), dict) else None
        vals = {
            "cost": float(agent.get("costUsd") or 0.0),
            "in": float(tok.get("in", 0) or 0) if tok else 0.0,
            "cache": float(tok.get("cache", 0) or 0) if tok else 0.0,
            "out": float(tok.get("out", 0) or 0) if tok else 0.0,
            "sav": float(agent.get("cacheSavingsUsd") or 0.0),
            "dur": float(agent.get("durS") or 0.0),
        }
        _spread(buckets, step, t0, t1, _lab_of(agent), vals, _mapped_state(agent.get("state")))

    flow["timeline"] = _pack_buckets(buckets, step)
    return flow


def _flow_has_live(flow: dict[str, Any]) -> bool:
    for agent in flow.get("agents") or ():
        if isinstance(agent, dict) and agent.get("state") in _LIVE_AGENT_STATES:
            return True
    return False


def _flow_content_version(flow: dict[str, Any]) -> str:
    """Compute stable flow version string excluding ticking durS of live agents."""
    h = hashlib.blake2b(digest_size=12)

    def _f(v: Any) -> None:
        h.update(repr(v).encode("utf-8", errors="replace"))
        h.update(b"\x1f")

    _f(flow.get("id"))
    _f(flow.get("title"))
    _f(flow.get("updatedAt"))
    _f(flow.get("decision"))
    _f(len(flow.get("posts") or ()))
    _f(len(flow.get("outputs") or ()))
    for a in flow.get("agents") or ():
        if not isinstance(a, dict):
            continue
        _f(a.get("id"))
        _f(a.get("state"))
        _f(a.get("tokens"))
        _f(a.get("costUsd"))
        _f(a.get("effort"))
        _f(a.get("last"))
        _f(a.get("label"))
        _f(a.get("task"))
        _f(a.get("verdict"))
        _f(len(a.get("errors") or ()))
        if a.get("state") not in _LIVE_AGENT_STATES:
            _f(a.get("durS"))
    return h.hexdigest()


def _refresh_cached_live_durations(enriched: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
    """Copy updated live agent durS from raw flow onto cached label-enriched flow without re-labeling."""
    raw_agents = raw.get("agents") or ()
    enr_agents = enriched.get("agents") or ()
    if not raw_agents or len(raw_agents) != len(enr_agents):
        return enriched
    has_live = any(isinstance(a, dict) and a.get("state") in _LIVE_AGENT_STATES for a in enr_agents)
    if not has_live:
        return enriched
    raw_dur_by_id = {
        a.get("id"): a.get("durS")
        for a in raw_agents
        if isinstance(a, dict) and a.get("state") in _LIVE_AGENT_STATES
    }
    if not raw_dur_by_id:
        return enriched
    new_agents = []
    changed = False
    for a in enr_agents:
        if isinstance(a, dict) and a.get("id") in raw_dur_by_id:
            new_d = raw_dur_by_id[a["id"]]
            if new_d != a.get("durS"):
                ac = dict(a)
                ac["durS"] = new_d
                new_agents.append(ac)
                changed = True
                continue
        new_agents.append(a)
    if not changed:
        return enriched
    out = dict(enriched)
    out["agents"] = new_agents
    return out


class BoardSnapshot:
    """Immutable RCU snapshot of discovered flows, summaries, active threads, and agent index."""

    __slots__ = (
        "version",
        "flows",
        "flow_by_id",
        "flow_versions",
        "flow_summaries",
        "active_threads",
        "agent_index",
        "default_agent_facets",
        "errors",
        "digest",
        "cached_at",
        "label_sig",
        "has_live",
    )

    def __init__(
        self,
        *,
        version: int,
        flows: list[dict[str, Any]],
        flow_by_id: dict[str, dict[str, Any]],
        flow_versions: dict[str, str],
        flow_summaries: dict[str, dict[str, Any]],
        active_threads: list[dict[str, Any]],
        agent_index: list[tuple[Any, ...]],
        default_agent_facets: dict[str, dict[str, int]],
        errors: dict[str, str],
        digest: str,
        cached_at: float,
        label_sig: tuple[int, float],
        has_live: bool,
    ) -> None:
        self.version = version
        self.flows = flows
        self.flow_by_id = flow_by_id
        self.flow_versions = flow_versions
        self.flow_summaries = flow_summaries
        self.active_threads = active_threads
        self.agent_index = agent_index
        self.default_agent_facets = default_agent_facets
        self.errors = errors
        self.digest = digest
        self.cached_at = cached_at
        self.label_sig = label_sig
        self.has_live = has_live


class BoardRegistry:
    """Thread-safe, TTL-cached aggregator across all read-only harness adapters."""

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        *,
        cache_ttl_s: float = 2.0,
    ) -> None:
        self.config: dict[str, Any] = dict(config) if config else {}
        self.cache_ttl_s: float = max(0.0, float(cache_ttl_s))

        self.rate_table = RateTable(self.config.get("rates_path"))
        self.usage_index = UsageIndex(self.config.get("usage_cache_path"))

        label_override: dict[str, Any] = {}
        for k in ("labeler", "labeler_config"):
            if isinstance(self.config.get(k), dict):
                label_override.update(self.config[k])
        if "labeler_enabled" in self.config:
            label_override["enabled"] = bool(self.config["labeler_enabled"])
        elif "enabled" not in label_override and any(
            k in self.config for k in _TEST_ISOLATION_KEYS
        ):
            label_override["enabled"] = False

        label_cache_raw = self.config.get("label_cache_path")
        if label_cache_raw:
            label_cache_path: Path | None = Path(label_cache_raw)
        elif self.config.get("state_dir"):
            label_cache_path = Path(self.config["state_dir"]) / "labels-cache.json"
        else:
            label_cache_path = None

        self._label_config: dict[str, Any] | None
        self._label_cache: Any | None
        self._bg_labeler: Any | None
        if (
            load_labeler_config is not None
            and LabelCache is not None
            and BackgroundLabeler is not None
        ):
            self._label_config = load_labeler_config(label_override or None)
            if label_override.get("enabled") is False and isinstance(self._label_config, dict):
                self._label_config["enabled"] = False
            self._label_cache = LabelCache(label_cache_path)
            self._bg_labeler = BackgroundLabeler(
                config=self._label_config,
                cache=self._label_cache,
            )
            if label_override.get("enabled") is False:
                self._bg_labeler.enabled = False
                self._bg_labeler.config["enabled"] = False
        else:
            self._label_config = None
            self._label_cache = None
            self._bg_labeler = None

        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._cache_lock = threading.RLock()
        self._executor = ThreadPoolExecutor(
            max_workers=4,
            thread_name_prefix="swarm-board-adapter",
        )
        self._snapshot: BoardSnapshot | None = None
        self._snapshot_version: int = 0
        self._snapshot_history: OrderedDict[int, dict[str, str]] = OrderedDict()
        self._snapshot_manual_dirty: bool = False
        self._has_snapshot_flag: bool = False
        self._cached_at_val: float = 0.0
        self._cached_flows_val: list[dict[str, Any]] = []
        self._flow_by_id_val: dict[str, dict[str, Any]] = {}
        self._cached_active_threads_val: list[dict[str, Any]] = []
        self._pending_t3_active: list[dict[str, Any]] | None = None
        self._enriched_flow_cache: dict[
            str, tuple[bytes, dict[str, Any], dict[str, Any], tuple[Any, ...]]
        ] = {}
        self._hydrated_flow_cache: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
        self._stats_cache: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
        self._timeline_cache: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
        self._summary_cache: OrderedDict[tuple[str, str, int], dict[str, Any]] = OrderedDict()
        self._cached_label_sig: tuple[int, float] = self._label_state_sig()
        self.last_errors: dict[str, str] = {}

    @property
    def _has_snapshot(self) -> bool:
        return self._has_snapshot_flag

    @_has_snapshot.setter
    def _has_snapshot(self, value: bool) -> None:
        self._has_snapshot_flag = bool(value)
        if not self._has_snapshot_flag:
            self._snapshot = None

    @property
    def _cached_at(self) -> float:
        return self._cached_at_val

    @_cached_at.setter
    def _cached_at(self, value: float) -> None:
        self._cached_at_val = float(value)
        if self._snapshot is not None:
            self._snapshot.cached_at = self._cached_at_val

    @property
    def _cached_flows(self) -> list[dict[str, Any]]:
        return self._cached_flows_val

    @_cached_flows.setter
    def _cached_flows(self, value: list[dict[str, Any]]) -> None:
        self._cached_flows_val = value
        self._snapshot_manual_dirty = True
        if not self._has_snapshot_flag:
            self._has_snapshot_flag = True
        if self._cached_at_val == 0.0:
            self._cached_at_val = time.monotonic()
        with self._cache_lock:
            self._hydrated_flow_cache.clear()
            self._stats_cache.clear()
            self._timeline_cache.clear()
            self._summary_cache.clear()

    @property
    def _flow_by_id(self) -> dict[str, dict[str, Any]]:
        return self._flow_by_id_val

    @_flow_by_id.setter
    def _flow_by_id(self, value: dict[str, dict[str, Any]]) -> None:
        self._flow_by_id_val = value
        self._snapshot_manual_dirty = True
        if not self._has_snapshot_flag:
            self._has_snapshot_flag = True
        if self._cached_at_val == 0.0:
            self._cached_at_val = time.monotonic()
        with self._cache_lock:
            self._hydrated_flow_cache.clear()
            self._stats_cache.clear()
            self._timeline_cache.clear()
            self._summary_cache.clear()

    @property
    def _cached_active_threads(self) -> list[dict[str, Any]]:
        return self._cached_active_threads_val

    @_cached_active_threads.setter
    def _cached_active_threads(self, value: list[dict[str, Any]]) -> None:
        self._cached_active_threads_val = value
        self._snapshot_manual_dirty = True
        with self._cache_lock:
            self._stats_cache.clear()

    def _label_state_sig(self) -> tuple[int, float]:
        ver = int(self._bg_labeler.version()) if self._bg_labeler is not None else 0
        mtime = float(self._label_cache.mtime()) if self._label_cache is not None else 0.0
        return (ver, mtime)

    def close(self) -> None:
        """Stop background workers owned by this registry."""
        bg = getattr(self, "_bg_labeler", None)
        if bg is not None:
            try:
                bg.close()
            except Exception:  # noqa: BLE001
                pass
        executor = getattr(self, "_executor", None)
        if executor is not None:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                try:
                    executor.shutdown(wait=False)
                except Exception:  # noqa: BLE001
                    pass
            except Exception:  # noqa: BLE001
                pass
            self._executor = None

    def _import_optional_adapter(self, module_name: str) -> Any | None:
        return importlib.import_module(f".{module_name}", package=__package__)

    def _run_adapter_task(self, name: str) -> tuple[str, Any, str | None]:
        cfg = self.config
        now_ts = cfg.get("now_ts")
        try:
            if name == "agy_swarms":
                mod = self._import_optional_adapter("agy_swarms")
                if mod is not None and hasattr(mod, "discover_swarms"):
                    flows = mod.discover_swarms(
                        brain_roots=_as_path_list(cfg.get("brain_roots")),
                        rate_table=self.rate_table,
                        usage_index=self.usage_index,
                        now_ts=now_ts,
                    )
                    return name, (flows if isinstance(flows, list) else []), None
                return name, [], None

            if name == "cli_subagents":
                mod = self._import_optional_adapter("cli_subagents")
                if mod is not None and hasattr(mod, "discover_cli_flows"):
                    flows = mod.discover_cli_flows(
                        grok_sessions_root=cfg.get("grok_sessions_root"),
                        codex_db_path=cfg.get("codex_db"),
                        claude_root=cfg.get("claude_root"),
                        dropin_dir=cfg.get("dropin_dir"),
                        rate_table=self.rate_table,
                        usage_index=self.usage_index,
                        now_ts=now_ts,
                    )
                    return name, (flows if isinstance(flows, list) else []), None
                return name, [], None

            if name == "t3_delegations":
                mod = self._import_optional_adapter("t3_delegations")
                if mod is not None and hasattr(mod, "discover_t3_snapshot"):
                    flows, active = mod.discover_t3_snapshot(
                        db_path=cfg.get("statev2_db"),
                        env_id=cfg.get("env_id"),
                        limit_trees=int(cfg.get("limit_trees", 25)),
                        rate_table=self.rate_table,
                        usage_index=self.usage_index,
                        brain_roots=_as_path_list(cfg.get("brain_roots")),
                        grok_sessions_root=cfg.get("grok_sessions_root"),
                        claude_root=cfg.get("claude_root"),
                        now_ts=now_ts,
                    )
                    return name, (flows if isinstance(flows, list) else [], active if isinstance(active, list) else []), None
                if mod is not None and hasattr(mod, "discover_t3_flows"):
                    flows = mod.discover_t3_flows(
                        db_path=cfg.get("statev2_db"),
                        env_id=cfg.get("env_id"),
                        limit_trees=int(cfg.get("limit_trees", 25)),
                        rate_table=self.rate_table,
                        usage_index=self.usage_index,
                        brain_roots=_as_path_list(cfg.get("brain_roots")),
                        grok_sessions_root=cfg.get("grok_sessions_root"),
                        claude_root=cfg.get("claude_root"),
                        now_ts=now_ts,
                    )
                    return name, (flows if isinstance(flows, list) else [], None), None
                return name, ([], None), None

            if name == "harness_runs":
                flows = discover_harness_runs(
                    committee_dir=cfg.get("committee_dir"),
                    orchestrate_dir=cfg.get("orchestrate_dir"),
                    sessions_ledger=cfg.get("sessions_ledger"),
                    grok_sessions_root=cfg.get("grok_sessions_root"),
                    claude_root=cfg.get("claude_root"),
                    brain_roots=_as_path_list(cfg.get("brain_roots")),
                    rate_table=self.rate_table,
                    usage_index=self.usage_index,
                    now_ts=now_ts,
                )
                return name, (flows if isinstance(flows, list) else []), None
        except Exception as exc:  # noqa: BLE001 - isolate failing adapter
            return name, ([] if name != "t3_delegations" else ([], None)), f"{type(exc).__name__}: {exc}"
        return name, [], None

    def _collect_all_flows_unlocked(
        self,
        *,
        enrich_labels: bool = True,
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        errors: dict[str, str] = {}
        collected: list[dict[str, Any]] = []
        self._pending_t3_active = None

        # Warm rate table once before fan-out to avoid duplicate cold stats.
        try:
            self.rate_table.cache_signature()
        except Exception:  # noqa: BLE001
            pass

        adapter_names = ("t3_delegations", "agy_swarms", "cli_subagents", "harness_runs")
        results: list[tuple[str, Any, str | None]] = []
        executor = getattr(self, "_executor", None)
        if executor is not None:
            futures = [executor.submit(self._run_adapter_task, name) for name in adapter_names]
            for fut in futures:
                results.append(fut.result())
        else:
            for name in adapter_names:
                results.append(self._run_adapter_task(name))

        for name, payload, err in results:
            if err:
                errors[name] = err
            if name == "t3_delegations" and isinstance(payload, tuple) and len(payload) == 2:
                t3_flows, t3_active = payload
                if isinstance(t3_flows, list):
                    collected.extend(t3_flows)
                if isinstance(t3_active, list):
                    self._pending_t3_active = t3_active
            elif isinstance(payload, list):
                collected.extend(payload)

        # Deduplicate by flow ID while keeping the first seen or newer entry.
        by_id: dict[str, dict[str, Any]] = {}
        for flow in collected:
            if not isinstance(flow, dict):
                continue
            fid = str(flow.get("id") or "").strip()
            if not fid:
                continue
            prev = by_id.get(fid)
            if prev is None:
                by_id[fid] = flow
            else:
                prev_ts = parse_iso_ts(prev.get("updatedAt") or prev.get("startedAt")) or 0.0
                cur_ts = parse_iso_ts(flow.get("updatedAt") or flow.get("startedAt")) or 0.0
                if cur_ts > prev_ts:
                    by_id[fid] = flow

        sorted_flows = sorted(by_id.values(), key=_flow_sort_key)
        enriched_flows: list[dict[str, Any]] = []
        if enrich_labels:
            label_sig = (
                *self._label_state_sig(),
                bool(self._bg_labeler.enabled) if self._bg_labeler is not None else False,
                id(self._bg_labeler),
                id(self._label_cache),
            )
            lbl_cfg = None if self._bg_labeler is not None else self._label_config
            active_fids: set[str] = set()
            for flow in sorted_flows:
                fid = str(flow.get("id") or "")
                active_fids.add(fid)
                cached = self._enriched_flow_cache.get(fid)
                if cached is not None and cached[2] is flow and cached[3] == label_sig:
                    enriched_flows.append(cached[1])
                    continue
                fsig = _flow_enrich_sig(flow, label_sig)
                if cached is not None and cached[0] == fsig:
                    refreshed = _refresh_cached_live_durations(cached[1], flow)
                    self._enriched_flow_cache[fid] = (fsig, refreshed, flow, label_sig)
                    enriched_flows.append(refreshed)
                    continue

                f_copy = dict(flow)
                raw_agents = flow.get("agents")
                if isinstance(raw_agents, list):
                    f_copy["agents"] = [
                        dict(a) if isinstance(a, dict) else a for a in raw_agents
                    ]
                raw_outputs = flow.get("outputs")
                if isinstance(raw_outputs, list):
                    f_copy["outputs"] = list(raw_outputs)

                if enrich_flow_labels is not None:
                    try:
                        f_copy = enrich_flow_labels(
                            f_copy,
                            cache=self._label_cache,
                            background=self._bg_labeler,
                            config=lbl_cfg,
                        )
                    except Exception as exc:  # noqa: BLE001 - isolate labeler failures
                        errors.setdefault("labeler", f"{type(exc).__name__}: {exc}")

                for agent in f_copy.get("agents") or ():
                    if isinstance(agent, dict):
                        agent.pop("_labelHint", None)
                self._enriched_flow_cache[fid] = (fsig, f_copy, flow, label_sig)
                enriched_flows.append(f_copy)

            if len(self._enriched_flow_cache) > len(active_fids):
                for stale_id in [k for k in self._enriched_flow_cache if k not in active_fids]:
                    self._enriched_flow_cache.pop(stale_id, None)
        else:
            for flow in sorted_flows:
                f_copy = dict(flow)
                raw_agents = flow.get("agents")
                if isinstance(raw_agents, list):
                    f_copy["agents"] = [
                        dict(a) if isinstance(a, dict) else a for a in raw_agents
                    ]
                raw_outputs = flow.get("outputs")
                if isinstance(raw_outputs, list):
                    f_copy["outputs"] = [
                        dict(o) if isinstance(o, dict) else o for o in raw_outputs
                    ]
                enriched_flows.append(f_copy)

        return enriched_flows, errors

    def _collect_active_threads_unlocked(
        self,
        flows: list[dict[str, Any]],
        errors: dict[str, str],
    ) -> list[dict[str, Any]]:
        cfg = self.config
        now_ts = cfg.get("now_ts")
        brain_roots = _as_path_list(cfg.get("brain_roots"))
        collected: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        pending_t3 = self._pending_t3_active
        self._pending_t3_active = None
        if isinstance(pending_t3, list):
            for item in pending_t3:
                if not isinstance(item, dict):
                    continue
                tid = str(item.get("id") or "").strip()
                if not tid or tid in seen_ids:
                    continue
                seen_ids.add(tid)
                collected.append(item)
        else:
            try:
                mod = self._import_optional_adapter("t3_delegations")
                if mod is not None and hasattr(mod, "discover_active_threads"):
                    items = mod.discover_active_threads(
                        db_path=cfg.get("statev2_db"),
                        env_id=cfg.get("env_id"),
                        rate_table=self.rate_table,
                        usage_index=self.usage_index,
                        brain_roots=brain_roots,
                        grok_sessions_root=cfg.get("grok_sessions_root"),
                        claude_root=cfg.get("claude_root"),
                        now_ts=now_ts,
                    )
                    if isinstance(items, list):
                        for item in items:
                            if not isinstance(item, dict):
                                continue
                            tid = str(item.get("id") or "").strip()
                            if not tid or tid in seen_ids:
                                continue
                            seen_ids.add(tid)
                            collected.append(item)
            except Exception as exc:  # noqa: BLE001 - isolate failing adapter
                errors["t3_active_threads"] = f"{type(exc).__name__}: {exc}"

        for flow in flows:
            if not isinstance(flow, dict) or str(flow.get("harness") or "") == "t3":
                continue
            item = _live_flow_to_active_thread(flow, now_ts=now_ts)
            if item is None:
                continue
            tid = str(item.get("id") or "")
            if tid and tid not in seen_ids:
                seen_ids.add(tid)
                collected.append(item)

        collected.sort(key=_active_thread_sort_key)
        return collected

    def list_raw_flows(self) -> list[dict[str, Any]]:
        """Return shallow-copied discovered flows with `_labelHint` intact (for CLI batch labeling)."""
        with self._refresh_lock:
            flows, _ = self._collect_all_flows_unlocked(enrich_labels=False)
            self._pending_t3_active = None
            return flows

    def _compute_digest_from_lists(
        self,
        flows: list[dict[str, Any]],
        active_threads: list[dict[str, Any]],
        *,
        label_sig: tuple[int, float] | None = None,
    ) -> str:
        lv, lm = label_sig if label_sig is not None else self._label_state_sig()
        summary = {
            "lv": lv,
            "lm": lm,
            "flows": [
                {
                    "id": f.get("id"),
                    "u": f.get("updatedAt"),
                    "p": len(f.get("posts") or ()),
                    "o": len(f.get("outputs") or ()),
                    "d": f.get("decision"),
                    "a": [
                        (
                            a.get("id"),
                            a.get("state"),
                            a.get("verdict"),
                            a.get("last"),
                            a.get("label"),
                            a.get("task"),
                        )
                        for a in (f.get("agents") or ())
                        if isinstance(a, dict)
                    ],
                }
                for f in flows
                if isinstance(f, dict)
            ],
            "active": [
                (
                    t.get("id"),
                    t.get("state"),
                    t.get("updatedAt"),
                    t.get("activeChildren"),
                )
                for t in active_threads
                if isinstance(t, dict)
            ],
        }
        payload = json.dumps(summary, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()[:16]

    def _build_snapshot(
        self,
        flows: list[dict[str, Any]],
        active_threads: list[dict[str, Any]],
        errors: dict[str, str],
        *,
        cached_at: float,
        label_sig: tuple[int, float],
        flow_by_id: dict[str, dict[str, Any]] | None = None,
    ) -> BoardSnapshot:
        by_id = (
            flow_by_id
            if flow_by_id is not None
            else {str(f["id"]): f for f in flows if isinstance(f, dict) and f.get("id")}
        )
        now_ts = self.config.get("now_ts")
        flow_versions: dict[str, str] = {}
        flow_summaries: dict[str, dict[str, Any]] = {}
        has_live = False
        summary_bucket = int(now_ts // 10) if now_ts is not None else int(time.time() // 10)
        for f in flows:
            if not isinstance(f, dict):
                continue
            fid = str(f.get("id") or "")
            if not fid:
                continue
            f_live = _flow_has_live(f)
            if f_live:
                has_live = True
            fver = _flow_content_version(f)
            flow_versions[fid] = fver
            skey = (fid, fver, summary_bucket if f_live else 0)
            with self._cache_lock:
                cached_sum = self._summary_cache.get(skey)
                if cached_sum is not None:
                    self._summary_cache.move_to_end(skey)
            if cached_sum is None:
                cached_sum = self._build_flow_summary(f, fver, now_ts=now_ts)
                with self._cache_lock:
                    self._summary_cache[skey] = cached_sum
                    while len(self._summary_cache) > 512:
                        self._summary_cache.popitem(last=False)
            flow_summaries[fid] = cached_sum

        digest = self._compute_digest_from_lists(flows, active_threads, label_sig=label_sig)
        prev_snap = self._snapshot
        if (
            prev_snap is not None
            and not self._snapshot_manual_dirty
            and not has_live
            and not prev_snap.has_live
            and prev_snap.flow_versions == flow_versions
            and prev_snap.digest == digest
            and prev_snap.errors == errors
            and prev_snap.active_threads == active_threads
        ):
            ver = prev_snap.version
            agent_index = prev_snap.agent_index
            default_agent_facets = prev_snap.default_agent_facets
        else:
            agent_index, default_agent_facets = self._build_agent_index(
                flows, active_threads, now_ts=now_ts
            )
            self._snapshot_version += 1
            ver = self._snapshot_version
            self._snapshot_history[ver] = dict(flow_versions)
            while len(self._snapshot_history) > 64:
                self._snapshot_history.popitem(last=False)

        return BoardSnapshot(
            version=ver,
            flows=flows,
            flow_by_id=by_id,
            flow_versions=flow_versions,
            flow_summaries=flow_summaries,
            active_threads=active_threads,
            agent_index=agent_index,
            default_agent_facets=default_agent_facets,
            errors=errors,
            digest=digest,
            cached_at=cached_at,
            label_sig=label_sig,
            has_live=has_live,
        )

    def _ensure_fresh(self, force: bool = False) -> BoardSnapshot:
        """Lock-free RCU fast path with single-flight background refresh outside self._lock."""
        if not force and not self._snapshot_manual_dirty:
            snap = self._snapshot
            if snap is not None and self._has_snapshot_flag:
                now_mono = time.monotonic()
                if (
                    (now_mono - snap.cached_at) < self.cache_ttl_s
                    and self._label_state_sig() == snap.label_sig
                ):
                    return snap

        with self._refresh_lock:
            now_mono = time.monotonic()
            cur_label_sig = self._label_state_sig()
            if self._snapshot_manual_dirty:
                if (
                    not force
                    and self._has_snapshot_flag
                    and (now_mono - self._cached_at_val) < self.cache_ttl_s
                    and cur_label_sig == self._cached_label_sig
                ):
                    snap = self._build_snapshot(
                        self._cached_flows_val,
                        self._cached_active_threads_val,
                        dict(self.last_errors),
                        cached_at=self._cached_at_val,
                        label_sig=self._cached_label_sig,
                        flow_by_id=self._flow_by_id_val,
                    )
                    self._snapshot = snap
                    self._snapshot_manual_dirty = False
                    return snap
            else:
                snap = self._snapshot
                if (
                    not force
                    and snap is not None
                    and self._has_snapshot_flag
                    and (now_mono - snap.cached_at) < self.cache_ttl_s
                    and cur_label_sig == snap.label_sig
                ):
                    return snap

            flows, errors = self._collect_all_flows_unlocked()
            active_threads = self._collect_active_threads_unlocked(flows, errors)
            cached_at = time.monotonic()
            post_label_sig = self._label_state_sig()
            snap = self._build_snapshot(
                flows,
                active_threads,
                errors,
                cached_at=cached_at,
                label_sig=post_label_sig,
            )
            self._snapshot = snap
            self._cached_flows_val = flows
            self._flow_by_id_val = snap.flow_by_id
            self._cached_active_threads_val = active_threads
            self.last_errors = errors
            self._cached_at_val = cached_at
            self._cached_label_sig = post_label_sig
            self._has_snapshot_flag = True
            self._snapshot_manual_dirty = False
            return snap

    def _ensure_fresh_unlocked(self, force: bool = False) -> None:
        self._ensure_fresh(force=force)

    def _compact_flow(self, flow: dict[str, Any]) -> dict[str, Any]:
        """Return a shallow compacted copy with oversized inline output bodies cleared for lazy loading."""
        cloned = dict(flow)
        outputs = flow.get("outputs")
        if isinstance(outputs, list):
            new_outputs: list[Any] = []
            for out in outputs:
                if isinstance(out, dict):
                    body = out.get("body")
                    if isinstance(body, str) and len(body) > _MAX_INLINE_OUTPUT_BYTES_IN_LIST:
                        out_copy = dict(out)
                        out_copy["body"] = None
                        new_outputs.append(out_copy)
                        continue
                new_outputs.append(out)
            cloned["outputs"] = new_outputs
        return cloned

    def _extra_allowed_roots(self) -> list[str]:
        return _as_str_list(self.config.get("extra_allowed_roots"))

    def _output_allowed_roots(self, flow: dict[str, Any]) -> list[str]:
        """Allowed roots for reading registered adapter Output artifacts."""
        roots: list[str] = []
        proj_root = flow.get("projectRoot")
        if isinstance(proj_root, str) and proj_root:
            roots.append(proj_root)
        roots.extend(self._extra_allowed_roots())

        fid = str(flow.get("id") or "")
        harness = str(flow.get("harness") or "")
        if harness == "committee" or fid.startswith("committee:"):
            run_name = fid.split(":", 1)[1] if ":" in fid else ""
            if run_name:
                if self.config.get("committee_dir"):
                    roots.append(str(Path(self.config["committee_dir"]) / run_name))
                else:
                    roots.append(str(DEFAULT_COMMITTEE_DIR / run_name))
                    roots.append(str(Path(tempfile.gettempdir()) / "committee" / run_name))
        elif harness == "orchestrate" or fid.startswith("orchestrate:"):
            run_name = fid.split(":", 1)[1] if ":" in fid else ""
            if run_name:
                if self.config.get("orchestrate_dir"):
                    roots.append(str(Path(self.config["orchestrate_dir"]) / run_name))
                else:
                    roots.append(str(DEFAULT_ORCHESTRATE_DIR / run_name))
                    roots.append(str(Path(tempfile.gettempdir()) / "orchestrate" / run_name))

        dropin = self.config.get("dropin_dir")
        if dropin:
            roots.append(str(dropin))

        dedup: list[str] = []
        seen: set[str] = set()
        for r in roots:
            if not r:
                continue
            try:
                key = os.path.realpath(r)
            except OSError:
                key = r
            if key not in seen:
                seen.add(key)
                dedup.append(r)
        return dedup

    def list_flows(self, force: bool = False) -> list[dict[str, Any]]:
        """Return all discovered flows sorted with running flows first, then updatedAt desc."""
        snap = self._ensure_fresh(force=force)
        return [self._compact_flow(f) for f in snap.flows]

    def list_active_threads(self, force: bool = False) -> list[dict[str, Any]]:
        """Return active standalone T3 threads and live non-T3 flows."""
        snap = self._ensure_fresh(force=force)
        return [dict(t) for t in snap.active_threads]

    def get_active_count(self) -> int:
        """Return count of currently live active threads without triggering a cold scan."""
        snap = self._snapshot
        if snap is None or not self._has_snapshot_flag:
            return 0
        return sum(
            1
            for t in snap.active_threads
            if isinstance(t, dict) and t.get("isLive")
        )

    def get_flow(self, flow_id: str) -> dict[str, Any] | None:
        """Return a single full flow enriched with telemetry breakdown and timeline buckets."""
        snap = self._ensure_fresh(force=False)
        flow = snap.flow_by_id.get(flow_id)
        if flow is None:
            return None
        fver = snap.flow_versions.get(flow_id) or _flow_content_version(flow)
        rate_sig = self.rate_table.cache_signature()
        now_ts_cfg = self.config.get("now_ts")
        live_dur_sig = (
            int(sum(float(a.get("durS") or 0.0) for a in (flow.get("agents") or ()) if isinstance(a, dict) and a.get("state") in _LIVE_AGENT_STATES))
            if _flow_has_live(flow)
            else 0
        )
        cache_key = (flow_id, fver, rate_sig, now_ts_cfg, live_dur_sig)
        with self._cache_lock:
            cached = self._hydrated_flow_cache.get(cache_key)
            if cached is not None:
                self._hydrated_flow_cache.move_to_end(cache_key)
                return cached

        cloned = dict(flow)
        raw_agents = flow.get("agents")
        if isinstance(raw_agents, list):
            cloned["agents"] = [dict(a) if isinstance(a, dict) else a for a in raw_agents]
        raw_posts = flow.get("posts")
        if isinstance(raw_posts, list):
            cloned["posts"] = list(raw_posts)
        raw_outputs = flow.get("outputs")
        if isinstance(raw_outputs, list):
            cloned["outputs"] = list(raw_outputs)

        enriched = enrich_flow_telemetry(cloned, rate_table=self.rate_table, now_ts=now_ts_cfg)
        enriched["version"] = fver
        with self._cache_lock:
            self._hydrated_flow_cache[cache_key] = enriched
            self._hydrated_flow_cache.move_to_end(cache_key)
            while len(self._hydrated_flow_cache) > 64:
                self._hydrated_flow_cache.popitem(last=False)
        return enriched

    def get_env_id(self) -> str | None:
        """Return configured or locally stored T3 environment ID."""
        cfg_env = self.config.get("env_id")
        if isinstance(cfg_env, str) and cfg_env.strip():
            return cfg_env.strip()
        try:
            mod = self._import_optional_adapter("t3_delegations")
            if mod is not None and hasattr(mod, "_read_env_id"):
                return mod._read_env_id(None)
        except Exception:  # noqa: BLE001
            pass
        try:
            text = (default_t3_userdata_dir() / "environment-id").read_text(encoding="utf-8").strip()
            return text or None
        except OSError:
            return None

    def get_raw_file_path(self, flow_id: str, path: str) -> dict[str, Any]:
        """Resolve and validate a raw file path strictly within a flow's allowed roots."""
        if not path or not isinstance(path, str):
            return {"ok": False, "error": "Missing file path"}
        snap = self._ensure_fresh(force=False)
        flow = snap.flow_by_id.get(flow_id)
        if flow is None:
            return {"ok": False, "error": f"Unknown flow: {flow_id}"}
        allowed_roots = self._output_allowed_roots(flow)

        if not allowed_roots:
            return {"ok": False, "error": "Flow has no allowed roots"}

        secret_reason = redact_if_secret_name(path)
        if secret_reason:
            return {"ok": False, "error": secret_reason}

        p = Path(path)
        if p.is_absolute():
            ok, res = is_path_allowed(path, allowed_roots)
            if not ok or not res:
                return {"ok": False, "error": res or "Access denied"}
            if not os.path.isfile(res):
                return {"ok": False, "error": "Not found under allowed roots"}
            return {"ok": True, "path": res}

        last_err = "Not found under allowed roots"
        for root in allowed_roots:
            cand = str(Path(root) / p)
            ok, res = is_path_allowed(cand, [root])
            if not ok:
                last_err = res or "Access denied"
                continue
            if res and os.path.isfile(res):
                return {"ok": True, "path": res}
        return {"ok": False, "error": last_err}

    def get_stats(
        self,
        scope: str = "all",
        flow_id: str | None = None,
        rng: str = "all",
        lab: str | None = None,
    ) -> dict[str, Any]:
        """Compute deduplicated, range-sliced telemetry statistics across flows or one flow."""
        scope_norm = "flow" if scope == "flow" else "all"
        rng_norm = rng if rng in ("24h", "7d", "all") else "all"
        lab_norm = (
            lab.strip().lower()
            if isinstance(lab, str) and lab.strip() and lab.strip().lower() != "all"
            else None
        )

        snap = self._ensure_fresh(force=False)
        rate_sig = self.rate_table.cache_signature()
        now_cfg = self.config.get("now_ts")
        if now_cfg is not None:
            now = float(now_cfg)
            time_bucket: Any = ("cfg", now)
        else:
            now = time.time()
            if snap.has_live:
                time_bucket = ("live", int(now // 10))
            elif rng_norm in ("24h", "7d"):
                time_bucket = ("win", int(now // 60))
            else:
                time_bucket = ("all", 0)

        cache_key = (
            snap.version,
            scope_norm,
            flow_id if scope_norm == "flow" else None,
            rng_norm,
            lab_norm,
            rate_sig,
            time_bucket,
        )
        with self._cache_lock:
            cached_stats = self._stats_cache.get(cache_key)
            if cached_stats is not None:
                self._stats_cache.move_to_end(cache_key)
                return cached_stats

        errors = dict(snap.errors)
        if scope_norm == "flow":
            single = snap.flow_by_id.get(flow_id) if flow_id else None
            target_flows = [single] if single is not None else []
        else:
            target_flows = sorted(
                snap.flows,
                key=lambda fl: (
                    _HARNESS_PRIORITY.get(str(fl.get("harness") or ""), 99),
                    str(fl.get("id") or ""),
                ),
            )

        if scope_norm == "all":
            step = 3600
            hi_ts = int(now // 3600) * 3600
            if rng_norm == "24h":
                window_start: float | None = float(hi_ts - 23 * 3600)
                window_end: float | None = float(hi_ts + 3600)
                fixed_t0: int | None = int(window_start)
            elif rng_norm == "7d":
                window_start = float(hi_ts - 167 * 3600)
                window_end = float(hi_ts + 3600)
                fixed_t0 = int(window_start)
            else:
                window_start = None
                window_end = None
                fixed_t0 = None
        else:
            all_spans: list[tuple[float, float]] = []
            for f in target_flows:
                for a in f.get("agents") or ():
                    if isinstance(a, dict):
                        sp = _agent_span(a, now, flow=f)
                        if sp is not None:
                            all_spans.append(sp)
            if all_spans:
                lo = min(s[0] for s in all_spans)
                hi = max(s[1] for s in all_spans)
                step = _nice_step(hi - lo)
            else:
                step = 3600
            if rng_norm in ("24h", "7d"):
                dur_w = 86400.0 if rng_norm == "24h" else 7.0 * 86400.0
                window_start = now - dur_w
                window_end = now
                fixed_t0 = int(window_start // step) * step
            else:
                window_start = None
                window_end = None
                fixed_t0 = None

        seen_cross_flow_sids: dict[str, str] = {}
        dup_rows = 0
        agents_count = 0
        matched_flow_ids: set[str] = set()
        buckets_acc: dict[int, dict[str, dict[str, float]]] = {}
        by_model: dict[str, dict[str, Any]] = {}
        top_agents: list[list[Any]] = []

        for f in target_flows:
            if not isinstance(f, dict):
                continue
            f_id = str(f.get("id") or "")
            f_title = str(f.get("title") or f_id)[:40]
            f_harness = str(f.get("harness") or "")
            seen_in_flow_usage: set[tuple[tuple[tuple[str, int], ...], float | None]] = set()
            seen_in_flow_session_sids: set[str] = set()

            raw_agents = [a for a in (f.get("agents") or ()) if isinstance(a, dict)]
            # Match compute_flow_rollups() canonical owner order: (depth, startedAt, id).
            if len(raw_agents) > 1:
                parent_map: dict[str, str | None] = {
                    str(a.get("id") or ""): (str(a["parent"]) if a.get("parent") else None)
                    for a in raw_agents
                }
                depth_cache: dict[str, int] = {}

                def _agent_depth(aid: str) -> int:
                    if aid in depth_cache:
                        return depth_cache[aid]
                    seen_d: set[str] = set()
                    cur: str | None = aid
                    d = 0
                    while cur and cur not in seen_d:
                        seen_d.add(cur)
                        par = parent_map.get(cur)
                        if not par or par not in parent_map or par == cur:
                            break
                        d += 1
                        cur = par
                    depth_cache[aid] = d
                    return d

                raw_agents.sort(
                    key=lambda a: (
                        _agent_depth(str(a.get("id") or "")),
                        parse_iso_ts(a.get("startedAt")) or float("inf"),
                        str(a.get("id") or ""),
                    )
                )

            for a in raw_agents:
                a_id = str(a.get("id") or "")
                a_lab = _lab_of(a)
                tok = a.get("tokens") if isinstance(a.get("tokens"), dict) else None
                cost = a.get("costUsd")
                sids = _canonical_session_ids(a)
                session_sids = _verified_session_ids(a)
                tok_key = (tuple(sorted((str(k), int(v or 0)) for k, v in tok.items())), cost) if tok is not None else None

                is_dup = False
                if a.get("usageDeduped"):
                    is_dup = True
                elif scope_norm == "all" and (tok is not None or cost is not None):
                    if any(sid in seen_cross_flow_sids and seen_cross_flow_sids[sid] != f_id for sid in sids):
                        is_dup = True
                if not is_dup and (tok is not None or cost is not None):
                    if session_sids:
                        if any(sid in seen_in_flow_session_sids for sid in session_sids):
                            is_dup = True
                    elif tok_key is not None and a_id.startswith("node:") and tok_key in seen_in_flow_usage:
                        is_dup = True

                if not is_dup and (tok is not None or cost is not None):
                    if tok_key is not None:
                        seen_in_flow_usage.add(tok_key)
                    for sid in session_sids:
                        seen_in_flow_session_sids.add(sid)
                    if scope_norm == "all":
                        for sid in sids:
                            seen_cross_flow_sids.setdefault(sid, f_id)

                if lab_norm is not None and a_lab != lab_norm:
                    continue

                sp = _agent_span(a, now, flow=f)
                if window_start is not None and window_end is not None:
                    if sp is None:
                        t0_only = parse_iso_ts(a.get("startedAt"))
                        if t0_only is not None and window_start <= t0_only <= window_end:
                            frac = 1.0
                        else:
                            continue
                    else:
                        ov = min(sp[1], window_end) - max(sp[0], window_start)
                        if ov <= 0.0:
                            continue
                        frac = ov / (sp[1] - sp[0])
                else:
                    frac = 1.0

                agents_count += 1
                matched_flow_ids.add(f_id)

                if is_dup:
                    dup_rows += 1
                    tok_eff_src: dict[str, int] | None = None
                    cost_eff_src: float | None = None
                else:
                    tok_eff_src = tok
                    cost_eff_src = float(cost) if cost is not None else None

                cost_split, sav = self.rate_table.cost_breakdown(
                    a.get("model"),
                    tok_eff_src,
                    cost_usd=cost_eff_src,
                )
                in_raw = int(tok_eff_src.get("in", 0) or 0) if tok_eff_src else 0
                cache_raw = int(tok_eff_src.get("cache", 0) or 0) if tok_eff_src else 0
                out_raw = int(tok_eff_src.get("out", 0) or 0) if tok_eff_src else 0
                if is_dup:
                    cache_read_raw = 0
                    calls_raw = 0
                else:
                    cr_val = a.get("cacheRead")
                    if tok_eff_src and isinstance(cr_val, (int, float)) and not isinstance(cr_val, bool):
                        cache_read_raw = min(cache_raw, max(0, int(cr_val)))
                    else:
                        cache_read_raw = cache_raw
                    calls_raw = _agent_tool_calls(a)
                dur_raw = float(a.get("durS") or 0.0)

                if sp is not None:
                    vals_full = {
                        "cost": cost_eff_src or 0.0,
                        "in": float(in_raw),
                        "cache": float(cache_raw),
                        "out": float(out_raw),
                        "sav": float(sav or 0.0),
                        "dur": dur_raw,
                    }
                    _spread(
                        buckets_acc,
                        step,
                        sp[0],
                        sp[1],
                        a_lab,
                        vals_full,
                        _mapped_state(a.get("state")),
                        clip_lo=window_start,
                        clip_hi=window_end,
                    )

                eff_dur = dur_raw * frac
                eff_in = in_raw * frac
                eff_cache = cache_raw * frac
                eff_cache_read = cache_read_raw * frac
                eff_out = out_raw * frac
                eff_calls = calls_raw * frac
                eff_cost = (cost_eff_src * frac) if cost_eff_src is not None else None
                eff_sav = (float(sav) * frac) if sav is not None else 0.0

                mk = str(a.get("model") or "unknown")
                m_rec = by_model.get(mk)
                if m_rec is None:
                    m_rec = {
                        "model": mk,
                        "lab": a_lab,
                        "agents": 0,
                        "durS": 0.0,
                        "in": 0.0,
                        "cache": 0.0,
                        "cacheRead": 0.0,
                        "out": 0.0,
                        "toolCalls": 0.0,
                        "costUsd": 0.0,
                        "costEstimated": True,
                        "cacheSav": 0.0,
                        "costSplit": {"cached": 0.0, "uncached": 0.0, "output": 0.0},
                        "rated": 0,
                        "_all_exact": True,
                    }
                    by_model[mk] = m_rec
                m_rec["agents"] += 1
                m_rec["durS"] += eff_dur
                m_rec["in"] += eff_in
                m_rec["cache"] += eff_cache
                m_rec["cacheRead"] += eff_cache_read
                m_rec["out"] += eff_out
                m_rec["toolCalls"] += eff_calls
                if eff_cost is not None:
                    m_rec["costUsd"] += eff_cost
                    m_rec["rated"] += 1
                    a_est = a.get("costEstimated")
                    if not isinstance(a_est, bool):
                        a_est = False if f_harness == "grok" else True
                    if a_est:
                        m_rec["_all_exact"] = False
                m_rec["cacheSav"] += eff_sav
                if cost_split:
                    for k_split in ("cached", "uncached", "output"):
                        m_rec["costSplit"][k_split] += cost_split[k_split] * frac

                if (
                    (eff_cost is not None and eff_cost > 0.0)
                    or (eff_in + eff_cache + eff_out) > 0.0
                    or eff_calls > 0.0
                ):
                    disp_name = (
                        "root"
                        if a.get("role") == "root"
                        else str(a.get("label") or a.get("name") or a_id.split("%3A")[-1][-24:])
                    )[:48]
                    top_agents.append(
                        [
                            disp_name,
                            f_title,
                            a.get("model"),
                            a_lab,
                            a.get("state"),
                            round(eff_dur),
                            round(eff_in),
                            round(eff_cache),
                            round(eff_out),
                            round(eff_cost, 4) if eff_cost is not None else None,
                            round(sp[0]) if sp is not None else None,
                            round(sp[1]) if sp is not None else None,
                            f_id,
                            a_id,
                            round(eff_calls),
                        ]
                    )

        model_rows = sorted(
            by_model.values(),
            key=lambda r: (-r["costUsd"], -(r["in"] + r["cache"] + r["out"])),
        )
        for m in model_rows:
            all_exact = m.pop("_all_exact", False)
            m["costEstimated"] = True if (m["rated"] == 0 or not all_exact) else False
            m["durS"] = round(m["durS"])
            m["in"] = round(m["in"])
            m["cache"] = round(m["cache"])
            m["cacheRead"] = round(m["cacheRead"])
            m["out"] = round(m["out"])
            m["toolCalls"] = round(m["toolCalls"])
            in_total = m["in"] + m["cache"]
            m["cacheHitPct"] = round(100.0 * m["cacheRead"] / in_total, 1) if in_total > 0 else None
            m["costUsd"] = round(m["costUsd"], 4)
            m["cacheSav"] = round(m["cacheSav"], 4)
            m["costSplit"] = {k: round(v, 4) for k, v in m["costSplit"].items()}

        cost_by_type = {
            k: round(sum(m["costSplit"][k] for m in model_rows), 4)
            for k in ("cached", "uncached", "output")
        }
        top_agents.sort(
            key=lambda row: (
                -(row[9] if row[9] is not None else -1.0),
                -(row[6] + row[7] + row[8]),
            )
        )
        rated_agents = sum(m["rated"] for m in model_rows)
        total_in_all = sum(m["in"] + m["cache"] for m in model_rows)
        total_cache_read = sum(m["cacheRead"] for m in model_rows)
        flows_count = (
            len(target_flows)
            if (rng_norm == "all" and lab_norm is None)
            else len(matched_flow_ids)
        )
        if fixed_t0 is not None:
            packed_t0 = fixed_t0
        elif buckets_acc:
            packed_t0 = min(buckets_acc)
        else:
            packed_t0 = int(now // step) * step

        stats_res = {
            "scope": scope_norm,
            "rng": rng_norm,
            "lab": lab_norm,
            "flowsCount": flows_count,
            "agentsCount": agents_count,
            "ratedAgents": rated_agents,
            "now": round(now),
            "costUsd": round(sum(m["costUsd"] for m in model_rows), 4),
            "cacheSavingsUsd": round(sum(m["cacheSav"] for m in model_rows), 4),
            "cacheHitPct": round(100.0 * total_cache_read / total_in_all, 1) if total_in_all > 0 else None,
            "toolCalls": sum(m["toolCalls"] for m in model_rows),
            "costByType": cost_by_type,
            "buckets": _pack_buckets(buckets_acc, step, fixed_t0=packed_t0),
            "byModel": model_rows,
            "topAgents": top_agents[:100],
            "dupRows": dup_rows,
            "rateMeta": self.rate_table.rate_meta(),
            "errors": errors,
        }
        with self._cache_lock:
            self._stats_cache[cache_key] = stats_res
            self._stats_cache.move_to_end(cache_key)
            while len(self._stats_cache) > 128:
                self._stats_cache.popitem(last=False)
        return stats_res

    def get_output(self, flow_id: str, output_id: str) -> dict[str, Any] | None:
        """Resolve an output's content (inline body, transcript/post/subagent loader, or safe file read)."""
        snap = self._ensure_fresh(force=False)
        flow = snap.flow_by_id.get(flow_id)
        if flow is None:
            return None
        target: dict[str, Any] | None = None
        for out in flow.get("outputs") or ():
            if isinstance(out, dict) and out.get("id") == output_id:
                target = copy.deepcopy(out)
                break
        if target is None:
            return None
        allowed_roots = self._output_allowed_roots(flow)
        harness = str(flow.get("harness") or "")
        proj_root = flow.get("projectRoot")

        # 1. Inline body already present.
        if isinstance(target.get("body"), str):
            return {**target, "ok": True}

        kind = str(target.get("kind") or "")
        meta = target.get("meta") if isinstance(target.get("meta"), dict) else {}

        # 2. Transcript outputs (checked BEFORE subagentId since T3 transcripts carry both).
        if kind == "transcript":
            thread_id = meta.get("threadId")
            if thread_id:
                try:
                    mod = self._import_optional_adapter("t3_delegations")
                    if mod is not None and hasattr(mod, "load_thread_messages"):
                        msgs = mod.load_thread_messages(self.config.get("statev2_db"), str(thread_id))
                        if msgs:
                            return {
                                **target,
                                "ok": True,
                                "messages": msgs,
                                "body": json.dumps(msgs, indent=2, ensure_ascii=False),
                            }
                except Exception as exc:  # noqa: BLE001
                    return {**target, "ok": False, "error": f"Failed to load transcript: {exc}"}

                # Fallback when a T3 thread's messages aren't in SQLite but an AGY transcript path exists.
                t_path = target.get("path")
                if isinstance(t_path, str) and t_path:
                    p = Path(t_path)
                    if p.name == "transcript.jsonl" and len(p.parents) >= 4 and p.is_file():
                        try:
                            agy_mod = self._import_optional_adapter("agy_swarms")
                            if agy_mod is not None and hasattr(agy_mod, "load_transcript_messages"):
                                msgs = agy_mod.load_transcript_messages(p.parents[3], p.parents[2].name)
                                return {
                                    **target,
                                    "ok": True,
                                    "messages": msgs,
                                    "body": json.dumps(msgs, indent=2, ensure_ascii=False),
                                }
                        except Exception as exc:  # noqa: BLE001
                            return {**target, "ok": False, "error": f"Failed to load transcript: {exc}"}

            brain_dir = meta.get("brainDir") or meta.get("brain_dir")
            conv_id = meta.get("conversationId") or meta.get("convId") or meta.get("conv_id")
            if brain_dir and conv_id:
                try:
                    mod = self._import_optional_adapter("agy_swarms")
                    if mod is not None and hasattr(mod, "load_transcript_messages"):
                        msgs = mod.load_transcript_messages(Path(brain_dir), str(conv_id))
                        return {
                            **target,
                            "ok": True,
                            "messages": msgs,
                            "body": json.dumps(msgs, indent=2, ensure_ascii=False),
                        }
                except Exception as exc:  # noqa: BLE001
                    return {**target, "ok": False, "error": f"Failed to load transcript: {exc}"}

            if harness == "grok" and isinstance(target.get("path"), str) and target["path"]:
                try:
                    cli_mod = self._import_optional_adapter("cli_subagents")
                    if cli_mod is not None and hasattr(cli_mod, "load_grok_chat_history"):
                        msgs = cli_mod.load_grok_chat_history(target["path"])
                        return {
                            **target,
                            "ok": True,
                            "messages": msgs,
                            "body": json.dumps(msgs, indent=2, ensure_ascii=False),
                        }
                except Exception as exc:  # noqa: BLE001
                    return {**target, "ok": False, "error": f"Failed to load Grok chat: {exc}"}

        # 3. Oversized AGY board posts (> 64 KB) stored lazily in board.jsonl.
        if kind in ("post", "brief") and meta.get("boardPath"):
            try:
                agy_mod = self._import_optional_adapter("agy_swarms")
                if agy_mod is not None and hasattr(agy_mod, "load_swarm_output"):
                    res = agy_mod.load_swarm_output(
                        {"outputs": [target], "projectRoot": proj_root},
                        output_id,
                    )
                    if isinstance(res, dict) and res.get("ok"):
                        return {
                            **target,
                            "ok": True,
                            "body": res.get("body"),
                        }
                    return {
                        **target,
                        "ok": False,
                        "error": (res or {}).get("error") or "Board post not found",
                    }
            except Exception as exc:  # noqa: BLE001
                return {**target, "ok": False, "error": f"Failed to load board post: {exc}"}

        # 4. Lazy T3 subagent detail loader (prompt + full result).
        subagent_id = meta.get("subagentId") or meta.get("subagent_id")
        if subagent_id:
            try:
                mod = self._import_optional_adapter("t3_delegations")
                if mod is not None and hasattr(mod, "load_subagent_detail"):
                    detail = mod.load_subagent_detail(self.config.get("statev2_db"), str(subagent_id))
                    if detail:
                        if kind == "result" and isinstance(detail, dict) and isinstance(detail.get("result"), str):
                            body = detail["result"]
                        elif isinstance(detail, str):
                            body = detail
                        else:
                            body = json.dumps(detail, indent=2, ensure_ascii=False)
                        return {**target, "ok": True, "detail": detail, "body": body}
                    return {**target, "ok": False, "error": "Subagent detail not found"}
            except Exception as exc:  # noqa: BLE001
                return {**target, "ok": False, "error": f"Failed to load subagent detail: {exc}"}

        # 5. Safe read from disk up to 1 MB.
        path = target.get("path")
        if isinstance(path, str) and path:
            res = safe_read_text(path, allowed_roots, max_bytes=1_048_576)
            if res.get("ok"):
                return {
                    **target,
                    "ok": True,
                    "path": res["path"],
                    "size": res["size"],
                    "truncated": res["truncated"],
                    "mime": res["mime"],
                    "body": res["body"],
                }
            return {**target, "ok": False, "error": res.get("error") or "Access denied"}

        return {**target, "ok": False, "error": "Output has no readable body or path"}

    def get_citation(
        self,
        flow_id: str,
        path: str,
        line: int,
        ctx: int = 4,
    ) -> dict[str, Any]:
        """Read citation lines strictly confined to [flow['projectRoot'], *extra_allowed_roots]."""
        snap = self._ensure_fresh(force=False)
        flow = snap.flow_by_id.get(flow_id)
        if flow is None:
            return {"ok": False, "error": f"Unknown flow: {flow_id}"}
        allowed_roots: list[str] = []
        proj_root = flow.get("projectRoot")
        if isinstance(proj_root, str) and proj_root:
            allowed_roots.append(proj_root)
        allowed_roots.extend(self._extra_allowed_roots())

        if not allowed_roots:
            return {"ok": False, "error": "Flow has no allowed project root"}
        return safe_read_citation_lines(path, line, allowed_roots, ctx=ctx)

    def get_thread_messages(
        self,
        thread_id: str,
        limit: int = 50,
        before: str | None = None,
    ) -> list[dict[str, Any]]:
        """Load messages for a T3 thread or Antigravity conversation lazily."""
        messages: list[dict[str, Any]] = []
        used_sqlite_before = False
        before_ts = parse_iso_ts(before) if before else None
        try:
            mod = self._import_optional_adapter("t3_delegations")
            if mod is not None and hasattr(mod, "load_thread_messages"):
                before_arg = before if before_ts is not None else None
                res = mod.load_thread_messages(
                    self.config.get("statev2_db"),
                    thread_id,
                    limit=limit,
                    before_created_at=before_arg,
                )
                if isinstance(res, list) and res:
                    messages = res
                    if before_arg is not None:
                        used_sqlite_before = True
        except Exception:  # noqa: BLE001
            pass

        if not messages:
            try:
                mod = self._import_optional_adapter("agy_swarms")
                if mod is not None and hasattr(mod, "load_transcript_messages"):
                    brain_roots = _as_path_list(self.config.get("brain_roots"))
                    if brain_roots is None and hasattr(mod, "default_brain_roots"):
                        brain_roots = mod.default_brain_roots()
                    for br in brain_roots or ():
                        candidate = br / thread_id
                        if candidate.is_dir():
                            res = mod.load_transcript_messages(br, thread_id, limit=limit)
                            if isinstance(res, list) and res:
                                messages = res
                                break
            except Exception:  # noqa: BLE001
                pass

        if before and messages and not used_sqlite_before:
            if before_ts is not None:
                filtered = [
                    m
                    for m in messages
                    if isinstance(m, dict)
                    and (parse_iso_ts(m.get("at") or m.get("createdAt")) or 0.0) < before_ts
                ]
                messages = filtered[-limit:] if limit > 0 else filtered
            else:
                idx = next(
                    (i for i, m in enumerate(messages) if isinstance(m, dict) and str(m.get("id")) == before),
                    None,
                )
                if idx is not None:
                    messages = messages[max(0, idx - limit) : idx]

        return messages

    def _build_flow_summary(
        self,
        flow: dict[str, Any],
        version: str,
        *,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Build a compact flow card summary (with rollup & priority stubs) targeting <= 50 KB total."""
        now = float(now_ts) if now_ts is not None else time.time()
        f_tmp = {
            "id": flow.get("id"),
            "harness": flow.get("harness"),
            "startedAt": flow.get("startedAt"),
            "updatedAt": flow.get("updatedAt"),
            "agents": [dict(a) for a in (flow.get("agents") or ()) if isinstance(a, dict)],
        }
        for a in f_tmp["agents"]:
            cost = a.get("costUsd")
            if cost is not None and a.get("costClass") not in ("measured", "priced", "none"):
                a["costClass"] = "measured" if a.get("costEstimated") is False else "priced"
            elif cost is None:
                a["costClass"] = "none"
            if not isinstance(a.get("spanQuality"), str) or not isinstance(a.get("spanInferred"), bool):
                sq, si = classify_agent_span(
                    a.get("startedAt"),
                    a.get("endedAt"),
                    a.get("durS"),
                    a.get("state"),
                    last_activity_at=a.get("lastActivityAt"),
                )
                a.setdefault("spanQuality", sq)
                a.setdefault("spanInferred", si)

        full_rollup = compute_flow_rollups(f_tmp, now_ts=now)

        # Compact rollup omits fields already present on the flow summary root or at default 0/False.
        compact_rollup: dict[str, Any] = {}
        tok = full_rollup.get("tokens")
        if isinstance(tok, dict):
            compact_tok: dict[str, int] = {}
            t_in = int(tok.get("in") or 0)
            t_ca = int(tok.get("cache") or 0)
            t_cr = int(tok.get("cacheRead") or 0)
            t_out = int(tok.get("out") or 0)
            if t_in:
                compact_tok["in"] = t_in
            if t_ca:
                compact_tok["cache"] = t_ca
            if t_cr and t_cr != t_ca:
                compact_tok["cacheRead"] = t_cr
            if t_out:
                compact_tok["out"] = t_out
            if compact_tok:
                compact_rollup["tokens"] = compact_tok
        if full_rollup.get("costUsd") is not None:
            compact_rollup["costUsd"] = full_rollup["costUsd"]
        cc = full_rollup.get("costClass")
        if cc not in (None, "none", "priced"):
            compact_rollup["costClass"] = cc
        if full_rollup.get("toolCalls"):
            compact_rollup["toolCalls"] = full_rollup["toolCalls"]
        aw_val = float(full_rollup.get("activeWallS") or 0.0)
        at_val = float(full_rollup.get("agentTimeS") or 0.0)
        sp_val = float(full_rollup.get("spanS") or 0.0)
        par_val = float(full_rollup.get("parallelism") or 0.0)
        if aw_val:
            compact_rollup["activeWallS"] = full_rollup["activeWallS"]
        if at_val and abs(at_val - aw_val) >= 0.05:
            compact_rollup["agentTimeS"] = full_rollup["agentTimeS"]
        if sp_val and abs(sp_val - aw_val) >= 0.05:
            compact_rollup["spanS"] = full_rollup["spanS"]
        if par_val and abs(par_val - 1.0) >= 0.05:
            compact_rollup["parallelism"] = full_rollup["parallelism"]
        for ck in (
            "runningCount",
            "waitingCount",
            "queuedCount",
            "staleCount",
            "errorCount",
            "unackedErrorCount",
            "dedupedCount",
            "billedElsewhereCount",
        ):
            cv = full_rollup.get(ck)
            if cv:
                compact_rollup[ck] = cv
        if full_rollup.get("isPartialCost"):
            compact_rollup["isPartialCost"] = True
        if full_rollup.get("isPartialTime"):
            compact_rollup["isPartialTime"] = True

        labs_set: set[str] = set()
        models_set: set[str] = set()
        efforts_set: set[str] = set()
        raw_agents = f_tmp["agents"]
        is_live = False

        for a in raw_agents:
            st = str(a.get("state") or "done")
            if st in _LIVE_AGENT_STATES:
                is_live = True
            a_lab = _lab_of(a)
            if a_lab and a_lab != "other":
                labs_set.add(a_lab)
            elif a.get("lab"):
                labs_set.add(str(a["lab"]))
            m = a.get("model")
            if isinstance(m, str) and m.strip():
                models_set.add(m.strip())
            eff = a.get("effort")
            if isinstance(eff, str) and eff.strip():
                efforts_set.add(eff.strip())

        def _compact_stub(a: dict[str, Any]) -> dict[str, Any]:
            stub: dict[str, Any] = {
                "id": a.get("id"),
                "state": a.get("state") or "done",
            }
            lbl = a.get("label") or a.get("name")
            if isinstance(lbl, str) and lbl:
                stub["label"] = lbl[:40]
            for k in ("role", "model", "effort", "costUsd", "durS"):
                v = a.get(k)
                if v is not None and v != "":
                    stub[k] = v
            return stub

        priority_stubs: list[dict[str, Any]] = []
        priority_candidates = [
            a
            for a in raw_agents
            if a.get("state") in _LIVE_AGENT_STATES or a.get("state") == "error"
        ]
        priority_candidates.sort(
            key=lambda a: (
                0 if a.get("state") in _LIVE_AGENT_STATES else 1,
                -(parse_iso_ts(a.get("lastActivityAt") or a.get("endedAt") or a.get("startedAt")) or 0.0),
                str(a.get("id") or ""),
            )
        )
        for a in priority_candidates[:1]:
            priority_stubs.append(_compact_stub(a))

        title_raw = str(flow.get("title") or "")
        started_raw = flow.get("startedAt")
        updated_raw = flow.get("updatedAt")
        summary: dict[str, Any] = {
            "id": flow.get("id"),
            "harness": flow.get("harness"),
            "kind": flow.get("kind"),
            "title": title_raw[:44],
            "updatedAt": updated_raw,
            "version": version[:8],
            "agentCount": len(raw_agents),
            "rollup": compact_rollup,
        }
        if started_raw and started_raw != updated_raw:
            summary["startedAt"] = started_raw
        proj = flow.get("project")
        if proj:
            summary["project"] = proj
        if is_live:
            summary["isLive"] = True
        if priority_stubs:
            summary["agents"] = priority_stubs
        if len(raw_agents) > len(priority_stubs) and priority_stubs:
            summary["agentsTruncated"] = True
        post_c = len(flow.get("posts") or ())
        if post_c:
            summary["postCount"] = post_c
        out_c = len(flow.get("outputs") or ())
        if out_c:
            summary["outputCount"] = out_c
        if labs_set:
            summary["labs"] = sorted(labs_set)
        if models_set:
            summary["models"] = sorted(models_set)
        if efforts_set:
            summary["efforts"] = sorted(efforts_set)
        if flow.get("decision") is not None:
            summary["decision"] = flow["decision"]
        return summary

    def list_flows_summary(self, force: bool = False) -> list[dict[str, Any]]:
        """Return compact flow summaries + rollups suitable for list/overview polling (<= 50 KB)."""
        snap = self._ensure_fresh(force=force)
        out: list[dict[str, Any]] = []
        for f in snap.flows:
            if not isinstance(f, dict):
                continue
            fid = str(f.get("id") or "")
            s = snap.flow_summaries.get(fid)
            if s is not None:
                out.append(s)
        return out

    @staticmethod
    def _top_facet_counts(counts: dict[str, int], limit: int) -> dict[str, int]:
        if not counts:
            return {}
        return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit])

    def _build_agent_index(
        self,
        flows: list[dict[str, Any]],
        active_threads: list[dict[str, Any]],
        *,
        now_ts: float | None = None,
    ) -> tuple[list[tuple[Any, ...]], dict[str, dict[str, int]]]:
        """Pre-index all flow agents and deduped standalone active threads for sub-2ms search."""
        entries: list[tuple[Any, ...]] = []
        covered_flow_ids: set[str] = set()
        covered_tids: set[str] = set()

        facets_state: dict[str, int] = {}
        facets_lab: dict[str, int] = {}
        facets_model: dict[str, int] = {}
        facets_effort: dict[str, int] = {}
        facets_role: dict[str, int] = {}
        facets_harness: dict[str, int] = {}
        facets_project: dict[str, int] = {}
        facets_ekind: dict[str, int] = {}

        def _append_row(rec: dict[str, Any], haystack: str, sort_tup: tuple[Any, ...]) -> None:
            st = str(rec["state"] or "done")
            a_lab = str(rec["lab"] or "other")
            model_v = str(rec.get("model") or "")
            eff_v = str(rec.get("effort") or "")
            role_v = str(rec.get("role") or "")
            har_v = str(rec.get("harness") or "")
            proj_v = str(rec.get("project") or "")
            ekinds = tuple(str(k).lower() for k in (rec.get("errorKinds") or ()))

            facets_state[st] = facets_state.get(st, 0) + 1
            facets_lab[a_lab] = facets_lab.get(a_lab, 0) + 1
            if model_v:
                facets_model[model_v] = facets_model.get(model_v, 0) + 1
            if eff_v:
                facets_effort[eff_v] = facets_effort.get(eff_v, 0) + 1
            if role_v:
                facets_role[role_v] = facets_role.get(role_v, 0) + 1
            if har_v:
                facets_harness[har_v] = facets_harness.get(har_v, 0) + 1
            if proj_v:
                facets_project[proj_v] = facets_project.get(proj_v, 0) + 1
            for ek in rec.get("errorKinds") or ():
                facets_ekind[ek] = facets_ekind.get(ek, 0) + 1

            entries.append(
                (
                    haystack,
                    st.lower(),
                    a_lab.lower(),
                    model_v.lower(),
                    eff_v.lower(),
                    role_v.lower(),
                    har_v.lower(),
                    proj_v.lower(),
                    rec.get("flowId"),
                    ekinds,
                    sort_tup[2],
                    sort_tup[3],
                    bool(rec["isLive"]),
                    sort_tup,
                    str(rec["agentId"]),
                    rec,
                )
            )

        for flow in flows:
            if not isinstance(flow, dict):
                continue
            fid = str(flow.get("id") or "")
            if fid:
                covered_flow_ids.add(fid)
                if ":" in fid:
                    covered_tids.add(fid.split(":", 1)[1])
            f_title = str(flow.get("title") or fid)
            f_harness = str(flow.get("harness") or "")
            f_proj = str(flow.get("project") or "")
            f_root = flow.get("projectRoot")

            for a in flow.get("agents") or ():
                if not isinstance(a, dict):
                    continue
                aid = str(a.get("id") or "")
                for cand in (aid, *(a.get("aliases") or ())):
                    if isinstance(cand, str) and cand:
                        covered_tids.add(cand)
                        if ":" in cand:
                            covered_tids.add(cand.split(":", 1)[1])
                for lk in a.get("links") or ():
                    if isinstance(lk, dict):
                        href = str(lk.get("href") or "")
                        if "t3://thread/" in href:
                            covered_tids.add(href.split("t3://thread/", 1)[1])

                st = str(a.get("state") or "done")
                a_lab = _lab_of(a)
                tok = a.get("tokens") if isinstance(a.get("tokens"), dict) else None
                tok_total = (
                    int(tok.get("in", 0) or 0)
                    + int(tok.get("cache", 0) or 0)
                    + int(tok.get("out", 0) or 0)
                ) if tok else 0
                errs = [e for e in (a.get("errors") or ()) if isinstance(e, dict)]
                err_kinds = sorted({str(e.get("kind") or "error") for e in errs if e.get("kind") or e.get("message")})
                last_act = a.get("lastActivityAt") or a.get("endedAt") or a.get("startedAt")
                sort_ts = parse_iso_ts(last_act) or 0.0
                cost_val = a.get("costUsd")
                cost_num = float(cost_val) if isinstance(cost_val, (int, float)) and not isinstance(cost_val, bool) else -1.0
                dur_val = a.get("durS")
                dur_num = float(dur_val) if isinstance(dur_val, (int, float)) and not isinstance(dur_val, bool) else -1.0
                state_rank = 0 if st in _LIVE_AGENT_STATES else (1 if st == "error" else 2)

                rec: dict[str, Any] = {
                    "flowId": fid,
                    "flowTitle": f_title,
                    "harness": f_harness,
                    "project": f_proj,
                    "projectRoot": f_root,
                    "agentId": aid,
                    "name": a.get("name"),
                    "label": a.get("label"),
                    "role": a.get("role"),
                    "kind": a.get("kind"),
                    "parent": a.get("parent"),
                    "state": st,
                    "isLive": st in _LIVE_AGENT_STATES,
                    "lab": a_lab,
                    "model": a.get("model"),
                    "effort": a.get("effort"),
                    "effortSource": a.get("effortSource"),
                    "costUsd": cost_val,
                    "costClass": a.get("costClass") or ("none" if cost_val is None else ("measured" if a.get("costEstimated") is False else "priced")),
                    "usageIncludedIn": a.get("usageIncludedIn"),
                    "usageDeduped": bool(a.get("usageDeduped")),
                    "tokens": tok,
                    "tokenTotal": tok_total,
                    "durS": dur_val,
                    "startedAt": a.get("startedAt"),
                    "endedAt": a.get("endedAt"),
                    "lastActivityAt": last_act,
                    "brief": a.get("brief"),
                    "task": a.get("task"),
                    "last": a.get("last"),
                    "errors": errs,
                    "errorKinds": err_kinds,
                    "errorCount": len(errs),
                    "isStandalone": False,
                }
                hay_parts = [
                    aid,
                    str(a.get("name") or ""),
                    str(a.get("label") or ""),
                    str(a.get("role") or ""),
                    str(a.get("model") or ""),
                    str(a.get("effort") or ""),
                    a_lab,
                    f_harness,
                    f_proj,
                    f_title,
                    str(a.get("brief") or ""),
                    str(a.get("task") or ""),
                    str(a.get("last") or ""),
                    " ".join(str(e.get("message") or "") for e in errs[:3]),
                ]
                haystack = " ".join(p for p in hay_parts if p).lower()
                sort_tup = (sort_ts, tok_total, cost_num, dur_num, state_rank, len(errs))
                _append_row(rec, haystack, sort_tup)

        for t in active_threads:
            if not isinstance(t, dict):
                continue
            tfid = str(t.get("flowId") or "")
            tid = str(t.get("id") or "")
            raw_tid = tid.split(":", 1)[1] if ":" in tid else tid
            if (tfid and tfid in covered_flow_ids) or (tid in covered_tids) or (raw_tid in covered_tids):
                continue
            st = str(t.get("state") or t.get("status") or ("running" if t.get("isLive") else "done"))
            is_live = bool(t.get("isLive")) or st in _LIVE_AGENT_STATES
            last_act = t.get("updatedAt") or t.get("lastActivityAt") or t.get("startedAt")
            sort_ts = parse_iso_ts(last_act) or 0.0
            cost_val = t.get("costUsd")
            cost_num = float(cost_val) if isinstance(cost_val, (int, float)) and not isinstance(cost_val, bool) else -1.0
            dur_val = t.get("durS")
            dur_num = float(dur_val) if isinstance(dur_val, (int, float)) and not isinstance(dur_val, bool) else -1.0
            tok = t.get("tokens") if isinstance(t.get("tokens"), dict) else None
            tok_total = (
                int(tok.get("in", 0) or 0)
                + int(tok.get("cache", 0) or 0)
                + int(tok.get("out", 0) or 0)
            ) if tok else 0
            rec = {
                "flowId": tfid or None,
                "flowTitle": t.get("title") or tid,
                "harness": t.get("harness") or "t3",
                "project": t.get("project") or "",
                "projectRoot": t.get("projectRoot"),
                "agentId": tid,
                "name": t.get("title") or raw_tid,
                "label": t.get("title"),
                "role": "thread",
                "kind": t.get("kind") or "t3_thread",
                "parent": None,
                "state": st,
                "isLive": is_live,
                "lab": t.get("lab") or "other",
                "model": t.get("model"),
                "effort": t.get("effort"),
                "effortSource": t.get("effortSource") or "unavailable",
                "costUsd": cost_val,
                "costClass": "none" if cost_val is None else "priced",
                "usageIncludedIn": None,
                "usageDeduped": False,
                "tokens": tok,
                "tokenTotal": tok_total,
                "durS": dur_val,
                "startedAt": t.get("startedAt"),
                "endedAt": t.get("endedAt"),
                "lastActivityAt": last_act,
                "brief": t.get("prompt") or t.get("last"),
                "task": t.get("prompt"),
                "last": t.get("last"),
                "errors": [],
                "errorKinds": [],
                "errorCount": 0,
                "isStandalone": True,
            }
            haystack = " ".join(
                str(x or "")
                for x in (
                    tid,
                    rec["name"],
                    rec["model"],
                    rec["lab"],
                    rec["harness"],
                    rec["project"],
                    rec["last"],
                )
            ).lower()
            sort_tup = (sort_ts, tok_total, cost_num, dur_num, 0 if is_live else 2, 0)
            _append_row(rec, haystack, sort_tup)

        entries.sort(key=lambda e: (e[13][0], e[14]), reverse=True)
        default_facets = {
            "state": self._top_facet_counts(facets_state, 32),
            "lab": self._top_facet_counts(facets_lab, 16),
            "model": self._top_facet_counts(facets_model, 32),
            "effort": self._top_facet_counts(facets_effort, 16),
            "role": self._top_facet_counts(facets_role, 32),
            "harness": self._top_facet_counts(facets_harness, 16),
            "project": self._top_facet_counts(facets_project, 32),
            "errorKind": self._top_facet_counts(facets_ekind, 16),
        }
        return entries, default_facets

    def query_agents(
        self,
        *,
        q: str | None = None,
        state: str | None = None,
        lab: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        role: str | None = None,
        harness: str | None = None,
        project: str | None = None,
        flow_id: str | None = None,
        error_kind: str | None = None,
        min_cost: float | None = None,
        min_dur: float | None = None,
        live_only: bool = False,
        sort: str = "recent",
        order: str = "desc",
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Fast sub-2ms server-side search & faceted filter over all indexed agents and active threads."""
        snap = self._ensure_fresh(force=False)
        entries = snap.agent_index
        off = max(0, int(offset))
        lim = max(1, min(int(limit), 1000))
        reverse = str(order or "desc").lower() != "asc"
        sort_norm = str(sort or "recent").lower()

        def _parse_filter_set(val: str | None) -> set[str] | None:
            if not isinstance(val, str):
                return None
            parts = {p.strip().lower() for p in val.split(",") if p.strip() and p.strip().lower() != "all"}
            return parts or None

        q_terms = tuple(t for t in str(q or "").lower().split() if t) if isinstance(q, str) and q.strip() else ()
        st_set = _parse_filter_set(state)
        lab_set = _parse_filter_set(lab)
        model_set = _parse_filter_set(model)
        effort_set = _parse_filter_set(effort)
        role_set = _parse_filter_set(role)
        harness_set = _parse_filter_set(harness)
        project_set = _parse_filter_set(project)
        fid_filter = str(flow_id).strip() if isinstance(flow_id, str) and flow_id.strip() else None
        ek_set = _parse_filter_set(error_kind)

        idx_map = {
            "recent": 0,
            "tokens": 1,
            "cost": 2,
            "dur": 3,
            "state": 4,
            "errors": 5,
        }
        s_idx = idx_map.get(sort_norm, 0)

        # Ultra-fast O(limit) path when no filter predicates are active.
        if (
            not q_terms
            and st_set is None
            and lab_set is None
            and model_set is None
            and effort_set is None
            and role_set is None
            and harness_set is None
            and project_set is None
            and fid_filter is None
            and ek_set is None
            and min_cost is None
            and min_dur is None
            and not live_only
        ):
            total = len(entries)
            if sort_norm == "recent" and reverse:
                page = [e[15] for e in entries[off : off + lim]]
            elif sort_norm == "state":
                ordered = sorted(entries, key=lambda e: (e[13][4], -e[13][0], e[14]))
                page = [e[15] for e in ordered[off : off + lim]]
            else:
                ordered = sorted(entries, key=lambda e: (e[13][s_idx], e[13][0], e[14]), reverse=reverse)
                page = [e[15] for e in ordered[off : off + lim]]
            return {
                "ok": True,
                "total": total,
                "offset": off,
                "limit": lim,
                "items": page,
                "facets": snap.default_agent_facets,
            }

        matched: list[tuple[Any, ...]] = []
        f_state: dict[str, int] = {}
        f_lab: dict[str, int] = {}
        f_model: dict[str, int] = {}
        f_effort: dict[str, int] = {}
        f_role: dict[str, int] = {}
        f_harness: dict[str, int] = {}
        f_project: dict[str, int] = {}
        f_ekind: dict[str, int] = {}
        has_ek_any = ek_set is not None and ("any" in ek_set or "true" in ek_set)

        for e in entries:
            if live_only and not e[12]:
                continue
            if fid_filter is not None and e[8] != fid_filter:
                continue
            if st_set is not None and e[1] not in st_set:
                continue
            if lab_set is not None and e[2] not in lab_set:
                continue
            if model_set is not None and e[3] not in model_set:
                continue
            if effort_set is not None and e[4] not in effort_set:
                continue
            if role_set is not None and e[5] not in role_set:
                continue
            if harness_set is not None and e[6] not in harness_set:
                continue
            if project_set is not None and e[7] not in project_set:
                continue
            if ek_set is not None:
                ekinds = e[9]
                if has_ek_any:
                    if not ekinds:
                        continue
                elif not any(k in ek_set for k in ekinds):
                    continue
            if min_cost is not None and e[10] < float(min_cost):
                continue
            if min_dur is not None and e[11] < float(min_dur):
                continue
            if q_terms:
                hay = e[0]
                if not all(term in hay for term in q_terms):
                    continue

            matched.append(e)
            rec = e[15]
            st_raw = str(rec["state"] or "done")
            lab_raw = str(rec["lab"] or "other")
            f_state[st_raw] = f_state.get(st_raw, 0) + 1
            f_lab[lab_raw] = f_lab.get(lab_raw, 0) + 1
            if rec["model"]:
                mv = str(rec["model"])
                f_model[mv] = f_model.get(mv, 0) + 1
            if rec["effort"]:
                ev = str(rec["effort"])
                f_effort[ev] = f_effort.get(ev, 0) + 1
            if rec["role"]:
                rv = str(rec["role"])
                f_role[rv] = f_role.get(rv, 0) + 1
            if rec["harness"]:
                hv = str(rec["harness"])
                f_harness[hv] = f_harness.get(hv, 0) + 1
            if rec["project"]:
                pv = str(rec["project"])
                f_project[pv] = f_project.get(pv, 0) + 1
            for ek in rec["errorKinds"]:
                f_ekind[ek] = f_ekind.get(ek, 0) + 1

        if sort_norm == "state":
            matched.sort(key=lambda e: (e[13][4], -e[13][0], e[14]))
        elif not (sort_norm == "recent" and reverse):
            matched.sort(key=lambda e: (e[13][s_idx], e[13][0], e[14]), reverse=reverse)

        total = len(matched)
        return {
            "ok": True,
            "total": total,
            "offset": off,
            "limit": lim,
            "items": [e[15] for e in matched[off : off + lim]],
            "facets": {
                "state": self._top_facet_counts(f_state, 32),
                "lab": self._top_facet_counts(f_lab, 16),
                "model": self._top_facet_counts(f_model, 32),
                "effort": self._top_facet_counts(f_effort, 16),
                "role": self._top_facet_counts(f_role, 32),
                "harness": self._top_facet_counts(f_harness, 16),
                "project": self._top_facet_counts(f_project, 32),
                "errorKind": self._top_facet_counts(f_ekind, 16),
            },
        }

    def _normalize_segment(
        self,
        kind: str,
        t0: float,
        t1: float,
        source: str,
        label: str | None = None,
        *,
        started_iso: str | None = None,
        ended_iso: str | None = None,
    ) -> dict[str, Any]:
        seg: dict[str, Any] = {
            "kind": kind,
            "startTs": round(t0, 3),
            "endTs": round(t1, 3),
            "durS": round(max(0.0, t1 - t0), 3),
            "startedAt": started_iso if isinstance(started_iso, str) and started_iso else to_iso_utc(t0),
            "endedAt": ended_iso if isinstance(ended_iso, str) and ended_iso else to_iso_utc(t1),
            "source": source,
        }
        if label:
            seg["label"] = label
        return seg

    def _build_t3_agent_segments(
        self,
        t_data: dict[str, Any],
        span: tuple[float, float] | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        segments: list[dict[str, Any]] = []
        usage_series: list[dict[str, Any]] = []
        runs = t_data.get("runs") or ()
        turns = t_data.get("turns") or ()
        items = t_data.get("items") or ()

        # 1. Queued segments from runs.
        for r in runs:
            if not isinstance(r, dict):
                continue
            req_s = r.get("requested_at")
            sa_s = r.get("started_at")
            req = parse_iso_ts(req_s)
            sa = parse_iso_ts(sa_s)
            if req is not None and sa is not None and sa > req:
                segments.append(
                    self._normalize_segment("queued", req, sa, "event", started_iso=req_s, ended_iso=sa_s)
                )

        # 2. Tool call intervals from turn_items.
        tool_intervals: list[tuple[float, float]] = []
        for it in items:
            if not isinstance(it, dict):
                continue
            s0_str = it.get("started_at")
            s1_str = it.get("completed_at") or it.get("updated_at")
            s0 = parse_iso_ts(s0_str)
            s1 = parse_iso_ts(s1_str)
            lbl = it.get("tool_name") or it.get("title") or it.get("type")
            lbl_s = str(lbl).strip()[:64] if isinstance(lbl, str) and lbl.strip() else None
            if s0 is not None and s1 is not None and s1 > s0:
                tool_intervals.append((s0, s1))
                segments.append(
                    self._normalize_segment("tool", s0, s1, "event", label=lbl_s, started_iso=s0_str, ended_iso=s1_str)
                )

        tool_intervals.sort()

        # 3. Provider turns -> usageSeries + model/gap segments around tool calls (O(turns + tools) pointer scan).
        prev_turn_end: float | None = None
        prev_turn_end_iso: str | None = None
        t_idx = 0
        n_tools = len(tool_intervals)
        for turn in turns:
            if not isinstance(turn, dict):
                continue
            ts_str = turn.get("started_at")
            te_str = turn.get("completed_at")
            t_start = parse_iso_ts(ts_str)
            t_end = parse_iso_ts(te_str)
            if prev_turn_end is not None and t_start is not None and (t_start - prev_turn_end) >= 5.0:
                segments.append(
                    self._normalize_segment(
                        "waiting", prev_turn_end, t_start, "gap",
                        started_iso=prev_turn_end_iso, ended_iso=ts_str,
                    )
                )
            if t_start is not None and t_end is not None and t_end > t_start:
                while t_idx < n_tools and tool_intervals[t_idx][1] <= t_start:
                    t_idx += 1
                cursor = t_start
                j = t_idx
                while j < n_tools and tool_intervals[j][0] < t_end:
                    s0 = max(t_start, tool_intervals[j][0])
                    s1 = min(t_end, tool_intervals[j][1])
                    if s0 - cursor >= 0.05:
                        segments.append(self._normalize_segment("model", cursor, s0, "gap"))
                    if s1 > cursor:
                        cursor = s1
                    j += 1
                if t_end - cursor >= 0.05:
                    segments.append(self._normalize_segment("model", cursor, t_end, "gap"))
                prev_turn_end = t_end
                prev_turn_end_iso = te_str

            raw_tu = turn.get("ttu") or turn.get("tu")
            tu_obj = None
            if isinstance(raw_tu, str) and raw_tu.strip().startswith("{"):
                try:
                    tu_obj = json.loads(raw_tu)
                except ValueError:
                    tu_obj = None
            elif isinstance(raw_tu, dict):
                tu_obj = raw_tu
            if isinstance(tu_obj, dict) and (t_end or t_start):
                ts_u = t_end or t_start or 0.0
                iso_u = te_str if (t_end and isinstance(te_str, str)) else ts_str
                in_t = int(tu_obj.get("inputTokens") or tu_obj.get("input_tokens") or 0)
                ca_t = int(
                    tu_obj.get("cachedInputTokens")
                    or tu_obj.get("cacheReadInputTokens")
                    or tu_obj.get("cache_read_input_tokens")
                    or 0
                )
                if "cachedInputTokens" in tu_obj:  # T3 counts cached and cache-writing tokens inside inputTokens
                    ca_t += int(tu_obj.get("cacheCreationTokens") or 0)
                    in_t = max(0, in_t - ca_t)
                out_t = int(tu_obj.get("outputTokens") or tu_obj.get("output_tokens") or 0)
                if in_t or ca_t or out_t:
                    usage_series.append(
                        {
                            "at": iso_u if isinstance(iso_u, str) and iso_u else to_iso_utc(ts_u),
                            "ts": round(ts_u, 3),
                            "in": in_t,
                            "cache": ca_t,
                            "out": out_t,
                        }
                    )

        segments.sort(key=lambda s: (s["startTs"], s["endTs"]))
        if segments:
            has_event = any(s.get("source") == "event" for s in segments)
            return segments, usage_series, ("measured" if has_event else "derived")
        if span is not None and span[1] > span[0]:
            return (
                [self._normalize_segment("model", span[0], span[1], "coarse_only")],
                usage_series,
                "coarse_only",
            )
        return [], usage_series, "unavailable"

    def get_flow_timeline(self, flow_id: str) -> dict[str, Any] | None:
        """Lazily extract detailed per-agent spans, sub-turn segments, dependency edges, and critical path."""
        snap = self._ensure_fresh(force=False)
        flow = snap.flow_by_id.get(flow_id)
        if flow is None:
            return None

        fver = snap.flow_versions.get(flow_id) or _flow_content_version(flow)
        now = (
            float(self.config["now_ts"])
            if self.config.get("now_ts") is not None
            else time.time()
        )
        live_dur_sig = (
            int(sum(float(a.get("durS") or 0.0) for a in (flow.get("agents") or ()) if isinstance(a, dict) and a.get("state") in _LIVE_AGENT_STATES))
            if _flow_has_live(flow)
            else 0
        )
        tkey = (flow_id, fver, live_dur_sig)
        with self._cache_lock:
            cached = self._timeline_cache.get(tkey)
            if cached is not None:
                self._timeline_cache.move_to_end(tkey)
                return cached

        harness = str(flow.get("harness") or "")
        agents = [a for a in (flow.get("agents") or ()) if isinstance(a, dict)]
        outputs = [o for o in (flow.get("outputs") or ()) if isinstance(o, dict)]

        # Pre-index output transcript/event paths by author/agent ID.
        transcript_by_agent: dict[str, Path] = {}
        events_by_agent: dict[str, Path] = {}
        for out in outputs:
            by_aid = str(out.get("by") or "")
            p_str = out.get("path")
            if not isinstance(p_str, str) or not p_str:
                continue
            p_obj = Path(p_str)
            kind = str(out.get("kind") or "")
            if p_obj.name == "events.jsonl" or kind == "events":
                if by_aid:
                    events_by_agent[by_aid] = p_obj
            elif kind == "transcript":
                if by_aid and by_aid not in transcript_by_agent:
                    transcript_by_agent[by_aid] = p_obj
                cand_ev = p_obj.parent / "events.jsonl"
                if by_aid and by_aid not in events_by_agent and cand_ev.is_file():
                    events_by_agent[by_aid] = cand_ev
            elif harness == "grok" and by_aid and by_aid not in events_by_agent:
                cand_ev = p_obj.parent / "events.jsonl"
                if cand_ev.is_file():
                    events_by_agent[by_aid] = cand_ev

        # Batch fetch T3 sub-turn SQLite rows once if this is a T3 flow.
        t3_data_map: dict[str, dict[str, Any]] = {}
        aid_to_tid: dict[str, str] = {}
        if harness == "t3":
            for out in outputs:
                meta = out.get("meta") if isinstance(out.get("meta"), dict) else {}
                tid = meta.get("threadId")
                by_aid = str(out.get("by") or "")
                if by_aid and isinstance(tid, str) and tid.strip():
                    aid_to_tid[by_aid] = tid.strip()
            for a in agents:
                aid = str(a.get("id") or "")
                if aid not in aid_to_tid:
                    for lk in a.get("links") or ():
                        if isinstance(lk, dict):
                            href = str(lk.get("href") or "")
                            if "t3://thread/" in href:
                                aid_to_tid[aid] = href.split("t3://thread/", 1)[1]
                                break
                if aid not in aid_to_tid and aid:
                    cand_tid = aid.split(":", 1)[1] if ":" in aid else aid
                    if cand_tid:
                        aid_to_tid[aid] = cand_tid
            if aid_to_tid:
                try:
                    t3_mod = self._import_optional_adapter("t3_delegations")
                    if t3_mod is not None and hasattr(t3_mod, "load_t3_flow_timeline_data"):
                        t3_data_map = t3_mod.load_t3_flow_timeline_data(
                            self.config.get("statev2_db"),
                            list(set(aid_to_tid.values())),
                        )
                except Exception:  # noqa: BLE001
                    t3_data_map = {}

        agy_mod = None
        cli_mod = None
        if harness == "agy":
            try:
                agy_mod = self._import_optional_adapter("agy_swarms")
            except Exception:  # noqa: BLE001
                agy_mod = None
        elif harness in ("grok", "claude"):
            try:
                cli_mod = self._import_optional_adapter("cli_subagents")
            except Exception:  # noqa: BLE001
                cli_mod = None

        tl_agents: list[dict[str, Any]] = []
        spans_by_id: dict[str, tuple[float, float]] = {}
        edges: list[dict[str, Any]] = []
        agent_ids_set = {str(a.get("id") or "") for a in agents if a.get("id")}

        for a in agents:
            aid = str(a.get("id") or "")
            sp = _agent_span(a, now, flow=flow)
            if sp is not None:
                spans_by_id[aid] = sp
            sq, si = classify_agent_span(
                a.get("startedAt"),
                a.get("endedAt"),
                a.get("durS"),
                a.get("state"),
                last_activity_at=a.get("lastActivityAt"),
            )

            segments: list[dict[str, Any]] = []
            usage_series: list[dict[str, Any]] = []
            seg_source = "coarse_only"

            if harness == "t3":
                tid = aid_to_tid.get(aid)
                tdata = t3_data_map.get(tid) if tid else None
                if isinstance(tdata, dict):
                    segments, usage_series, seg_source = self._build_t3_agent_segments(tdata, sp)
            elif harness == "agy" and agy_mod is not None and hasattr(agy_mod, "load_agy_transcript_segments"):
                tp = transcript_by_agent.get(aid)
                if tp is not None:
                    raw_segs, usage_series = agy_mod.load_agy_transcript_segments(tp)
                    for s in raw_segs:
                        segments.append(
                            self._normalize_segment(
                                str(s.get("kind") or "model"),
                                float(s["startTs"]),
                                float(s["endTs"]),
                                str(s.get("source") or "gap"),
                                label=s.get("label"),
                            )
                        )
                    seg_source = "derived" if segments else "coarse_only"
            elif harness == "grok" and cli_mod is not None and hasattr(cli_mod, "load_grok_events_segments"):
                ep = events_by_agent.get(aid)
                if ep is not None:
                    raw_segs = cli_mod.load_grok_events_segments(ep)
                    for s in raw_segs:
                        segments.append(
                            self._normalize_segment(
                                str(s.get("kind") or "model"),
                                float(s["startTs"]),
                                float(s["endTs"]),
                                str(s.get("source") or "event"),
                                label=s.get("label"),
                            )
                        )
                    seg_source = "measured" if segments else "coarse_only"
            elif harness == "claude" and cli_mod is not None and hasattr(cli_mod, "load_claude_jsonl_segments"):
                jp = transcript_by_agent.get(aid)
                if jp is not None:
                    raw_segs, usage_series = cli_mod.load_claude_jsonl_segments(jp)
                    for s in raw_segs:
                        segments.append(
                            self._normalize_segment(
                                str(s.get("kind") or "model"),
                                float(s["startTs"]),
                                float(s["endTs"]),
                                str(s.get("source") or "gap"),
                                label=s.get("label"),
                            )
                        )
                    seg_source = "derived" if segments else "coarse_only"

            if not segments:
                if sp is not None and sp[1] > sp[0]:
                    segments = [self._normalize_segment("model", sp[0], sp[1], "coarse_only")]
                    seg_source = "coarse_only"
                else:
                    seg_source = "unavailable"

            composition = {"queued": 0.0, "model": 0.0, "tool": 0.0, "waiting": 0.0, "gap": 0.0}
            for s in segments:
                k = str(s.get("kind") or "model")
                d = float(s.get("durS") or 0.0)
                if k in composition:
                    composition[k] = round(composition[k] + d, 3)
                else:
                    composition["gap"] = round(composition["gap"] + d, 3)

            parent_id = a.get("parent")
            if isinstance(parent_id, str) and parent_id and parent_id in agent_ids_set:
                edges.append({"from": parent_id, "to": aid, "kind": "parent"})
            after_list = [str(x) for x in (a.get("after") or ()) if isinstance(x, str) and x]
            for dep in after_list:
                edges.append({"from": dep, "to": aid, "kind": "after"})

            tl_agents.append(
                {
                    "id": aid,
                    "name": a.get("name"),
                    "label": a.get("label"),
                    "role": a.get("role"),
                    "parent": parent_id,
                    "after": after_list,
                    "state": a.get("state") or "done",
                    "lab": _lab_of(a),
                    "model": a.get("model"),
                    "effort": a.get("effort"),
                    "startedAt": to_iso_utc(sp[0]) if sp is not None else a.get("startedAt"),
                    "endedAt": to_iso_utc(sp[1]) if sp is not None else a.get("endedAt"),
                    "startTs": round(sp[0], 3) if sp is not None else None,
                    "endTs": round(sp[1], 3) if sp is not None else None,
                    "durS": round(sp[1] - sp[0], 3) if sp is not None else a.get("durS"),
                    "spanQuality": a.get("spanQuality") or sq,
                    "spanInferred": bool(a.get("spanInferred") if isinstance(a.get("spanInferred"), bool) else si),
                    "segmentSource": seg_source,
                    "segments": segments,
                    "composition": composition,
                    "usageSeries": usage_series,
                }
            )

        # Compute finish-determining chain / critical path across spans and dependencies.
        finish_chain: list[str] = []
        if spans_by_id:
            preds_by_id: dict[str, list[str]] = {aid: [] for aid in agent_ids_set}
            for e in edges:
                to_id = str(e.get("to") or "")
                from_id = str(e.get("from") or "")
                if to_id in preds_by_id and from_id in spans_by_id and from_id != to_id:
                    preds_by_id[to_id].append(from_id)

            end_node = max(
                spans_by_id,
                key=lambda aid: (spans_by_id[aid][1], spans_by_id[aid][1] - spans_by_id[aid][0], aid),
            )
            cur: str | None = end_node
            visited: set[str] = set()
            rev_chain: list[str] = []
            while cur is not None and cur not in visited:
                visited.add(cur)
                rev_chain.append(cur)
                c0, c1 = spans_by_id[cur]
                cand_preds = [
                    p
                    for p in preds_by_id.get(cur, ())
                    if p not in visited and spans_by_id[p][0] <= c1
                ]
                if cand_preds:
                    cur = max(
                        cand_preds,
                        key=lambda p: (
                            1 if spans_by_id[p][1] <= c0 + 1.0 else 0,
                            spans_by_id[p][1],
                            spans_by_id[p][1] - spans_by_id[p][0],
                        ),
                    )
                else:
                    # Also connect earlier overlapping wave predecessor finishing near c0 if any.
                    earlier = [
                        aid
                        for aid, (p0, p1) in spans_by_id.items()
                        if aid not in visited and p1 <= c0 + 0.5 and p0 < c0
                    ]
                    if earlier:
                        cur = max(earlier, key=lambda p: (spans_by_id[p][1], spans_by_id[p][1] - spans_by_id[p][0]))
                    else:
                        cur = None
            finish_chain = list(reversed(rev_chain))

        rollup = flow.get("rollup")
        if not isinstance(rollup, dict):
            f_tmp = {
                "id": flow.get("id"),
                "harness": harness,
                "startedAt": flow.get("startedAt"),
                "updatedAt": flow.get("updatedAt"),
                "agents": [dict(a) for a in agents],
            }
            rollup = compute_flow_rollups(f_tmp, now_ts=now)

        lo_ts = min((s[0] for s in spans_by_id.values()), default=None)
        hi_ts = max((s[1] for s in spans_by_id.values()), default=None)
        result = {
            "ok": True,
            "flowId": flow_id,
            "harness": harness,
            "startedAt": to_iso_utc(lo_ts) if lo_ts is not None else flow.get("startedAt"),
            "endedAt": to_iso_utc(hi_ts) if hi_ts is not None else flow.get("updatedAt"),
            "spanS": rollup.get("spanS"),
            "activeWallS": rollup.get("activeWallS"),
            "agents": tl_agents,
            "edges": edges,
            "criticalPath": finish_chain,
            "finishChain": finish_chain,
        }
        with self._cache_lock:
            self._timeline_cache[tkey] = result
            self._timeline_cache.move_to_end(tkey)
            while len(self._timeline_cache) > 64:
                self._timeline_cache.popitem(last=False)
        return result

    def snapshot_version(self) -> int:
        """Return current monotonic snapshot version without triggering a cold scan."""
        snap = self._snapshot
        if snap is not None and self._has_snapshot_flag:
            return snap.version
        return self._snapshot_version

    def get_patch_since(
        self,
        version: int | None = None,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        """Return incremental flow summary diff since `version` for SSE patch events."""
        snap = self._ensure_fresh(force=force)
        prev_map = (
            self._snapshot_history.get(int(version))
            if version is not None
            else None
        )
        if prev_map is None:
            changed_ids = [
                str(f.get("id") or "")
                for f in snap.flows
                if isinstance(f, dict) and f.get("id")
            ]
            removed_ids: list[str] = []
            full_reset = True
        else:
            changed_ids = [
                fid
                for fid, fver in snap.flow_versions.items()
                if prev_map.get(fid) != fver
            ]
            removed_ids = [fid for fid in prev_map if fid not in snap.flow_versions]
            full_reset = False

        return {
            "ok": True,
            "version": snap.version,
            "sinceVersion": version,
            "fullReset": full_reset,
            "changedFlowIds": changed_ids,
            "removedFlowIds": removed_ids,
            "flowSummaries": [
                snap.flow_summaries[fid]
                for fid in changed_ids
                if fid in snap.flow_summaries
            ],
            "activeCount": sum(
                1
                for t in snap.active_threads
                if isinstance(t, dict) and t.get("isLive")
            ),
            "snapshot": snap.digest,
        }

    def snapshot_digest(self) -> str:
        """Fast deterministic hash of flow/agent states and post/output counts for SSE diffing."""
        snap = self._ensure_fresh(force=False)
        return snap.digest


__all__ = [
    "BoardRegistry",
    "BoardSnapshot",
    "_active_thread_sort_key",
    "_live_flow_to_active_thread",
    "discover_harness_runs",
    "enrich_flow_telemetry",
]
