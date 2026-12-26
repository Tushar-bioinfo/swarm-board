// ===== live.js · keyed store, lazy endpoints, SSE patch/update, 1 Hz clock =====
const DS = {
  flows: new Map(),      // id → flow (summary or full)
  order: [],             // flow ids, live first then recent
  full: new Map(),       // id → updatedAt of the hydrated copy
  active: [], activeLoaded: false,
  agents: null,          // fleet index rows (from /api/agents or derived)
  stats: new Map(),      // rng → {ts, data}
  timeline: new Map(),   // flow id → {ts, v, data|null}
  msgs: new Map(), outputs: new Map(), files: new Map(),
  conn: DEMO ? 'demo' : 'connecting', loaded: false, err: null, summaryOk: true, agentsApi: true, timelineApi: true,
};
const INFL = new Map();
function once(k, fn) { if (INFL.has(k)) return INFL.get(k); const p = Promise.resolve().then(fn).finally(() => INFL.delete(k)); INFL.set(k, p); return p; }
async function getJ(u) {
  const r = await fetch(u, { headers: { Accept: 'application/json' } });
  let d = null; try { d = await r.json(); } catch (e) { /* not json */ }
  return { ok: r.ok, status: r.status, data: d };
}
const rawUrl = (fid, p) => `/api/raw?flow=${EU(fid)}&path=${EU(p)}`;
function sortFlows() {
  const arr = Array.from(DS.flows.values());
  arr.sort((a, b) => (isFlowLive(b) - isFlowLive(a)) || ((parseT(b.updatedAt || b.startedAt) || 0) - (parseT(a.updatedAt || a.startedAt) || 0)));
  DS.order = arr.map((f) => f.id);
}
const flowById = (id) => DS.flows.get(id) || null;
/* merge a list of flows in place; returns ids whose content changed */
function mergeFlows(list, full) {
  const changed = new Set(), seen = new Set();
  (list || []).forEach((nf) => {
    if (!nf || nf.id == null) return;
    seen.add(nf.id);
    const pf = DS.flows.get(nf.id);
    if (!pf) { DS.flows.set(nf.id, nf); changed.add(nf.id); if (full) DS.full.set(nf.id, nf.updatedAt || ''); return; }
    const sameUpdated = !!(pf.updatedAt && nf.updatedAt === pf.updatedAt);
    if (!full && DS.full.has(nf.id)) {
      if (sameUpdated) return;
      DS.full.delete(nf.id);
      const merged = Object.assign({}, pf, nf, { agents: pf.agents, outputs: pf.outputs, posts: pf.posts, workstreams: pf.workstreams });
      DS.flows.set(nf.id, merged);
      changed.add(nf.id);
      if (nf.id === CUR) hydrate(nf.id, true);
      return;
    }
    const same = sameUpdated && (pf.agents || []).length === (nf.agents || []).length && (pf.agentCount == null || pf.agentCount === nf.agentCount);
    const keepOut = pf.outputs && nf.outputs ? mergeOutputs(pf.outputs, nf.outputs) : nf.outputs;
    DS.flows.set(nf.id, Object.assign({}, nf, { outputs: keepOut }));
    if (full) DS.full.set(nf.id, nf.updatedAt || '');
    if (!same || full) changed.add(nf.id);
  });
  return { changed, seen };
}
function mergeOutputs(pv, nx) {
  const by = new Map(pv.map((o) => [o.id, o]));
  return nx.map((o) => { const p = by.get(o.id); if (p && p._loaded && (p.size === o.size || o.size == null)) return Object.assign({}, o, { body: p.body, messages: p.messages, detail: p.detail, truncated: p.truncated, _loaded: true }); return o; });
}

