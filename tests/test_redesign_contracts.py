"""Regression and contract tests for the Swarm Board 10x backend, server, and rollup upgrades."""

from __future__ import annotations

import gzip
import http.client
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest

from swarm_board.adapters import BoardRegistry, agy_swarms
from swarm_board.schema import (
    RateTable,
    bound_brief,
    compute_flow_rollups,
    extract_effort_from_model,
    make_agent,
)
from swarm_board.server import create_server, _format_board_url


class BackendRollupAndHygieneTests(unittest.TestCase):
    def test_rate_table_reloads_after_cache_signature_check(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "rates.json"
            p.write_text(
                json.dumps({"m-alpha": {"input_cost_per_token": 1e-6, "output_cost_per_token": 2e-6}}),
                encoding="utf-8",
            )
            rt = RateTable(p, override_paths=[], stat_ttl_s=0.05)
            r1 = rt.lookup("m-alpha")
            self.assertIsNotNone(r1)
            self.assertAlmostEqual(r1["input_cost_per_token"], 1e-6)

            time.sleep(0.08)
            p.write_text(
                json.dumps({"m-alpha": {"input_cost_per_token": 7e-6, "output_cost_per_token": 14e-6}}),
                encoding="utf-8",
            )
            rt.cache_signature()
            r2 = rt.lookup("m-alpha")
            self.assertIsNotNone(r2)
            self.assertAlmostEqual(r2["input_cost_per_token"], 7e-6)

    def test_agy_swarms_discovers_mid_conversation_swarm_after_ttl(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            brain = Path(td)
            conv = brain / "conv-existing"
            (conv / ".system_generated").mkdir(parents=True)
            orig_ttl = agy_swarms._SWARM_DIRS_CACHE_TTL_S
            agy_swarms._SWARM_DIRS_CACHE_TTL_S = 0.05
            try:
                self.assertEqual(agy_swarms.discover_swarms(brain_roots=[brain]), [])
                sw = conv / ".system_generated" / "swarm"
                sw.mkdir()
                (sw / "board.jsonl").write_text(
                    json.dumps({"seq": 1, "from": "coordinator", "body": "go", "ts": "2026-12-13T00:00:00Z"}) + "\n",
                    encoding="utf-8",
                )
                time.sleep(0.08)
                agy_swarms.discover_swarms(brain_roots=[brain])
                cached = agy_swarms._SWARM_DIRS_CACHE.get(str(brain))
                self.assertIsNotNone(cached)
                self.assertIn(sw, cached[2])
            finally:
                agy_swarms._SWARM_DIRS_CACHE_TTL_S = orig_ttl

    def test_brief_redaction_effort_suffix_and_stale_span_cap(self) -> None:
        brief = bound_brief("OPENAI_API_KEY=sk-proj-1234567890abcdef token ghp_abcdef1234567890 run")
        self.assertIsNotNone(brief)
        self.assertNotIn("sk-proj-", brief)
        self.assertNotIn("ghp_", brief)
        self.assertIn("[REDACTED]", brief)

        self.assertIsNone(extract_effort_from_model("gpt-5.1-codex-max"))
        self.assertEqual(extract_effort_from_model("gemini-4-neon-high"), "high")

        stale = make_agent(
            agent_id="st1",
            name="Stale worker",
            role="worker",
            state="stale",
            started_at="2026-12-13T00:00:00Z",
            dur_s=36000,
            last_activity_at="2026-12-13T00:04:00Z",
        )
        self.assertEqual(stale["spanQuality"], "start_only")
        self.assertTrue(stale["spanInferred"])
        flow = {"id": "f-stale", "agents": [stale]}
        compute_flow_rollups(flow)
        self.assertEqual(flow["rollup"]["agentTimeS"], 240.0)

    def test_rollup_disjoint_zero_double_count_and_interval_union(self) -> None:
        root = make_agent(
            agent_id="r",
            name="Root",
            role="root",
            state="done",
            started_at="2026-12-13T00:00:00Z",
            ended_at="2026-12-13T00:10:00Z",
            dur_s=600,
            tokens={"in": 100, "cache": 0, "out": 50},
            cost_usd=1.0,
        )
        child = make_agent(
            agent_id="c1",
            parent="r",
            name="Child",
            role="lead",
            state="done",
            started_at="2026-12-13T00:01:00Z",
            ended_at="2026-12-13T00:06:00Z",
            dur_s=300,
            tokens={"in": 200, "cache": 0, "out": 100},
            cost_usd=2.0,
        )
        grand = make_agent(
            agent_id="g1",
            parent="c1",
            name="Grand",
            role="worker",
            state="done",
            started_at="2026-12-13T00:02:00Z",
            ended_at="2026-12-13T00:05:00Z",
            dur_s=180,
            tokens={"in": 300, "cache": 0, "out": 150},
            cost_usd=3.0,
        )
        dedup = make_agent(
            agent_id="g2",
            parent="c1",
            name="Shared session",
            role="worker",
            state="done",
            started_at="2026-12-13T00:02:00Z",
            ended_at="2026-12-13T00:04:00Z",
            dur_s=120,
            tokens=None,
            cost_usd=None,
        )
        dedup["usageDeduped"] = True
        dedup["usageIncludedIn"] = "c1"
        flow = {"id": "f-rollup", "agents": [root, child, grand, dedup]}
        compute_flow_rollups(flow)

        r_sub = root["rollup"]["subtree"]
        self.assertAlmostEqual(
            root["rollup"]["self"]["costUsd"]
            + root["rollup"]["directChildren"]["costUsd"]
            + root["rollup"]["deeper"]["costUsd"],
            r_sub["costUsd"],
            places=6,
        )
        self.assertAlmostEqual(r_sub["costUsd"], 6.0, places=6)
        self.assertAlmostEqual(r_sub["activeWallS"], 600.0, places=3)
        self.assertAlmostEqual(r_sub["agentTimeS"], 1200.0, places=3)
        self.assertGreaterEqual(r_sub["parallelism"], 1.0)
        self.assertAlmostEqual(r_sub["parallelism"], 2.0, places=3)


class ServerProtocolAndThemeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        td = Path(self._td.name)
        dropin = td / "dropin"
        dropin.mkdir()
        flow_doc = {
            "id": "dropin:demo1",
            "title": "Demo Flow",
            "project": "demo",
            "harness": "t3",
            "kind": "tree",
            "startedAt": "2026-12-13T00:00:00Z",
            "updatedAt": "2026-12-13T00:10:00Z",
            "agents": [
                {
                    "id": "r1",
                    "parent": None,
                    "name": "Root",
                    "role": "root",
                    "lab": "google",
                    "model": "gemini-4-neon-high",
                    "effort": "high",
                    "state": "done",
                    "startedAt": "2026-12-13T00:00:00Z",
                    "endedAt": "2026-12-13T00:05:00Z",
                    "durS": 300,
                    "tokens": {"in": 1000, "cache": 500, "out": 200},
                    "costUsd": 0.15,
                },
                {
                    "id": "w1",
                    "parent": "r1",
                    "name": "Worker",
                    "role": "worker",
                    "lab": "anthropic",
                    "model": "claude-opus-5-5",
                    "effort": "high",
                    "state": "done",
                    "startedAt": "2026-12-13T00:01:00Z",
                    "endedAt": "2026-12-13T00:04:00Z",
                    "durS": 180,
                    "tokens": {"in": 500, "cache": 100, "out": 100},
                    "costUsd": 0.10,
                },
            ],
        }
        (dropin / "demo1.json").write_text(json.dumps(flow_doc), encoding="utf-8")

        reg = BoardRegistry(
            config={
                "statev2_db": td / "no-t3.sqlite",
                "brain_roots": [],
                "claude_root": td / "no-claude",
                "codex_db": td / "no-codex",
                "grok_sessions_root": td / "no-grok",
                "dropin_dir": dropin,
                "committee_dir": td / "no-com",
                "orchestrate_dir": td / "no-orch",
                "sessions_ledger": td / "no-ledger.jsonl",
                "rates_path": td / "no-rates",
                "usage_cache_path": td / "no-usage",
                "labeler_enabled": False,
            }
        )
        self.srv = create_server(host="127.0.0.1", port=0, registry=reg, theme="night")
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(
            target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self.thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=3.0)
        self._td.cleanup()

    def test_keepalive_gzip_etag_304_and_new_endpoints(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/flows?view=summary", headers={"Accept-Encoding": "gzip"})
            r1 = conn.getresponse()
            body1 = r1.read()
            self.assertEqual(r1.status, 200)
            self.assertEqual(r1.getheader("Connection"), "keep-alive")
            etag = r1.getheader("ETag")
            self.assertTrue(etag and etag.startswith('W/"'))
            raw1 = gzip.decompress(body1) if r1.getheader("Content-Encoding") == "gzip" else body1
            doc1 = json.loads(raw1)
            self.assertEqual(doc1.get("view"), "summary")
            self.assertEqual(len(doc1["flows"]), 1)

            # Reuse same TCP socket for 304 check
            conn.request("GET", "/api/flows?view=summary", headers={"If-None-Match": etag})
            r2 = conn.getresponse()
            body2 = r2.read()
            self.assertEqual(r2.status, 304)
            self.assertEqual(body2, b"")

            # /api/agents endpoint
            conn.request("GET", "/api/agents?effort=high&limit=10&offset=999999999")
            r3 = conn.getresponse()
            doc3 = json.loads(r3.read())
            self.assertEqual(r3.status, 200)
            self.assertEqual(doc3["total"], 2)
            self.assertEqual(doc3["offset"], 100_000)

            # /api/flow/<id>/timeline endpoint
            conn.request("GET", "/api/flow/dropin%3Ademo1/timeline")
            r4 = conn.getresponse()
            doc4 = json.loads(r4.read())
            self.assertEqual(r4.status, 200)
            self.assertTrue(doc4["ok"])
            self.assertEqual(len(doc4["timeline"]["agents"]), 2)

            # Theme injection default night & ?theme=day override
            conn.request("GET", "/")
            r5 = conn.getresponse()
            html_night = r5.read().decode("utf-8", errors="ignore")
            self.assertIn('data-default-theme="night"', html_night)

            conn.request("GET", "/?theme=day")
            r6 = conn.getresponse()
            html_day = r6.read().decode("utf-8", errors="ignore")
            self.assertIn('data-default-theme="day"', html_day)
        finally:
            conn.close()

    def test_get_with_body_rejected_and_closed(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(
                b"GET /health HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Content-Length: 37\r\n\r\n"
                b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
            )
            chunks = []
            while True:
                data = sock.recv(4096)
                if not data:
                    break
                chunks.append(data)
            raw = b"".join(chunks)
            self.assertIn(b"400 Bad Request", raw)
            self.assertEqual(raw.count(b"HTTP/1.1"), 1)

    def test_format_board_url_theme_rules(self) -> None:
        self.assertEqual(_format_board_url("127.0.0.1", 18420), "http://127.0.0.1:18420")
        self.assertEqual(
            _format_board_url("127.0.0.1", 18420, resolved_theme="day"),
            "http://127.0.0.1:18420/?theme=day",
        )
        self.assertEqual(
            _format_board_url("127.0.0.1", 18420, resolved_theme="nocturne"),
            "http://127.0.0.1:18420/?theme=nocturne",
        )
        self.assertEqual(
            _format_board_url("127.0.0.1", 18420, resolved_theme="night", explicit_theme="night"),
            "http://127.0.0.1:18420/?theme=night",
        )


if __name__ == "__main__":
    unittest.main()
