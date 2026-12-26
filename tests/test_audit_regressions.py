"""One replay per bug found in the December 2026 code audit."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from scripts import install
from swarm_board import server
from swarm_board.adapters import BoardRegistry
from swarm_board.adapters.agy_swarms import discover_swarms
from swarm_board.adapters.cli_subagents import _parse_grok_events_details, discover_cli_flows
from swarm_board.adapters.t3_delegations import load_t3_flow_timeline_data
from swarm_board.labeler import BackgroundLabeler
from swarm_board.schema import RateTable, UsageIndex, to_iso_utc
from swarm_board.ui import build

UI = Path(build.__file__).parent / "src"


def _jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _rates(root: Path) -> RateTable:
    path = root / "rates.json"
    price = {"input_cost_per_token": 1e-6, "output_cost_per_token": 2e-6}
    path.write_text(json.dumps({"document": {"gemini/gemini-4-neon": price, "openai/gpt-5.3-codex": price}}))
    return RateTable(path)


class AuditRegressions(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_a_batch_that_is_being_labelled_is_not_queued_again(self) -> None:
        started, release, runs = threading.Event(), threading.Event(), []
        lab = BackgroundLabeler(config={"enabled": True})
        self.addCleanup(lab.close)
        self.addCleanup(release.set)

        def slow(*args):
            runs.append(args)
            started.set()
            release.wait(5)

        lab.run_batch_sync = slow
        items = [{"agentId": "a", "cacheKey": "k"}]
        lab.enqueue("f", "Flow", items)
        self.assertTrue(started.wait(5))
        lab.enqueue("f", "Flow", items)
        self.assertEqual(len(lab._queue), 0)
        release.set()

    def test_a_transcript_that_appears_later_is_noticed(self) -> None:
        cid, worker = "1" * 8, "2" * 8
        sdir = self.root / cid / ".system_generated" / "swarm"
        sdir.mkdir(parents=True)
        (sdir / "swarm.json").write_text(json.dumps({"swarm_id": cid, "created_at": to_iso_utc(time.time())}))
        (sdir / "members.json").write_text(json.dumps({"title": "T", "members": {
            "w1": {"conversation_id": worker, "role": "worker", "wake_mode": "mentions"}}}))

        rates = _rates(self.root)
        index = UsageIndex(self.root / "none")
        look = lambda: next(a for a in discover_swarms([self.root], rate_table=rates, usage_index=index)[0]["agents"]
                            if a["id"] == "w1").get("tokens")
        self.assertFalse(look())
        _jsonl(self.root / worker / ".system_generated" / "logs" / "transcript.jsonl", [
            {"type": "PLANNER_RESPONSE", "status": "DONE", "model": "gemini-4-neon", "input_tokens": 100, "output_tokens": 20,
             "created_at": to_iso_utc(time.time()), "content": "hi"}])
        self.assertEqual(look()["in"], 100)

    def test_a_long_subagent_run_counts_from_its_first_line(self) -> None:
        _jsonl(self.root / "claude" / "projects" / "p" / "subagents" / "agent-a.jsonl", [
            {"timestamp": f"2026-11-25T10:{i // 6:02d}:{i % 6 * 10:02d}Z", "sessionId": "s", "message": {"model": "claude-haiku-4-5"}}
            for i in range(40)])
        flow = self._cli_flows()[0]
        agent = next(a for a in flow["agents"] if a["id"] == "agent-a")
        self.assertEqual(agent["startedAt"][:19], "2026-11-25T10:00:00")
        self.assertEqual(agent["durS"], 390)
        self.assertEqual(flow["startedAt"][:19], "2026-11-25T10:00:00")

    def test_codex_without_a_model_is_priced_by_its_usage_record(self) -> None:
        db = self.root / "state.sqlite"
        with sqlite3.connect(db) as con:
            con.execute("CREATE TABLE threads (id TEXT, cwd TEXT, title TEXT, model TEXT, agent_nickname TEXT, agent_role TEXT,"
                        " attached_thread_parent_id TEXT, source TEXT, created_at_ms INTEGER, updated_at_ms INTEGER, preview TEXT)")
            for tid, parent in (("p", None), ("c", "p")):
                con.execute("INSERT INTO threads VALUES (?, '/tmp', 'T', NULL, NULL, NULL, ?, 'cli', 1795600000000, 1795600060000, '')",
                            (tid, parent))
        con.close()
        rec = {"in": 10000, "cache": 0, "out": 2000, "costUsd": None, "model": "gpt-5.3-codex"}
        index = mock.MagicMock()
        index.get.side_effect = lambda sid: rec if sid == "c" else None
        flow = self._cli_flows(codex_db_path=db, usage_index=index, rate_table=_rates(self.root))[0]
        agent = next(a for a in flow["agents"] if a["id"] == "c")
        self.assertAlmostEqual(agent["costUsd"], 0.014)

    def _cli_flows(self, **kw):
        none = self.root / "none"
        return discover_cli_flows(**{"grok_sessions_root": none, "codex_db_path": none, "claude_root": self.root / "claude",
                                     "dropin_dir": none, **kw})

    def test_grok_shows_api_errors_and_a_wait_for_permission(self) -> None:
        path = self.root / "events.jsonl"
        _jsonl(path, [{"type": "api_error", "message": "rate limit"}, {"type": "turn_ended", "outcome": "completed"},
                      {"type": "permission_requested"}])
        _, errors, phase = _parse_grok_events_details(path)
        self.assertEqual([e["msg"] for e in errors], ["rate limit"])
        self.assertEqual(phase, "waiting_approval")
        for later in ({"type": "tool_started", "tool_name": "x"}, {"type": "permission_denied"}, {"type": "turn_ended"}):
            _jsonl(path, [{"type": "permission_requested"}, later])
            self.assertIsNone(_parse_grok_events_details(path)[2], later)

    def test_grok_session_waiting_for_permission_is_waiting(self) -> None:
        now = to_iso_utc(time.time())
        sess = self.root / "grok" / "p" / "s1"
        _jsonl(sess / "events.jsonl", [{"type": "turn_ended", "outcome": "completed"}, {"type": "permission_requested"}])
        (sess / "summary.json").write_text(json.dumps({"session_kind": "headless", "info": {"id": "s1"}, "created_at": now, "updated_at": now}))
        agent = self._cli_flows(grok_sessions_root=self.root / "grok")[0]["agents"][0]
        self.assertEqual((agent["state"], agent["phase"]), ("waiting", "waiting_approval"))
        old = time.time() - 7200
        os.utime(sess / "events.jsonl", (old, old))  # the question is hours old, only the summary is new
        agent = self._cli_flows(grok_sessions_root=self.root / "grok")[0]["agents"][0]
        self.assertNotEqual(agent["state"], "waiting")

    def test_timeline_counts_cached_tokens_once(self) -> None:
        turn = {"started_at": "2026-11-25T10:00:00Z", "completed_at": "2026-11-25T10:01:00Z", "ttu": json.dumps(
            {"inputTokens": 10000, "cachedInputTokens": 8000, "cacheCreationTokens": 1000, "outputTokens": 500})}
        _, usage, _ = BoardRegistry(config={})._build_t3_agent_segments({"turns": [turn]}, None)
        self.assertEqual([(u["in"], u["cache"], u["out"]) for u in usage], [(1000, 9000, 500)])

    def test_a_retried_timeline_query_does_not_double_the_turns(self) -> None:
        db = self.root / "t3.sqlite"
        with sqlite3.connect(db) as con:
            con.execute("CREATE TABLE orchestration_v2_projection_runs (thread_id TEXT, status TEXT, ordinal INTEGER)")
            con.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('t', 'completed', 1)")
            # No `ordinal` column: the third query fails on both tries.
            con.execute("CREATE TABLE orchestration_v2_projection_turn_items (thread_id TEXT, type TEXT)")
        con.close()
        self.assertEqual(len(load_t3_flow_timeline_data(db, ["t"])["t"]["runs"]), 1)

    def test_verify_allows_the_page_size_the_build_allows(self) -> None:
        self.assertEqual(install.UI_SIZE_LIMIT, build.SIZE_LIMIT)

    def test_stop_looks_where_status_looks(self) -> None:
        with mock.patch.object(server, "server_status", return_value={"running": False}) as status:
            server.stop_server()
        self.assertIsNone(status.call_args.kwargs["state_dir"])  # a path here switches off the default-port search

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_opening_a_long_post_loads_it_once(self) -> None:
        live, reader = (UI / "live.js").read_text(), (UI / "reader.js").read_text()
        fns = [re.search(rf"(?ms)^(async )?function {n}\(.*?^}}", src).group(0)
               for n, src in (("loadOutput", live), ("outputBody", reader))]
        js = """