/* ---------- loaders ---------- */
async function loadFlows(force) {
  if (DEMO) return;
  return once('flows', async () => {
    try {
      let r = null;
      if (DS.summaryOk) { r = await getJ('/api/flows?view=summary' + (force ? '&force=1' : '')); if (!r.ok) { DS.summaryOk = false; r = null; } }
      if (!r) r = await getJ('/api/flows' + (force ? '?force=1' : ''));
      if (!r.ok || !r.data) throw new Error((r.data && r.data.error) || 'HTTP ' + r.status);
      const isFull = !(r.data.view === 'summary');
      const { changed, seen } = mergeFlows(r.data.flows || [], isFull);
      Array.from(DS.flows.keys()).forEach((k) => { if (!seen.has(k)) { DS.flows.delete(k); changed.add(k); } });
      if (r.data.activeCount != null) DS.activeCount = +r.data.activeCount;
      DS.loaded = true; DS.err = null; sortFlows();
      DS.agents = DS.agentsApi ? DS.agents : null;
      onData(changed);
    } catch (e) {
      if (!DS.loaded && !DS.flows.size && typeof enterDemo === 'function') { enterDemo(); return; }
      DS.loaded = true; DS.err = (e && e.message) || 'Failed to load flows'; onData(new Set());
    }
  });
}
async function hydrate(id, force) {
  const f = flowById(id);
  if (!f || DEMO) return f;
  if (!force && DS.full.get(id) === (f.updatedAt || '')) return f;
  return once('flow:' + id, async () => {
    try {
      const r = await getJ(`/api/flow/${EU(id)}`);
      if (r.ok && r.data && r.data.flow) { const { changed } = mergeFlows([r.data.flow], true); sortFlows(); if (changed.size) onData(changed, true); }
    } catch (e) { /* keep summary copy */ }
    return flowById(id);
  });
}
async function loadActive() {
  if (DEMO) return;
  return once('active', async () => {
    try {
      const r = await getJ('/api/active');
      if (r.ok && r.data && isArr(r.data.threads)) { DS.active = r.data.threads; DS.activeLoaded = true; if (r.data.liveCount != null) DS.activeCount = +r.data.liveCount; }
      else DS.activeLoaded = true;
    } catch (e) { DS.activeLoaded = true; }
    renderHeader();
  });
}
/* fleet index: /api/agents when the server offers it; otherwise derived from loaded flows */
function deriveAgents() {
  const rows = [], seen = new Set();
  DS.order.forEach((fid) => {
    const f = flowById(fid); if (!f) return;
    (f.agents || []).forEach((a) => {
      const k = fid + '|' + a.id; if (seen.has(k)) return; seen.add(k);
      rows.push(agentRow(f, a));
    });
  });
  return rows;
}
function agentRow(f, a) {
  const sp = spanOf(a), w = workOf(a);
  return {
    id: String(a.id), flowId: f.id, flowTitle: f.title || f.id, harness: f.harness || '', project: f.project || '', a,
    name: aName(a), task: aTask(a), role: a.role || 'worker', model: a.model || '', lab: a.lab || 'other', effort: effortOf(a), state: a.state || 'done',
    vs: vState(a, f.id), live: !!LIVE_STATES[a.state], t0: sp ? sp[0] : null, active: sp ? sp[1] - sp[0] : null, work: w,
    tokens: a.tokens ? (+a.tokens.in || 0) + (+a.tokens.cache || 0) + (+a.tokens.out || 0) : null, cost: a.usageDeduped ? null : (a.costUsd != null ? +a.costUsd : null),
    est: a.costEstimated !== false && a.costClass !== 'measured', deduped: !!a.usageDeduped, errKind: (a.errors && a.errors[0] && a.errors[0].kind) || '', errs: errCount(a),
  };
}
async function loadAgents() {
  if (DEMO || !DS.agentsApi) { DS.agents = deriveAgents(); return DS.agents; }
  return once('agents', async () => {
    try {
      const pageLimit = 1000;
      const r = await getJ('/api/agents?limit=' + pageLimit + '&offset=0');
      const firstRows = r.ok && r.data && (r.data.items || r.data.agents || r.data.rows);
      if (isArr(firstRows)) {
        const allRows = firstRows.slice();
        const total = +(r.data.total || allRows.length);
        for (let off = allRows.length; off < total && off < 3000; off += pageLimit) {
          const r2 = await getJ('/api/agents?limit=' + pageLimit + '&offset=' + off);
          const more = r2.ok && r2.data && (r2.data.items || r2.data.agents || r2.data.rows);
          if (!isArr(more) || !more.length) break;
          allRows.push(...more);
        }
        DS.agents = allRows.map((x) => {
          const aid = x.agentId != null ? String(x.agentId) : String(x.id || '');
          const f = flowById(x.flowId), a = f && (f.agents || []).find((y) => String(y.id) === aid);
          if (f && a) return agentRow(f, a);
          const errs = isArr(x.errors) ? x.errors : (x.errorCount ? [{ kind: x.errorKind || 'error', count: +x.errorCount || 1 }] : []);
          const a2 = Object.assign({
            id: aid, name: x.label || x.name || aid, label: x.label, task: x.task, brief: x.brief, role: x.role, model: x.model, lab: x.lab,
            state: x.state, effort: x.effort || x.reasoningEffort, durS: x.durS, costUsd: x.costUsd, costClass: x.costClass,
            costEstimated: x.costEstimated, usageDeduped: x.usageDeduped, usageIncludedIn: x.usageIncludedIn, toolCalls: x.toolCalls, errors: errs,
            startedAt: x.startedTs ? x.startedTs * 1000 : x.startedAt, endedAt: x.endedTs ? x.endedTs * 1000 : x.endedAt,
            tokens: x.tokens || (x.tokensIn != null || x.tokensTotal != null ? { in: x.tokensIn || 0, cache: x.tokensCache || 0, out: x.tokensOut || 0 } : null),
          });
          return agentRow({ id: x.flowId, title: x.flowTitle || x.flowId, harness: x.harness, project: x.project }, a2);
        });
      } else { DS.agentsApi = false; DS.agents = deriveAgents(); }
    } catch (e) { DS.agentsApi = false; DS.agents = deriveAgents(); }
    return DS.agents;
  });
}
async function loadTimeline(fid) {
  const f = flowById(fid); if (!f) return null;
  const c = DS.timeline.get(fid);
  if (c && c.v === f.updatedAt) return c.data;
  if (DEMO || !DS.timelineApi) { DS.timeline.set(fid, { v: f.updatedAt, data: null }); return null; }
  return once('tl:' + fid, async () => {
    let data = null;
    try {
      const r = await getJ(`/api/flow/${EU(fid)}/timeline`);
      if (r.ok && r.data) data = r.data.timeline || r.data;
      else if (r.status === 404 && !(r.data && /flow/i.test(r.data.error || ''))) DS.timelineApi = false;
    } catch (e) { /* derive */ }
    DS.timeline.set(fid, { v: f.updatedAt, data });
    if (LENS === 'res') renderResources();
    return data;
  });
}
async function loadStats(rng) {
  const c = DS.stats.get(rng);
  if (c && Date.now() - c.ts < 15000) return c.data;
  if (DEMO) { const d = deriveStats(rng); DS.stats.set(rng, { ts: Date.now(), data: d }); if (LENS === 'res') setTimeout(renderResources, 0); return d; }
  return once('st:' + rng, async () => {
    let d = null;
    try { const r = await getJ(`/api/stats?scope=all&rng=${EU(rng)}`); if (r.ok && r.data && r.data.stats) d = r.data.stats; } catch (e) { /* derive */ }
    if (!d) d = deriveStats(rng);
    DS.stats.set(rng, { ts: Date.now(), data: d });
    if (LENS === 'res') renderResources();
    return d;
  });
}
/* client-side stats when /api/stats is unavailable (demo or older server) */
function deriveStats(rng) {
  const cut = rng === '24h' ? nowS() - 86400 : rng === '7d' ? nowS() - 7 * 86400 : -Infinity;
  const byModel = {}, top = [], step = rng === '24h' ? 3600 : rng === '7d' ? 6 * 3600 : 86400, B = {};
  let cost = 0, agents = 0, rated = 0, flowsN = 0, calls = 0, cin = 0, cread = 0;
  const ct = { cached: 0, uncached: 0, output: 0 };
  DS.order.forEach((fid) => {
    const f = flowById(fid); let hit = false;
    (f.agents || []).forEach((a) => {
      const sp = spanOf(a); if (sp && sp[1] < cut) return;
      if (!sp && cut > -Infinity) return;
      hit = true; agents++;
      const m = a.model || 'unknown', r = byModel[m] || (byModel[m] = { model: m, lab: a.lab || 'other', agents: 0, durS: 0, in: 0, cache: 0, cacheRead: 0, out: 0, toolCalls: 0, costUsd: 0, rated: 0, costEstimated: true });
      r.agents++; r.durS += workOf(a) || 0;
      const t = a.usageDeduped ? null : a.tokens;
      if (t) { r.in += +t.in || 0; r.cache += +t.cache || 0; r.cacheRead += +t.cache || 0; r.out += +t.out || 0; cin += (+t.in || 0) + (+t.cache || 0); cread += +t.cache || 0; }
      r.toolCalls += +a.toolCalls || 0; calls += +a.toolCalls || 0;
      const c = a.usageDeduped ? null : a.costUsd;
      if (c != null) {
        r.costUsd += +c; r.rated++; cost += +c; rated++;
        if (t) { const tot = (+t.in || 0) * 3 + (+t.cache || 0) * 0.3 + (+t.out || 0) * 15 || 1; ct.uncached += c * (+t.in || 0) * 3 / tot; ct.cached += c * (+t.cache || 0) * 0.3 / tot; ct.output += c * (+t.out || 0) * 15 / tot; }
      }
      if (sp) {
        const k0 = FLR(sp[0] / step), k1 = FLR(sp[1] / step), n = k1 - k0 + 1;
        for (let k = k0; k <= k1; k++) { const b = B[k] || (B[k] = { cost: 0, tok: 0, dur: 0 }); b.cost += (c || 0) / n; b.tok += t ? ((+t.in || 0) + (+t.cache || 0) + (+t.out || 0)) / n : 0; b.dur += (workOf(a) || 0) / n; }
      }
      top.push([aName(a), f.title, a.model, a.lab, a.state, RD(workOf(a) || 0), t ? +t.in || 0 : 0, t ? +t.cache || 0 : 0, t ? +t.out || 0 : 0, c, sp ? sp[0] : null, sp ? sp[1] : null, f.id, a.id, +a.toolCalls || 0]);
    });
    if (hit) flowsN++;
  });
  const ks = Object.keys(B).map(Number).sort((a, b) => a - b), t0 = ks.length ? ks[0] * step : FLR(nowS() / step) * step;
  top.sort((x, y) => (y[9] == null ? -1 : y[9]) - (x[9] == null ? -1 : x[9]));
  const rows = Object.values(byModel).sort((a, b) => b.costUsd - a.costUsd);
  rows.forEach((r) => { const tin = r.in + r.cache; r.cacheHitPct = tin ? RD(1000 * r.cacheRead / tin) / 10 : null; });
  return { scope: 'all', rng, flowsCount: flowsN, agentsCount: agents, ratedAgents: rated, now: RD(nowS()), costUsd: cost, cacheHitPct: cin ? RD(1000 * cread / cin) / 10 : null, toolCalls: calls,
    costByType: ct, buckets: { t0, step, derived: true, b: ks.map((k) => ({ t: k - ks[0], v: B[k] })) }, byModel: rows, topAgents: top.slice(0, 100) };
}
async function loadOutput(f, o) {
  if (!f || !o || o._loaded || o._err || /^(video|audio)$/.test(o.kind)) return o;
  if (DEMO) { if (o.body == null) o._err = 'Output content streams from the board server.'; else o._loaded = true; return o; }
  return once(`out:${f.id}|${o.id}`, async () => {
    try {
      const r = await getJ(`/api/output/${EU(f.id)}/${EU(o.id)}`);
      if (!r.ok || !r.data || r.data.ok === false) o._err = (r.data && r.data.error) || 'HTTP ' + r.status;
      else { ['body', 'messages', 'detail', 'size', 'path'].forEach((k) => { if (r.data[k] != null) o[k] = r.data[k]; }); o.truncated = !!r.data.truncated; o._loaded = true; }
    } catch (e) { o._err = (e && e.message) || 'Failed to load output'; }
    return o;
  });
}
async function loadCitation(fid, p, ln, ctx = 12) {
  const k = `${fid}|${p}|${ln}|${ctx}`;
  if (DS.files.has(k)) return DS.files.get(k);
  if (DEMO) { const res = { ok: false, error: 'File previews read from the project on the board server.' }; DS.files.set(k, res); return res; }
  return once('cit:' + k, async () => {
    let res;
    try { const r = await getJ(`/api/file?flow=${EU(fid)}&path=${EU(p)}&line=${EU(ln)}&ctx=${EU(ctx)}`); res = r.data || { ok: false, error: 'HTTP ' + r.status }; }
    catch (e) { res = { ok: false, error: (e && e.message) || 'Failed to load file' }; }
    DS.files.set(k, res); return res;
  });
}
async function loadMessages(tid) {
  if (!tid) return { err: 'No thread linked for this agent.' };
  if (DS.msgs.has(tid)) return { ms: DS.msgs.get(tid) };
  if (DEMO) return { ms: DEMO_MSGS };
  return once('msg:' + tid, async () => {
    try {
      const r = await getJ(`/api/thread/${EU(tid)}/messages?limit=8`);
      if (!r.ok || !r.data || r.data.ok === false) return { err: (r.data && r.data.error) || 'HTTP ' + r.status };
      const ms = r.data.messages || []; DS.msgs.set(tid, ms); return { ms };
    } catch (e) { return { err: (e && e.message) || 'Failed to load messages' }; }
  });
}

