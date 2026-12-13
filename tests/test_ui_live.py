"""Tests for building and verifying the Overprint Contour Swarm Board UI."""

from __future__ import annotations

import gzip
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
UI_DIR = REPO_ROOT / "swarm_board" / "ui"
SRC_DIR = UI_DIR / "src"
BUILD_PY = UI_DIR / "build.py"
INDEX_HTML = UI_DIR / "index.html"
SIZE_LIMIT = 307_200
GZIP_SIZE_LIMIT = 122_880

FORBIDDEN_FILES = (
    "fixtures.py",
    "fixtures_base.py",
    "fixtures2.py",
    "fixtures_stats.py",
    "run.py",
    "run2.py",
    "check.js",
    "check2.js",
)
FORBIDDEN_PATTERNS = (
    "window." + "__DATA",
    "/ho" + "me/",
    "fix" + "tures",
    "check" + "2",
    "check" + ".js",
    "fonts.googleapis.com",
)
REQUIRED_ENDPOINTS = (
    "/api/flows",
    "/api/flows?view=summary",
    "/api/active",
    "/api/agents",
    "/api/flow/",
    "/timeline",
    "/api/stats",
    "/api/output/",
    "/api/file",
    "/api/raw",
    "/api/thread/",
    "/events",
    "EventSource",
)
REQUIRED_MARKERS = (
    "#08080B",
    "#EFE4CC",
    "#0E1446",
    "#5CCBF2",
    "#FF4F8B",
    "#3D2DA8",
    "defaultTheme",
    "gauges",
    "crumb",
    "leader",
    "Release rehearsal",
    "Platform audit",
    "Map",
    "Ledger",
    "Resources",
    "need you",
    "Cache hit",
    "Tool calls",
    "<video",
    "<audio",
    "Open chat ↗",
    "data-hit",
    "tabindex=",
)


class UiLiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        proc = subprocess.run(
            [sys.executable, str(BUILD_PY)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"build.py failed ({proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
            )
        cls.build_output = proc.stdout
        cls.html = INDEX_HTML.read_text(encoding="utf-8")

    def test_index_exists_and_under_budget(self) -> None:
        self.assertTrue(INDEX_HTML.is_file())
        raw = INDEX_HTML.read_bytes()
        size = len(raw)
        gz_size = len(gzip.compress(raw, compresslevel=9, mtime=0))
        self.assertGreater(size, 60_000)
        self.assertLess(size, SIZE_LIMIT, f"index.html size {size} B >= {SIZE_LIMIT} B")
        self.assertLess(
            gz_size,
            GZIP_SIZE_LIMIT,
            f"index.html gzipped size {gz_size} B >= {GZIP_SIZE_LIMIT} B",
        )

    def test_no_scratch_files_forbidden_tokens_or_halftone_patterns(self) -> None:
        for fname in FORBIDDEN_FILES:
            self.assertFalse((UI_DIR / fname).exists(), f"Unexpected file: {UI_DIR / fname}")
            self.assertFalse((SRC_DIR / fname).exists(), f"Unexpected src file: {SRC_DIR / fname}")

        files_to_scan = [INDEX_HTML, *sorted(SRC_DIR.iterdir())]
        for path in files_to_scan:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            for pat in FORBIDDEN_PATTERNS:
                self.assertNotIn(
                    pat,
                    text,
                    f"Forbidden token {pat!r} found in {path.relative_to(REPO_ROOT)}",
                )

        # Zero SVG halftone <pattern> or <filter> elements in the Overprint Contour UI.
        self.assertNotIn("<pattern", self.html)
        self.assertNotIn("<filter", self.html)
        self.assertNotIn("htScreen", self.html)

    def test_all_live_endpoints_and_ui_markers_present(self) -> None:
        for ep in REQUIRED_ENDPOINTS:
            self.assertIn(ep, self.html, f"Missing live endpoint wiring: {ep}")
        for marker in REQUIRED_MARKERS:
            self.assertIn(marker, self.html, f"Missing expected UI marker: {marker}")
        self.assertNotIn("Cache sav.", self.html)
        self.assertNotIn("Cache savings", self.html)

    def test_inline_script_passes_node_syntax_check(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed")
        scripts = re.findall(r"<script>([\s\S]*?)</script>", self.html)
        self.assertEqual(len(scripts), 1, "Expected exactly one inline <script> block")
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as tmp:
            tmp.write(scripts[0])
            tmp.flush()
            proc = subprocess.run(
                [node_bin, "--check", tmp.name],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"node --check failed:\n{proc.stderr}\n{proc.stdout}",
            )

    def test_headless_node_vm_live_contract_smoke_check(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed")
        scripts = re.findall(r"<script>([\s\S]*?)</script>", self.html)
        self.assertEqual(len(scripts), 1)
        smoke_js = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[2], 'utf8');

function runSim({ search = '', defaultTheme = 'night', savedTheme = null } = {}) {
  const elements = new Map();
  const storage = new Map();
  if (savedTheme) storage.set('cb.theme', JSON.stringify(savedTheme));

  function makeClassList() {
    const s = new Set();
    return {
      add: (...cs) => cs.forEach((c) => s.add(c)),
      remove: (...cs) => cs.forEach((c) => s.delete(c)),
      toggle: (c, f) => {
        if (f === undefined) { if (s.has(c)) { s.delete(c); return false; } s.add(c); return true; }
        if (f) s.add(c); else s.delete(c);
        return !!f;
      },
      contains: (c) => s.has(c),
    };
  }
  function makeEl(tag, id) {
    const attrs = {};
    const el = {
      tagName: tag.toUpperCase(), id: id || '', dataset: {},
      style: { setProperty: () => {}, removeProperty: () => {}, transform: '', backgroundImage: '' },
      classList: makeClassList(), hidden: false,
      clientWidth: 1440, clientHeight: 900, offsetWidth: 220, offsetHeight: 80, scrollTop: 0,
      isConnected: true, children: [], firstChild: null, textContent: '', value: '', _html: '',
      get innerHTML() { return this._html; },
      set innerHTML(v) { this._html = String(v); },
      setAttribute(k, v) { attrs[k] = String(v); },
      getAttribute(k) { return attrs[k] ?? null; },
      removeAttribute(k) { delete attrs[k]; },
      addEventListener() {}, dispatchEvent() {},
      getBoundingClientRect: () => ({ left: 0, top: 0, right: 1440, bottom: 900, width: 1440, height: 900 }),
      querySelector: () => makeEl('span'), querySelectorAll: () => [],
      closest: () => null, matches: () => false,
      focus() {}, blur() {}, select() {}, append() {}, remove() {}, scrollIntoView() {},
      setPointerCapture() {}, getContext: () => null,
      toDataURL: () => '',
    };
    if (id) elements.set(id, el);
    return el;
  }
  [
    'grain','hdr','wfBtn','wfName','srchBtn','needBtn','needN','conn','themeBtn','stage',
    'lensMap','art','world','mapEmpty','mapFoot','legend','gauges','crumb','leader',
    'mapStat','pillTable','pillStill',
    'lensLedger','lensRes','dock','tray','gloss','switch','cmd','reader','toast','demoTag',
  ].forEach((id) => makeEl('div', id));

  const htmlEl = makeEl('html');
  htmlEl.dataset.defaultTheme = defaultTheme;

  const fullFlow = {
    id: 't3:tree-1', title: 'Alpha Tree', project: 'demo', harness: 't3', kind: 'tree',
    startedAt: '2026-12-13T00:00:00Z', updatedAt: '2026-12-13T00:10:00Z', isLive: true,
    agentCount: 3, workstreams: [], posts: [], outputs: [], links: [],
    agents: [
      { id: 'r1', parent: null, name: 'Root', role: 'root', lab: 'google', model: 'gemini-4-neon', effort: 'high', state: 'running', startedAt: '2026-12-13T00:00:00Z', durS: 600, tokens: { in: 100, cache: 50, out: 20 }, costUsd: 0.12, costClass: 'priced', errors: [], trace: [], links: [], outputIds: [] },
      { id: 'w1', parent: 'r1', name: 'Worker 1', role: 'worker', lab: 'anthropic', model: 'claude-opus-5-5', effort: 'high', state: 'done', startedAt: '2026-12-13T00:01:00Z', endedAt: '2026-12-13T00:05:00Z', durS: 240, tokens: { in: 50, cache: 20, out: 10 }, costUsd: 0.08, costClass: 'priced', errors: [], trace: [], links: [], outputIds: [] },
      { id: 'w2', parent: 'r1', name: 'Worker 2', role: 'worker', lab: 'openai', model: 'gpt-6', effort: 'medium', state: 'waiting', startedAt: '2026-12-13T00:02:00Z', durS: 120, tokens: null, costUsd: null, costClass: 'none', errors: [], trace: [], links: [], outputIds: [] },
    ],
  };
  const summaryFlow = {
    id: 't3:tree-1', title: 'Alpha Tree', project: 'demo', harness: 't3', kind: 'tree',
    startedAt: '2026-12-13T00:00:00Z', updatedAt: '2026-12-13T00:10:00Z', isLive: true,
    agentCount: 3, agents: [fullFlow.agents[0]],
  };
  const fetched = [];
  let lastES = null;
  class MockEventSource {
    constructor(url) { this.url = url; this.readyState = 1; this._ls = {}; lastES = this; }
    addEventListener(t, fn) { (this._ls[t] = this._ls[t] || []).push(fn); }
    emit(t, ev) { (this._ls[t] || []).forEach((fn) => fn(ev || {})); }
    close() { this.readyState = 2; }
  }

  const sandbox = {
    console, setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
    URLSearchParams, Map, Set, Array, Object, Number, String, Math, Date, JSON, Promise, RegExp, Error,
    encodeURIComponent, decodeURIComponent, parseInt, parseFloat, isNaN, isFinite,
    innerWidth: 1440, innerHeight: 900, scrollY: 0, scrollX: 0, scrollTo: () => {},
    requestAnimationFrame: () => 1, cancelAnimationFrame: () => {},
    matchMedia: () => ({ matches: false }), ResizeObserver: class { observe() {} },
    EventSource: MockEventSource, performance: { now: () => Date.now() },
    navigator: { onLine: true, clipboard: { writeText: () => Promise.resolve() } },
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    location: { protocol: 'http:', search, hash: '', href: 'http://127.0.0.1:18420/' + search },
    history: { replaceState: () => {}, pushState: () => {} },
    document: {
      documentElement: htmlEl, body: makeEl('body'), activeElement: null, hidden: false,
      getElementById: (id) => elements.get(id) || null,
      createElement: (t) => makeEl(t),
      createTreeWalker: () => ({ nextNode: () => false }),
      querySelector: () => makeEl('span'), querySelectorAll: () => [],
      addEventListener: () => {},
    },
    addEventListener: () => {},
    fetch: async (url) => {
      fetched.push(url);
      if (url.startsWith('/api/flows?view=summary')) {
        return { ok: true, status: 200, json: async () => ({ ok: true, view: 'summary', version: 1, activeCount: 1, flows: [summaryFlow] }) };
      }
      if (url.startsWith('/api/flow/') && url.endsWith('/timeline')) {
        return { ok: true, status: 200, json: async () => ({ ok: true, timeline: { ok: true, flowId: 't3:tree-1', agents: [{ agentId: 'r1', segmentSource: 'coarse_only', segments: [] }] } }) };
      }
      if (url.startsWith('/api/flow/')) {
        return { ok: true, status: 200, json: async () => ({ ok: true, flow: fullFlow }) };
      }
      if (url.startsWith('/api/agents')) {
        return {
          ok: true, status: 200,
          json: async () => ({
            ok: true, total: 3, offset: 0, limit: 1000,
            items: fullFlow.agents.map((a) => ({
              agentId: a.id, flowId: fullFlow.id, flowTitle: fullFlow.title,
              harness: 't3', project: 'demo', label: a.name, role: a.role,
              model: a.model, lab: a.lab, effort: a.effort, state: a.state,
              durS: a.durS, costUsd: a.costUsd, costClass: a.costClass,
            })),
          }),
        };
      }
      if (url.startsWith('/api/stats')) {
        return { ok: true, status: 200, json: async () => ({ ok: true, stats: { flowsCount: 1, agentsCount: 3, ratedAgents: 2, costUsd: 0.20, cacheHitPct: 40, toolCalls: 5, byModel: [], topAgents: [] } }) };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true, threads: [] }) };
    },
  };
  sandbox.window = sandbox; sandbox.self = sandbox; sandbox.top = sandbox;
  vm.runInNewContext(code, sandbox);
  return { sandbox, htmlEl, fetched, getES: () => lastES };
}

