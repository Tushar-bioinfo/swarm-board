"""Tests for Step 3A accounting, deduplication, range slicing, AGY CLI join, layered rates, and path safety."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
from itertools import permutations
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scripts import update_rates
from swarm_board.adapters import BoardRegistry, enrich_flow_telemetry
from swarm_board.adapters.agy_swarms import default_brain_roots
from swarm_board.adapters.cli_subagents import _scan_claude_subagent_files, discover_cli_flows
from swarm_board.adapters.harness_runs import _resolve_harness_dirs, discover_harness_runs
from swarm_board.adapters.t3_delegations import discover_active_threads, discover_t3_flows
from swarm_board.schema import (
    RateTable,
    UsageIndex,
    _parse_usage_file_streaming,
    default_t3_userdata_dir,
    default_usage_cache_path,
    get_claude_jsonl_map,
    make_session_link,
    parse_claude_jsonl_usage,
    resolve_claude_usage,
    to_iso_utc,
)


def _create_t3_db(db_path: Path) -> None:
    con = sqlite3.connect(str(db_path))
    try:
        con.executescript(
            """
            CREATE TABLE projection_projects (
                project_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                workspace_root TEXT NOT NULL
            );
            CREATE TABLE orchestration_v2_projection_threads (
                thread_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                title TEXT NOT NULL,
                default_provider TEXT,
                provider_instance_id TEXT,
                active_provider_thread_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                archived_at TEXT,
                deleted_at TEXT,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE orchestration_v2_projection_subagents (
                subagent_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                parent_node_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                driver TEXT NOT NULL,
                provider_instance_id TEXT NOT NULL,
                provider_thread_id TEXT,
                child_thread_id TEXT,
                origin TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                completed_at TEXT,
                updated_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE orchestration_v2_projection_runs (
                run_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE orchestration_v2_projection_provider_threads (
                provider_thread_id TEXT PRIMARY KEY,
                thread_id TEXT,
                provider TEXT,
                driver TEXT,
                updated_at TEXT,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE orchestration_v2_projection_messages (
                message_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                run_id TEXT,
                node_id TEXT,
                role TEXT NOT NULL,
                streaming INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            """
        )
        con.commit()
    finally:
        con.close()


def _write_rates_file(path: Path, doc: dict[str, dict[str, float]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"fetchedAtMs": 1795600000000, "document": doc}), encoding="utf-8")


def _write_agy_transcript(brain_root: Path, conv_id: str, steps: list[dict]) -> Path:
    tr = brain_root / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    tr.parent.mkdir(parents=True, exist_ok=True)
    tr.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
    return tr


class CrossPlatformPathTests(unittest.TestCase):
    def test_default_t3_userdata_dir_env_linux_and_macos(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            env_dir = home / "custom-t3"
            with patch.dict(os.environ, {"HOME": str(home), "T3_USERDATA_DIR": str(env_dir)}):
                self.assertEqual(default_t3_userdata_dir(), env_dir)

            # Linux ~/.t3/userdata preferred when present
            linux_dir = home / ".t3" / "userdata"
            linux_dir.mkdir(parents=True)
            with patch.dict(os.environ, {"HOME": str(home)}, clear=False):
                os.environ.pop("T3_USERDATA_DIR", None)
                self.assertEqual(default_t3_userdata_dir(), linux_dir)

            # macOS Application Support fallback when ~/.t3/userdata absent
            linux_dir.rmdir()
            mac_dir = home / "Library" / "Application Support" / "T3 Code" / "userdata"
            mac_dir.mkdir(parents=True)
            with patch.dict(os.environ, {"HOME": str(home)}, clear=False):
                os.environ.pop("T3_USERDATA_DIR", None)
                self.assertEqual(default_t3_userdata_dir(), mac_dir)

    def test_default_brain_roots_includes_gemini_cli_and_macos_t3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cli_brain = home / ".gemini" / "antigravity-cli" / "brain"
            mac_brain = (
                home
                / "Library"
                / "Application Support"
                / "T3 Code"
                / "userdata"
                / "providers"
                / "antigravity"
                / "hash1"
                / "antigravity-acp"
                / "brain"
            )
            cli_brain.mkdir(parents=True)
            mac_brain.mkdir(parents=True)
            with patch.dict(os.environ, {"HOME": str(home)}, clear=False):
                os.environ.pop("T3_USERDATA_DIR", None)
                roots = [os.path.realpath(p) for p in default_brain_roots()]
            self.assertIn(os.path.realpath(cli_brain), roots)
            self.assertIn(os.path.realpath(mac_brain), roots)

    def test_harness_dir_resolution_dedup_on_tmpdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("swarm_board.adapters.harness_runs.tempfile.gettempdir", return_value=tmp):
                dirs = _resolve_harness_dirs(None, Path("/tmp/committee"), "committee")
                self.assertEqual(len(dirs), 2)
                self.assertEqual(dirs[0], Path("/tmp/committee"))
                self.assertEqual(dirs[1], Path(tmp) / "committee")
            with patch("swarm_board.adapters.harness_runs.tempfile.gettempdir", return_value="/tmp"):
                deduped = _resolve_harness_dirs(None, Path("/tmp/committee"), "committee")
                self.assertEqual(len(deduped), 1)


class NodeDeduplicationTests(unittest.TestCase):
    def test_t3_node_continuation_dedup_preserves_fresh_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            proj.mkdir()
            db_path = root / "statev2.sqlite"
            _create_t3_db(db_path)

            rates_path = root / "rates.json"
            _write_rates_file(
                rates_path,
                {
                    "gemini/gemini-4-neon": {
                        "input_cost_per_token": 2e-6,
                        "output_cost_per_token": 8e-6,
                        "cache_read_input_token_cost": 2e-7,
                    },
                    "gemini/gemini-4-hydrogen": {
                        "input_cost_per_token": 1e-6,
                        "output_cost_per_token": 4e-6,
                        "cache_read_input_token_cost": 1e-7,
                    },
                },
            )
            usage_path = root / "usage.json"
            usage_path.write_text(
                json.dumps(
                    {
                        "files": {
                            "/tmp/nid-1.jsonl": {
                                "cs": {"sessionId": "nid-1", "model": "gemini-4-neon"},
                                "r": [[0, 0, 0, 1_000_000, 500_000, 0, 100_000, 0, 0, None]],
                            },
                            "/tmp/nid-fresh.jsonl": {
                                "cs": {"sessionId": "nid-fresh", "model": "gemini-4-hydrogen"},
                                "r": [[0, 0, 0, 200_000, 100_000, 0, 50_000, 0, 0, None]],
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )

            con = sqlite3.connect(str(db_path))
            con.execute("INSERT INTO projection_projects VALUES ('p1', 'Demo', ?)", (str(proj),))
            con.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('root-1', 'p1', 'Root Flow', 'antigravity', 'antigravity', NULL, '2026-11-25T10:00:00Z', '2026-11-25T10:20:00Z', NULL, NULL, ?)",
                (json.dumps({"lineage": {"rootThreadId": "root-1"}}),),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('child-1', 'p1', 'Worker Thread', 'antigravity', 'antigravity', 'pt-1', '2026-11-25T10:01:00Z', '2026-11-25T10:15:00Z', NULL, NULL, ?)",
                (json.dumps({"lineage": {"rootThreadId": "root-1", "parentThreadId": "root-1"}, "modelSelection": {"model": "gemini-4-neon"}}),),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt-1', 'child-1', 'antigravity', 'antigravity', '2026-11-25T10:05:00Z', ?)",
                (json.dumps({"nativeThreadRef": {"nativeId": "nid-1"}}),),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt-fresh', 'child-1', 'antigravity', 'antigravity', '2026-11-25T10:15:00Z', ?)",
                (json.dumps({"nativeThreadRef": {"nativeId": "nid-fresh"}}),),
            )
            # 1st row: owns child_thread_id 'child-1' -> nid-1
            con.execute(
                "INSERT INTO orchestration_v2_projection_subagents VALUES ('sub-initial', 'root-1', 'r1', 'n1', 'antigravity', 'antigravity', 'antigravity', 'pt-1', 'child-1', 'delegate', 'completed', '2026-11-25T10:01:00Z', '2026-11-25T10:05:00Z', '2026-11-25T10:05:00Z', ?)",
                (json.dumps({"title": "Worker 1", "role": "worker", "model": "gemini-4-neon"}),),
            )
            # 2nd row: node:* continuation sharing nativeId nid-1 even with switched model -> MUST deduplicate
            con.execute(
                "INSERT INTO orchestration_v2_projection_subagents VALUES ('node:cont-same-native', 'root-1', 'r2', 'n2', 'antigravity', 'antigravity', 'antigravity', 'pt-1', 'child-1', 'thread-send', 'completed', '2026-11-25T10:06:00Z', '2026-11-25T10:08:00Z', '2026-11-25T10:08:00Z', ?)",
                (json.dumps({"title": "Continue 1", "role": "worker", "model": "gemini-4-hydrogen"}),),
            )
            # 3rd row: node:* continuation without pt_id falling back to child-1 (nid-1) -> MUST deduplicate
            con.execute(
                "INSERT INTO orchestration_v2_projection_subagents VALUES ('node:cont-fallback', 'root-1', 'r3', 'n3', 'antigravity', 'antigravity', 'antigravity', NULL, 'child-1', 'thread-send', 'completed', '2026-11-25T10:09:00Z', '2026-11-25T10:10:00Z', '2026-11-25T10:10:00Z', ?)",
                (json.dumps({"title": "Continue 2", "role": "worker", "model": "gemini-4-neon"}),),
            )
            # 4th row: node:* continuation with freshContext (distinct nativeId nid-fresh) -> MUST keep tokens/cost
            con.execute(
                "INSERT INTO orchestration_v2_projection_subagents VALUES ('node:cont-fresh', 'root-1', 'r4', 'n4', 'antigravity', 'antigravity', 'antigravity', 'pt-fresh', 'child-1', 'thread-send', 'completed', '2026-11-25T10:11:00Z', '2026-11-25T10:15:00Z', '2026-11-25T10:15:00Z', ?)",
                (json.dumps({"title": "Fresh Continue", "role": "worker", "model": "gemini-4-hydrogen"}),),
            )
            con.commit()
            con.close()

            rt = RateTable(rates_path, override_paths=[])
            ui = UsageIndex(usage_path)
            flows = discover_t3_flows(
                db_path=db_path,
                env_id="env-1",
                rate_table=rt,
                usage_index=ui,
                brain_roots=[],
                grok_sessions_root=root / "none",
            )
            self.assertEqual(len(flows), 1)
            by_id = {a["id"]: a for a in flows[0]["agents"]}
            self.assertEqual(len(by_id), 5)  # All node:* rows remain visible on the tree

            # First row keeps nid-1 usage ($2.90)
            self.assertEqual(by_id["child-1"]["tokens"], {"in": 1_000_000, "cache": 500_000, "out": 100_000})
            self.assertAlmostEqual(by_id["child-1"]["costUsd"], 2.9, places=4)
            self.assertFalse(by_id["child-1"].get("usageDeduped", False))

            # Duplicate node:* continuations have usage cleared
            for dup_id in ("node:cont-same-native", "node:cont-fallback"):
                self.assertIsNone(by_id[dup_id]["tokens"])
                self.assertIsNone(by_id[dup_id]["costUsd"])
                self.assertTrue(by_id[dup_id]["usageDeduped"])
                self.assertEqual(by_id[dup_id]["meta"], {"usageDeduped": True})

            # Fresh context continuation keeps its own distinct usage ($0.41)
            self.assertEqual(by_id["node:cont-fresh"]["tokens"], {"in": 200_000, "cache": 100_000, "out": 50_000})
            self.assertAlmostEqual(by_id["node:cont-fresh"]["costUsd"], 0.41, places=4)
            self.assertFalse(by_id["node:cont-fresh"].get("usageDeduped", False))

            reg = BoardRegistry(
                {
                    "committee_dir": root / "no-c",
                    "orchestrate_dir": root / "no-o",
                    "sessions_ledger": root / "no-l",
                    "grok_sessions_root": root / "no-g",
                    "codex_db": root / "no-cx",
                    "claude_root": root / "no-cl",
                    "brain_roots": [],
                    "statev2_db": db_path,
                    "env_id": "env-1",
                    "rates_path": rates_path,
                    "usage_cache_path": usage_path,
                },
                cache_ttl_s=0.0,
            )
            reg.rate_table = rt
            stats = reg.get_stats(scope="flow", flow_id="t3:root-1")
            self.assertEqual(stats["dupRows"], 2)
            self.assertEqual(stats["agentsCount"], 5)
            self.assertEqual(stats["ratedAgents"], 2)
            self.assertAlmostEqual(stats["costUsd"], 3.31, places=2)


class StatsCrossAdapterAndRangeTests(unittest.TestCase):
    def _build_registry(self, tmp: Path, now_ts: float) -> BoardRegistry:
        rates_path = tmp / "rates.json"
        _write_rates_file(
            rates_path,
            {
                "gemini/gemini-4-neon": {
                    "input_cost_per_token": 2e-6,
                    "output_cost_per_token": 1e-5,
                    "cache_read_input_token_cost": 2e-7,
                },
                "anthropic.claude-opus-5": {
                    "input_cost_per_token": 5e-6,
                    "output_cost_per_token": 2e-5,
                    "cache_read_input_token_cost": 5e-7,
                },
                "xai/grok-4.7-build": {
                    "input_cost_per_token": 1e-6,
                    "output_cost_per_token": 5e-6,
                    "cache_read_input_token_cost": 1e-7,
                },
            },
        )
        reg = BoardRegistry(
            {
                "committee_dir": tmp / "no-c",
                "orchestrate_dir": tmp / "no-o",
                "sessions_ledger": tmp / "no-l",
                "grok_sessions_root": tmp / "no-g",
                "codex_db": tmp / "no-cx",
                "claude_root": tmp / "no-cl",
                "brain_roots": [],
                "statev2_db": tmp / "no-t3",
                "rates_path": rates_path,
                "usage_cache_path": tmp / "no-usage.json",
                "now_ts": now_ts,
            },
            cache_ttl_s=60.0,
        )
        reg.rate_table = RateTable(rates_path, override_paths=[])
        return reg

    def test_cross_adapter_dedup_in_get_stats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now_ts = float(int(datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc).timestamp()))
            reg = self._build_registry(root, now_ts)

            shared_grok_sid = "01a2102a-ecfc-7903-b085-7a8065ec329a"
            shared_agy_sid = "1d5d6844-dcd1-4483-8975-a002506aa3ac"

            flows = [
                {
                    "id": "delegate:1",
                    "title": "Delegate Batch",
                    "project": "p",
                    "projectRoot": None,
                    "harness": "delegate",
                    "kind": "flat",
                    "startedAt": to_iso_utc(now_ts - 3600),
                    "updatedAt": to_iso_utc(now_ts - 3600),
                    "goal": None,
                    "decision": None,
                    "workstreams": [],
                    "posts": [],
                    "outputs": [],
                    "links": [],
                    "agents": [
                        {
                            "id": "run-1",
                            "parent": None,
                            "name": "grok run",
                            "role": "worker",
                            "lab": "xai",
                            "model": "grok-4.7-build",
                            "state": "done",
                            "startedAt": to_iso_utc(now_ts - 3600),
                            "endedAt": to_iso_utc(now_ts - 3600),
                            "durS": 60,
                            "tokens": {"in": 1000, "cache": 0, "out": 200},
                            "costUsd": 2.50,
                            "costEstimated": False,
                            "links": [{"kind": "session", "id": shared_grok_sid}],
                            "outputIds": [],
                        }
                    ],
                },
                {
                    "id": "grok:01a2102a",
                    "title": "Grok Session",
                    "project": "p",
                    "projectRoot": None,
                    "harness": "grok",
                    "kind": "flat",
                    "startedAt": to_iso_utc(now_ts - 3600),
                    "updatedAt": to_iso_utc(now_ts - 3540),
                    "goal": None,
                    "decision": None,
                    "workstreams": [],
                    "posts": [],
                    "outputs": [],
                    "links": [],
                    "agents": [
                        {
                            "id": shared_grok_sid,
                            "parent": None,
                            "name": "Grok Real",
                            "role": "worker",
                            "lab": "xai",
                            "model": "grok-4.7-build",
                            "state": "done",
                            "startedAt": to_iso_utc(now_ts - 3600),
                            "endedAt": to_iso_utc(now_ts - 3540),
                            "durS": 60,
                            "tokens": {"in": 1000, "cache": 0, "out": 200},
                            "costUsd": 2.50,
                            "costEstimated": False,
                            "links": [{"kind": "session", "id": shared_grok_sid}],
                            "outputIds": [],
                        }
                    ],
                },
                {
                    "id": "t3:root-1",
                    "title": "T3 Flow",
                    "project": "p",
                    "projectRoot": None,
                    "harness": "t3",
                    "kind": "flat",
                    "startedAt": to_iso_utc(now_ts - 7200),
                    "updatedAt": to_iso_utc(now_ts - 3600),
                    "goal": None,
                    "decision": None,
                    "workstreams": [],
                    "posts": [],
                    "outputs": [],
                    "links": [],
                    "agents": [
                        {
                            "id": "root-1",
                            "parent": None,
                            "name": "Root",
                            "role": "root",
                            "lab": "google",
                            "model": "gemini-4-neon",
                            "state": "done",
                            "startedAt": to_iso_utc(now_ts - 7200),
                            "endedAt": to_iso_utc(now_ts - 3600),
                            "durS": 100,
                            "tokens": {"in": 500_000, "cache": 1_000_000, "out": 50_000},
                            "costUsd": 1.70,
                            "costEstimated": True,
                            "links": [{"kind": "session", "id": shared_agy_sid}],
                            "outputIds": [],
                        }
                    ],
                },
                {
                    "id": f"agy:{shared_agy_sid}",
                    "title": "AGY Swarm",
                    "project": "p",
                    "projectRoot": None,
                    "harness": "agy",
                    "kind": "swarm",
                    "startedAt": to_iso_utc(now_ts - 7200),
                    "updatedAt": to_iso_utc(now_ts - 3600),
                    "goal": None,
                    "decision": None,
                    "workstreams": [],
                    "posts": [],
                    "outputs": [],
                    "links": [],
                    "agents": [
                        {
                            "id": "coordinator",
                            "parent": None,
                            "name": "coordinator",
                            "role": "coordinator",
                            "lab": "google",
                            "model": "gemini-4-neon",
                            "state": "done",
                            "startedAt": to_iso_utc(now_ts - 7200),
                            "endedAt": to_iso_utc(now_ts - 3600),
                            "durS": 100,
                            "tokens": {"in": 500_000, "cache": 1_000_000, "out": 50_000},
                            "costUsd": 1.70,
                            "costEstimated": True,
                            "links": [{"kind": "session", "id": shared_agy_sid}],
                            "outputIds": [],
                        }
                    ],
                },
            ]
            with reg._lock:
                reg._cached_flows = flows
                reg._flow_by_id = {f["id"]: f for f in flows}
                reg._has_snapshot = True
                reg._cached_at = 1e12

            # Board list_flows still keeps all 4 flows visible
            self.assertEqual(len(reg.list_flows(force=False)), 4)

            stats = reg.get_stats(scope="all", rng="all")
            self.assertEqual(stats["dupRows"], 2)
            self.assertEqual(stats["flowsCount"], 4)
            self.assertEqual(stats["agentsCount"], 4)
            self.assertEqual(stats["ratedAgents"], 2)
            self.assertAlmostEqual(stats["costUsd"], 4.20, places=2)
            # Grok had costEstimated=False and was preferred over delegate's duplicate
            grok_row = next(m for m in stats["byModel"] if m["model"] == "grok-4.7-build")
            self.assertFalse(grok_row["costEstimated"])
            self.assertAlmostEqual(grok_row["costUsd"], 2.50, places=2)

    def test_range_slicing_24h_7d_all_and_flow_enrichment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Align now_ts to exact hour + 1800s (so hi_ts = now_ts - 1800, window_end = now_ts + 1800)
            hi_ts = int(datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc).timestamp())
            now_ts = float(hi_ts + 1800)
            w24_start = float(hi_ts - 23 * 3600)

            reg = self._build_registry(root, now_ts)
            flows = [
                {
                    "id": "t3:range-test",
                    "title": "Range Test Flow",
                    "project": "p",
                    "projectRoot": None,
                    "harness": "t3",
                    "kind": "flat",
                    "startedAt": to_iso_utc(hi_ts - 10 * 86400),
                    "updatedAt": to_iso_utc(now_ts),
                    "goal": None,
                    "decision": None,
                    "workstreams": [],
                    "posts": [],
                    "outputs": [],
                    "links": [],
                    "agents": [
                        {
                            "id": "a-old",
                            "parent": None,
                            "name": "Old Agent",
                            "role": "worker",
                            "lab": "openai",
                            "model": "grok-4.7-build",  # intentionally different lab test
                            "state": "done",
                            "startedAt": to_iso_utc(hi_ts - 10 * 86400),
                            "endedAt": to_iso_utc(hi_ts - 10 * 86400 + 3600),
                            "durS": 3600,
                            "tokens": {"in": 1_000_000, "cache": 0, "out": 0},
                            "costUsd": 10.0,
                            "costEstimated": True,
                            "links": [],
                            "outputIds": [],
                        },
                        {
                            "id": "a-week",
                            "parent": None,
                            "name": "Week Agent",
                            "role": "worker",
                            "lab": "anthropic",
                            "model": "claude-opus-5",
                            "state": "done",
                            "startedAt": to_iso_utc(hi_ts - 3 * 86400),
                            "endedAt": to_iso_utc(hi_ts - 3 * 86400 + 3600),
                            "durS": 3600,
                            "tokens": {"in": 1_000_000, "cache": 0, "out": 0},
                            "costUsd": 5.0,
                            "costEstimated": True,
                            "links": [],
                            "outputIds": [],
                        },
                        {
                            "id": "a-straddle",
                            "parent": None,
                            "name": "Straddle Agent",
                            "role": "worker",
                            "lab": "google",
                            "model": "gemini-4-neon",
                            # 1h before w24_start to 1h after w24_start -> exactly 50% in 24h!
                            "startedAt": to_iso_utc(w24_start - 3600),
                            "endedAt": to_iso_utc(w24_start + 3600),
                            "durS": 7200,
                            "tokens": {"in": 1_000_000, "cache": 2_000_000, "out": 100_000},
                            "costUsd": 4.0,
                            "costEstimated": True,
                            "links": [],
                            "outputIds": [],
                        },
                        {
                            "id": "a-recent",
                            "parent": None,
                            "name": "Recent Agent",
                            "role": "worker",
                            "lab": "google",
                            "model": "gemini-4-neon",
                            "state": "done",
                            "startedAt": to_iso_utc(hi_ts - 3600),
                            "endedAt": to_iso_utc(hi_ts),
                            "durS": 3600,
                            "tokens": {"in": 500_000, "cache": 0, "out": 0},
                            "costUsd": 1.0,
                            "costEstimated": True,
                            "links": [],
                            "outputIds": [],
                        },
                    ],
                }
            ]
            with reg._lock:
                reg._cached_flows = flows
                reg._flow_by_id = {f["id"]: f for f in flows}
                reg._has_snapshot = True
                reg._cached_at = 1e12

            # rng = "all" -> $10 + $5 + $4 + $1 = $20.00
            st_all = reg.get_stats(scope="all", rng="all")
            self.assertAlmostEqual(st_all["costUsd"], 20.0, places=2)
            self.assertEqual(st_all["agentsCount"], 4)
            self.assertEqual(len(st_all["topAgents"][0]), 15)
            self.assertEqual(st_all["topAgents"][0][12:], ["t3:range-test", "a-old", 0])

            # rng = "7d" -> excludes a-old ($10), keeps $5 + $4 + $1 = $10.00
            st_7d = reg.get_stats(scope="all", rng="7d")
            self.assertAlmostEqual(st_7d["costUsd"], 10.0, places=2)
            self.assertEqual(st_7d["agentsCount"], 3)
            self.assertEqual(len(st_7d["byModel"]), 2)

            # rng = "24h" -> excludes a-old and a-week, pro-rates a-straddle 50% ($2.0) + a-recent ($1.0) = $3.00
            st_24h = reg.get_stats(scope="all", rng="24h")
            self.assertAlmostEqual(st_24h["costUsd"], 3.0, places=2)
            self.assertEqual(st_24h["agentsCount"], 2)
            self.assertEqual(len(st_24h["byModel"]), 1)
            self.assertEqual(st_24h["byModel"][0]["model"], "gemini-4-neon")
            self.assertEqual(st_24h["byModel"][0]["in"], 1_000_000)  # 500k + 500k
            self.assertEqual(st_24h["byModel"][0]["cache"], 1_000_000)  # 50% of 2M
            self.assertEqual(st_24h["byModel"][0]["durS"], 7200)  # 3600 + 3600
            # Verify costByType matches costUsd
            cbt_sum = sum(st_24h["costByType"].values())
            self.assertAlmostEqual(cbt_sum, st_24h["costUsd"], places=2)
            # Verify buckets sum matches costUsd
            bucket_cost = sum(
                vals[0]
                for b in st_24h["buckets"]["b"]
                for vals in b["l"].values()
            )
            self.assertAlmostEqual(bucket_cost, st_24h["costUsd"], places=2)

            # Lab filter
            st_anth = reg.get_stats(scope="all", rng="all", lab="anthropic")
            self.assertAlmostEqual(st_anth["costUsd"], 5.0, places=2)
            self.assertEqual(st_anth["agentsCount"], 1)

            # get_flow enriches per-agent costSplit, cacheSavingsUsd, costEstimated, and timeline
            enriched = reg.get_flow("t3:range-test")
            self.assertIsNotNone(enriched)
            self.assertIsNotNone(enriched["timeline"])
            straddle_agent = next(a for a in enriched["agents"] if a["id"] == "a-straddle")
            self.assertIn("costSplit", straddle_agent)
            self.assertIn("cacheSavingsUsd", straddle_agent)
            self.assertTrue(straddle_agent["costEstimated"])
            self.assertAlmostEqual(
                sum(straddle_agent["costSplit"].values()),
                4.0,
                places=2,
            )

    def test_cache_hit_pct_and_tool_calls_aggregation_and_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hi_ts = int(datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc).timestamp())
            now_ts = float(hi_ts + 1800)
            w24_start = float(hi_ts - 23 * 3600)
            reg = self._build_registry(root, now_ts)

            shared_sid = "22222222-2222-2222-2222-222222222222"
            flows = [
                {
                    "id": "t3:hit-tools",
                    "title": "Cache Hit & Tools",
                    "project": "p",
                    "projectRoot": None,
                    "harness": "t3",
                    "kind": "flat",
                    "startedAt": to_iso_utc(w24_start - 3600),
                    "updatedAt": to_iso_utc(hi_ts),
                    "goal": None,
                    "decision": None,
                    "workstreams": [],
                    "posts": [],
                    "outputs": [],
                    "links": [],
                    "agents": [
                        {
                            "id": "claude-1",
                            "parent": None,
                            "name": "Claude Worker",
                            "role": "worker",
                            "lab": "anthropic",
                            "model": "claude-opus-5",
                            "state": "done",
                            "startedAt": to_iso_utc(hi_ts - 1800),
                            "endedAt": to_iso_utc(hi_ts),
                            "durS": 1800,
                            # cacheRead=800, cache=1000 (800 read + 200 write), in=40 -> 800/1040 = 76.9%
                            "tokens": {"in": 40, "cache": 1000, "out": 50},
                            "cacheRead": 800,
                            "costUsd": 1.0,
                            "costEstimated": True,
                            "trace": [["command", 12], ["tool", 8]],
                            "links": [{"kind": "session", "id": shared_sid}],
                            "outputIds": [],
                        },
                        {
                            # Duplicate node:* row in same flow: usage & tool calls must be suppressed
                            "id": "node:dup-claude",
                            "parent": "claude-1",
                            "name": "Claude Continuation",
                            "role": "worker",
                            "lab": "anthropic",
                            "model": "claude-opus-5",
                            "state": "done",
                            "startedAt": to_iso_utc(hi_ts - 900),
                            "endedAt": to_iso_utc(hi_ts),
                            "durS": 900,
                            "tokens": {"in": 40, "cache": 1000, "out": 50},
                            "cacheRead": 800,
                            "costUsd": 1.0,
                            "costEstimated": True,
                            "trace": [["command", 12], ["tool", 8]],
                            "links": [{"kind": "session", "id": shared_sid}],
                            "outputIds": [],
                        },
                        {
                            # Straddling AGY agent without explicit cacheRead -> falls back to cache
                            # 50% in 24h window -> 50% of 100 calls = 50 calls
                            "id": "agy-straddle",
                            "parent": None,
                            "name": "AGY Straddle",
                            "role": "worker",
                            "lab": "google",
                            "model": "gemini-4-neon",
                            "state": "done",
                            "startedAt": to_iso_utc(w24_start - 3600),
                            "endedAt": to_iso_utc(w24_start + 3600),
                            "durS": 7200,
                            "tokens": {"in": 200, "cache": 800, "out": 100},
                            "costUsd": 2.0,
                            "costEstimated": True,
                            "trace": [["read_file", 60], ["edit_file", 40]],
                            "links": [],
                            "outputIds": [],
                        },
                        {
                            # Zero-token/cost agent with tool calls -> included in topAgents, cacheHitPct is None
                            "id": "tools-only",
                            "parent": None,
                            "name": "Tools Only",
                            "role": "worker",
                            "lab": "xai",
                            "model": "grok-4.7-build",
                            "state": "done",
                            "startedAt": to_iso_utc(hi_ts - 600),
                            "endedAt": to_iso_utc(hi_ts),
                            "durS": 600,
                            "tokens": None,
                            "costUsd": None,
                            "trace": [["list_dir", 5]],
                            "links": [],
                            "outputIds": [],
                        },
                    ],
                },
                {
                    # Cross-adapter flow sharing shared_sid -> suppressed in scope='all'
                    "id": "claude:dup-flow",
                    "title": "Dup Flow",
                    "project": "p",
                    "projectRoot": None,
                    "harness": "claude",
                    "kind": "flat",
                    "startedAt": to_iso_utc(hi_ts - 1800),
                    "updatedAt": to_iso_utc(hi_ts),
                    "goal": None,
                    "decision": None,
                    "workstreams": [],
                    "posts": [],
                    "outputs": [],
                    "links": [],
                    "agents": [
                        {
                            "id": "claude-dup-agent",
                            "parent": None,
                            "name": "Claude Dup",
                            "role": "worker",
                            "lab": "anthropic",
                            "model": "claude-opus-5",
                            "state": "done",
                            "startedAt": to_iso_utc(hi_ts - 1800),
                            "endedAt": to_iso_utc(hi_ts),
                            "durS": 1800,
                            "tokens": {"in": 40, "cache": 1000, "out": 50},
                            "cacheRead": 800,
                            "costUsd": 1.0,
                            "costEstimated": True,
                            "trace": [["command", 12], ["tool", 8]],
                            "links": [{"kind": "session", "id": shared_sid}],
                            "outputIds": [],
                        }
                    ],
                },
            ]
            with reg._lock:
                reg._cached_flows = flows
                reg._flow_by_id = {f["id"]: f for f in flows}
                reg._has_snapshot = True
                reg._cached_at = 1e12

            st_all = reg.get_stats(scope="all", rng="all")
            self.assertEqual(st_all["dupRows"], 2)
            self.assertEqual(st_all["toolCalls"], 125)  # 20 + 100 + 5 (no dup double count)
            # Total input across non-dup models: (40+1000) + (200+800) = 2040; cacheRead = 800 + 800 = 1600 -> 78.4%
            self.assertAlmostEqual(st_all["cacheHitPct"], 78.4, places=1)

            by_m = {m["model"]: m for m in st_all["byModel"]}
            self.assertAlmostEqual(by_m["claude-opus-5"]["cacheHitPct"], 76.9, places=1)
            self.assertEqual(by_m["claude-opus-5"]["cacheRead"], 800)
            self.assertEqual(by_m["claude-opus-5"]["toolCalls"], 20)
            self.assertAlmostEqual(by_m["gemini-4-neon"]["cacheHitPct"], 80.0, places=1)
            self.assertEqual(by_m["gemini-4-neon"]["toolCalls"], 100)
            self.assertIsNone(by_m["grok-4.7-build"]["cacheHitPct"])
            self.assertEqual(by_m["grok-4.7-build"]["toolCalls"], 5)

            top_by_id = {row[13]: row for row in st_all["topAgents"]}
            self.assertEqual(top_by_id["claude-1"][14], 20)
            self.assertNotIn("node:dup-claude", top_by_id)
            self.assertNotIn("claude-dup-agent", top_by_id)
            self.assertEqual(top_by_id["agy-straddle"][14], 100)
            self.assertEqual(top_by_id["tools-only"][14], 5)

            # 24h range pro-rates agy-straddle to 50% (50 calls)
            st_24h = reg.get_stats(scope="all", rng="24h")
            self.assertEqual(st_24h["toolCalls"], 75)  # 20 + 50 + 5
            by_m_24 = {m["model"]: m for m in st_24h["byModel"]}
            self.assertEqual(by_m_24["gemini-4-neon"]["toolCalls"], 50)
            self.assertAlmostEqual(by_m_24["gemini-4-neon"]["cacheHitPct"], 80.0, places=1)


class AgyCliTranscriptJoinTests(unittest.TestCase):
    def test_joins_agy_transcripts_across_committee_orchestrate_and_delegate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            ws.mkdir()
            brain = root / "gemini" / "antigravity-cli" / "brain"

            sid_com1 = "11111111-1111-1111-1111-111111111111"
            sid_com2 = "22222222-2222-2222-2222-222222222222"
            sid_com3 = "33333333-3333-3333-3333-333333333333"
            sid_orch = "44444444-4444-4444-4444-444444444444"
            sid_del = "55555555-5555-5555-5555-555555555555"

            for sid, model_name in (
                (sid_com1, "gemini-4-neon-high"),
                (sid_com2, "gemini-4-neon-high"),
                (sid_com3, "gemini-4-neon-high"),
                (sid_orch, "gemini-4-neon"),
                (sid_del, "gemini-4-neon-high"),
            ):
                _write_agy_transcript(
                    brain,
                    sid,
                    [
                        {
                            "type": "PLANNER_RESPONSE",
                            "model": model_name,
                            "input_tokens": 100_000,
                            "cache_read_tokens": 200_000,
                            "output_tokens": 10_000,
                            "tool_calls": [{"name": "read_file"}, {"name": "edit_file"}],
                        }
                    ],
                )

            rates_path = root / "rates.json"
            _write_rates_file(
                rates_path,
                {
                    "gemini/gemini-4-neon": {
                        "input_cost_per_token": 3e-6,
                        "output_cost_per_token": 1.5e-5,
                        "cache_read_input_token_cost": 1.5e-7,
                    }
                },
            )
            rt = RateTable(rates_path, override_paths=[])

            # Committee run with 3 Google seats:
            # seat 1 has cost_per_task (keeps 3.74, gets tokens)
            # seat 2 has explicit cost_usd in .out.json (keeps 1.25 exact, gets tokens)
            # seat 3 has neither (estimates costUsd from RateTable, gets tokens)
            c_dir = root / "committee"
            c_run = c_dir / "agy-com"
            c_run.mkdir(parents=True)
            (c_run / "committee.resolved.json").write_text(
                json.dumps(
                    {
                        "workspace": str(ws),
                        "question": "Check AGY join",
                        "members": [
                            {"id": "committee-1", "seat": 1, "model": "gemini-4-neon-high", "cost_per_task": 3.74, "route": {"cli": "agy"}},
                            {"id": "committee-2", "seat": 2, "model": "gemini-4-neon-high", "route": {"cli": "agy"}},
                            {"id": "committee-3", "seat": 3, "model": "gemini-4-neon-high", "route": {"cli": "agy"}},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (c_run / "committee-1.out.json").write_text(
                json.dumps({"status": "success", "cli": "agy", "session_id": sid_com1, "response": "**PASS**"}),
                encoding="utf-8",
            )
            (c_run / "committee-2.out.json").write_text(
                json.dumps({"status": "success", "cli": "agy", "session_id": sid_com2, "cost_usd": 1.25, "response": "**PASS**"}),
                encoding="utf-8",
            )
            (c_run / "committee-3.out.json").write_text(
                json.dumps({"status": "success", "cli": "agy", "session_id": sid_com3, "response": "**PASS**"}),
                encoding="utf-8",
            )

            # Orchestrate run
            o_dir = root / "orchestrate"
            o_run = o_dir / "agy-orch"
            o_run.mkdir(parents=True)
            (o_run / "plan.resolved.json").write_text(
                json.dumps(
                    {
                        "goal": "Run orch",
                        "workspace": str(ws),
                        "tasks": [{"id": "t1", "title": "AGY task", "model": "gemini-4-neon", "route": {"cli": "agy"}}],
                    }
                ),
                encoding="utf-8",
            )
            (o_run / "t1.out.json").write_text(
                json.dumps({"status": "success", "cli": "agy", "session_id": sid_orch, "response": "Done"}),
                encoding="utf-8",
            )

            # Agent-delegate ledger (>= 2 runs in cluster)
            ledger = root / "sessions.jsonl"
            ledger.write_text(
                "\n".join(
                    [
                        json.dumps({"ts": 1795600000, "session_id": sid_del, "cli": "agy", "model": "gemini-4-neon-high", "role": "worker"}),
                        json.dumps({"ts": 1795600010, "session_id": "other-sid", "cli": "claude", "model": "claude-opus-5", "role": "reviewer"}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            flows = discover_harness_runs(
                committee_dir=c_dir,
                orchestrate_dir=o_dir,
                sessions_ledger=ledger,
                grok_sessions_root=root / "no-grok",
                brain_roots=[brain],
                rate_table=rt,
                usage_index=UsageIndex(root / "no-usage.json"),
                now_ts=1795600500.0,
            )

            expected_tok = {"in": 100_000, "cache": 200_000, "out": 10_000}
            expected_est_cost = round(100_000 * 3e-6 + 200_000 * 1.5e-7 + 10_000 * 1.5e-5, 4)  # 0.48

            com = next(f for f in flows if f["id"] == "committee:agy-com")
            c_agents = {a["id"]: a for a in com["agents"]}
            self.assertEqual(c_agents["committee-1"]["tokens"], expected_tok)
            self.assertAlmostEqual(c_agents["committee-1"]["costUsd"], 3.74, places=2)
            self.assertTrue(c_agents["committee-1"]["costEstimated"])

            self.assertEqual(c_agents["committee-2"]["tokens"], expected_tok)
            self.assertAlmostEqual(c_agents["committee-2"]["costUsd"], 1.25, places=2)
            self.assertFalse(c_agents["committee-2"]["costEstimated"])

            self.assertEqual(c_agents["committee-3"]["tokens"], expected_tok)
            self.assertEqual(c_agents["committee-3"]["cacheRead"], 200_000)
            self.assertEqual(c_agents["committee-3"]["trace"], [["read_file", 1], ["edit_file", 1]])
            self.assertAlmostEqual(c_agents["committee-3"]["costUsd"], expected_est_cost, places=4)
            self.assertTrue(c_agents["committee-3"]["costEstimated"])

            orch = next(f for f in flows if f["id"] == "orchestrate:agy-orch")
            self.assertEqual(orch["agents"][0]["tokens"], expected_tok)
            self.assertEqual(orch["agents"][0]["cacheRead"], 200_000)
            self.assertEqual(orch["agents"][0]["trace"], [["read_file", 1], ["edit_file", 1]])
            self.assertAlmostEqual(orch["agents"][0]["costUsd"], expected_est_cost, places=4)

            del_flow = next(f for f in flows if f["harness"] == "delegate")
            agy_del = next(a for a in del_flow["agents"] if a["lab"] == "google")
            self.assertEqual(agy_del["tokens"], expected_tok)
            self.assertEqual(agy_del["cacheRead"], 200_000)
            self.assertEqual(agy_del["trace"], [["read_file", 1], ["edit_file", 1]])
            self.assertAlmostEqual(agy_del["costUsd"], expected_est_cost, places=4)


class LayeredRatesAndUpdateScriptTests(unittest.TestCase):
    def test_layered_override_precedence_fallback_and_cost_breakdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fallback_path = root / "litellm-rates.json"
            _write_rates_file(
                fallback_path,
                {
                    "gemini/gemini-4-neon": {
                        "input_cost_per_token": 2e-6,
                        "output_cost_per_token": 8e-6,
                        "cache_read_input_token_cost": 2e-7,
                    }
                },
            )
            repo_ov = root / "repo_override.json"
            user_ov = root / "user_override.json"
            env_ov = root / "env_override.json"

            repo_ov.write_text(
                json.dumps(
                    {
                        "models": {
                            "gemini-4-neon": {
                                "input_cost_per_token": 3e-6,
                                "output_cost_per_token": 1.2e-5,
                            },
                            "custom-model-a": {
                                "input_cost_per_token": 1e-6,
                                "output_cost_per_token": 4e-6,
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            user_ov.write_text(
                json.dumps(
                    {
                        "models": {
                            "gemini-4-neon": {
                                "input_cost_per_token": 4e-6,
                                "output_cost_per_token": 1.6e-5,
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            env_ov.write_text(
                json.dumps(
                    {
                        "models": {
                            "gemini-pro-orchestrator-neon": {
                                "input_cost_per_token": 5e-6,
                                "output_cost_per_token": 2.0e-5,
                                "cache_read_input_token_cost": 5e-7,
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )

            # Primary path missing -> uses fallback_path + layered overrides [env, user, repo]
            rt = RateTable(
                root / "missing-primary.json",
                fallback_path=fallback_path,
                override_paths=[env_ov, user_ov, repo_ov],
            )
            self.assertAlmostEqual(rt.lookup("custom-model-a")["input_cost_per_token"], 1e-6)
            # user_ov beats repo_ov beats fallback_path
            self.assertAlmostEqual(rt.lookup("gemini-4-neon")["input_cost_per_token"], 4e-6)
            # env_ov direct override on aliased slug beats alias fallback
            self.assertAlmostEqual(
                rt.lookup("gemini-pro-orchestrator-neon")["input_cost_per_token"], 5e-6
            )

            # cost_breakdown unscaled vs scaled
            tok = {"in": 1000, "cache": 2000, "out": 500}
            split_unscaled, sav = rt.cost_breakdown("gemini-pro-orchestrator-neon", tok)
            # uncached=1000*5e-6=0.005, cached=2000*5e-7=0.001, out=500*2e-5=0.01 -> total=0.016
            self.assertEqual(split_unscaled, {"cached": 0.001, "uncached": 0.005, "output": 0.01})
            # savings = 2000 * (5e-6 - 5e-7) = 0.009
            self.assertAlmostEqual(sav, 0.009, places=4)

            split_scaled, _ = rt.cost_breakdown("gemini-pro-orchestrator-neon", tok, cost_usd=0.032)
            self.assertEqual(split_scaled, {"cached": 0.002, "uncached": 0.01, "output": 0.02})

    def test_update_rates_sync_and_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / ".config" / "swarm-board" / "litellm-rates.json"
            sample_remote = {
                "gpt-6.2-sol": {
                    "input_cost_per_token": 1.5e-6,
                    "output_cost_per_token": 6e-6,
                }
            }

            class _FakeResp:
                def __init__(self, data: bytes) -> None:
                    self._bio = io.BytesIO(data)

                def read(self) -> bytes:
                    return self._bio.read()

                def __enter__(self) -> _FakeResp:
                    return self

                def __exit__(self, *args: object) -> None:
                    return None

            with patch(
                "scripts.update_rates.urllib.request.urlopen",
                return_value=_FakeResp(json.dumps(sample_remote).encode("utf-8")),
            ):
                sync_res = update_rates.sync_litellm_rates(
                    url="https://example.invalid/rates.json",
                    dest=dest,
                )

            self.assertEqual(sync_res["modelsCount"], 1)
            self.assertTrue(dest.is_file())
            written = json.loads(dest.read_text(encoding="utf-8"))
            self.assertIn("fetchedAtMs", written)
            self.assertEqual(written["document"], sample_remote)

            dropin_dir = root / "dropin"
            dropin_dir.mkdir()
            (dropin_dir / "sample.json").write_text(
                json.dumps(
                    {
                        "id": "dropin:rates-check",
                        "title": "Rates Check Dropin",
                        "agents": [
                            {"id": "a1", "name": "a1", "model": "gpt-6.2-sol", "state": "done"},
                            {"id": "a2", "name": "a2", "model": "unverified-alias-xyz", "state": "done"},
                        ],
                    }
                ),
                encoding="utf-8",
            )

            rt = RateTable(root / "no-primary.json", fallback_path=dest, override_paths=[])
            reg = BoardRegistry(
                {
                    "committee_dir": root / "no-c",
                    "orchestrate_dir": root / "no-o",
                    "sessions_ledger": root / "no-l",
                    "grok_sessions_root": root / "no-g",
                    "codex_db": root / "no-cx",
                    "claude_root": root / "no-cl",
                    "brain_roots": [],
                    "statev2_db": root / "no-t3",
                    "dropin_dir": dropin_dir,
                },
                cache_ttl_s=0.0,
            )

            report = update_rates.check_rates(registry=reg, rate_table=rt)
            self.assertEqual([m["model"] for m in report["ratedModels"]], ["gpt-6.2-sol"])
            self.assertEqual([m["model"] for m in report["missingModels"]], ["unverified-alias-xyz"])


class RawFileAndEnvIdTests(unittest.TestCase):
    def test_get_raw_file_path_containment_and_secrets_and_env_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "project"
            (ws / "docs").mkdir(parents=True)
            (ws / ".git").mkdir()
            (ws / "secrets").mkdir()
            ok_doc = ws / "docs" / "guide.md"
            ok_doc.write_text("# Guide\n", encoding="utf-8")
            (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
            (ws / ".env.local").write_text("SECRET=2\n", encoding="utf-8")
            (ws / "auth.json").write_text("{}\n", encoding="utf-8")
            (ws / "server.key").write_text("KEY\n", encoding="utf-8")
            (ws / ".git" / "config").write_text("[core]\n", encoding="utf-8")
            (ws / "secrets" / "token.txt").write_text("tok\n", encoding="utf-8")

            outside = root / "outside"
            outside.mkdir()
            outside_file = outside / "secret.txt"
            outside_file.write_text("nope\n", encoding="utf-8")
            os.symlink(outside_file, ws / "escape.txt")

            extra_dir = root / "extra"
            extra_dir.mkdir()
            extra_file = extra_dir / "artifact.txt"
            extra_file.write_text("ok\n", encoding="utf-8")

            c_dir = root / "committee"
            c_run = c_dir / "c-demo"
            c_run.mkdir(parents=True)
            (c_run / "committee.resolved.json").write_text(
                json.dumps(
                    {
                        "workspace": str(ws),
                        "members": [{"id": "committee-1", "seat": 1, "model": "claude-opus-5", "route": {"cli": "claude"}}],
                    }
                ),
                encoding="utf-8",
            )
            (c_run / "committee-1.md").write_text("brief\n", encoding="utf-8")
            (c_run / "committee-1.out.json").write_text(
                json.dumps({"status": "success", "response": "**PASS**"}),
                encoding="utf-8",
            )

            t3_ud = root / "t3-userdata"
            t3_ud.mkdir()
            (t3_ud / "environment-id").write_text("env-from-file\n", encoding="utf-8")

            with patch.dict(os.environ, {"T3_USERDATA_DIR": str(t3_ud)}):
                reg = BoardRegistry(
                    {
                        "committee_dir": c_dir,
                        "orchestrate_dir": root / "no-o",
                        "sessions_ledger": root / "no-l",
                        "grok_sessions_root": root / "no-g",
                        "codex_db": root / "no-cx",
                        "claude_root": root / "no-cl",
                        "brain_roots": [],
                        "statev2_db": root / "no-t3",
                        "extra_allowed_roots": [str(extra_dir)],
                    },
                    cache_ttl_s=0.0,
                )
                self.assertEqual(reg.get_env_id(), "env-from-file")

            reg_explicit = BoardRegistry({"env_id": "env-explicit"})
            self.assertEqual(reg_explicit.get_env_id(), "env-explicit")

            reg.list_flows(force=True)
            fid = "committee:c-demo"

            # Allowed inside projectRoot, committee_dir/<run>, and extra_allowed_roots
            res_rel = reg.get_raw_file_path(fid, "docs/guide.md")
            self.assertTrue(res_rel["ok"])
            self.assertEqual(res_rel["path"], os.path.realpath(ok_doc))

            res_abs = reg.get_raw_file_path(fid, str(c_run / "committee-1.md"))
            self.assertTrue(res_abs["ok"])
            self.assertEqual(res_abs["path"], os.path.realpath(c_run / "committee-1.md"))

            res_extra = reg.get_raw_file_path(fid, str(extra_file))
            self.assertTrue(res_extra["ok"])
            self.assertEqual(res_extra["path"], os.path.realpath(extra_file))

            # Denied: outside, traversal, symlink escape, directory, missing, unknown flow, and secrets
            for bad in (
                str(outside_file),
                "../outside/secret.txt",
                str(ws / "escape.txt"),
                str(ws / "docs"),
                "docs/does-not-exist.md",
                ".env",
                ".env.local",
                "auth.json",
                "server.key",
                ".git/config",
                "secrets/token.txt",
            ):
                r = reg.get_raw_file_path(fid, bad)
                self.assertFalse(r["ok"], f"Expected denial for {bad}")

            self.assertFalse(reg.get_raw_file_path("unknown:flow", "docs/guide.md")["ok"])


class ClaudeCostResolutionTests(unittest.TestCase):
    def test_usage_index_subagent_models_1h_filesize_and_dynamic_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ud = root / "t3-userdata"
            ud.mkdir()
            (ud / "usage-scan-cache-v17.json").write_text("{}", encoding="utf-8")
            v19 = ud / "usage-scan-cache-v19.json"

            # row fields: [offset, modelIdx, reqType, in, cr, cw, out, ..., row[13]=cw1h]
            cache_doc = {
                "files": {
                    "/home/u/.claude/projects/ws/11111111-1111-4111-8111-111111111111.jsonl": {
                        "s": 1234,
                        "r": [
                            [1, 0, 1000, 10, 0, 0, 5, 0, 0, 0, 0, 0, 0, 0],
                            [2, 2, 1001, 1000, 5000, 1200, 500, 0, 0, 0, 0, 0, 0, 1000],
                        ],
                    },
                    "/home/u/.claude/projects/ws/11111111-1111-4111-8111-111111111111/subagents/agent-a99f1.jsonl": {
                        "s": 456,
                        "r": [
                            [3, 1, 1002, 200, 1000, 400, 50, 0, 0, 0, 0, 0, 0, 300],
                        ],
                    },
                },
                "models": ["<synthetic>", "claude-sonnet-5-5", "claude-opus-5-5"],
                "days": ["2026-11-29"],
                "projects": ["/tmp/ws"],
                "sessions": ["uuid-1"],
            }
            v19.write_text(json.dumps(cache_doc), encoding="utf-8")

            with patch.dict(os.environ, {"T3_USERDATA_DIR": str(ud)}):
                self.assertEqual(default_usage_cache_path(), v19)
                ui = UsageIndex()
                self.assertEqual(ui.path, v19)

                sess = ui.get("11111111-1111-4111-8111-111111111111")
                self.assertIsNotNone(sess)
                assert sess is not None
                self.assertEqual(sess["model"], "claude-opus-5-5")
                self.assertEqual(sess["cacheRead"], 5000)
                self.assertEqual(sess["cacheWrite"], 1200)
                self.assertEqual(sess["cacheWrite1h"], 1000)
                self.assertEqual(sess["fileSize"], 1234)

                sub = ui.get("agent-a99f1")
                self.assertIsNotNone(sub)
                assert sub is not None
                self.assertEqual(sub["model"], "claude-sonnet-5-5")
                self.assertEqual(sub["cacheRead"], 1000)
                self.assertEqual(sub["cacheWrite"], 400)
                self.assertEqual(sub["cacheWrite1h"], 300)
                self.assertEqual(sub["fileSize"], 456)

    def test_rate_table_1h_cache_creation_and_session_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rates_path = Path(tmp) / "rates.json"
            _write_rates_file(
                rates_path,
                {
                    "claude-opus-5-5": {
                        "input_cost_per_token": 10e-6,
                        "output_cost_per_token": 50e-6,
                        "cache_read_input_token_cost": 1e-6,
                        "cache_creation_input_token_cost": 12.5e-6,
                        "cache_creation_input_token_cost_above_1hr": 20e-6,
                    }
                },
            )
            rt = RateTable(rates_path, override_paths=[Path(tmp) / "missing.json"])
            cost = rt.estimate_cost_usd(
                "claude-opus-5-5",
                {"in": 100_000, "cache": 400_000, "out": 10_000},
                cache_read=200_000,
                cache_write=200_000,
                cache_write_1h=100_000,
            )
            # 100k*10e-6 (1.0) + 10k*50e-6 (0.5) + 200k*1e-6 (0.2) + 100k*12.5e-6 (1.25) + 100k*20e-6 (2.0) = 4.95
            self.assertAlmostEqual(cost or 0.0, 4.95, places=4)

            sub_link = make_session_link("claude", "agent-a0e5da824db343a64")
            self.assertEqual(sub_link, {"kind": "session", "label": "Copy subagent ID", "href": None, "cmd": None, "id": "agent-a0e5da824db343a64"})
            uuid_link = make_session_link("claude", "6f9cf43e-5aac-4a94-813f-c9968d6690fd")
            assert uuid_link is not None
            self.assertEqual(uuid_link["kind"], "resume")
            self.assertIn("claude --resume 6f9cf43e-5aac-4a94-813f-c9968d6690fd", str(uuid_link["cmd"]))

    def test_claude_jsonl_dedup_and_resolve_fast_path_vs_growth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cl_root = root / ".claude"
            sess_id = "22222222-2222-4222-8222-222222222222"
            jpath = cl_root / "projects" / "ws" / f"{sess_id}.jsonl"
            jpath.parent.mkdir(parents=True)
            rows = [
                {
                    "type": "assistant",
                    "requestId": "req-syn",
                    "message": {
                        "id": "msg-syn",
                        "model": "<synthetic>",
                        "usage": {"input_tokens": 5, "output_tokens": 1},
                    },
                },
                {
                    "type": "assistant",
                    "requestId": "req-1",
                    "message": {
                        "id": "msg-1",
                        "model": "claude-opus-5-5",
                        "usage": {
                            "input_tokens": 100,
                            "cache_read_input_tokens": 1000,
                            "cache_creation_input_tokens": 300,
                            "cache_creation": {
                                "ephemeral_5m_input_tokens": 100,
                                "ephemeral_1h_input_tokens": 200,
                            },
                            "output_tokens": 12,
                        },
                        "content": [{"type": "tool_use", "id": "tu-1", "name": "Read"}],
                    },
                },
                # Duplicate streaming chunk for msg-1:req-1 with larger output_tokens -> keep max (25), not sum!
                {
                    "type": "assistant",
                    "requestId": "req-1",
                    "message": {
                        "id": "msg-1",
                        "model": "claude-opus-5-5",
                        "usage": {
                            "input_tokens": 100,
                            "cache_read_input_tokens": 1000,
                            "cache_creation_input_tokens": 300,
                            "cache_creation": {
                                "ephemeral_5m_input_tokens": 100,
                                "ephemeral_1h_input_tokens": 200,
                            },
                            "output_tokens": 25,
                        },
                        "content": [{"type": "tool_use", "id": "tu-1", "name": "Read"}],
                    },
                },
            ]
            jpath.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

            parsed = parse_claude_jsonl_usage(jpath)
            self.assertIsNotNone(parsed)
            assert parsed is not None
            self.assertEqual(parsed["model"], "claude-opus-5-5")
            self.assertEqual(parsed["in"], 105)
            self.assertEqual(parsed["cacheRead"], 1000)
            self.assertEqual(parsed["cacheWrite"], 300)
            self.assertEqual(parsed["cacheWrite1h"], 200)
            self.assertEqual(parsed["out"], 26)
            self.assertEqual(parsed["trace"], [["Read", 1]])

            exact_size = jpath.stat().st_size
            ucache_path = root / "usage-scan-cache-v17.json"
            ucache_path.write_text(
                json.dumps(
                    {
                        "models": ["claude-opus-5-5"],
                        "days": ["2026-11-29"],
                        "projects": ["/tmp/ws"],
                        "sessions": [sess_id],
                        "files": {
                            str(jpath): {
                                "s": exact_size,
                                "r": [[1, 0, 1000, 999, 888, 77, 66, 0, 0, 0, 0, 0, 0, 0]],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            ui = UsageIndex(ucache_path)
            cmap = get_claude_jsonl_map(cl_root)

            # Matching fileSize hits UsageIndex with 0 JSONL disk reads.
            with patch("swarm_board.schema.parse_claude_jsonl_usage", side_effect=AssertionError("should not parse unchanged file")):
                rec_fast, p_fast = resolve_claude_usage(sess_id, usage_index=ui, claude_map=cmap)
            self.assertEqual(p_fast.resolve(), jpath.resolve())  # macOS: /var is a link to /private/var
            assert rec_fast is not None
            self.assertEqual(rec_fast["in"], 999)

            # Append a new assistant turn so disk size grows past cached fileSize -> re-parses live JSONL!
            with jpath.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "type": "assistant",
                            "requestId": "req-2",
                            "message": {
                                "id": "msg-2",
                                "model": "claude-opus-5-5",
                                "usage": {"input_tokens": 50, "output_tokens": 10},
                            },
                        }
                    )
                    + "\n"
                )
            rec_grown, _ = resolve_claude_usage(sess_id, usage_index=ui, claude_map=cmap)
            assert rec_grown is not None
            self.assertEqual(rec_grown["in"], 155)
            self.assertEqual(rec_grown["out"], 36)

    def test_t3_provider_native_subagents_live_jsonl_and_turn_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "statev2.sqlite"
            _create_t3_db(db_path)
            con = sqlite3.connect(str(db_path))
            con.execute(
                """
                CREATE TABLE orchestration_v2_projection_provider_turns (
                    provider_turn_id TEXT PRIMARY KEY,
                    provider_thread_id TEXT,
                    thread_id TEXT,
                    payload_json TEXT NOT NULL
                )
                """
            )
            parent_uuid = "33333333-3333-4333-8333-333333333333"
            turn_only_uuid = "44444444-4444-4444-8444-444444444444"
            con.execute("INSERT INTO projection_projects VALUES ('p1', 'proj', '/tmp/ws')")
            con.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('root-t', 'p1', 'Root Thread', 'claudeAgent', 'inst-1', 'pt-root', '2026-11-29T10:00:00Z', '2026-11-29T10:10:00Z', NULL, NULL, ?)",
                (json.dumps({"model": "claude"}),),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('sub-fb', 'p1', 'Fallback Worker', 'claudeAgent', 'inst-1', 'pt-fb', '2026-11-29T10:02:00Z', '2026-11-29T10:05:00Z', NULL, NULL, ?)",
                (json.dumps({"model": "claude", "parentThreadId": "root-t"}),),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt-root', 'root-t', 'claudeAgent', 'claudeAgent', '2026-11-29T10:10:00Z', ?)",
                (json.dumps({"nativeThreadRef": {"nativeId": parent_uuid}}),),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt-fb', 'sub-fb', 'claudeAgent', 'claudeAgent', '2026-11-29T10:05:00Z', ?)",
                (json.dumps({"nativeThreadRef": {"nativeId": turn_only_uuid}}),),
            )
            # provider_native subagent with provider_thread_id=NULL and nativeTaskRef.nativeId
            con.execute(
                "INSERT INTO orchestration_v2_projection_subagents VALUES (?, 'root-t', 'run-1', 'n1', 'claudeAgent', 'claudeAgent', 'inst-1', NULL, 'thread:subagent:abc123', 'provider_native', 'completed', '2026-11-29T10:01:00Z', '2026-11-29T10:03:00Z', '2026-11-29T10:03:00Z', ?)",
                (
                    "node:provider:claudeAgent:native-item:task%3Aadfd9049414355719",
                    json.dumps(
                        {
                            "title": "Native Probe",
                            "role": "Explore",
                            "nativeTaskRef": {"nativeId": "adfd9049414355719"},
                        }
                    ),
                ),
            )
            # Delegated subagent without JSONL/UsageIndex falling back to provider_turns
            con.execute(
                "INSERT INTO orchestration_v2_projection_subagents VALUES ('sub-fb-row', 'root-t', 'run-1', 'n1', 'claudeAgent', 'claudeAgent', 'inst-1', 'pt-fb', 'sub-fb', 'delegate_task', 'completed', '2026-11-29T10:02:00Z', '2026-11-29T10:05:00Z', '2026-11-29T10:05:00Z', ?)",
                (json.dumps({"title": "Fallback Worker", "role": "worker", "model": "claude"}),),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_provider_turns VALUES ('turn-1', 'pt-fb', 'sub-fb', ?)",
                (
                    json.dumps(
                        {
                            "model": "claude-sonnet-5-5",
                            "turnTokenUsage": {
                                "inputTokens": 200_000,
                                "cachedInputTokens": 100_000,
                                "cacheCreationTokens": 50_000,
                                "outputTokens": 10_000,
                            },
                        }
                    ),
                ),
            )
            con.commit()
            con.close()

            cl_root = root / ".claude"
            root_jsonl = cl_root / "projects" / "ws" / f"{parent_uuid}.jsonl"
            sub_jsonl = cl_root / "projects" / "ws" / parent_uuid / "subagents" / "agent-adfd9049414355719.jsonl"
            sub_jsonl.parent.mkdir(parents=True)
            root_jsonl.write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "requestId": "r-root",
                        "message": {
                            "id": "m-root",
                            "model": "claude-opus-5-5",
                            "usage": {"input_tokens": 100_000, "cache_read_input_tokens": 500_000, "output_tokens": 20_000},
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            sub_jsonl.write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "sessionId": parent_uuid,
                        "requestId": "r-sub",
                        "message": {
                            "id": "m-sub",
                            "model": "claude-sonnet-5-5",
                            "usage": {
                                "input_tokens": 50_000,
                                "cache_read_input_tokens": 200_000,
                                "cache_creation_input_tokens": 100_000,
                                "cache_creation": {"ephemeral_5m_input_tokens": 40_000, "ephemeral_1h_input_tokens": 60_000},
                                "output_tokens": 5_000,
                            },
                            "content": [{"type": "tool_use", "id": "tu-s1", "name": "Grep"}],
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            rates_path = root / "rates.json"
            _write_rates_file(
                rates_path,
                {
                    "claude-opus-5-5": {
                        "input_cost_per_token": 10e-6,
                        "output_cost_per_token": 50e-6,
                        "cache_read_input_token_cost": 1e-6,
                    },
                    "claude-sonnet-5-5": {
                        "input_cost_per_token": 3e-6,
                        "output_cost_per_token": 15e-6,
                        "cache_read_input_token_cost": 0.3e-6,
                        "cache_creation_input_token_cost": 3.75e-6,
                        "cache_creation_input_token_cost_above_1hr": 6e-6,
                    },
                },
            )
            # Stale usage index has outdated smaller numbers & size for parent_uuid -> live JSONL must override!
            ucache_path = root / "usage-scan-cache-v17.json"
            ucache_path.write_text(
                json.dumps(
                    {
                        "models": ["claude-opus-5-5"],
                        "days": ["2026-11-29"],
                        "projects": ["/tmp/ws"],
                        "sessions": [parent_uuid],
                        "files": {
                            str(root_jsonl): {
                                "s": 10,
                                "r": [[1, 0, 1000, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0]],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            rt = RateTable(rates_path, override_paths=[root / "missing.json"])
            ui = UsageIndex(ucache_path)

            flows = discover_t3_flows(
                db_path=db_path,
                env_id="env-1",
                rate_table=rt,
                usage_index=ui,
                brain_roots=[],
                grok_sessions_root=root / "no-g",
                claude_root=cl_root,
                now_ts=1795946400.0,
            )
            self.assertEqual(len(flows), 1)
            by_id = {a["id"]: a for a in flows[0]["agents"]}

            # Root overrode stale UsageIndex via live JSONL
            self.assertEqual(by_id["root-t"]["model"], "claude-opus-5-5")
            self.assertEqual(by_id["root-t"]["tokens"], {"in": 100_000, "cache": 500_000, "out": 20_000})
            self.assertAlmostEqual(by_id["root-t"]["costUsd"] or 0.0, 2.5, places=4)

            # provider_native subagent resolved agent-adfd9049414355719.jsonl
            native_a = by_id["thread:subagent:abc123"]
            self.assertEqual(native_a["model"], "claude-sonnet-5-5")
            self.assertEqual(native_a["tokens"], {"in": 50_000, "cache": 300_000, "out": 5_000})
            # 50k*3e-6 (0.15) + 5k*15e-6 (0.075) + 200k*0.3e-6 (0.06) + 40k*3.75e-6 (0.15) + 60k*6e-6 (0.36) = 0.795
            self.assertAlmostEqual(native_a["costUsd"] or 0.0, 0.795, places=4)
            self.assertEqual(native_a["trace"], [["Grep", 1]])
            self.assertIn({"kind": "session", "label": "Copy subagent ID", "href": None, "cmd": None, "id": "agent-adfd9049414355719"}, native_a["links"])

            # provider_turns fallback worked for sub-fb
            fb_a = by_id["sub-fb"]
            self.assertEqual(fb_a["model"], "claude-sonnet-5-5")
            # in = 200k - 100k - 50k = 50k; cache = 150k; out = 10k
            self.assertEqual(fb_a["tokens"], {"in": 50_000, "cache": 150_000, "out": 10_000})
            self.assertIsNotNone(fb_a["costUsd"])

    def test_cli_subagents_attribution_and_stats_cross_adapter_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cl_root = root / ".claude"
            parent_uuid = "55555555-5555-4555-8555-555555555555"
            proj_dir = cl_root / "projects" / "ws"
            sub_dir = proj_dir / parent_uuid / "subagents"
            sub_dir.mkdir(parents=True)

            (proj_dir / f"{parent_uuid}.jsonl").write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "timestamp": "2026-11-29T10:00:00Z",
                        "requestId": "req-p",
                        "message": {
                            "id": "msg-p",
                            "model": "claude-opus-5-5",
                            "usage": {"input_tokens": 100_000, "cache_read_input_tokens": 0, "output_tokens": 20_000},
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            (sub_dir / "agent-sub1.jsonl").write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "sessionId": parent_uuid,
                        "cwd": str(root),
                        "timestamp": "2026-11-29T10:01:00Z",
                        "requestId": "req-s1",
                        "message": {
                            "id": "msg-s1",
                            "model": "claude-haiku-5-5",
                            "usage": {"input_tokens": 10_000, "cache_read_input_tokens": 0, "output_tokens": 2_000},
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            (sub_dir / "agent-sub2.jsonl").write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "sessionId": parent_uuid,
                        "cwd": str(root),
                        "timestamp": "2026-11-29T10:02:00Z",
                        "requestId": "req-s2",
                        "message": {
                            "id": "msg-s2",
                            "model": "claude-haiku-5-5",
                            "usage": {"input_tokens": 20_000, "cache_read_input_tokens": 0, "output_tokens": 4_000},
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            # Matching T3 tree referencing the same parent_uuid and agent-sub1 so both adapters emit them!
            db_path = root / "statev2.sqlite"
            _create_t3_db(db_path)
            con = sqlite3.connect(str(db_path))
            con.execute("INSERT INTO projection_projects VALUES ('p1', 'proj', ?)", (str(root),))
            con.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('t3-root', 'p1', 'T3 Root', 'claudeAgent', 'inst-1', 'pt-root', '2026-11-29T10:00:00Z', '2026-11-29T10:03:00Z', NULL, NULL, ?)",
                (json.dumps({"model": "claude"}),),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt-root', 't3-root', 'claudeAgent', 'claudeAgent', '2026-11-29T10:03:00Z', ?)",
                (json.dumps({"nativeThreadRef": {"nativeId": parent_uuid}}),),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_subagents VALUES (?, 't3-root', 'r1', 'n1', 'claudeAgent', 'claudeAgent', 'inst-1', NULL, 'thread:subagent:s1', 'provider_native', 'completed', '2026-11-29T10:01:00Z', '2026-11-29T10:02:00Z', '2026-11-29T10:02:00Z', ?)",
                (
                    "node:provider:claudeAgent:native-item:task%3Asub1",
                    json.dumps({"title": "Sub 1", "role": "worker", "nativeTaskRef": {"nativeId": "sub1"}}),
                ),
            )
            con.commit()
            con.close()

            rates_path = root / "rates.json"
            _write_rates_file(
                rates_path,
                {
                    "claude-opus-5-5": {"input_cost_per_token": 10e-6, "output_cost_per_token": 50e-6},
                    "claude-haiku-5-5": {"input_cost_per_token": 1e-6, "output_cost_per_token": 5e-6},
                },
            )
            rt = RateTable(rates_path, override_paths=[root / "missing.json"])
            ui = UsageIndex(root / "no-usage.json")

            cli_flows = discover_cli_flows(
                grok_sessions_root=root / "no-g",
                codex_db_path=root / "no-cx",
                claude_root=cl_root,
                dropin_dir=root / "no-d",
                rate_table=rt,
                usage_index=ui,
                now_ts=1795946400.0,
            )
            cf = next(f for f in cli_flows if f["id"] == f"claude-subagents:{parent_uuid}")
            by_a = {a["id"]: a for a in cf["agents"]}

            # Root gets $2.00 (100k*10e-6 + 20k*50e-6); subagents get their own $0.02 and $0.04, NOT $2.00!
            self.assertEqual(by_a[parent_uuid]["model"], "claude-opus-5-5")
            self.assertAlmostEqual(by_a[parent_uuid]["costUsd"] or 0.0, 2.0, places=4)
            self.assertAlmostEqual(by_a["agent-sub1"]["costUsd"] or 0.0, 0.02, places=4)
            self.assertAlmostEqual(by_a["agent-sub2"]["costUsd"] or 0.0, 0.04, places=4)
            self.assertEqual(by_a["agent-sub1"]["links"][0]["kind"], "session")
            self.assertIsNone(by_a["agent-sub1"]["links"][0]["cmd"])

            reg = BoardRegistry(
                {
                    "committee_dir": root / "no-c",
                    "orchestrate_dir": root / "no-o",
                    "sessions_ledger": root / "no-l",
                    "grok_sessions_root": root / "no-g",
                    "codex_db": root / "no-cx",
                    "claude_root": cl_root,
                    "dropin_dir": root / "no-d",
                    "brain_roots": [],
                    "statev2_db": db_path,
                    "env_id": "env-1",
                    "rates_path": rates_path,
                    "usage_cache_path": root / "no-usage.json",
                },
                cache_ttl_s=0.0,
            )
            reg.rate_table = rt
            stats = reg.get_stats(scope="all")
            # Total non-doubled cost: $2.00 (root) + $0.02 (sub1) + $0.04 (sub2) = $2.06
            self.assertAlmostEqual(stats["costUsd"] or 0.0, 2.06, places=4)
            self.assertGreaterEqual(stats["dupRows"], 2)

    def test_harness_runs_claude_live_jsonl_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c_dir = root / "committee"
            c_run = c_dir / "c-live-cl"
            c_run.mkdir(parents=True)
            sess_uuid = "66666666-6666-4666-8666-666666666666"
            (c_run / "committee.resolved.json").write_text(
                json.dumps(
                    {
                        "workspace": str(root),
                        "members": [
                            {"id": "committee-1", "seat": 1, "model": "claude-opus-5-5-high", "route": {"cli": "claude"}},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (c_run / "committee-1.md").write_text("brief\n", encoding="utf-8")
            (c_run / "committee-1.out.json").write_text(
                json.dumps({"status": "success", "session_id": sess_uuid, "response": "**APPROVE**"}),
                encoding="utf-8",
            )

            cl_root = root / ".claude"
            jpath = cl_root / "projects" / "ws" / f"{sess_uuid}.jsonl"
            jpath.parent.mkdir(parents=True)
            jpath.write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "requestId": "req-h",
                        "message": {
                            "id": "msg-h",
                            "model": "claude-opus-5-5",
                            "usage": {
                                "input_tokens": 100_000,
                                "cache_read_input_tokens": 0,
                                "cache_creation_input_tokens": 100_000,
                                "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 100_000},
                                "output_tokens": 10_000,
                            },
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            rates_path = root / "rates.json"
            _write_rates_file(
                rates_path,
                {
                    "claude-opus-5-5": {
                        "input_cost_per_token": 10e-6,
                        "output_cost_per_token": 50e-6,
                        "cache_creation_input_token_cost": 12.5e-6,
                        "cache_creation_input_token_cost_above_1hr": 20e-6,
                    }
                },
            )
            rt = RateTable(rates_path, override_paths=[root / "missing.json"])
            ui = UsageIndex(root / "no-usage.json")

            flows = discover_harness_runs(
                committee_dir=c_dir,
                orchestrate_dir=root / "no-o",
                sessions_ledger=root / "no-l",
                grok_sessions_root=root / "no-g",
                claude_root=cl_root,
                brain_roots=[],
                rate_table=rt,
                usage_index=ui,
                now_ts=1795946400.0,
            )
            self.assertEqual(len(flows), 1)
            a = flows[0]["agents"][0]
            self.assertEqual(a["tokens"], {"in": 100_000, "cache": 100_000, "out": 10_000})
            # 100k*10e-6 (1.0) + 10k*50e-6 (0.5) + 100k*20e-6 (2.0) = 3.50
            self.assertAlmostEqual(a["costUsd"] or 0.0, 3.5, places=4)

    def test_node_rows_with_distinct_agent_ids_not_dropped_as_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "statev2.sqlite"
            _create_t3_db(db_path)
            con = sqlite3.connect(str(db_path))
            parent_uuid = "77777777-7777-4777-8777-777777777777"
            con.execute("INSERT INTO projection_projects VALUES ('p1', 'proj', ?)", (str(root),))
            con.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('root-1', 'p1', 'Root', 'claudeAgent', 'inst-1', 'pt-root', '2026-11-29T10:00:00Z', '2026-11-29T10:10:00Z', NULL, NULL, ?)",
                (json.dumps({"model": "claude-opus-5-5"}),),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt-root', 'root-1', 'claudeAgent', 'claudeAgent', '2026-11-29T10:10:00Z', ?)",
                (json.dumps({"nativeThreadRef": {"nativeId": parent_uuid}}),),
            )
            # Two distinct provider_native node:* children (no child_thread_id) with identical token/cost totals!
            for idx, nid in enumerate(("subA", "subB"), start=1):
                con.execute(
                    "INSERT INTO orchestration_v2_projection_subagents VALUES (?, 'root-1', 'r1', 'n1', 'claudeAgent', 'claudeAgent', 'inst-1', NULL, NULL, 'provider_native', 'completed', '2026-11-29T10:01:00Z', '2026-11-29T10:02:00Z', '2026-11-29T10:02:00Z', ?)",
                    (
                        f"node:provider:claudeAgent:native-item:task%3A{nid}",
                        json.dumps({"title": f"Worker {idx}", "role": "worker", "nativeTaskRef": {"nativeId": nid}}),
                    ),
                )
            # Third node:* continuation with NO native_id / NO child_thread_id matching root totals MUST still deduplicate!
            con.execute(
                "INSERT INTO orchestration_v2_projection_subagents VALUES ('node:cont-no-id', 'root-1', 'r2', 'n2', 'claudeAgent', 'claudeAgent', 'inst-1', 'pt-root-missing', NULL, 'thread-send', 'completed', '2026-11-29T10:03:00Z', '2026-11-29T10:04:00Z', '2026-11-29T10:04:00Z', ?)",
                (json.dumps({"title": "Cont", "role": "worker", "model": "claude-opus-5-5"}),),
            )
            con.commit()
            con.close()

            cl_root = root / ".claude"
            sub_dir = cl_root / "projects" / "ws" / parent_uuid / "subagents"
            sub_dir.mkdir(parents=True)
            for nid in ("subA", "subB"):
                (sub_dir / f"agent-{nid}.jsonl").write_text(
                    json.dumps(
                        {
                            "type": "assistant",
                            "requestId": f"req-{nid}",
                            "message": {
                                "id": f"msg-{nid}",
                                "model": "claude-sonnet-5-5",
                                "usage": {"input_tokens": 50_000, "output_tokens": 10_000},
                            },
                        }
                    )
                    + "\n",
                    encoding="utf-8",
                )

            rates_path = root / "rates.json"
            _write_rates_file(
                rates_path,
                {
                    "claude-opus-5-5": {"input_cost_per_token": 10e-6, "output_cost_per_token": 50e-6},
                    "claude-sonnet-5-5": {"input_cost_per_token": 2e-6, "output_cost_per_token": 10e-6},
                },
            )
            rt = RateTable(rates_path, override_paths=[])
            ui = UsageIndex(root / "no-usage.json")
            flows = discover_t3_flows(
                db_path=db_path,
                env_id="env-1",
                rate_table=rt,
                usage_index=ui,
                brain_roots=[],
                grok_sessions_root=root / "no-g",
                claude_root=cl_root,
                now_ts=1795946400.0,
            )
            by_id = {a["id"]: a for a in flows[0]["agents"]}
            for sid in ("subA", "subB"):
                aid = f"node:provider:claudeAgent:native-item:task%3A{sid}"
                self.assertFalse(by_id[aid].get("usageDeduped", False))
                self.assertEqual(by_id[aid]["tokens"], {"in": 50_000, "cache": 0, "out": 10_000})
                self.assertAlmostEqual(by_id[aid]["costUsd"] or 0.0, 0.2, places=4)

            reg = BoardRegistry(
                {
                    "committee_dir": root / "no-c",
                    "orchestrate_dir": root / "no-o",
                    "sessions_ledger": root / "no-l",
                    "grok_sessions_root": root / "no-g",
                    "codex_db": root / "no-cx",
                    "claude_root": cl_root,
                    "dropin_dir": root / "no-d",
                    "brain_roots": [],
                    "statev2_db": db_path,
                    "env_id": "env-1",
                    "rates_path": rates_path,
                    "usage_cache_path": root / "no-usage.json",
                },
                cache_ttl_s=60.0,
            )
            reg.rate_table = rt
            reg.list_flows(force=True)
            # Single T3 flow directly in stats -> both subA ($0.20) & subB ($0.20) count, dupRows == 0
            st_flow = reg.get_stats(scope="flow", flow_id="t3:root-1")
            self.assertAlmostEqual(st_flow["costUsd"] or 0.0, 0.4, places=4)
            self.assertEqual(st_flow["dupRows"], 0)
            # Across both adapters end-to-end, cross-adapter dedup still yields $0.40 total
            st_all = reg.get_stats(scope="all")
            self.assertAlmostEqual(st_all["costUsd"] or 0.0, 0.4, places=4)

            # And a node:* continuation row WITHOUT session/resume IDs and identical tokens/cost still deduplicates in stats!
            synth_flow = {
                "id": "t3:synth",
                "title": "Synth",
                "harness": "t3",
                "startedAt": "2026-11-29T10:00:00Z",
                "updatedAt": "2026-11-29T10:05:00Z",
                "agents": [
                    {
                        "id": "worker-1",
                        "role": "worker",
                        "lab": "anthropic",
                        "model": "claude-opus-5-5",
                        "state": "done",
                        "startedAt": "2026-11-29T10:00:00Z",
                        "endedAt": "2026-11-29T10:02:00Z",
                        "tokens": {"in": 1000, "cache": 0, "out": 100},
                        "costUsd": 0.5,
                        "links": [{"kind": "thread", "id": "t-1"}],
                    },
                    {
                        "id": "node:cont-no-sid",
                        "role": "worker",
                        "lab": "anthropic",
                        "model": "claude-opus-5-5",
                        "state": "done",
                        "startedAt": "2026-11-29T10:02:00Z",
                        "endedAt": "2026-11-29T10:04:00Z",
                        "tokens": {"in": 1000, "cache": 0, "out": 100},
                        "costUsd": 0.5,
                        "links": [{"kind": "thread", "id": "t-1"}],
                    },
                ],
                "outputs": [],
                "links": [],
            }
            reg._cached_flows = [synth_flow]
            reg._flow_by_id = {"t3:synth": synth_flow}
            st_synth = reg.get_stats(scope="all")
            self.assertAlmostEqual(st_synth["costUsd"] or 0.0, 0.5, places=4)
            self.assertEqual(st_synth["dupRows"], 1)

    def test_malformed_token_counters_skipped_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cl_root = root / ".claude"
            bad_jsonl = cl_root / "projects" / "ws" / "88888888-8888-4888-8888-888888888888.jsonl"
            bad_jsonl.parent.mkdir(parents=True)
            rows = [
                {
                    "type": "assistant",
                    "requestId": "req-bad",
                    "message": {
                        "id": "msg-bad",
                        "model": "claude-opus-5-5",
                        "usage": {"input_tokens": "bad", "output_tokens": 10},
                        "content": [{"type": "tool_use", "id": "tu-1", "name": "Read"}],
                    },
                },
                {
                    "type": "assistant",
                    "requestId": "req-good",
                    "message": {
                        "id": "msg-good",
                        "model": "claude-opus-5-5",
                        "usage": {"input_tokens": 500, "output_tokens": 25},
                        "content": [{"type": "tool_use", "id": "tu-2", "name": "Grep"}],
                    },
                },
            ]
            bad_jsonl.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

            parsed = parse_claude_jsonl_usage(bad_jsonl)
            self.assertIsNotNone(parsed)
            assert parsed is not None
            self.assertEqual(parsed["in"], 500)
            self.assertEqual(parsed["out"], 25)
            self.assertEqual(dict(parsed["trace"]), {"Read": 1, "Grep": 1})

            # Malformed provider_turns row in SQLite must not crash discover_t3_flows
            db_path = root / "statev2.sqlite"
            _create_t3_db(db_path)
            con = sqlite3.connect(str(db_path))
            con.execute(
                """
                CREATE TABLE orchestration_v2_projection_provider_turns (
                    provider_turn_id TEXT PRIMARY KEY,
                    provider_thread_id TEXT,
                    thread_id TEXT,
                    payload_json TEXT NOT NULL
                )
                """
            )
            con.execute("INSERT INTO projection_projects VALUES ('p1', 'proj', ?)", (str(root),))
            con.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('root-t', 'p1', 'Root', 'claudeAgent', 'inst-1', 'pt-r', '2026-11-29T10:00:00Z', '2026-11-29T10:05:00Z', NULL, NULL, ?)",
                (json.dumps({"model": "claude-opus-5-5"}),),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_subagents VALUES ('sub-1', 'root-t', 'r1', 'n1', 'claudeAgent', 'claudeAgent', 'inst-1', 'pt-s', 'child-t', 'delegate_task', 'completed', '2026-11-29T10:01:00Z', '2026-11-29T10:03:00Z', '2026-11-29T10:03:00Z', ?)",
                (json.dumps({"title": "Child", "role": "worker", "model": "claude"}),),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_provider_turns VALUES ('turn-bad', 'pt-s', 'child-t', ?)",
                (json.dumps({"model": "claude-opus-5-5", "turnTokenUsage": {"inputTokens": "bad", "outputTokens": 1}}),),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_provider_turns VALUES ('turn-good', 'pt-s', 'child-t', ?)",
                (json.dumps({"model": "claude-opus-5-5", "turnTokenUsage": {"inputTokens": 1000, "outputTokens": 50}}),),
            )
            con.commit()
            con.close()

            flows = discover_t3_flows(
                db_path=db_path,
                env_id="env-1",
                rate_table=RateTable(root / "no-rates.json", override_paths=[]),
                usage_index=UsageIndex(root / "no-usage.json"),
                brain_roots=[],
                grok_sessions_root=root / "no-g",
                claude_root=root / "no-cl",
                now_ts=1795946400.0,
            )
            self.assertEqual(len(flows), 1)
            by_id = {a["id"]: a for a in flows[0]["agents"]}
            self.assertEqual(by_id["child-t"]["tokens"], {"in": 1000, "cache": 0, "out": 50})

            # Malformed tail entry in cli_subagents subagent JSONL must not crash discover_cli_flows
            sub_dir = cl_root / "projects" / "ws" / "88888888-8888-4888-8888-888888888888" / "subagents"
            sub_dir.mkdir(parents=True)
            (sub_dir / "agent-badtail.jsonl").write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "id": "m1",
                            "model": "claude-opus-5-5",
                            "usage": {"input_tokens": "bad", "output_tokens": 5},
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            cli_flows = discover_cli_flows(
                grok_sessions_root=root / "no-g",
                codex_db_path=root / "no-cx",
                claude_root=cl_root,
                dropin_dir=root / "no-d",
                rate_table=RateTable(root / "no-rates.json", override_paths=[]),
                usage_index=UsageIndex(root / "no-usage.json"),
                now_ts=1795946400.0,
            )
            self.assertTrue(any(f["id"] == "claude-subagents:88888888-8888-4888-8888-888888888888" for f in cli_flows))

    def test_warm_cache_invalidates_when_claude_jsonl_created_later(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cl_root = root / ".claude"
            proj_ws = cl_root / "projects" / "ws"
            proj_ws.mkdir(parents=True)

            rates_path = root / "rates.json"
            _write_rates_file(
                rates_path,
                {
                    "claude-opus-5-5": {"input_cost_per_token": 10e-6, "output_cost_per_token": 50e-6},
                },
            )
            rt = RateTable(rates_path, override_paths=[])
            ui = UsageIndex(root / "no-usage.json")

            # 1. harness_runs committee warm cache invalidates when JSONL is created after first scan
            c_dir = root / "committee"
            c_run = c_dir / "c-late-jsonl"
            c_run.mkdir(parents=True)
            comm_uuid = "99999999-9999-4999-8999-999999999999"
            (c_run / "committee.resolved.json").write_text(
                json.dumps(
                    {
                        "workspace": str(root),
                        "members": [{"id": "committee-1", "seat": 1, "model": "claude-opus-5-5", "route": {"cli": "claude"}}],
                    }
                ),
                encoding="utf-8",
            )
            (c_run / "committee-1.md").write_text("brief\n", encoding="utf-8")
            (c_run / "committee-1.out.json").write_text(
                json.dumps({"status": "success", "session_id": comm_uuid, "response": "**APPROVE**"}),
                encoding="utf-8",
            )

            f1 = discover_harness_runs(
                committee_dir=c_dir,
                orchestrate_dir=root / "no-o",
                sessions_ledger=root / "no-l",
                grok_sessions_root=root / "no-g",
                claude_root=cl_root,
                brain_roots=[],
                rate_table=rt,
                usage_index=ui,
                now_ts=None,
            )
            self.assertIsNone(f1[0]["agents"][0]["tokens"])

            (proj_ws / f"{comm_uuid}.jsonl").write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "requestId": "req-c",
                        "message": {
                            "id": "msg-c",
                            "model": "claude-opus-5-5",
                            "usage": {"input_tokens": 100_000, "output_tokens": 10_000},
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            f2 = discover_harness_runs(
                committee_dir=c_dir,
                orchestrate_dir=root / "no-o",
                sessions_ledger=root / "no-l",
                grok_sessions_root=root / "no-g",
                claude_root=cl_root,
                brain_roots=[],
                rate_table=rt,
                usage_index=ui,
                now_ts=None,
            )
            self.assertEqual(f2[0]["agents"][0]["tokens"], {"in": 100_000, "cache": 0, "out": 10_000})
            self.assertAlmostEqual(f2[0]["agents"][0]["costUsd"] or 0.0, 1.5, places=4)

            # 2. discover_t3_flows + discover_active_threads warm caches invalidate when live JSONL appears
            db_path = root / "statev2.sqlite"
            _create_t3_db(db_path)
            con = sqlite3.connect(str(db_path))
            con.execute(
                """
                CREATE TABLE orchestration_v2_projection_provider_turns (
                    provider_turn_id TEXT PRIMARY KEY,
                    provider_thread_id TEXT,
                    thread_id TEXT,
                    payload_json TEXT NOT NULL
                )
                """
            )
            t3_uuid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
            now_dt = datetime.now(timezone.utc)
            now_iso = now_dt.isoformat().replace("+00:00", "Z")
            upd_iso = (now_dt + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
            con.execute("INSERT INTO projection_projects VALUES ('p1', 'proj', ?)", (str(root),))
            con.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('live-t', 'p1', 'Live Claude', 'claudeAgent', 'inst-1', 'pt-live', ?, ?, NULL, NULL, ?)",
                (now_iso, upd_iso, json.dumps({"modelSelection": {"model": "claude"}})),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_runs VALUES ('run-live', 'live-t', 'running')"
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt-live', 'live-t', 'claudeAgent', 'claudeAgent', ?, ?)",
                (upd_iso, json.dumps({"nativeThreadRef": {"nativeId": t3_uuid}})),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_provider_turns VALUES ('turn-fb', 'pt-live', 'live-t', ?)",
                (json.dumps({"model": "claude", "turnTokenUsage": {"inputTokens": 100, "outputTokens": 10}}),),
            )
            con.commit()
            con.close()

            t3_1 = discover_t3_flows(
                db_path=db_path,
                env_id="env-1",
                rate_table=rt,
                usage_index=ui,
                brain_roots=[],
                grok_sessions_root=root / "no-g",
                claude_root=cl_root,
                now_ts=None,
            )
            self.assertEqual(t3_1[0]["agents"][0]["tokens"], {"in": 100, "cache": 0, "out": 10})
            act_1 = discover_active_threads(
                db_path=db_path,
                env_id="env-1",
                rate_table=rt,
                usage_index=ui,
                brain_roots=[],
                grok_sessions_root=root / "no-g",
                claude_root=cl_root,
                now_ts=None,
            )
            self.assertEqual(act_1[0]["model"], "claude")

            (proj_ws / f"{t3_uuid}.jsonl").write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "requestId": "req-t3",
                        "message": {
                            "id": "msg-t3",
                            "model": "claude-opus-5-5",
                            "usage": {"input_tokens": 200_000, "output_tokens": 20_000},
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            t3_2 = discover_t3_flows(
                db_path=db_path,
                env_id="env-1",
                rate_table=rt,
                usage_index=ui,
                brain_roots=[],
                grok_sessions_root=root / "no-g",
                claude_root=cl_root,
                now_ts=None,
            )
            self.assertEqual(t3_2[0]["agents"][0]["model"], "claude-opus-5-5")
            self.assertEqual(t3_2[0]["agents"][0]["tokens"], {"in": 200_000, "cache": 0, "out": 20_000})
            self.assertAlmostEqual(t3_2[0]["agents"][0]["costUsd"] or 0.0, 3.0, places=4)

            act_2 = discover_active_threads(
                db_path=db_path,
                env_id="env-1",
                rate_table=rt,
                usage_index=ui,
                brain_roots=[],
                grok_sessions_root=root / "no-g",
                claude_root=cl_root,
                now_ts=None,
            )
            self.assertEqual(act_2[0]["model"], "claude-opus-5-5")

    def test_transcript_request_id_reconcile_tail_1h_writes_and_symlink_containment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cl_root = root / ".claude"
            proj_ws = cl_root / "projects" / "ws"
            sub_dir = proj_ws / "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb" / "subagents"
            sub_dir.mkdir(parents=True)

            # 1. Bare message.id followed by same message.id with requestId (and reverse order) must not double-count
            p_fwd = proj_ws / "fwd.jsonl"
            p_fwd.write_text(
                "\n".join(
                    json.dumps(r)
                    for r in (
                        {
                            "type": "assistant",
                            "message": {
                                "id": "m1",
                                "model": "claude-opus-5-5",
                                "usage": {"input_tokens": 100, "output_tokens": 10},
                            },
                        },
                        {
                            "type": "assistant",
                            "requestId": "r1",
                            "message": {
                                "id": "m1",
                                "model": "claude-opus-5-5",
                                "usage": {"input_tokens": 100, "output_tokens": 25},
                            },
                        },
                    )
                )
                + "\n",
                encoding="utf-8",
            )
            fwd_rec = parse_claude_jsonl_usage(p_fwd)
            assert fwd_rec is not None
            self.assertEqual(fwd_rec["in"], 100)
            self.assertEqual(fwd_rec["out"], 25)

            p_rev = proj_ws / "rev.jsonl"
            p_rev.write_text(
                "\n".join(
                    json.dumps(r)
                    for r in (
                        {
                            "type": "assistant",
                            "requestId": "r1",
                            "message": {
                                "id": "m1",
                                "model": "claude-opus-5-5",
                                "usage": {"input_tokens": 100, "output_tokens": 25},
                            },
                        },
                        {
                            "type": "assistant",
                            "message": {
                                "id": "m1",
                                "model": "claude-opus-5-5",
                                "usage": {"input_tokens": 100, "output_tokens": 10},
                            },
                        },
                    )
                )
                + "\n",
                encoding="utf-8",
            )
            rev_rec = parse_claude_jsonl_usage(p_rev)
            assert rev_rec is not None
            self.assertEqual(rev_rec["in"], 100)
            self.assertEqual(rev_rec["out"], 25)

            # 2. CLI tail fallback with 100% 1-hour cache writes (when resolve_claude_usage yields None)
            sub_1h = sub_dir / "agent-tail1h.jsonl"
            sub_1h.write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "timestamp": "2026-11-29T10:00:00Z",
                        "message": {
                            "id": "m-1h",
                            "model": "claude-opus-5-5",
                            "usage": {
                                "input_tokens": 0,
                                "cache_read_input_tokens": 0,
                                "cache_creation_input_tokens": 100_000,
                                "cache_creation": {
                                    "ephemeral_5m_input_tokens": 0,
                                    "ephemeral_1h_input_tokens": 100_000,
                                },
                                "output_tokens": 0,
                            },
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            rates_path = root / "rates.json"
            _write_rates_file(
                rates_path,
                {
                    "claude-opus-5-5": {
                        "input_cost_per_token": 10e-6,
                        "output_cost_per_token": 50e-6,
                        "cache_creation_input_token_cost": 12.5e-6,
                        "cache_creation_input_token_cost_above_1hr": 20e-6,
                    }
                },
            )
            rt = RateTable(rates_path, override_paths=[])
            ui = UsageIndex(root / "no-usage.json")
            with patch("swarm_board.adapters.cli_subagents.resolve_claude_usage", return_value=(None, None)):
                cli_flows = discover_cli_flows(
                    grok_sessions_root=root / "no-g",
                    codex_db_path=root / "no-cx",
                    claude_root=cl_root,
                    dropin_dir=root / "no-d",
                    rate_table=rt,
                    usage_index=ui,
                    now_ts=1795946400.0,
                )
            cf = next(f for f in cli_flows if f["id"] == "claude-subagents:bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
            sub_a = next(a for a in cf["agents"] if a["id"] == "agent-tail1h")
            # Must use 20e-6 above-1hr rate for full 100k tokens = $2.00 (not $0.00!)
            self.assertAlmostEqual(sub_a["costUsd"] or 0.0, 2.0, places=4)

            # 3. Symlinks pointing outside claude_root must be ignored by get_claude_jsonl_map and _scan_claude_subagent_files
            outside = root / "outside-secret.jsonl"
            outside.write_text("{}\n", encoding="utf-8")
            esc_top = proj_ws / "cccccccc-cccc-4ccc-8ccc-cccccccccccc.jsonl"
            esc_sub = sub_dir / "agent-escape.jsonl"
            esc_top.symlink_to(outside)
            esc_sub.symlink_to(outside)
            cmap = get_claude_jsonl_map(cl_root)
            self.assertNotIn("cccccccc-cccc-4ccc-8ccc-cccccccccccc", cmap)
            self.assertNotIn("agent-escape", cmap)
            scanned = _scan_claude_subagent_files(cl_root / "projects")
            self.assertNotIn(outside.resolve(), [p.resolve() for p in scanned])
            self.assertEqual(len([p for p in scanned if p.name == "agent-escape.jsonl"]), 0)

    def test_cli_team_warm_cache_invalidates_when_member_jsonl_appears(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cl_root = root / ".claude"
            team_cfg = cl_root / "teams" / "team-late" / "config.json"
            team_cfg.parent.mkdir(parents=True)
            proj_ws = cl_root / "projects" / "ws"
            proj_ws.mkdir(parents=True)
            member_uuid = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
            now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            team_cfg.write_text(
                json.dumps(
                    {
                        "name": "team-late",
                        "createdAt": now_iso,
                        "members": [
                            {
                                "agentId": "alpha@team-late",
                                "name": "alpha",
                                "model": "claude-opus-5-5",
                                "sessionId": member_uuid,
                                "joinedAt": now_iso,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            rates_path = root / "rates.json"
            _write_rates_file(
                rates_path,
                {"claude-opus-5-5": {"input_cost_per_token": 10e-6, "output_cost_per_token": 50e-6}},
            )
            rt = RateTable(rates_path, override_paths=[])
            ui = UsageIndex(root / "no-usage.json")

            f1 = discover_cli_flows(
                grok_sessions_root=root / "no-g",
                codex_db_path=root / "no-cx",
                claude_root=cl_root,
                dropin_dir=root / "no-d",
                rate_table=rt,
                usage_index=ui,
                now_ts=None,
            )
            t1 = next(f for f in f1 if f["id"] == "claude-team:team-late")
            self.assertIsNone(t1["agents"][0]["tokens"])

            (proj_ws / f"{member_uuid}.jsonl").write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "requestId": "req-m",
                        "message": {
                            "id": "msg-m",
                            "model": "claude-opus-5-5",
                            "usage": {"input_tokens": 100_000, "output_tokens": 10_000},
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            f2 = discover_cli_flows(
                grok_sessions_root=root / "no-g",
                codex_db_path=root / "no-cx",
                claude_root=cl_root,
                dropin_dir=root / "no-d",
                rate_table=rt,
                usage_index=ui,
                now_ts=None,
            )
            t2 = next(f for f in f2 if f["id"] == "claude-team:team-late")
            self.assertEqual(t2["agents"][0]["tokens"], {"in": 100_000, "cache": 0, "out": 10_000})
            self.assertAlmostEqual(t2["agents"][0]["costUsd"] or 0.0, 1.5, places=4)

    def test_harness_runs_warm_cache_invalidates_without_provider_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cl_root = root / ".claude"
            proj_ws = cl_root / "projects" / "ws"
            proj_ws.mkdir(parents=True)
            rates_path = root / "rates.json"
            _write_rates_file(
                rates_path,
                {"claude-opus-5-5": {"input_cost_per_token": 10e-6, "output_cost_per_token": 50e-6}},
            )
            rt = RateTable(rates_path, override_paths=[])
            ui = UsageIndex(root / "no-usage.json")

            # Sessions ledger cluster with omitted cli & model
            ledger = root / "sessions.jsonl"
            sid1 = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee1"
            sid2 = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee2"
            ledger.write_text(
                "\n".join(
                    [
                        json.dumps({"session_id": sid1, "ts": "2026-11-30T05:00:00Z"}),
                        json.dumps({"session_id": sid2, "ts": "2026-11-30T05:00:30Z"}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            # Committee run with omitted route.cli & model
            c_dir = root / "committee"
            c_run = c_dir / "c-no-meta"
            c_run.mkdir(parents=True)
            sid3 = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee3"
            (c_run / "committee.resolved.json").write_text(
                json.dumps({"workspace": str(root), "members": [{"id": "committee-1", "seat": 1}]}),
                encoding="utf-8",
            )
            (c_run / "committee-1.md").write_text("brief\n", encoding="utf-8")
            (c_run / "committee-1.out.json").write_text(
                json.dumps({"status": "success", "session_id": sid3, "response": "**PASS**"}),
                encoding="utf-8",
            )

            first = discover_harness_runs(
                committee_dir=c_dir,
                orchestrate_dir=root / "no-o",
                sessions_ledger=ledger,
                grok_sessions_root=root / "no-g",
                claude_root=cl_root,
                brain_roots=[],
                rate_table=rt,
                usage_index=ui,
                now_ts=None,
            )
            by_hid = {f["id"]: f for f in first}
            self.assertIsNone(next(f for fid, f in by_hid.items() if fid.startswith("delegate:"))["agents"][0]["tokens"])
            self.assertIsNone(by_hid["committee:c-no-meta"]["agents"][0]["tokens"])

            for sid in (sid1, sid3):
                (proj_ws / f"{sid}.jsonl").write_text(
                    json.dumps(
                        {
                            "type": "assistant",
                            "requestId": f"req-{sid[-1]}",
                            "message": {
                                "id": f"msg-{sid[-1]}",
                                "model": "claude-opus-5-5",
                                "usage": {"input_tokens": 100_000, "output_tokens": 10_000},
                            },
                        }
                    )
                    + "\n",
                    encoding="utf-8",
                )

            second = discover_harness_runs(
                committee_dir=c_dir,
                orchestrate_dir=root / "no-o",
                sessions_ledger=ledger,
                grok_sessions_root=root / "no-g",
                claude_root=cl_root,
                brain_roots=[],
                rate_table=rt,
                usage_index=ui,
                now_ts=None,
            )
            by_hid2 = {f["id"]: f for f in second}
            del_a = next(f for fid, f in by_hid2.items() if fid.startswith("delegate:"))["agents"][0]
            self.assertEqual(del_a["tokens"], {"in": 100_000, "cache": 0, "out": 10_000})
            self.assertAlmostEqual(del_a["costUsd"] or 0.0, 1.5, places=4)
            comm_a = by_hid2["committee:c-no-meta"]["agents"][0]
            self.assertEqual(comm_a["tokens"], {"in": 100_000, "cache": 0, "out": 10_000})
            self.assertAlmostEqual(comm_a["costUsd"] or 0.0, 1.5, places=4)

    def test_parse_claude_jsonl_usage_order_independent_across_permutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = [
                {
                    "type": "assistant",
                    "requestId": "r1",
                    "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 100, "output_tokens": 10}},
                },
                {
                    "type": "assistant",
                    "requestId": "r2",
                    "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 100, "output_tokens": 10}},
                },
                {
                    "type": "assistant",
                    "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 100, "output_tokens": 5}},
                },
            ]
            for idx, perm in enumerate(permutations(rows)):
                p = root / f"perm-{idx}.jsonl"
                p.write_text("\n".join(json.dumps(r) for r in perm) + "\n", encoding="utf-8")
                rec = parse_claude_jsonl_usage(p)
                assert rec is not None
                self.assertEqual(rec["in"], 300, f"perm {idx}")
                self.assertEqual(rec["out"], 25, f"perm {idx}")

            # Single requestId + bare chunk must also stay order-independent and keep max
            single_pair = [
                {
                    "type": "assistant",
                    "requestId": "r1",
                    "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 100, "output_tokens": 10}},
                },
                {
                    "type": "assistant",
                    "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 100, "output_tokens": 25}},
                },
            ]
            for idx, perm in enumerate(permutations(single_pair)):
                p = root / f"single-{idx}.jsonl"
                p.write_text("\n".join(json.dumps(r) for r in perm) + "\n", encoding="utf-8")
                rec = parse_claude_jsonl_usage(p)
                assert rec is not None
                self.assertEqual(rec["in"], 100, f"single perm {idx}")
                self.assertEqual(rec["out"], 25, f"single perm {idx}")

    def test_in_project_symlink_keeps_scanned_attribution_id_and_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cl_root = root / ".claude"
            target_parent = "ffffffff-ffff-4fff-8fff-fffffffffff1"
            link_parent = "ffffffff-ffff-4fff-8fff-fffffffffff2"
            proj_ws = cl_root / "projects" / "ws"
            target_sub_dir = proj_ws / target_parent / "subagents"
            link_sub_dir = proj_ws / link_parent / "subagents"
            target_sub_dir.mkdir(parents=True)
            link_sub_dir.mkdir(parents=True)

            target_file = target_sub_dir / "agent-target.jsonl"
            target_file.write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "requestId": "req-t",
                        "message": {
                            "id": "msg-t",
                            "model": "claude-opus-5-5",
                            "usage": {"input_tokens": 100_000, "output_tokens": 10_000},
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            alias_link = link_sub_dir / "agent-alias.jsonl"
            alias_link.symlink_to(target_file)

            rates_path = root / "rates.json"
            _write_rates_file(
                rates_path,
                {"claude-opus-5-5": {"input_cost_per_token": 10e-6, "output_cost_per_token": 50e-6}},
            )
            rt = RateTable(rates_path, override_paths=[])
            ui = UsageIndex(root / "no-usage.json")
            cli_flows = discover_cli_flows(
                grok_sessions_root=root / "no-g",
                codex_db_path=root / "no-cx",
                claude_root=cl_root,
                dropin_dir=root / "no-d",
                rate_table=rt,
                usage_index=ui,
                now_ts=1795946400.0,
            )
            by_fid = {f["id"]: f for f in cli_flows}
            self.assertIn(f"claude-subagents:{target_parent}", by_fid)
            self.assertIn(f"claude-subagents:{link_parent}", by_fid)

            link_agents = {a["id"]: a for a in by_fid[f"claude-subagents:{link_parent}"]["agents"]}
            self.assertIn("agent-alias", link_agents)
            self.assertNotIn("agent-target", link_agents)
            self.assertEqual(link_agents["agent-alias"]["tokens"], {"in": 100_000, "cache": 0, "out": 10_000})
            self.assertAlmostEqual(link_agents["agent-alias"]["costUsd"] or 0.0, 1.5, places=4)

    def test_parse_claude_jsonl_usage_tie_breaks_deterministically_on_breakdown_and_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            row_uncached = {
                "type": "assistant",
                "requestId": "req-tie",
                "message": {
                    "id": "msg-tie",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 100, "cache_read_input_tokens": 0, "output_tokens": 10},
                },
            }
            row_cached = {
                "type": "assistant",
                "requestId": "req-tie",
                "message": {
                    "id": "msg-tie",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 10},
                },
            }
            fwd = root / "tie-fwd.jsonl"
            rev = root / "tie-rev.jsonl"
            fwd.write_text(json.dumps(row_uncached) + "\n" + json.dumps(row_cached) + "\n", encoding="utf-8")
            rev.write_text(json.dumps(row_cached) + "\n" + json.dumps(row_uncached) + "\n", encoding="utf-8")
            rec_f = parse_claude_jsonl_usage(fwd)
            rec_r = parse_claude_jsonl_usage(rev)
            assert rec_f is not None and rec_r is not None
            self.assertEqual(
                (rec_f["in"], rec_f["cacheRead"], rec_f["cacheWrite"], rec_f["out"], rec_f["model"]),
                (rec_r["in"], rec_r["cacheRead"], rec_r["cacheWrite"], rec_r["out"], rec_r["model"]),
            )

            # Also test identical token breakdown differing only in model name
            row_m1 = {
                "type": "assistant",
                "requestId": "req-m",
                "message": {
                    "id": "msg-m",
                    "model": "claude-sonnet-5-5",
                    "usage": {"input_tokens": 50, "cache_read_input_tokens": 20, "output_tokens": 5},
                },
            }
            row_m2 = {
                "type": "assistant",
                "requestId": "req-m",
                "message": {
                    "id": "msg-m",
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 50, "cache_read_input_tokens": 20, "output_tokens": 5},
                },
            }
            mf = root / "mod-fwd.jsonl"
            mr = root / "mod-rev.jsonl"
            mf.write_text(json.dumps(row_m1) + "\n" + json.dumps(row_m2) + "\n", encoding="utf-8")
            mr.write_text(json.dumps(row_m2) + "\n" + json.dumps(row_m1) + "\n", encoding="utf-8")
            self.assertEqual(parse_claude_jsonl_usage(mf)["model"], parse_claude_jsonl_usage(mr)["model"])

            # 3-row 6-permutation associativity test: winning out=20 row lacks model while 2 smaller rows disagree on model
            three_req_rows = [
                {
                    "type": "assistant",
                    "requestId": "req-3",
                    "message": {
                        "id": "msg-3",
                        "usage": {"input_tokens": 100, "cache_read_input_tokens": 0, "output_tokens": 20},
                    },
                },
                {
                    "type": "assistant",
                    "requestId": "req-3",
                    "message": {
                        "id": "msg-3",
                        "model": "claude-opus-5-5",
                        "usage": {"input_tokens": 100, "cache_read_input_tokens": 0, "output_tokens": 10},
                    },
                },
                {
                    "type": "assistant",
                    "requestId": "req-3",
                    "message": {
                        "id": "msg-3",
                        "model": "claude-sonnet-5-5",
                        "usage": {"input_tokens": 100, "cache_read_input_tokens": 0, "output_tokens": 10},
                    },
                },
            ]
            seen_results: set[tuple[object, ...]] = set()
            for idx, perm in enumerate(permutations(three_req_rows)):
                p = root / f"assoc3-{idx}.jsonl"
                p.write_text("\n".join(json.dumps(r) for r in perm) + "\n", encoding="utf-8")
                rec = parse_claude_jsonl_usage(p)
                assert rec is not None
                sig = (rec["in"], rec["cacheRead"], rec["cacheWrite"], rec["out"], rec["model"])
                self.assertEqual(rec["out"], 20, f"assoc3 perm {idx}")
                seen_results.add(sig)
            self.assertEqual(len(seen_results), 1, f"Permutations disagreed: {seen_results}")

            # 3-row mix with bare Row A + 2 rows sharing requestId="req-3" across all 6 permutations
            bare_mix_rows = [
                {
                    "type": "assistant",
                    "message": {
                        "id": "msg-3b",
                        "usage": {"input_tokens": 100, "cache_read_input_tokens": 0, "output_tokens": 20},
                    },
                },
                {
                    "type": "assistant",
                    "requestId": "req-3b",
                    "message": {
                        "id": "msg-3b",
                        "model": "claude-opus-5-5",
                        "usage": {"input_tokens": 100, "cache_read_input_tokens": 0, "output_tokens": 10},
                    },
                },
                {
                    "type": "assistant",
                    "requestId": "req-3b",
                    "message": {
                        "id": "msg-3b",
                        "model": "claude-sonnet-5-5",
                        "usage": {"input_tokens": 100, "cache_read_input_tokens": 0, "output_tokens": 10},
                    },
                },
            ]
            seen_bare_results: set[tuple[object, ...]] = set()
            for idx, perm in enumerate(permutations(bare_mix_rows)):
                p = root / f"bare3-{idx}.jsonl"
                p.write_text("\n".join(json.dumps(r) for r in perm) + "\n", encoding="utf-8")
                rec = parse_claude_jsonl_usage(p)
                assert rec is not None
                sig = (rec["in"], rec["cacheRead"], rec["cacheWrite"], rec["out"], rec["model"])
                self.assertEqual(rec["out"], 20, f"bare3 perm {idx}")
                seen_bare_results.add(sig)
            self.assertEqual(len(seen_bare_results), 1, f"Bare permutations disagreed: {seen_bare_results}")

    def test_cli_subagents_warm_cache_invalidates_when_sibling_parent_edited_across_projects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cl_root = root / ".claude"
            shared_uuid = "12121212-1212-4121-8121-121212121212"
            proj_a = cl_root / "projects" / "proj-a"
            proj_b = cl_root / "projects" / "proj-b"
            sub_dir = proj_a / shared_uuid / "subagents"
            sub_dir.mkdir(parents=True)
            proj_b.mkdir(parents=True)

            (sub_dir / "agent-s1.jsonl").write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "timestamp": "2026-11-30T05:00:00Z",
                        "requestId": "req-s",
                        "message": {"id": "msg-s", "model": "claude-opus-5-5", "usage": {"input_tokens": 10, "output_tokens": 1}},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            parent_a = proj_a / f"{shared_uuid}.jsonl"
            parent_a.write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "requestId": "req-pa",
                        "message": {"id": "msg-pa", "model": "claude-opus-5-5", "usage": {"input_tokens": 100, "output_tokens": 10}},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            parent_b = proj_b / f"{shared_uuid}.jsonl"
            parent_b.write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "requestId": "req-pb",
                        "message": {"id": "msg-pb", "model": "claude-opus-5-5", "usage": {"input_tokens": 500, "output_tokens": 10}},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            # Ensure proj-b has strictly newer mtime so global claude_map selects proj-b while proj-a prefers sibling
            os.utime(parent_a, (1_700_000_000, 1_700_000_000))
            os.utime(parent_b, (1_700_000_500, 1_700_000_500))

            rates_path = root / "rates.json"
            _write_rates_file(
                rates_path,
                {"claude-opus-5-5": {"input_cost_per_token": 10e-6, "output_cost_per_token": 50e-6}},
            )
            rt = RateTable(rates_path, override_paths=[])
            ui = UsageIndex(root / "no-usage.json")

            f1 = discover_cli_flows(
                grok_sessions_root=root / "no-g",
                codex_db_path=root / "no-cx",
                claude_root=cl_root,
                dropin_dir=root / "no-d",
                rate_table=rt,
                usage_index=ui,
                now_ts=None,
            )
            cf1 = next(f for f in f1 if f["id"] == f"claude-subagents:{shared_uuid}")
            root1 = next(a for a in cf1["agents"] if a["id"] == shared_uuid)
            self.assertEqual(root1["tokens"], {"in": 100, "cache": 0, "out": 10})

            # Edit preferred sibling parent_a while keeping its mtime still older than parent_b!
            parent_a.write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "requestId": "req-pa2",
                        "message": {"id": "msg-pa2", "model": "claude-opus-5-5", "usage": {"input_tokens": 1000, "output_tokens": 10}},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            os.utime(parent_a, (1_700_000_100, 1_700_000_100))

            f2 = discover_cli_flows(
                grok_sessions_root=root / "no-g",
                codex_db_path=root / "no-cx",
                claude_root=cl_root,
                dropin_dir=root / "no-d",
                rate_table=rt,
                usage_index=ui,
                now_ts=None,
            )
            cf2 = next(f for f in f2 if f["id"] == f"claude-subagents:{shared_uuid}")
            root2 = next(a for a in cf2["agents"] if a["id"] == shared_uuid)
            self.assertEqual(root2["tokens"], {"in": 1000, "cache": 0, "out": 10})

    def test_t3_provider_turns_and_usage_index_equal_weight_model_tie_order_invariant(self) -> None:
        """Equal-weight model ties in provider_turns fallback and UsageIndex must be row-order independent."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rates_path = root / "rates.json"
            _write_rates_file(
                rates_path,
                {
                    "claude-opus-5-5": {"input_cost_per_token": 15e-6, "output_cost_per_token": 75e-6},
                    "claude-sonnet-5-5": {"input_cost_per_token": 3e-6, "output_cost_per_token": 15e-6},
                },
            )
            rt = RateTable(rates_path, override_paths=[])

            # Part A: T3 SQLite provider_turns fallback (equal weights in opposite insertion orders)
            turn_models_orders = (
                ("opus_first", ["claude-opus-5-5", "claude-sonnet-5-5"]),
                ("sonnet_first", ["claude-sonnet-5-5", "claude-opus-5-5"]),
            )
            t3_results: list[tuple[str | None, float | None]] = []
            for label, model_order in turn_models_orders:
                db_path = root / f"statev2-{label}.sqlite"
                _create_t3_db(db_path)
                con = sqlite3.connect(str(db_path))
                con.execute(
                    """
                    CREATE TABLE orchestration_v2_projection_provider_turns (
                        provider_turn_id TEXT PRIMARY KEY,
                        provider_thread_id TEXT,
                        thread_id TEXT,
                        payload_json TEXT NOT NULL
                    )
                    """
                )
                con.execute("INSERT INTO projection_projects VALUES ('p1', 'proj', ?)", (str(root),))
                con.execute(
                    "INSERT INTO orchestration_v2_projection_threads VALUES ('root-t', 'p1', 'Root', 'claudeAgent', 'inst-1', 'pt-r', '2026-11-29T10:00:00Z', '2026-11-29T10:05:00Z', NULL, NULL, ?)",
                    (json.dumps({"model": "claude-opus-5-5"}),),
                )
                con.execute(
                    "INSERT INTO orchestration_v2_projection_subagents VALUES ('sub-1', 'root-t', 'r1', 'n1', 'claudeAgent', 'claudeAgent', 'inst-1', 'pt-s', 'child-t', 'delegate_task', 'completed', '2026-11-29T10:01:00Z', '2026-11-29T10:03:00Z', '2026-11-29T10:03:00Z', ?)",
                    (json.dumps({"title": "Child", "role": "worker", "model": "claude"}),),
                )
                for idx, m_name in enumerate(model_order):
                    con.execute(
                        "INSERT INTO orchestration_v2_projection_provider_turns VALUES (?, 'pt-s', 'child-t', ?)",
                        (
                            f"turn-{idx}",
                            json.dumps(
                                {
                                    "model": m_name,
                                    "turnTokenUsage": {
                                        "inputTokens": 1000,
                                        "cachedInputTokens": 0,
                                        "cacheCreationTokens": 0,
                                        "outputTokens": 100,
                                    },
                                }
                            ),
                        ),
                    )
                con.commit()
                con.close()

                flows = discover_t3_flows(
                    db_path=db_path,
                    env_id="env-1",
                    rate_table=rt,
                    usage_index=UsageIndex(root / "no-usage.json"),
                    brain_roots=[],
                    grok_sessions_root=root / "no-g",
                    claude_root=root / "no-cl",
                    now_ts=1795946400.0,
                )
                self.assertEqual(len(flows), 1)
                child = next(a for a in flows[0]["agents"] if a["id"] == "child-t")
                t3_results.append((child.get("model"), child.get("costUsd")))

            self.assertEqual(t3_results[0], t3_results[1])
            self.assertEqual(t3_results[0][0], "claude-sonnet-5-5")
            # Total tokens = 2000 in + 200 out at claude-sonnet-5-5 rates -> 0.006 + 0.003 = 0.009
            self.assertAlmostEqual(float(t3_results[0][1]), 0.009, places=6)

            # Part B: UsageIndex + streaming parser (models before files AND models after files)
            sid = "99999999-9999-4999-8999-999999999999"
            models_list = ["claude-opus-5-5", "claude-sonnet-5-5"]
            row_opus = ["2026-11-29T10:00:00Z", 0, 0, 100, 0, 0, 10]
            row_sonnet = ["2026-11-29T10:00:00Z", 1, 0, 100, 0, 0, 10]
            resolved_models: list[str | None] = []
            for r_label, r_rows in (("opus_first", [row_opus, row_sonnet]), ("sonnet_first", [row_sonnet, row_opus])):
                file_obj = {f"/tmp/{sid}.jsonl": {"r": r_rows}}
                head_path = root / f"usage-head-{r_label}.json"
                head_path.write_text(json.dumps({"models": models_list, "files": file_obj}), encoding="utf-8")
                ui_rec = UsageIndex(head_path).get(sid)
                assert ui_rec is not None
                resolved_models.append(ui_rec["model"])
                sp_head = _parse_usage_file_streaming(head_path)
                assert sp_head is not None
                resolved_models.append(sp_head[sid][6])

                tail_path = root / f"usage-tail-{r_label}.json"
                tail_path.write_text(json.dumps({"files": file_obj, "models": models_list}), encoding="utf-8")
                sp_tail = _parse_usage_file_streaming(tail_path)
                assert sp_tail is not None
                resolved_models.append(sp_tail[sid][6])

            self.assertEqual(set(resolved_models), {"claude-sonnet-5-5"})

    def test_usage_index_streaming_chunked_models_and_duplicate_sid_layout_invariant(self) -> None:
        """UsageIndex must resolve identical models across >128 KiB streaming chunk boundaries, layouts, and duplicate sids."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
            sid2 = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"
            models_list = ["claude-opus-5-5", "claude-sonnet-5-5", ""]
            row_opus = ["2026-11-29T10:00:00Z", 0, 0, 100, 0, 0, 10]
            row_sonnet = ["2026-11-29T10:00:00Z", 1, 0, 100, 0, 0, 10]
            row_empty_m = ["2026-11-29T10:00:00Z", 2, 0, 500, 0, 0, 50]
            row_invalid_m = ["2026-11-29T10:00:00Z", 99, 0, 500, 0, 0, 50]

            big_pad_str = "x" * 145_000
            decoy_obj = {"models": ["claude-haiku-5-5"], "blob": big_pad_str}

            for r_label, r_rows in (("opus_first", [row_opus, row_sonnet]), ("sonnet_first", [row_sonnet, row_opus])):
                files_single = {f"/tmp/{sid}.jsonl": {"r": r_rows}}
                # 1a. >128 KiB string padding separating head "models" from "files"
                p_head_str = root / f"stream-head-str-{r_label}.json"
                p_head_str.write_text(
                    json.dumps({"models": models_list, "pad": big_pad_str, "files": files_single}),
                    encoding="utf-8",
                )
                self.assertGreaterEqual(p_head_str.stat().st_size, 131_072)
                rec = UsageIndex(p_head_str).get(sid)
                assert rec is not None
                self.assertEqual(rec["model"], "claude-sonnet-5-5")

                # 1b. >128 KiB nested decoy object between head "models" and "files"
                p_head_decoy = root / f"stream-head-decoy-{r_label}.json"
                p_head_decoy.write_text(
                    json.dumps({"models": models_list, "decoy": decoy_obj, "files": files_single}),
                    encoding="utf-8",
                )
                self.assertGreaterEqual(p_head_decoy.stat().st_size, 131_072)
                rec = UsageIndex(p_head_decoy).get(sid)
                assert rec is not None
                self.assertEqual(rec["model"], "claude-sonnet-5-5")

                # 2. >128 KiB decoy padding separating "files" from trailing top-level "models"
                p_tail_decoy = root / f"stream-tail-decoy-{r_label}.json"
                p_tail_decoy.write_text(
                    json.dumps({"files": files_single, "decoy": decoy_obj, "models": models_list}),
                    encoding="utf-8",
                )
                self.assertGreaterEqual(p_tail_decoy.stat().st_size, 131_072)
                rec = UsageIndex(p_tail_decoy).get(sid)
                assert rec is not None
                self.assertEqual(rec["model"], "claude-sonnet-5-5")

                # 3. Duplicate session ID across two file entries: entry 1 unresolved/empty idx, entry 2 tied
                for bad_label, bad_row in (("invalid99", row_invalid_m), ("emptyidx2", row_empty_m)):
                    dup_files = {
                        f"/tmp/a/{sid}.jsonl": {"r": [bad_row]},
                        f"/tmp/b/{sid}.jsonl": {"r": r_rows},
                    }
                    # Small non-streaming (<128 KiB)
                    p_small = root / f"dup-small-{bad_label}-{r_label}.json"
                    p_small.write_text(json.dumps({"models": models_list, "files": dup_files}), encoding="utf-8")
                    self.assertLess(p_small.stat().st_size, 131_072)
                    rec_s = UsageIndex(p_small).get(sid)
                    assert rec_s is not None
                    self.assertEqual(rec_s["model"], "claude-sonnet-5-5")

                    # Streaming >128 KiB models-first
                    p_dup_head = root / f"dup-head-{bad_label}-{r_label}.json"
                    p_dup_head.write_text(
                        json.dumps({"models": models_list, "decoy": decoy_obj, "files": dup_files}),
                        encoding="utf-8",
                    )
                    self.assertGreaterEqual(p_dup_head.stat().st_size, 131_072)
                    rec_h = UsageIndex(p_dup_head).get(sid)
                    assert rec_h is not None
                    self.assertEqual(rec_h["model"], "claude-sonnet-5-5")

                    # Streaming >128 KiB models-last
                    p_dup_tail = root / f"dup-tail-{bad_label}-{r_label}.json"
                    p_dup_tail.write_text(
                        json.dumps({"files": dup_files, "decoy": decoy_obj, "models": models_list}),
                        encoding="utf-8",
                    )
                    self.assertGreaterEqual(p_dup_tail.stat().st_size, 131_072)
                    rec_t = UsageIndex(p_dup_tail).get(sid)
                    assert rec_t is not None
                    self.assertEqual(rec_t["model"], "claude-sonnet-5-5")

            # 4. Single entry combining high-weight invalid index 99 with lower-weight valid index 0 -> opus
            valid_fallback_files = {
                f"/tmp/{sid2}.jsonl": {"r": [row_invalid_m, row_opus]},
            }
            for lay_name, payload in (
                ("head", {"models": models_list, "decoy": decoy_obj, "files": valid_fallback_files}),
                ("tail", {"files": valid_fallback_files, "decoy": decoy_obj, "models": models_list}),
            ):
                p_fb = root / f"stream-fallback-{lay_name}.json"
                p_fb.write_text(json.dumps(payload), encoding="utf-8")
                self.assertGreaterEqual(p_fb.stat().st_size, 131_072)
                rec_fb = UsageIndex(p_fb).get(sid2)
                assert rec_fb is not None
                self.assertEqual(rec_fb["model"], "claude-opus-5-5")

            # 5. Escaped top-level keys ("m\u006fdels" and "f\u0069les") in small & >140 KiB head/tail fixtures
            files_esc_json = json.dumps({f"/tmp/{sid}.jsonl": {"r": [row_opus, row_sonnet]}})
            models_esc_json = json.dumps(models_list)
            for size_label, pad_part in (("small", ""), ("padded", f', "pad": {json.dumps(big_pad_str)}')):
                for layout_name, raw_text in (
                    (
                        "head_escaped_models",
                        f'{{"m\\u006fdels": {models_esc_json}{pad_part}, "f\\u0069les": {files_esc_json}}}',
                    ),
                    (
                        "tail_escaped_models",
                        f'{{"f\\u0069les": {files_esc_json}{pad_part}, "m\\u006fdels": {models_esc_json}}}',
                    ),
                ):
                    p_esc = root / f"esc-{size_label}-{layout_name}.json"
                    p_esc.write_text(raw_text, encoding="utf-8")
                    if size_label == "padded":
                        self.assertGreaterEqual(p_esc.stat().st_size, 143_360)
                    sp_esc = _parse_usage_file_streaming(p_esc)
                    assert sp_esc is not None
                    self.assertEqual(sp_esc[sid][6], "claude-sonnet-5-5")
                    ui_esc = UsageIndex(p_esc).get(sid)
                    assert ui_esc is not None
                    self.assertEqual(ui_esc["model"], "claude-sonnet-5-5")

            # 6. Top-level "models" array itself split directly across the 65,536-byte chunk boundary
            models_arr_str = json.dumps(models_list)
            head_prefix_base = '{"pad": "'
            # Position '"models": ' + models_arr_str so '[' is before byte 65_536 and ']' is after byte 65_536.
            head_marker = '", "models": '
            head_pad_len = 65_520 - len(head_prefix_base) - len(head_marker)
            head_before_arr = head_prefix_base + ("p" * head_pad_len) + head_marker
            self.assertLess(len(head_before_arr), 65_536)
            self.assertGreater(len(head_before_arr) + len(models_arr_str), 65_536)
            p_split_head = root / "split-models-head.json"
            p_split_head.write_text(
                f'{head_before_arr}{models_arr_str}, "files": {files_esc_json}, "tailpad": {json.dumps("z" * 80_000)}}}',
                encoding="utf-8",
            )
            self.assertGreaterEqual(p_split_head.stat().st_size, 143_360)
            sp_split_head = _parse_usage_file_streaming(p_split_head)
            assert sp_split_head is not None
            self.assertEqual(sp_split_head[sid][6], "claude-sonnet-5-5")
            ui_split_head = UsageIndex(p_split_head).get(sid)
            assert ui_split_head is not None
            self.assertEqual(ui_split_head["model"], "claude-sonnet-5-5")

            tail_prefix_base = f'{{"files": {files_esc_json}, "pad": "'
            tail_marker = '", "models": '
            tail_pad_len = 65_520 - len(tail_prefix_base) - len(tail_marker)
            tail_before_arr = tail_prefix_base + ("p" * tail_pad_len) + tail_marker
            self.assertLess(len(tail_before_arr), 65_536)
            self.assertGreater(len(tail_before_arr) + len(models_arr_str), 65_536)
            p_split_tail = root / "split-models-tail.json"
            p_split_tail.write_text(
                f'{tail_before_arr}{models_arr_str}, "tailpad": {json.dumps("z" * 80_000)}}}',
                encoding="utf-8",
            )
            self.assertGreaterEqual(p_split_tail.stat().st_size, 143_360)
            sp_split_tail = _parse_usage_file_streaming(p_split_tail)
            assert sp_split_tail is not None
            self.assertEqual(sp_split_tail[sid][6], "claude-sonnet-5-5")
            ui_split_tail = UsageIndex(p_split_tail).get(sid)
            assert ui_split_tail is not None
            self.assertEqual(ui_split_tail["model"], "claude-sonnet-5-5")

            # 7. Duplicate top-level "models" and "files" keys parity (small <128 KiB vs padded >140 KiB)
            opus_only_json = json.dumps(["claude-opus-5-5"])
            sonnet_only_json = json.dumps(["claude-sonnet-5-5"])
            files_m0_json = json.dumps({f"/tmp/{sid}.jsonl": {"r": [row_opus]}})
            for size_label, pad_part in (("small", ""), ("padded", f', "pad": {json.dumps(big_pad_str)}')):
                for case_name, raw_text, expected_model in (
                    (
                        "models_before_files_cleared_by_escaped_null",
                        f'{{"models": {opus_only_json}, "files": {files_m0_json}{pad_part}, "m\\u006fdels": null}}',
                        None,
                    ),
                    (
                        "models_after_files_cleared_by_escaped_null",
                        f'{{"files": {files_m0_json}{pad_part}, "models": {opus_only_json}, "m\\u006fdels": null}}',
                        None,
                    ),
                    (
                        "models_before_files_overridden_by_escaped_array",
                        f'{{"models": {opus_only_json}, "files": {files_m0_json}{pad_part}, "m\\u006fdels": {sonnet_only_json}}}',
                        "claude-sonnet-5-5",
                    ),
                    (
                        "models_after_files_overridden_by_escaped_array",
                        f'{{"files": {files_m0_json}{pad_part}, "models": {opus_only_json}, "m\\u006fdels": {sonnet_only_json}}}',
                        "claude-sonnet-5-5",
                    ),
                    (
                        "files_overridden_by_escaped_array",
                        f'{{"files": null{pad_part}, "f\\u0069les": {files_m0_json}, "models": {sonnet_only_json}}}',
                        "claude-sonnet-5-5",
                    ),
                ):
                    p_dup_k = root / f"dupkey-{size_label}-{case_name}.json"
                    p_dup_k.write_text(raw_text, encoding="utf-8")
                    if size_label == "padded":
                        self.assertGreaterEqual(p_dup_k.stat().st_size, 143_360)
                    sp_dk = _parse_usage_file_streaming(p_dup_k)
                    assert sp_dk is not None
                    self.assertEqual(sp_dk[sid][6], expected_model)
                    ui_dk = UsageIndex(p_dup_k).get(sid)
                    assert ui_dk is not None
                    self.assertEqual(ui_dk["model"], expected_model)

                p_cleared_files = root / f"dupkey-{size_label}-files-cleared-by-escaped-null.json"
                p_cleared_files.write_text(
                    f'{{"files": {files_m0_json}{pad_part}, "models": {sonnet_only_json}, "f\\u0069les": null}}',
                    encoding="utf-8",
                )
                if size_label == "padded":
                    self.assertGreaterEqual(p_cleared_files.stat().st_size, 143_360)
                self.assertEqual(_parse_usage_file_streaming(p_cleared_files), {})
                self.assertIsNone(UsageIndex(p_cleared_files).get(sid))

            # 8. Malformed list-valued sessionId + root override + repeated file paths inside "files"
            row_in_100 = ["2026-11-29T10:00:00Z", 0, 0, 100, 0, 0, 10]
            row_in_7 = ["2026-11-29T10:00:00Z", 0, 0, 7, 0, 0, 1]
            bad_sid_files = {f"/tmp/{sid}.jsonl": {"cs": {"sessionId": ["bad"]}, "r": [row_in_100]}}
            good_sid_files = {f"/tmp/{sid}.jsonl": {"r": [row_in_7]}}
            mixed_sid_files = {
                "/tmp/no-uuid-bad.jsonl": {"cs": {"sessionId": ["bad"]}, "r": [row_in_100]},
                f"/tmp/{sid}.jsonl": {"r": [row_in_7]},
            }
            for size_label, pad_part in (("small", ""), ("padded", f', "pad": {json.dumps(big_pad_str)}')):
                # Root override after earlier malformed files entry
                p_override_bad = root / f"bad-sid-override-{size_label}.json"
                p_override_bad.write_text(
                    f'{{"files": {json.dumps(bad_sid_files)}{pad_part}, "files": {json.dumps(good_sid_files)}, "models": {sonnet_only_json}}}',
                    encoding="utf-8",
                )
                if size_label == "padded":
                    self.assertGreaterEqual(p_override_bad.stat().st_size, 143_360)
                sp_ob = _parse_usage_file_streaming(p_override_bad)
                assert sp_ob is not None
                self.assertEqual(sp_ob[sid][0], 7)
                self.assertEqual(sp_ob[sid][6], "claude-sonnet-5-5")
                ui_ob = UsageIndex(p_override_bad).get(sid)
                assert ui_ob is not None
                self.assertEqual(ui_ob["in"], 7)
                self.assertEqual(ui_ob["model"], "claude-sonnet-5-5")

                # Non-overridden files object with list-valued sessionId beside valid entry
                p_mixed_sid = root / f"mixed-sid-{size_label}.json"
                p_mixed_sid.write_text(
                    f'{{"files": {json.dumps(mixed_sid_files)}{pad_part}, "models": {sonnet_only_json}}}',
                    encoding="utf-8",
                )
                if size_label == "padded":
                    self.assertGreaterEqual(p_mixed_sid.stat().st_size, 143_360)
                sp_ms = _parse_usage_file_streaming(p_mixed_sid)
                assert sp_ms is not None
                self.assertEqual(sp_ms[sid][0], 7)
                ui_ms = UsageIndex(p_mixed_sid).get(sid)
                assert ui_ms is not None
                self.assertEqual(ui_ms["in"], 7)

                # Repeated literal and escaped duplicate path inside "files" (100 overridden by 7)
                first_ent = json.dumps({"r": [row_in_100]})
                second_ent = json.dumps({"r": [row_in_7]})
                for rep_name, dup_inner in (
                    ("literal", f'"/tmp/reuse-{sid}.jsonl": {first_ent}, "/tmp/reuse-{sid}.jsonl": {second_ent}'),
                    ("escaped", f'"/tmp/reuse-{sid}.jsonl": {first_ent}, "/tmp/reu\\u0073e-{sid}.jsonl": {second_ent}'),
                ):
                    p_rep = root / f"repeat-path-{rep_name}-{size_label}.json"
                    p_rep.write_text(
                        f'{{"files": {{{dup_inner}}}{pad_part}, "models": {sonnet_only_json}}}',
                        encoding="utf-8",
                    )
                    if size_label == "padded":
                        self.assertGreaterEqual(p_rep.stat().st_size, 143_360)
                    sp_rep = _parse_usage_file_streaming(p_rep)
                    assert sp_rep is not None
                    self.assertEqual(sp_rep[sid][0], 7)
                    ui_rep = UsageIndex(p_rep).get(sid)
                    assert ui_rep is not None
                    self.assertEqual(ui_rep["in"], 7)

                # Repeated file path cleared by later empty entry
                p_rep_clear = root / f"repeat-path-cleared-{size_label}.json"
                p_rep_clear.write_text(
                    f'{{"files": {{"/tmp/clear-{sid}.jsonl": {first_ent}, "/tmp/clear-{sid}.jsonl": {{"r": []}}}}{pad_part}, "models": {sonnet_only_json}}}',
                    encoding="utf-8",
                )
                if size_label == "padded":
                    self.assertGreaterEqual(p_rep_clear.stat().st_size, 143_360)
                self.assertEqual(_parse_usage_file_streaming(p_rep_clear), {})
                self.assertIsNone(UsageIndex(p_rep_clear).get(sid))

            # 9. Huge integer s = 10**309 (and row[9] = 10**309) + merged finite costs overflowing float (1e308 + 1e308)
            huge_int = 10**309
            row_huge_cost = ["2026-11-29T10:00:00Z", 0, 0, 100, 0, 0, 10, 0, 0, huge_int]
            row_cost_1e308 = ["2026-11-29T10:00:00Z", 0, 0, 10, 0, 0, 1, 0, 0, 1e308]
            row_cost_small = ["2026-11-29T10:00:00Z", 0, 0, 10, 0, 0, 1, 0, 0, 0.01]
            for size_label, pad_part in (("small", ""), ("padded", f', "pad": {json.dumps(big_pad_str)}')):
                # Overwritten repeated path where first entry has s = 10**309 and row[9] = 10**309
                first_huge_s = json.dumps({"s": huge_int, "r": [row_huge_cost]})
                second_good_s = json.dumps({"r": [row_in_7]})
                p_huge_rep = root / f"huge-s-repeat-{size_label}.json"
                p_huge_rep.write_text(
                    f'{{"files": {{"/tmp/bigs-{sid}.jsonl": {first_huge_s}, "/tmp/bigs-{sid}.jsonl": {second_good_s}}}{pad_part}, "models": {sonnet_only_json}}}',
                    encoding="utf-8",
                )
                if size_label == "padded":
                    self.assertGreaterEqual(p_huge_rep.stat().st_size, 143_360)
                sp_hr = _parse_usage_file_streaming(p_huge_rep)
                assert sp_hr is not None
                self.assertEqual(sp_hr[sid][0], 7)
                ui_hr = UsageIndex(p_huge_rep).get(sid)
                assert ui_hr is not None
                self.assertEqual(ui_hr["in"], 7)

                # Non-overwritten entry with s = 10**309 preserves arbitrary-precision fileSize without OverflowError
                p_huge_keep = root / f"huge-s-keep-{size_label}.json"
                p_huge_keep.write_text(
                    f'{{"files": {{"/tmp/bigkeep-{sid}.jsonl": {first_huge_s}}}{pad_part}, "models": {sonnet_only_json}}}',
                    encoding="utf-8",
                )
                if size_label == "padded":
                    self.assertGreaterEqual(p_huge_keep.stat().st_size, 143_360)
                sp_hk = _parse_usage_file_streaming(p_huge_keep)
                assert sp_hk is not None
                self.assertEqual(sp_hk[sid][8], huge_int)
                self.assertIsNone(sp_hk[sid][7])
                ui_hk = UsageIndex(p_huge_keep).get(sid)
                assert ui_hk is not None
                self.assertEqual(ui_hk["fileSize"], huge_int)
                self.assertIsNone(ui_hk["costUsd"])

                # Merged 1e308 + 1e308 (and + 0.01 third file) must return None rather than inf or 0.01
                for fname, files_dict in (
                    (
                        "two",
                        {
                            f"/tmp/ov1/{sid}.jsonl": {"r": [row_cost_1e308]},
                            f"/tmp/ov2/{sid}.jsonl": {"r": [row_cost_1e308]},
                        },
                    ),
                    (
                        "three",
                        {
                            f"/tmp/ov1/{sid}.jsonl": {"r": [row_cost_1e308]},
                            f"/tmp/ov2/{sid}.jsonl": {"r": [row_cost_1e308]},
                            f"/tmp/ov3/{sid}.jsonl": {"r": [row_cost_small]},
                        },
                    ),
                ):
                    p_ov = root / f"cost-overflow-{fname}-{size_label}.json"
                    p_ov.write_text(
                        f'{{"files": {json.dumps(files_dict)}{pad_part}, "models": {sonnet_only_json}}}',
                        encoding="utf-8",
                    )
                    if size_label == "padded":
                        self.assertGreaterEqual(p_ov.stat().st_size, 143_360)
                    sp_ov = _parse_usage_file_streaming(p_ov)
                    assert sp_ov is not None
                    self.assertIsNone(sp_ov[sid][7])
                    ui_ov = UsageIndex(p_ov).get(sid)
                    assert ui_ov is not None
                    self.assertIsNone(ui_ov["costUsd"])


if __name__ == "__main__":
    unittest.main()