/* ---------- SSE: patch deltas in place; update → debounced refetch ---------- */
let SSE = null, SSE_T = 0, SSE_B = 1000, SSE_R = 0, LAST_PATCH_V = -1, LAST_PATCH_AT = 0;
function setConn(c) { if (DS.conn !== c) { DS.conn = c; renderHeader(); } }
function applyPatch(p) {
  if (!p || typeof p !== 'object') return false;
  const changed = new Set();
  if (p.flowSummaries && typeof p.flowSummaries === 'object') {
    const list = isArr(p.flowSummaries) ? p.flowSummaries : Object.values(p.flowSummaries);
    mergeFlows(list, false).changed.forEach((k) => changed.add(k));
  }
  if (isArr(p.removedFlowIds)) p.removedFlowIds.forEach((k) => { if (DS.flows.delete(k)) changed.add(k); });
  if (p.liveMetrics && typeof p.liveMetrics === 'object') {
    DS.flows.forEach((f) => {
      let hit = false;
      (f.agents || []).forEach((a) => { const m = p.liveMetrics[a.id] || p.liveMetrics[f.id + '|' + a.id]; if (m) { Object.assign(a, m); hit = true; } });
      if (hit) changed.add(f.id);
    });
  }
  if (p.activeDelta != null && isF(+p.activeDelta)) DS.activeCount = MX(0, (DS.activeCount || 0) + +p.activeDelta);
  const need = isArr(p.changedFlowIds) ? p.changedFlowIds.filter((k) => !changed.has(k) || k === CUR) : [];
  sortFlows();
  if (changed.size) onData(changed);
  need.forEach((k) => { DS.full.delete(k); if (k === CUR) hydrate(k, true); });
  if (need.some((k) => !DS.flows.has(k))) loadFlows(false);
  return changed.size > 0 || need.length > 0 || p.toVersion != null || p.activeDelta != null;
}
function connectSSE() {
  clearTimeout(SSE_R);
  if (DEMO) return;
  if (typeof EventSource === 'undefined') { setConn('offline'); return; }
  if (SSE) try { SSE.close(); } catch (e) { /* closed */ }
  const es = (SSE = new EventSource('/events'));
  es.onopen = () => { SSE_B = 1000; setConn('live'); };
  es.addEventListener('ready', () => setConn('live'));
  const refetch = () => { clearTimeout(SSE_T); SSE_T = setTimeout(() => { DS.stats.clear(); DS.msgs.clear(); loadFlows(false); if (SWITCH_OPEN || DS.activeLoaded) loadActive(); if (LENS === 'ledger' && LEDGER.sub === 'fleet') loadAgents().then(() => renderLedger()); }, 180); };
  es.addEventListener('update', (ev) => {
    setConn('live');
    let u = null; try { u = ev && ev.data ? JSON.parse(ev.data) : null; } catch (e) { /* non-json */ }
    if ((u && u.version != null && +u.version <= LAST_PATCH_V) || (Date.now() - LAST_PATCH_AT < 400)) return;
    refetch();
  });
  es.addEventListener('patch', (ev) => {
    setConn('live');
    let p = null; try { p = JSON.parse(ev.data); } catch (e) { /* bad frame */ }
    if (applyPatch(p)) {
      if (p && p.toVersion != null) LAST_PATCH_V = MX(LAST_PATCH_V, +p.toVersion);
      LAST_PATCH_AT = Date.now();
    } else refetch();
  });
  es.onerror = () => {
    if (es.readyState === 2) {
      if (navigator.onLine === false) { setConn('offline'); return; }
      setConn('reconnecting'); SSE_R = setTimeout(connectSSE, SSE_B); SSE_B = MN(15000, SSE_B * 2);
    } else setConn('reconnecting');
  };
}
on(window, 'online', () => { SSE_B = 1000; if (!SSE || SSE.readyState === 2) connectSSE(); loadFlows(false); });
on(window, 'offline', () => setConn('offline'));

/* ---------- one shared live clock: 1 Hz, paused when hidden, off when nothing is live ---------- */
let CLOCK = 0;
function syncClock() {
  const f = flowById(CUR);
  const want = !DOC.hidden && !!f && isFlowLive(f);
  if (want && !CLOCK) CLOCK = setInterval(tick, 1000);
  else if (!want && CLOCK) { clearInterval(CLOCK); CLOCK = 0; }
}
function tick() {
  qa('[data-live-t0]').forEach((el) => { const t0 = +el.dataset.liveT0; if (t0) el.textContent = fDur(nowS() - t0); });
  TICKS++;
  if (TICKS % 15 === 0) { if (LENS === 'map') renderMapFoot(); }
}
let TICKS = 0;
on(DOC, 'visibilitychange', syncClock);
