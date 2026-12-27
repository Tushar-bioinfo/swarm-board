"""The parsed transcripts survive a restart, and a changed file, new code or a damaged store is never trusted."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from swarm_board import parsed_files, schema
from swarm_board.adapters import cli_subagents, harness_runs, t3_delegations


class ParsedFiles(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        saved = [(c, dict(c)) for c, _ in parsed_files._CACHES.values()]
        self.addCleanup(lambda: [(c.clear(), c.update(old)) for c, old in saved])
        self.restart()
        self.claude, self.agy = self.dir / "a.jsonl", self.dir / "sid" / ".system_generated" / "logs" / "transcript.jsonl"
        self.agy.parent.mkdir(parents=True)
        self.claude.write_text(json.dumps({"timestamp": "2026-11-25T10:00:00Z", "requestId": "r", "message": {
            "id": "m", "model": "claude-x", "usage": {"input_tokens": 5, "output_tokens": 7, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
            "content": [{"type": "tool_use", "id": "t", "name": "Read"}, {"type": "tool_result", "is_error": True, "content": "no"}]}}) + "\n")
        self.agy.write_text(json.dumps({"type": "PLANNER_RESPONSE", "model": "g", "input_tokens": 3, "tool_calls": [{"name": "run"}]}) + "\n")

    def restart(self) -> None:
        for cache, _ in parsed_files._CACHES.values():
            cache.clear()

    def parse(self):
        return (cli_subagents._parse_claude_subagent_details(self.claude), schema.parse_claude_jsonl_usage(self.claude),
                t3_delegations._parse_agy_transcript(self.agy), harness_runs._AgyTranscriptLookup([self.dir]).get("sid"))

    def test_a_restart_gets_the_same_without_reading_again(self) -> None:
        first = self.parse()
        self.assertEqual(first[0][0], [["Read", 1]])
        parsed_files.save(self.dir)
        self.assertEqual(stat.S_IMODE((self.dir / parsed_files.FILE_NAME).stat().st_mode), 0o600)
        self.restart()
        self.assertEqual(parsed_files.load(self.dir), 4)
        with mock.patch("json.loads", side_effect=AssertionError("read again")):
            self.assertEqual(self.parse(), first)

    def test_a_changed_file_is_read_again(self) -> None:
        self.parse()
        parsed_files.save(self.dir)
        self.restart()
        with self.claude.open("a") as fh:
            fh.write(json.dumps({"message": {"content": [{"type": "tool_use", "id": "u", "name": "Read"}]}}) + "\n")
        parsed_files.load(self.dir)
        self.assertEqual(self.parse()[0][0], [["Read", 2]])

    def test_other_code_or_a_damaged_store_is_ignored(self) -> None:
        self.parse()
        parsed_files.save(self.dir)
        with mock.patch.object(parsed_files, "_VERSION", "other"):
            self.assertEqual(parsed_files.load(self.dir), 0)
        for text in ("", "{", "[]", '{"version": 1}'):
            (self.dir / parsed_files.FILE_NAME).write_text(text)
            self.assertEqual(parsed_files.load(self.dir), 0)
        parsed_files.save(self.dir / "missing")  # no folder: no error
        with mock.patch("os.replace", side_effect=OSError):
            parsed_files.save(self.dir)
        self.assertEqual([p for p in os.listdir(self.dir) if p.startswith(".")], [])

    def test_entries_of_a_wrong_shape_are_left_out(self) -> None:
        self.parse()
        parsed_files.save(self.dir)
        store = self.dir / parsed_files.FILE_NAME
        good = json.loads(store.read_text())
        for entry in ({"()": [1]}, {"()": [1, 2, "bad"]}, {"()": "ab"}, None, 5):
            store.write_text(json.dumps({**good, "caches": {**good["caches"], "claude_details": {str(self.claude): entry}}}))
            self.restart()
            self.assertEqual(parsed_files.load(self.dir), 3, entry)
            self.assertEqual(self.parse()[0][0], [["Read", 1]])
        store.write_text(json.dumps({**good, "caches": {**good["caches"], "claude_usage": None}}))
        self.restart()
        self.assertEqual(parsed_files.load(self.dir), 0)
        self.assertFalse(any(c for c, _ in parsed_files._CACHES.values()))

    def test_secrets_and_deleted_transcripts_are_not_stored(self) -> None:
        self.claude.write_text(self.claude.read_text().replace('"no"', '"API_KEY=abcdef1234567890abcdef"'))
        self.parse()
        self.agy.unlink()
        parsed_files.save(self.dir)
        text = (self.dir / parsed_files.FILE_NAME).read_text()
        self.assertNotIn("abcdef", text)
        self.assertNotIn("transcript.jsonl", text)
        self.assertIn("a.jsonl", text)  # its token counts hold nothing private
        self.claude.unlink()
        parsed_files.save(self.dir)
        self.assertNotIn("a.jsonl", (self.dir / parsed_files.FILE_NAME).read_text())

    def test_an_update_on_disk_does_not_relabel_old_results(self) -> None:
        self.parse()
        with mock.patch.object(parsed_files, "_code_version", return_value="new code on disk"):
            parsed_files.save(self.dir)
        self.assertEqual(json.loads((self.dir / parsed_files.FILE_NAME).read_text())["version"], parsed_files._VERSION)


if __name__ == "__main__":
    unittest.main()