const DEMO = false, EU = encodeURIComponent, E = String, isArr = Array.isArray, md = (t) => ({ html: t }), mediaHTML = () => null,
  codeView = String, fKB = String, once = (k, f) => f();
let MD_FID, calls = 0, reply;
const getJ = async () => { calls++; return { ok: true, data: reply }; };
const RDR = { cur: {} };
let shown = 0, last;
const showReader = () => { if (++shown > 5) { console.log('LOOP'); process.exit(1); } last = outputBody({ id: 'f' }, RDR.cur.o).html; };
""" + "\n".join(fns) + """
(async () => {
  for (const r of [{ ok: true, body: 'long text' }, { ok: true, detail: 'no body' }]) {
    calls = shown = 0; reply = r; RDR.cur.o = { id: 'post-2', kind: 'post', body: null };
    showReader(); await new Promise((d) => setTimeout(d, 20));
    console.log(calls, shown, ['long text', 'no body'].find((t) => last.includes(t)));
  }
})();
"""
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.stdout.split("\n")[:2], ["1 2 long text", "1 2 no body"], out.stdout + out.stderr[-500:])

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_only_the_last_agent_asked_for_is_pinned(self) -> None:
        src = (UI / "inspector.js").read_text()
        fn = re.search(r"(?ms)^let WANT.*?^}", src).group(0)
        js = fn + """
let CUR = 'A', pins = []; const CUR_M = { by: { a1: 1, a2: 1 } }, pinAgent = (id) => { WANT = null; pins.push(id); };
const run = async (steps) => { pins = []; CUR = 'A'; WANT = null; let go; const p = new Promise((r) => { go = r; }); steps(p); go(); await p; await 0; console.log(pins.join() || '-'); };
(async () => {
  await run((p) => { pinWhenLoaded('a1', p); });
  await run((p) => { pinWhenLoaded('a1', p); pinWhenLoaded('a2', p); });
  await run((p) => { pinWhenLoaded('a1', p); CUR = 'B'; });
  await run((p) => { pinWhenLoaded('a1', p); pinAgent('a2'); });
})();
"""
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.stdout.split(), ["a1", "a2", "-", "a2"], out.stderr[-500:])


if __name__ == "__main__":
    unittest.main()