(async () => {
  const assert = (c, m) => { if (!c) throw new Error(m); };

  // 1. Theme precedence: ?theme > saved > server default > night
  const tDefault = runSim({ defaultTheme: 'night' });
  assert(tDefault.htmlEl.dataset.theme === 'night', 'Default theme must be night');
  const tSaved = runSim({ defaultTheme: 'night', savedTheme: 'day' });
  assert(tSaved.htmlEl.dataset.theme === 'day', 'Saved localStorage theme must override server default');
  const tQuery = runSim({ search: '?theme=night', defaultTheme: 'day', savedTheme: 'day' });
  assert(tQuery.htmlEl.dataset.theme === 'night', 'URL ?theme must override saved theme');

  // 2. Live hydration + SSE update must NOT clobber hydrated agents
  const s = runSim();
  await new Promise((r) => setTimeout(r, 60));
  const SB = s.sandbox.SB;
  assert(SB && SB.DS && SB.DS.loaded, 'SB failed to boot');
  assert(SB.MAP.M && SB.MAP.M.n === 3, 'Expected 3 hydrated agents, got ' + (SB.MAP.M && SB.MAP.M.n));
  // Trigger an SSE update (which fetches /api/flows?view=summary) and verify it never clobbers the 3 hydrated agents
  s.getES().emit('update', { data: JSON.stringify({ version: 1 }) });
  await new Promise((r) => setTimeout(r, 260));
  assert(SB.MAP.M.n === 3, 'Summary reload clobbered hydrated flow to ' + SB.MAP.M.n);

  // 3. SSE patch + immediate matching update must not trigger redundant /api/flows refetch
  s.fetched.length = 0;
  s.getES().emit('patch', { data: JSON.stringify({ toVersion: 2, activeDelta: 0, flowSummaries: [{ id: 't3:tree-1', title: 'Alpha Tree', updatedAt: '2026-12-13T00:10:00Z', agentCount: 3, agents: [] }], changedFlowIds: [] }) });
  s.getES().emit('update', { data: JSON.stringify({ version: 2 }) });
  await new Promise((r) => setTimeout(r, 250));
  assert(!s.fetched.some((u) => u.startsWith('/api/flows')), 'Back-to-back update after patch triggered redundant /api/flows fetch');
  assert(SB.MAP.M.n === 3, 'SSE patch clobbered hydrated flow');
})().catch((err) => { console.error(err); process.exit(1); });
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as bundle_tmp:
            bundle_tmp.write(scripts[0])
            bundle_tmp.flush()
            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as driver_tmp:
                driver_tmp.write(smoke_js)
                driver_tmp.flush()
                proc = subprocess.run(
                    [node_bin, driver_tmp.name, bundle_tmp.name],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=15.0,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Headless UI smoke check failed:\n{proc.stderr}\n{proc.stdout}",
                )


if __name__ == "__main__":
    unittest.main()
