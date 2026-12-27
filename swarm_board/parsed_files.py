"""What the slow parsers found in each transcript, kept between two runs of the server.

Transcripts rarely change once written, yet every start read hundreds of them again. Each entry carries the file's
time and size, so a changed file is read anew. Kept are counts, model names and short tool or error lines. An entry
with a line that looks like it holds a secret is not kept, nor is one whose transcript is gone.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
from typing import Any

from swarm_board import schema
from swarm_board.adapters import cli_subagents, harness_runs, t3_delegations

_LOGGER = logging.getLogger(__name__)
FILE_NAME = "parsed-files.json"
_CACHES = {
    "claude_details": (cli_subagents._CLAUDE_SUB_DETAIL_CACHE, cli_subagents._CACHE_LOCK),
    "claude_usage": (schema._CLAUDE_JSONL_USAGE_CACHE, schema._CLAUDE_CACHE_LOCK),
    "agy_runs": (harness_runs._AGY_TRANSCRIPT_CACHE, harness_runs._CACHE_LOCK),
    "agy_threads": (t3_delegations._TRANSCRIPT_CACHE, t3_delegations._CACHE_LOCK),
}


def _code_version() -> str:
    """Changes with the parsers, so that new code never uses what old code found."""
    digest = hashlib.sha256()
    for name in (__file__, *(m.__file__ for m in (schema, cli_subagents, harness_runs, t3_delegations))):
        digest.update(Path(name).read_bytes())
    return digest.hexdigest()[:16]


_VERSION = _code_version()  # of the code that runs: an update on disk while the server lives must not count


def _pack(value: Any) -> Any:
    """JSON has no tuples: mark them, so that the parsers get back exactly what they stored."""
    if isinstance(value, tuple):
        return {"()": [_pack(v) for v in value]}
    if isinstance(value, list):
        return [_pack(v) for v in value]
    if isinstance(value, dict):
        return {k: _pack(v) for k, v in value.items()}
    return value


def _unpack(value: dict[str, Any]) -> Any:
    return tuple(value["()"]) if value.keys() == {"()"} and isinstance(value["()"], list) else value


def _shape_ok(name: str, entry: Any) -> bool:
    """True when the entry looks like what that parser stores: the file's time and size, then the result."""
    if not isinstance(entry, tuple):
        return False
    if name == "claude_usage":
        return len(entry) == 2 and isinstance(entry[0], tuple) and len(entry[0]) == 2 and isinstance(entry[1], dict)
    if len(entry) != 3:
        return False
    if name == "claude_details":
        return isinstance(entry[2], tuple) and [type(v) for v in entry[2]] == [list, list]
    return isinstance(entry[2], dict)


def _holds_secret(value: Any) -> bool:
    if isinstance(value, str):
        return bool(schema._BRIEF_SECRET_TOKEN_RE.search(value) or schema._BRIEF_SECRET_ASSIGN_RE.search(value))
    if isinstance(value, dict):
        return any(_holds_secret(v) for v in value.values())
    return isinstance(value, (list, tuple)) and any(_holds_secret(v) for v in value)


def load(state_dir: Path) -> int:
    """Fill the parsers' caches from the last run; returns the number of files. Never raises."""
    try:
        raw = json.loads((state_dir / FILE_NAME).read_text(encoding="utf-8"), object_hook=_unpack)
        if raw["version"] != _VERSION:
            return 0
        found = {name: {k: v for k, v in raw["caches"][name].items() if _shape_ok(name, v)} for name in _CACHES}
    except FileNotFoundError:
        return 0
    except Exception as exc:  # noqa: BLE001 - a damaged file only costs time
        _LOGGER.debug("Could not use %s: %s", FILE_NAME, exc)
        return 0
    for name, (cache, lock) in _CACHES.items():
        with lock:
            for key, entry in found[name].items():
                cache.setdefault(key, entry)
    return sum(map(len, found.values()))


def save(state_dir: Path) -> None:
    """Write the caches for the next run, readable only by the user. Never raises."""
    tmp_name = None
    try:
        caches, seen = {}, 0
        for name, (cache, lock) in _CACHES.items():
            with lock:
                entries = dict(cache)
            seen += len(entries)
            caches[name] = {k: v for k, v in entries.items() if os.path.exists(k) and not _holds_secret(v)}
        if not seen:
            return  # nothing was read in this run: keep what the last one left
        text = json.dumps(_pack({"version": _VERSION, "caches": caches}), separators=(",", ":"))
        fd, tmp_name = tempfile.mkstemp(prefix=f".{FILE_NAME}-", dir=str(state_dir))  # mode 0600
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_name, state_dir / FILE_NAME)
        tmp_name = None
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("Could not write %s: %s", FILE_NAME, exc)
    finally:
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)
