// ===== model.js · flow → tree model, rollups, time, critical path =====
/*
  buildModel(flow) → M
  M.list: nodes, M.by[id], M.top (root or hub id), M.n (real agents)
  node = {id, a, name, kind: root|sub|worker|hub, parent, kids[], depth, hub?}
*/
function buildModel(f) {
  const ag = (f && f.agents) || [];
  const by = {}, list = [];
  ag.forEach((a) => { if (!a || a.id == null || by[a.id]) return; const n = { id: String(a.id), a, name: aName(a), kids: [], parent: null, depth: 0, kind: 'worker' }; by[n.id] = n; list.push(n); });
  list.forEach((n) => {
    let p = n.a.parent != null ? String(n.a.parent) : null;
    if (p && by[p] && p !== n.id) {
      /* break cycles defensively */
      let q = p, guard = 0, cyc = false;
      while (q && guard++ < 64) { if (q === n.id) { cyc = true; break; } q = by[q] && by[q].a.parent != null ? String(by[q].a.parent) : null; }
      if (!cyc) { n.parent = p; by[p].kids.push(n.id); }
    }
  });
  let roots = list.filter((n) => !n.parent);
  let top = null;
  if (roots.length === 1) top = roots[0].id;
  else if (roots.length > 1) {
    /* prefer an explicit root role */
    const r = roots.find((n) => n.a.role === 'root' || n.a.role === 'coordinator' || n.a.role === 'chair');
    if (r && roots.length > 1 && f.kind !== 'committee') {
      roots.forEach((n) => { if (n !== r) { n.parent = r.id; r.kids.push(n.id); } });
      top = r.id;
    } else {
      const hub = { id: '__hub', a: null, name: (f.decision && f.decision.word) || f.title || 'Flow', kids: roots.map((n) => n.id), parent: null, depth: 0, kind: 'hub', hub: true };
      roots.forEach((n) => { n.parent = '__hub'; });
      by.__hub = hub; list.unshift(hub); top = '__hub';
    }
  }
  const walk = (id, d) => { const n = by[id]; n.depth = d; n.kids.forEach((k) => walk(k, d + 1)); };
  if (top) walk(top, 0);
  list.forEach((n) => { if (n.hub) return; n.kind = n.id === top ? 'root' : n.kids.length ? 'sub' : 'worker'; });
  const M = { f, fid: f.id, by, list, top, n: list.filter((n) => !n.hub).length, maxDepth: list.reduce((m, n) => MX(m, n.depth), 0) };
  M.desc = (id) => { const out = []; const w = (k) => by[k].kids.forEach((c) => { out.push(c); w(c); }); if (by[id]) w(id); return out; };
  M.anc = (id) => { const out = []; let p = by[id] && by[id].parent; while (p) { out.push(p); p = by[p] && by[p].parent; } return out; };
  M.lineage = (id) => new Set([id, ...M.anc(id), ...M.desc(id)]);
  return M;
}
/* time of one agent (epoch s); running agents tick to now */
function spanOf(a) {
  if (!a) return null;
  const t0 = parseT(a.startedAt);
  if (t0 == null) return null;
  let t1 = parseT(a.endedAt), open = false;
  if (t1 == null) {
    if (LIVE_STATES[a.state] || a.state === 'stale') { t1 = a.state === 'stale' && a.lastActivityAt ? parseT(a.lastActivityAt) || nowS() : nowS(); open = true; }
    else if (a.durS != null && isF(+a.durS)) t1 = t0 + +a.durS;
    else { t1 = t0; open = true; }
  }
  return [t0, MX(t0, t1), open];
}
function workOf(a) {
  if (!a) return null;
  if (LIVE_STATES[a.state] || a.state === 'stale') { const s = spanOf(a); if (s && !(a.state === 'queued' && s[1] === s[0])) return s[1] - s[0]; if (a.durS != null) return +a.durS; return null; }
  return a.durS != null && isF(+a.durS) ? +a.durS : (() => { const s = spanOf(a); return s && !s[2] ? s[1] - s[0] : null; })();
}
function unionDur(iv) {
  if (!iv.length) return 0;
  const s = iv.slice().sort((x, y) => x[0] - y[0]);
  let tot = 0, lo = s[0][0], hi = s[0][1];
  for (let i = 1; i < s.length; i++) { const [a, b] = s[i]; if (a <= hi) hi = MX(hi, b); else { tot += hi - lo; lo = a; hi = b; } }
  return tot + hi - lo;
}
/* sum a set of agent ids with zero double counting: deduped agents carry no billable usage */
function sumSet(M, ids) {
  const set = new Set(ids);
  let cost = 0, rated = 0, unrated = 0, est = false, measured = 0, tin = 0, tcache = 0, tout = 0, tokKnown = 0, work = 0, workKnown = 0, calls = 0;
  const iv = [], elsewhere = {}, deduped = [];
  set.forEach((id) => {
    const n = M.by[id]; if (!n || !n.a) return;
    const a = n.a;
    if (a.usageDeduped) {
      deduped.push(id);
      const own = a.usageIncludedIn && String(a.usageIncludedIn);
      if (own && !set.has(own)) elsewhere[own] = (elsewhere[own] || 0) + 1;
    } else {
      if (a.costClass !== 'none' && a.costUsd != null && isF(+a.costUsd)) { cost += +a.costUsd; rated++; if (a.costEstimated !== false && a.costClass !== 'measured') est = true; else measured++; }
      else if (a.state !== 'queued') unrated++;
      if (a.tokens) { tin += +a.tokens.in || 0; tcache += +a.tokens.cache || 0; tout += +a.tokens.out || 0; tokKnown++; }
      calls += +a.toolCalls || 0;
    }
    const w = workOf(a); if (w != null) { work += w; workKnown++; }
    const sp = spanOf(a); if (sp) iv.push([sp[0], sp[1]]);
  });
  const active = unionDur(iv);
  const t0 = iv.length ? MN(...iv.map((x) => x[0])) : null, t1 = iv.length ? MX(...iv.map((x) => x[1])) : null;
  return {
    count: set.size, cost: rated ? cost : null, rated, unrated, partial: unrated > 0 || Object.keys(elsewhere).length > 0, est, measured,
    tokens: tokKnown ? { in: tin, cache: tcache, out: tout, total: tin + tcache + tout } : null,
    work: workKnown ? work : null, active: iv.length ? active : null, span: t0 != null ? t1 - t0 : null, t0, t1,
    par: active > 0 && workKnown ? work / active : null, elsewhere, deduped, calls,
  };
}
function scopeIds(M, id, scope) {
  const n = M.by[id]; if (!n) return [];
  if (scope === 'own') return n.hub ? [] : [id];
  if (scope === 'kids') return (n.hub ? [] : [id]).concat(n.kids);
  return (n.hub ? [] : [id]).concat(M.desc(id));
}
function costText(s) { return s.cost == null ? (s.unrated ? '⌜Unknown⌟' : '—') : fUsd(s.cost, { partial: s.partial, est: s.est }); }
/* split: own + direct children + deeper = subtree (disjoint) */
function splitOf(M, id) {
  const n = M.by[id], kids = n ? n.kids : [];
  const deeper = []; kids.forEach((k) => deeper.push(...M.desc(k)));
  return { own: sumSet(M, n && !n.hub ? [id] : []), kids: sumSet(M, kids), deeper: sumSet(M, deeper), sub: sumSet(M, scopeIds(M, id, 'sub')) };
}
/* critical path: effective finish F(u) = max(own end, F(children)); walk from top to argmax child */
function criticalPath(M) {
  const F = {};
  const fin = (id) => {
    if (F[id] != null) return F[id];
    const n = M.by[id], sp = n.a ? spanOf(n.a) : null;
    let v = sp ? sp[1] : -Infinity;
    n.kids.forEach((k) => { v = MX(v, fin(k)); });
    return (F[id] = v);
  };
  const path = [];
  let cur = M.top, guard = 0;
  while (cur && guard++ < 64) {
    path.push(cur);
    const n = M.by[cur]; if (!n.kids.length) break;
    let best = null, bv = -Infinity;
    n.kids.forEach((k) => { const v = fin(k); if (v > bv) { bv = v; best = k; } });
    const own = n.a && spanOf(n.a);
    if (!best || (own && own[1] >= bv && !n.hub && path.length > 1)) break;
    cur = best;
  }
  return new Set(path);
}
/* concurrency silhouette: [[t, count], ...] steps */
function concurrency(M, ids) {
  const ev = [];
  ids.forEach((id) => { const n = M.by[id]; const sp = n && n.a && spanOf(n.a); if (sp && sp[1] > sp[0]) { ev.push([sp[0], 1]); ev.push([sp[1], -1]); } });
  ev.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const out = []; let c = 0;
  ev.forEach(([t, d]) => { c += d; if (out.length && out[out.length - 1][0] === t) out[out.length - 1][1] = c; else out.push([t, c]); });
  return out;
}
/* needs-you list for one flow: waiting agents + unacknowledged failures */
function needsOf(f) {
  const out = [];
  (f.agents || []).forEach((a) => {
    const vs = vState(a, f.id);
    if (vs === 'waiting' || vs === 'failed') out.push({ f, a, vs });
  });
  return out;
}
/* role tag for cards: "worker · under Relay" / "root · 2 branches" */
function roleTag(M, n) {
  if (!n) return '';
  if (n.hub) return 'council · ' + n.kids.length + ' seats';
  const role = (n.a && n.a.role && n.a.role !== 'worker' ? n.a.role : n.kind === 'root' ? 'root' : n.kind === 'sub' ? 'orchestrator' : 'worker');
  if (n.kind === 'root') return role + ' · ' + n.kids.length + (n.kids.length === 1 ? ' branch' : ' branches');
  const p = M.by[n.parent];
  return role + (p ? ' · under ' + trunc(p.name, 22) : '');
}
