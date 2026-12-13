// ===== resources.js · zero-halftone overprint monograph spread =====
const RES = { sub: 'flow', rng: '24h', metric: 'cost', score: store.get('score', false), hl: null };
const linkWord = (M, id) => { const n = M.by[id]; if (!n) return ''; const vs = n.hub ? 'done' : vState(n.a, M.fid); return `<span class="link-word${isExc(vs) ? ' pk' : ''}" data-card="agent" data-id="${E(id)}" tabindex="0">${E(n.name)}</span>`; };
function branchOf(M) {
  const p = MAP.pin && M.by[MAP.pin];
  if (!p) return focusRoot() || M.top;
  if (p.kids.length || p.hub) return p.id;
  return p.parent || M.top;
}
function leadSentence(M, bid, sp) {
  const n = M.by[bid], kids = n.kids.map((k) => ({ id: k, s: sumSet(M, scopeIds(M, k, 'sub')) }));
  const priced = kids.filter((k) => k.s.cost != null).sort((a, b) => b.s.cost - a.s.cost);
  const unpriced = kids.filter((k) => k.s.cost == null && M.by[k.id].a && M.by[k.id].a.state !== 'queued');
  const need = kids.filter((k) => isExc(vState(M.by[k.id].a, M.fid)));
  const who = n.hub ? 'The council' : E(n.name) + '’s';
  if (!kids.length) return `${E(n.name)} works alone; everything below is its own.`;
  const childShare = (sp.kids.cost || 0) + (sp.deeper.cost || 0), own = sp.own.cost || 0;
  let s = `${who} ${n.hub ? 'seats carry all of its cost' : childShare >= own ? 'children carry most of its cost' : 'own work carries most of its cost'}`;
  if (priced.length) s += `: ${linkWord(M, priced[0].id)} is the largest priced ${n.hub ? 'seat' : 'child'}`;
  if (unpriced.length) s += `${priced.length ? ', and ' : ': '}${linkWord(M, unpriced[0].id)} has no price yet`;
  else if (need.length) s += `${priced.length ? ', and ' : ': '}${linkWord(M, need[0].id)} needs you`;
  return s + '.';
}
function costBarHTML(M, bid, sp) {
  const n = M.by[bid], segs = [];
  if (!n.hub && sp.own.cost) segs.push({ id: bid, k: 'own', c: sp.own.cost, name: n.name + ' (own)' });
  const unk = [];
  n.kids.forEach((k) => {
    const own = sumSet(M, [k]), deep = sumSet(M, M.desc(k));
    if (own.cost) segs.push({ id: k, k: 'kids', c: own.cost, name: M.by[k].name });
    if (deep.cost) segs.push({ id: k, k: 'deeper', c: deep.cost, name: M.by[k].name + ' · below' });
    if (own.cost == null && own.unrated) unk.push(k);
  });
  const tot = segs.reduce((a, s) => a + s.c, 0) || 1;
  const bar = segs.map((s) => `<i class="cb-${s.k}${RES.hl === s.id ? ' hl' : ''}" style="flex:${f2(MX(0.004, s.c / tot))}" data-card="agent" data-id="${E(s.id)}"></i>`).join('') + (unk.length ? `<i class="cb-unk" title="${unk.length} without a price"${termAttr({ name: 'No price yet', tag: unk.length + ' agent' + (unk.length > 1 ? 's' : ''), body: unk.map((k) => M.by[k].name).join(', ') + ' — counted in the floor (≥) only.' })}></i>` : '');
  return `<div class="costbar">${bar}</div><div class="splitlab big"><span><em>Own</em> ${E(costText(sp.own))}</span><span><em>Children</em> ${E(costText(sp.kids))}</span>${sp.deeper.count ? `<span><em>Deeper</em> ${E(costText(sp.deeper))}</span>` : ''}</div>`;
}
/* phase segments: timeline endpoint first, agent.segments next, else coarse span */
function segsFor(a, tl) {
  let s = null, quality = a.timelineSegments || (a.telemetryQuality && a.telemetryQuality.timelineSegments) || null;
  if (tl && isArr(tl.agents)) { const r = tl.agents.find((x) => String(x.id || x.agentId) === String(a.id)); if (r) { s = r.segments || r.phases || null; quality = r.segmentSource || r.timelineSegments || r.quality || quality; } }
  if (!s && isArr(a.segments)) s = a.segments;
  if (!s) return { segs: null, quality: quality || 'coarse_only' };
  const norm = s.map((x) => (isArr(x) ? { kind: x[0], t0: parseT(x[1]), t1: parseT(x[2]) } : { kind: x.kind || x.phase, t0: parseT(x.t0 != null ? x.t0 : x.start || x.startTs), t1: parseT(x.t1 != null ? x.t1 : x.end || x.endTs) })).filter((x) => x.t0 != null && x.t1 != null);
  return { segs: norm, quality: quality || 'measured' };
}
function rhythmHTML(M, ids, crit) {
  const s = sumSet(M, ids);
  if (s.t0 == null) return '<p class="soft">No timing recorded for this scope yet.</p>';
  const W = 560, H = RES.score ? 0 : 170, t0 = s.t0, t1 = MX(s.t1, t0 + 1), X = (t) => f2(((t - t0) / (t1 - t0)) * W);
  const axis = `<div class="axis"><span>0m</span><span>${fDur(t1 - t0)}</span></div>`;
  if (!RES.score) {
    const st = concurrency(M, ids), mx = MX(1, ...st.map((x) => x[1]));
    let d = `M0 ${H}`, prevY = H;
    st.forEach(([t, c]) => { const x = X(t), y = f2(H - 8 - (c / mx) * (H - 22)); d += `L${x} ${prevY}L${x} ${y}`; prevY = y; });
    d += `L${W} ${prevY}L${W} ${H}Z`;
    const cp = Array.from(crit).map((id) => M.by[id] && M.by[id].a && spanOf(M.by[id].a)).filter(Boolean);
    const c0 = cp.length ? MN(...cp.map((x) => x[0])) : null, c1 = cp.length ? MX(...cp.map((x) => x[1])) : null;
    return `<svg class="rhythm" viewBox="0 -12 ${W} ${H + 12}" preserveAspectRatio="none" aria-label="Concurrency over time"><path d="${d}" class="rh-area"/><path d="${d.replace(/L\d+(\.\d+)? \d+(\.\d+)?Z$/, '')}" class="rh-line"/>${c0 != null ? cp.slice().sort((a, b) => a[0] - b[0]).map((x, i) => `<line x1="${X(x[0])}" x2="${X(x[1])}" y1="-7" y2="-7" class="${i % 2 ? 'rh-crit2' : 'rh-crit'}"/><line x1="${X(x[0])}" x2="${X(x[0])}" y1="-11" y2="-3" class="rh-tick"/>`).join('') : ''}</svg>${axis}<p class="soft cap">Peak ${mx} at once${c0 != null ? ` · <span${termAttr({ name: 'Finish chain', body: 'The chain of agents whose end decided when this scope finished.', value: Array.from(crit).map((k) => M.by[k] && M.by[k].name).filter(Boolean).join(' → ') })} class="link-word">finish chain</span> on top` : ''}</p>`;
  }
  /* Execution Score: one row per agent */
  const tl = DS.timeline.get(M.fid), tld = tl && tl.data;
  let rows = ids.map((id) => M.by[id]).filter((n) => n && n.a).map((n) => ({ n, sp: spanOf(n.a) })).sort((a, b) => (a.sp ? a.sp[0] : Infinity) - (b.sp ? b.sp[0] : Infinity));
  const more = rows.length > 60 ? rows.length - 60 : 0; rows = rows.slice(0, 60);
  const RH = rows.length > 30 ? 10 : 18, LW = 128;
  let g = '';
  rows.forEach((r, i) => {
    const y = i * RH, a = r.n.a, vs = vState(a, M.fid), cls = isExc(vs) ? 'pk' : vs === 'done' || vs === 'calm' || vs === 'stopped' ? 'dn' : '';
    const onC = crit.has(r.n.id);
    g += `<g transform="translate(0 ${y})" class="srow ${cls}${onC ? ' crit' : ''}" data-card="agent" data-id="${E(r.n.id)}"><rect x="0" y="0" width="${LW + W}" height="${RH}" class="shit"/><text x="${LW - 8}" y="${RH * 0.7}" text-anchor="end">${E(trunc(r.n.name, 18))}</text>`;
    if (onC) g += `<rect x="${LW - 4}" y="2" width="2" height="${RH - 4}" class="kbar"/>`;
    if (!r.sp) { g += `<line x1="${LW}" x2="${LW + W}" y1="${RH / 2}" y2="${RH / 2}" class="snone"/></g>`; return; }
    const x0 = LW + +X(r.sp[0]), x1 = LW + +X(r.sp[1]), h = RH - 4, { segs, quality } = segsFor(a, tld);
    if (!segs || quality === 'coarse_only') g += `<rect x="${f2(x0)}" y="2" width="${f2(MX(1.5, x1 - x0))}" height="${h}" class="scoarse"/>`;
    else segs.forEach((sg) => {
      const sx = LW + +X(MX(t0, sg.t0)), ex = LW + +X(MN(t1, sg.t1)); if (ex - sx < 0.6) return;
      if (sg.kind === 'queued') g += `<line x1="${f2(sx)}" x2="${f2(ex)}" y1="${RH / 2}" y2="${RH / 2}" class="squeue"/>`;
      else if (sg.kind === 'waiting' || sg.kind === 'idle_wait' || sg.kind === 'idle') g += `<rect x="${f2(sx)}" y="${RH - 3}" width="${f2(ex - sx)}" height="1" class="sbar"/>`;
      else { const hh = sg.kind === 'tool' ? h * 0.6 : h; g += `<rect x="${f2(sx)}" y="${f2(2 + h - hh)}" width="${f2(ex - sx)}" height="${f2(hh)}" class="sbar"/>`; }
    });
    if (r.sp[2]) g += `<line x1="${f2(x1)}" x2="${f2(MN(LW + W, x1 + 26))}" y1="${RH / 2}" y2="${RH / 2}" class="stail"/>`;
    g += '</g>';
  });
  const HH = rows.length * RH;
  return `<svg class="score" viewBox="0 0 ${LW + W} ${HH}" width="100%" aria-label="Execution score">${g}</svg><div class="axis" style="margin-left:${f2(100 * LW / (LW + W))}%"><span>0m</span><span>${fDur(t1 - t0)}</span></div>
  <p class="soft cap legend-s"><span class="lg lg-m"></span>model <span class="lg lg-t"></span>tool <span class="lg lg-w"></span>waiting <span class="lg lg-q"></span>queued <span class="lg lg-c"></span>coarse only <span class="lg lg-o"></span>end unknown${more ? ` · ${more} more agents not drawn` : ''}</p>`;
}
function tokenCompHTML(s) {
  if (!s.tokens || !s.tokens.total) return '<p class="soft">Tokens not recorded for this scope.</p>';
  const t = s.tokens, tot = t.total;
  const seg = (k, v, nm, body) => (v ? `<i class="tk-${k}" style="flex:${f2(v / tot)}"${termAttr({ name: nm, value: fTok(v) + ' tokens · ' + RD(100 * v / tot) + '%', body })}></i>` : '');
  return `<div class="tokbar">${seg('in', t.in, 'Uncached input', 'Fresh prompt tokens, billed at the full input rate.')}${seg('cache', t.cache, 'Cached input', 'Prompt tokens read from cache, billed at a fraction of the input rate.')}${seg('out', t.out, 'Output', 'Tokens the models wrote, the most expensive kind.')}</div><div class="splitlab"><span><em>Uncached input</em> ${fTok(t.in)}</span><span><em>Cached input</em> ${fTok(t.cache)}</span><span><em>Output</em> ${fTok(t.out)}</span></div>`;
}
function byModelHTML(M, ids) {
  const by = {};
  ids.forEach((id) => { const a = M.by[id] && M.by[id].a; if (!a) return; const k = modelShort(a.model) || 'unknown'; (by[k] = by[k] || []).push(id); });
  const rows = Object.keys(by).map((k) => [k, sumSet(M, by[k])]).sort((a, b) => (b[1].cost || 0) - (a[1].cost || 0));
  return `<table class="bk-table"><caption><b>By model</b></caption><thead><tr><th>Model</th><th class="num">Agents</th><th class="num">Tokens</th><th class="num">Cost</th></tr></thead><tbody>${rows.map(([k, s]) => `<tr><td class="mono">${E(k)}</td><td class="num">${s.count}</td><td class="num">${s.tokens ? fTok(s.tokens.total) : '—'}</td>${s.cost == null ? missing() : `<td class="num">${E(costText(s))}</td>`}</tr>`).join('')}</tbody></table>`;
}
function kidsTableHTML(M, bid) {
  const n = M.by[bid];
  const list = (n.kids.length ? n.kids : [bid]).map((k) => ({ k, s: sumSet(M, scopeIds(M, k, 'sub')), vs: M.by[k].hub ? 'done' : vState(M.by[k].a, M.fid) })).sort((a, b) => STATE_ORDER[a.vs] - STATE_ORDER[b.vs] || (b.s.cost || 0) - (a.s.cost || 0));
  const need = list.filter((x) => isExc(x.vs)).length;
  const cap = need ? `${need === 1 ? 'One' : need} of ${E(n.name)}’s ${list.length} ${n.hub ? 'seats' : 'children'} need${need === 1 ? 's' : ''} you` : `${E(n.name)}’s ${list.length} ${n.hub ? 'seats' : list.length === 1 ? 'child' : 'children'}, worst state first`;
  return `<table class="bk-table"><caption><b>Table 2</b> ${cap}</caption><thead><tr><th>Agent</th><th>State</th><th class="num">Subtree work</th><th class="num">Subtree cost</th></tr></thead><tbody>${list.map((x) => { const nn = M.by[x.k]; return `<tr data-card="row" data-id="${E(x.k)}" tabindex="0" class="${x.k === MAP.pin ? 'is-key' : ''}"><td class="ag">${glyph(x.vs, 18, nn.kids.length ? 'sub' : 'worker')}<span class="nm">${E(trunc(nn.name, 26))}</span></td><td class="st${isExc(x.vs) ? ' alarm' : ''}">${STATE_WORD[x.vs]}</td><td class="num">${x.s.work != null ? fClock(x.s.work) : '—'}</td>${x.s.cost == null ? (nn.a && nn.a.state === 'queued' ? '<td class="num soft">$0.00</td>' : missing()) : `<td class="num">${E(costText(x.s))}</td>`}</tr>`; }).join('')}</tbody></table>`;
}
function flowSpreadHTML(M) {
  const bid = branchOf(M), n = M.by[bid], ids = scopeIds(M, bid, 'sub'), sp = splitOf(M, bid), s = sp.sub, crit = criticalPath(M);
  const critIn = new Set(Array.from(crit).filter((k) => ids.includes(k)));
  loadTimeline(M.fid);
  const title = bid === M.top ? (M.f.title || n.name) : n.name;
  return `<div class="spread">
  <header class="sp-hd"><h1>${E(title)} resources</h1><p class="lead">${leadSentence(M, bid, sp)}</p></header>
  <div class="sp-l">
    <div class="sp-k">Subtree cost</div><div class="hero">${E(costText(s))}</div>
    ${costBarHTML(M, bid, sp)}
    <p class="soft cap">${s.rated ? `priced from API rates · ${s.measured} measured` : 'no priced agents in this scope'}${s.unrated ? ` · ${s.unrated} without a price` : ''}</p>
    ${notesHTML(M, s)}
    <div class="sp-k2"><span>Execution rhythm</span><span class="subtabs sm"><button data-rscore="0" aria-selected="${!RES.score}">Silhouette</button><i>·</i><button data-rscore="1" aria-selected="${RES.score}">Score</button></span></div>
    ${rhythmHTML(M, ids, critIn)}
    ${timePairHTML(s)}
  </div>
  <div class="sp-r">
    ${kidsTableHTML(M, bid)}
    <div class="sp-k2"><span>Token composition</span></div>
    ${tokenCompHTML(s)}
    ${byModelHTML(M, ids)}
  </div></div>`;
}
/* ---------- all flows ---------- */
function bucketSeries(st) {
  const B = st && st.buckets; if (!B || !isArr(B.b) || !B.b.length) return null;
  const cols = B.cols || ['cost', 'in', 'cache', 'out', 'sav'];
  const ci = cols.indexOf('cost'), ii = cols.indexOf('in'), ki = cols.indexOf('cache'), oi = cols.indexOf('out');
  const pts = B.b.map((b) => {
    let cost = 0, tok = 0, dur = 0;
    if (b.v) { cost = b.v.cost; tok = b.v.tok; dur = b.v.dur; }
    else Object.values(b.l || {}).forEach((r) => { cost += +r[ci] || 0; tok += (+r[ii] || 0) + (+r[ki] || 0) + (+r[oi] || 0); for (let i = cols.length; i < r.length; i++) dur += +r[i] || 0; });
    return { t: B.t0 + b.t * B.step, cost, tok, dur };
  });
  return { pts, step: B.step };
}
function splineChart(ser, metric) {
  const W = 900, H = 210, P = ser.pts, v = (p) => (metric === 'cost' ? p.cost : metric === 'tokens' ? p.tok : p.dur / 3600);
  if (P.length < 2) return '<p class="soft">Not enough points for a curve yet.</p>';
  const t0 = P[0].t, t1 = P[P.length - 1].t, mx = MX(...P.map(v)) || 1;
  const X = (t) => ((t - t0) / MX(1, t1 - t0)) * W, Y = (y) => H - 10 - (y / mx) * (H - 30);
  const Q = P.map((p) => [X(p.t), Y(v(p))]);
  let d = `M${pt(Q[0][0], Q[0][1])}`;
  for (let i = 0; i < Q.length - 1; i++) { const p0 = Q[MX(0, i - 1)], p1 = Q[i], p2 = Q[i + 1], p3 = Q[MN(Q.length - 1, i + 2)]; d += `C${pt(p1[0] + (p2[0] - p0[0]) / 6, MN(H - 10, p1[1] + (p2[1] - p0[1]) / 6))} ${pt(p2[0] - (p3[0] - p1[0]) / 6, MN(H - 10, p2[1] - (p3[1] - p1[1]) / 6))} ${pt(p2[0], p2[1])}`; }
  let hatch = '';
  for (let x = 3; x < W; x += 6) { let yy = H - 10; for (let i = 0; i < Q.length - 1; i++) if (x >= Q[i][0] && x <= Q[i + 1][0]) { const k = (x - Q[i][0]) / MX(1e-6, Q[i + 1][0] - Q[i][0]); yy = Q[i][1] + (Q[i + 1][1] - Q[i][1]) * k; break; } if (yy < H - 12) hatch += `M${f2(x)} ${H - 10}V${f2(yy + 3)}`; }
  const fmt = (y) => (metric === 'cost' ? fUsd(y, { est: true }) : metric === 'tokens' ? fTok(y) : fDur(y * 3600));
  const dots = Q.map((q, i) => `<circle cx="${f2(q[0])}" cy="${f2(q[1])}" r="7" class="chit"${termAttr({ name: fWhen(P[i].t), tag: metric === 'time' ? 'agent time' : metric, value: E(fmt(v(P[i]))), body: 'Spread evenly across each agent\'s span, so the shape is an estimate.' })}/>`).join('');
  return `<svg class="spline" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><path d="${d}L${W} ${H - 10}L0 ${H - 10}Z" class="sp-area"/><path d="${hatch}" class="sp-hatch"/><path d="${d}" class="sp-line"/><line x1="0" x2="${W}" y1="${H - 10}" y2="${H - 10}" class="sp-base"/>${dots}</svg><div class="axis"><span>${E(fWhen(t0))}</span><span>peak ${E(fmt(mx))}</span><span>${E(fWhen(t1))}</span></div>`;
}
function allFlowsHTML() {
  const c = DS.stats.get(RES.rng), st = c && c.data;
  if (!st) { loadStats(RES.rng); return '<p class="soft pad">Loading usage…</p>'; }
  if (Date.now() - c.ts > 15000) loadStats(RES.rng);
  const ser = bucketSeries(st), word = { '24h': 'in the past 24 hours', '7d': 'in the past 7 days', all: 'across all time' }[RES.rng];
  const top = (st.topAgents || []).slice(0, 12);
  return `<div class="spread all">
  <header class="sp-hd"><h1>All flows</h1><p class="lead">${st.flowsCount || 0} workflows and ${st.agentsCount || 0} agents ${word}.</p>
  <div class="subtabs">${[['24h', 'Past 24h'], ['7d', '7 days'], ['all', 'All']].map(([k, t]) => `<button data-rrng="${k}" aria-selected="${RES.rng === k}">${t}</button>`).join('<i>·</i>')}</div></header>
  <div class="sp-l"><div class="sp-k">Total cost</div><div class="hero">${E(fUsd(st.costUsd || 0, { est: true, partial: (st.agentsCount || 0) > (st.ratedAgents || 0) }))}</div>
  <p class="soft cap">priced from API rates · ${st.ratedAgents || 0} of ${st.agentsCount || 0} agents priced${st.cacheHitPct != null ? ` · Cache hit ${st.cacheHitPct}%` : ''} · Tool calls ${fTok(st.toolCalls || 0)}</p>
  <div class="sp-k2"><span>Over time</span><span class="subtabs sm">${[['cost', 'Cost'], ['tokens', 'Tokens'], ['time', 'Time']].map(([k, t]) => `<button data-rmet="${k}" aria-selected="${RES.metric === k}">${t}</button>`).join('<i>·</i>')}</span></div>
  ${ser ? splineChart(ser, RES.metric) : '<p class="soft">No timed usage in this range.</p>'}
  <p class="soft cap">Hatched area: values are spread across each agent's span, not measured per minute.</p></div>
  <div class="sp-r"><table class="bk-table"><caption><b>By model</b></caption><thead><tr><th>Model</th><th class="num">Agents</th><th class="num">Tokens</th><th class="num">Cache hit</th><th class="num">Tool calls</th><th class="num">Cost</th></tr></thead><tbody>${(st.byModel || []).slice(0, 12).map((m) => `<tr><td class="mono">${E(trunc(modelShort(m.model), 22))}</td><td class="num">${E(+m.agents || 0)}</td><td class="num">${fTok((+m.in || 0) + (+m.cache || 0) + (+m.out || 0))}</td><td class="num">${m.cacheHitPct != null && isF(+m.cacheHitPct) ? E(RD(+m.cacheHitPct)) + '%' : '—'}</td><td class="num">${fTok(+m.toolCalls || 0)}</td>${m.rated ? `<td class="num">${E(fUsd(m.costUsd, { est: m.costEstimated !== false }))}</td>` : missing()}</tr>`).join('')}</tbody></table>
  <table class="bk-table"><caption><b>By agent</b> most expensive first</caption><thead><tr><th>Agent</th><th>Workflow</th><th class="num">Tokens</th><th class="num">Cost</th></tr></thead><tbody>${top.map((r) => `<tr data-jump="${E(r[12] + '|' + r[13])}" tabindex="0"><td class="ag"><span class="nm">${E(trunc(r[0], 24))}</span></td><td class="soft">${E(trunc(r[1], 20))}</td><td class="num">${fTok((r[6] || 0) + (r[7] || 0) + (r[8] || 0))}</td>${r[9] == null ? missing() : `<td class="num">${E(fUsd(r[9], { est: true }))}</td>`}</tr>`).join('')}</tbody></table></div></div>`;
}
function renderResources() {
  const el = $('lensRes'); if (!el || LENS !== 'res') return;
  const M = CUR_M;
  const tabs = `<div class="subtabs top" role="tablist"><button role="tab" data-rsub="flow" aria-selected="${RES.sub === 'flow'}">${MAP.pin && M && M.by[MAP.pin] ? 'Selected branch' : focusRoot() ? 'Focused branch' : 'This workflow'}</button><i>·</i><button role="tab" data-rsub="all" aria-selected="${RES.sub === 'all'}">All flows</button></div>`;
  const body = RES.sub === 'all' ? allFlowsHTML() : M && M.top ? flowSpreadHTML(M) : `<p class="soft pad">${DS.loaded ? 'No agents in this workflow.' : 'Loading…'}</p>`;
  const sc = el.scrollTop;
  setHTML(el, `<div class="page wide">${tabs}${body}</div>`);
  el.scrollTop = sc;
}
