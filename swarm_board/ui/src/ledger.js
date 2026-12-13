// ===== ledger.js · book-page table, fleet explorer with facets, pin-to-compare =====
const LEDGER = { sub: 'flow', sort: { k: null, dir: 1 }, rowScope: {}, collapsed: new Set(), cfid: null, q: '', facets: {}, live: false, minCost: '', minDur: '', limit: 300, fsort: { k: 'recent', dir: -1 }, pop: false };
let SAVED = store.get('views', []);
const CMP = [];
const SCOPE_CYC = { own: 'kids', kids: 'sub', sub: 'own' }, SCOPE_SHORT = { own: 'Own', kids: '+Kids', sub: 'Subtree' };
const missing = (t = 'Unknown') => `<td class="num missing"><span>${t}</span></td>`;
function rowStats(M, n) {
  const sc = n.kids.length ? LEDGER.rowScope[n.id] || 'own' : 'own';
  return { sc, s: sumSet(M, scopeIds(M, n.id, sc)) };
}
function costCell(M, n, s) {
  const a = n.a;
  if (s.count === 1 && a.usageDeduped) return `<td class="num soft" title="Usage billed under its session owner">in ${E(trunc((M.by[a.usageIncludedIn] || {}).name || 'owner', 12))}</td>`;
  if (s.cost == null) return a.state === 'queued' && s.count === 1 ? '<td class="num soft">—</td>' : missing();
  return `<td class="num">${E(fUsd(s.cost, { partial: s.partial, est: s.est }))}</td>`;
}
function sortVal(M, n, k) {
  const a = n.a || {}, { s } = rowStats(M, n);
  switch (k) {
    case 'agent': return n.name.toLowerCase();
    case 'state': return STATE_ORDER[vState(a, M.fid)];
    case 'effort': return ['low', 'medium', 'high', 'xhigh', 'max'].indexOf(effortOf(a));
    case 'active': return s.active == null ? -1 : s.active;
    case 'work': return s.work == null ? -1 : s.work;
    case 'tokens': return s.tokens ? s.tokens.total : -1;
    case 'cost': return s.cost == null ? -1 : s.cost;
    default: return 0;
  }
}
function flowTableHTML(M, o) {
  o = o || {};
  const compact = !!o.compact, srt = LEDGER.sort;
  /* drilled down on the map: the table opens at the focused branch (o.root, narrowed to o.only) */
  const root = o.root && M.by[o.root] ? o.root : M.top, only = o.only ? new Set(o.only) : null, branch = root !== M.top || !!only;
  if (LEDGER.cfid !== M.fid) { LEDGER.cfid = M.fid; LEDGER.collapsed = new Set(); LEDGER.rowScope = {}; if (M.n > 40) M.list.forEach((n) => { if (n.depth >= (M.by[M.top].hub ? 2 : 2) && n.kids.length) LEDGER.collapsed.add(n.id); }); }
  const rows = [];
  const walk = (id, depth) => {
    const n = M.by[id];
    if (!n.hub) rows.push([n, depth]);
    if (LEDGER.collapsed.has(id) && !n.hub) return;
    let ks = n.kids.slice();
    if (only && id === root) ks = ks.filter((k) => only.has(k));
    if (srt.k) ks.sort((x, y) => { const a = sortVal(M, M.by[x], srt.k), b = sortVal(M, M.by[y], srt.k); return (a < b ? -1 : a > b ? 1 : 0) * srt.dir; });
    ks.forEach((k) => walk(k, n.hub ? depth : depth + 1));
  };
  if (branch) LEDGER.collapsed.delete(root);
  if (root) walk(root, 0);
  const th = (k, t, num) => `<th${num ? ' class="num"' : ''}><button data-sort="${k}"${srt.k === k ? ` aria-sort="${srt.dir > 0 ? 'ascending' : 'descending'}"` : ''}>${t}${srt.k === k ? (srt.dir > 0 ? ' ↑' : ' ↓') : ''}</button></th>`;
  const head = compact ? `<tr>${th('agent', 'Agent')}${th('state', 'State')}${th('work', 'Work', 1)}${th('cost', 'Cost', 1)}</tr>`
    : `<tr>${th('agent', 'Agent')}${th('state', 'State')}${th('effort', 'Effort')}${th('active', 'Active', 1)}${th('work', 'Agent work', 1)}${th('tokens', 'Tokens', 1)}${th('cost', 'Cost', 1)}</tr>`;
  const body = rows.map(([n, d]) => {
    const a = n.a, vs = vState(a, M.fid), { sc, s } = rowStats(M, n), eff = effortOf(a), kids = n.kids.length;
    const caret = kids ? `<button class="caret" data-collapse="${E(n.id)}" aria-label="${LEDGER.collapsed.has(n.id) ? 'Expand' : 'Collapse'} ${E(n.name)}">${LEDGER.collapsed.has(n.id) ? '▸' : '▾'}</button>` : '<span class="caret"></span>';
    const scope = kids ? `<button class="scyc" data-rscope="${E(n.id)}" title="Cycle Own · +Kids · Subtree">${SCOPE_SHORT[sc]}</button>` : '';
    const name = `<td class="ag" style="padding-left:${10 + d * 16}px">${caret}${glyph(vs, 18, kids ? 'sub' : 'worker')}<span class="nm">${E(trunc(n.name, compact ? 22 : 40))}</span>${kids && !compact ? `<span class="kc">${M.desc(n.id).length}</span>` : ''}${scope}</td>`;
    const stc = `<td class="st${isExc(vs) ? ' alarm' : ''}">${STATE_WORD[vs]}</td>`;
    const live = a.state === 'running' && parseT(a.startedAt) && sc === 'own';
    const act = s.active == null ? (a.state === 'queued' ? '<td class="num soft">—</td>' : missing()) : `<td class="num"${live ? ` data-live-t0="${parseT(a.startedAt)}"` : ''}>${fDur(s.active)}</td>`;
    const wk = s.work == null ? (a.state === 'queued' ? '<td class="num soft">—</td>' : missing()) : `<td class="num">${fDur(s.work)}</td>`;
    const tk = s.tokens ? `<td class="num">${fTok(s.tokens.total)}</td>` : a.state === 'queued' || a.usageDeduped ? '<td class="num soft">—</td>' : missing();
    const cls = (n.id === MAP.pin ? 'is-key' : '') + (MAP.scope && MAP.pin && scopeIds(M, MAP.pin, MAP.scope).includes(n.id) && n.id !== MAP.pin ? ' is-scope' : '');
    return `<tr data-card="row" data-id="${E(n.id)}" tabindex="0" class="${cls}">${name}${stc}${compact ? wk + costCell(M, n, s) : `<td class="soft">${eff ? E(eff) : '—'}</td>${act}${wk}${tk}${costCell(M, n, s)}`}</tr>`;
  }).join('');
  const ids = !branch ? M.list.filter((n) => !n.hub).map((n) => n.id) : only ? (M.by[root].hub ? [] : [root]).concat(...Array.from(only).map((k) => [k, ...M.desc(k)])) : scopeIds(M, root, 'sub');
  const all = sumSet(M, ids);
  const cap = compact ? '' : `<caption><b>Table 1</b> ${branch ? 'Branch · ' + E(M.by[root].name) + (only ? ' · ' + only.size + ' workers' : '') : E(M.f.title || 'Workflow')} · ${ids.length} agents · ${E(costText(all))}${all.rated ? ` · <span class="soft">priced from API rates · ${all.measured} measured</span>` : ''}</caption>`;
  return `<table class="bk-table${compact ? ' compact' : ''}">${cap}<thead>${head}</thead><tbody>${body}</tbody></table>`;
}
function syncLedgerMarks() {
  qa('tr[data-id]').forEach((tr) => {
    const id = tr.dataset.id;
    tr.classList.toggle('is-key', id === MAP.pin);
    tr.classList.toggle('is-wash', id === MAP.hover && id !== MAP.pin);
  });
}
function hoverRow(id, onOff) {
  if (LENS !== 'map' && !(LENS === 'ledger' && LEDGER.sub === 'flow')) return;
  if (!CUR_M || !CUR_M.by[id]) return;
  MAP.hover = onOff ? id : null;
  if (LENS === 'map') { light(); if (CARD.src === 'map') hideCard(); } else syncLedgerMarks();
}

/* ---------- fleet ---------- */
const FACETS = [['state', 'State', (r) => STATE_WORD[r.vs]], ['lab', 'Lab', (r) => LAB_NAME[r.lab] || r.lab], ['model', 'Model', (r) => modelShort(r.model) || 'unknown'], ['effort', 'Effort', (r) => r.effort || 'not recorded'],
  ['role', 'Role', (r) => r.role], ['harness', 'Harness', (r) => HARNESS_NAME[r.harness] || r.harness || 'other'], ['project', 'Project', (r) => r.project || '—'], ['err', 'Error kind', (r) => (r.errKind ? ERR_WORD(r.errKind) : null)]];
function fleetRows() {
  const rows = DS.agents || [];
  const q = LEDGER.q.trim(), F = LEDGER.facets, minC = parseFloat(LEDGER.minCost), minD = parseFloat(LEDGER.minDur) * 60;
  let out = rows.filter((r) => {
    if (LEDGER.live && !r.live) return false;
    for (const [k, , fn] of FACETS) { const set = F[k]; if (set && set.size && !set.has(fn(r))) return false; }
    if (isF(minC) && !(r.cost >= minC)) return false;
    if (isF(minD) && !(r.work >= minD)) return false;
    return true;
  });
  if (q) out = out.map((r) => [r, MX(fuzzy(q, r.name), fuzzy(q, r.task) * 0.6, fuzzy(q, r.flowTitle) * 0.5, fuzzy(q, r.model) * 0.5)]).filter((x) => x[1] > 0).sort((a, b) => b[1] - a[1]).map((x) => x[0]);
  else {
    const k = LEDGER.fsort.k, d = LEDGER.fsort.dir;
    const val = (r) => (k === 'recent' ? r.t0 || 0 : k === 'cost' ? (r.cost == null ? -1 : r.cost) : k === 'tokens' ? (r.tokens == null ? -1 : r.tokens) : k === 'active' ? (r.active == null ? -1 : r.active) : k === 'state' ? -STATE_ORDER[r.vs] : k === 'agent' ? r.name.toLowerCase() : k === 'flow' ? r.flowTitle.toLowerCase() : k === 'model' ? r.model : k === 'effort' ? ['low', 'medium', 'high', 'xhigh', 'max'].indexOf(r.effort) : 0);
    out = out.slice().sort((a, b) => { const x = val(a), y = val(b); return (x < y ? -1 : x > y ? 1 : 0) * d; });
  }
  return out;
}
function facetsActive() { let n = Object.values(LEDGER.facets).reduce((a, s) => a + (s ? s.size : 0), 0); if (LEDGER.live) n++; if (LEDGER.minCost) n++; if (LEDGER.minDur) n++; return n; }
function facetPopHTML() {
  const rows = DS.agents || [];
  let h = '<div class="fpop" role="dialog" aria-label="Filters">';
  FACETS.forEach(([k, t, fn]) => {
    const cnt = {}; rows.forEach((r) => { const v = fn(r); if (v != null) cnt[v] = (cnt[v] || 0) + 1; });
    const vals = Object.keys(cnt).sort((a, b) => (a === 'not recorded') - (b === 'not recorded') || cnt[b] - cnt[a]).slice(0, 14);
    if (!vals.length) return;
    const set = LEDGER.facets[k] || new Set();
    h += `<div class="fgrp"><h4>${t}</h4><div>${vals.map((v) => `<button class="fchip${v === 'not recorded' ? ' nr' : ''}" data-facet="${k}" data-val="${E(v)}" aria-pressed="${set.has(v)}">${E(v)} <em>${cnt[v]}</em></button>`).join('')}</div></div>`;
  });
  h += `<div class="fgrp"><h4>Thresholds</h4><div class="thr"><label>Cost ≥ $<input id="fMinCost" inputmode="decimal" value="${E(LEDGER.minCost)}" size="5"></label><label>Runtime ≥ <input id="fMinDur" inputmode="decimal" value="${E(LEDGER.minDur)}" size="4"> min</label><button class="fchip" data-act="flive" aria-pressed="${LEDGER.live}">Live only</button></div></div>`;
  h += `<div class="fgrp"><h4>Saved views</h4><div class="thr"><input id="fViewName" placeholder="Name this view" size="16"><button class="qbtn" data-act="vsave">Save</button><button class="qbtn" data-act="vclear">Clear filters</button></div><div>${SAVED.map((v, i) => `<span class="vchip"><button class="fchip" data-view="${i}">${E(v.name)}</button><button class="vx" data-vdel="${i}" aria-label="Delete ${E(v.name)}">×</button></span>`).join('') || '<span class="soft">None yet.</span>'}</div></div>`;
  return h + '</div>';
}
function fleetHTML() {
  if (!DS.agents) { loadAgents().then(() => renderLedger()); return '<p class="soft pad">Loading the fleet index…</p>'; }
  const rows = fleetRows(), shown = rows.slice(0, LEDGER.limit), fa = facetsActive(), fs = LEDGER.fsort;
  const th = (k, t, num) => `<th${num ? ' class="num"' : ''}><button data-fsort="${k}">${t}${fs.k === k ? (fs.dir > 0 ? ' ↑' : ' ↓') : ''}</button></th>`;
  const tot = rows.reduce((a, r) => a + (r.cost || 0), 0), unr = rows.filter((r) => r.cost == null && !r.deduped && r.state !== 'queued').length;
  let h = `<div class="fbar"><label class="fsearch"><span>/</span><input id="fleetQ" placeholder="Search ${rows.length === (DS.agents || []).length ? DS.agents.length : rows.length + ' of ' + DS.agents.length} agents across every workflow" value="${E(LEDGER.q)}" autocomplete="off"></label><button class="qbtn${fa ? ' on' : ''}" data-act="facets" aria-expanded="${LEDGER.pop}">Filters${fa ? ' · ' + fa : ''}</button></div>`;
  if (LEDGER.pop) h += facetPopHTML();
  h += `<table class="bk-table fleet"><caption><b>All agents</b> ${rows.length} shown · ${E(fUsd(tot, { partial: unr > 0, est: true }))}${unr ? ` · <span class="soft">${unr} unpriced</span>` : ''}</caption><thead><tr>${th('agent', 'Agent')}${th('flow', 'Workflow')}${th('state', 'State')}${th('model', 'Model')}${th('effort', 'Effort')}${th('active', 'Active', 1)}${th('tokens', 'Tokens', 1)}${th('cost', 'Cost', 1)}</tr></thead><tbody>`;
  h += shown.map((r) => `<tr data-card="fleet" data-id="${E(r.flowId + '|' + r.id)}" tabindex="0"><td class="ag">${glyph(r.vs, 18)}<span class="nm">${E(trunc(r.name, 34))}</span></td><td class="soft">${E(trunc(r.flowTitle, 26))}</td><td class="st${isExc(r.vs) ? ' alarm' : ''}">${STATE_WORD[r.vs]}</td><td class="soft mono">${E(trunc(modelShort(r.model), 18) || '—')}</td><td class="soft">${E(r.effort || '—')}</td>${r.active == null ? (r.state === 'queued' ? '<td class="num soft">—</td>' : missing()) : `<td class="num">${fDur(r.active)}</td>`}${r.tokens == null ? '<td class="num soft">—</td>' : `<td class="num">${fTok(r.tokens)}</td>`}${r.cost == null ? (r.deduped ? '<td class="num soft">in owner</td>' : r.state === 'queued' ? '<td class="num soft">—</td>' : missing()) : `<td class="num">${E(fUsd(r.cost, { est: r.est }))}</td>`}</tr>`).join('');
  h += '</tbody></table>';
  if (rows.length > shown.length) h += `<button class="qbtn more" data-act="fmore">Show ${MN(300, rows.length - shown.length)} more of ${rows.length - shown.length}</button>`;
  return h;
}
function renderLedger() {
  const el = $('lensLedger'); if (!el || LENS !== 'ledger') return;
  const M = CUR_M;
  const tabs = `<div class="subtabs" role="tablist"><button role="tab" data-lsub="flow" aria-selected="${LEDGER.sub === 'flow'}">This workflow</button><i>·</i><button role="tab" data-lsub="fleet" aria-selected="${LEDGER.sub === 'fleet'}">All agents</button></div>`;
  let body;
  if (LEDGER.sub === 'fleet') body = fleetHTML();
  else body = M && M.top ? branchBarHTML(M) + flowTableHTML(M, { root: focusRoot(), only: MAP.focusOnly && MAP.focusOnly.ids }) : `<p class="soft pad">${DS.loaded ? 'No agents in this workflow.' : 'Loading…'}</p>`;
  const ae = DOC.activeElement, keep = ae && ae.id && /^(fleetQ|fMinCost|fMinDur|fViewName)$/.test(ae.id) ? [ae.id, ae.selectionStart, ae.selectionEnd] : null;
  const sc = el.scrollTop;
  setHTML(el, `<div class="page">${tabs}${body}</div>`);
  el.scrollTop = sc;
  if (keep) { const x = $(keep[0]); if (x) { x.focus({ preventScroll: true }); try { x.setSelectionRange(keep[1], keep[2]); } catch (e) { /* number input */ } } }
}
/* while drilled down on the map, the ledger says which branch it shows and how to widen it */
function branchBarHTML(M) {
  const id = focusRoot(); if (!id) return '';
  const crumbs = [`<button data-crumb="-1">${E(trunc(M.by[M.top].name, 22))}</button>`];
  MAP.focusStack.forEach((k, i) => { if (k !== M.top && M.by[k]) crumbs.push(i === MAP.focusStack.length - 1 && !MAP.focusOnly ? `<b>${E(trunc(M.by[k].name, 28))}</b>` : `<button data-crumb="${i}">${E(trunc(M.by[k].name, 22))}</button>`); });
  if (MAP.focusOnly) crumbs.push(`<b>own workers · ${MAP.focusOnly.ids.length}</b>`);
  return `<div class="lbranch"><em>Focused branch</em>${crumbs.join('<i>›</i>')}<button class="qbtn" data-crumb="-1">Whole workflow</button></div>`;
}
function useSavedView(v) { LEDGER.q = v.q || ''; LEDGER.live = !!v.live; LEDGER.minCost = v.minCost || ''; LEDGER.minDur = v.minDur || ''; LEDGER.facets = {}; Object.keys(v.facets || {}).forEach((k) => { LEDGER.facets[k] = new Set(v.facets[k]); }); LEDGER.limit = 300; }
function saveView(name) {
  const f = {}; Object.keys(LEDGER.facets).forEach((k) => { if (LEDGER.facets[k].size) f[k] = Array.from(LEDGER.facets[k]); });
  SAVED = SAVED.filter((v) => v.name !== name).concat([{ name, q: LEDGER.q, live: LEDGER.live, minCost: LEDGER.minCost, minDur: LEDGER.minDur, facets: f }]).slice(-12);
  store.set('views', SAVED);
}

/* ---------- pin-to-compare tray (P) ---------- */
function toggleCompare(fid, id) {
  const i = CMP.findIndex((c) => c.fid === fid && c.id === id);
  if (i >= 0) CMP.splice(i, 1);
  else { if (CMP.length >= 4) CMP.shift(); const f = flowById(fid), M = f && buildModel(f); CMP.push({ fid, id, scope: M && M.by[id] && M.by[id].kids.length ? 'sub' : 'own' }); }
  renderTray();
}
function renderTray() {
  const el = $('tray');
  if (!CMP.length) { el.classList.remove('on'); el.innerHTML = ''; HTML.classList.remove('traying'); return; }
  const models = {}, cols = [];
  CMP.forEach((c) => {
    const f = flowById(c.fid); if (!f) return;
    const M = models[c.fid] || (models[c.fid] = buildModel(f)), n = M.by[c.id]; if (!n) return;
    const ids = scopeIds(M, c.id, c.scope);
    cols.push({ c, M, n, s: sumSet(M, ids), ids });
  });
  /* selection total: union of every column's agents, per flow, summed once */
  const union = {}; cols.forEach((x) => { (union[x.c.fid] = union[x.c.fid] || new Set()); x.ids.forEach((i) => union[x.c.fid].add(i)); });
  let tc = 0, tp = false, te = false, tw = 0, tt = 0, tn = 0;
  Object.keys(union).forEach((fid) => { const s = sumSet(models[fid], Array.from(union[fid])); tc += s.cost || 0; tp = tp || s.partial || s.cost == null; te = te || s.est; tw += s.work || 0; tt += s.tokens ? s.tokens.total : 0; tn += s.count; });
  const overlap = cols.reduce((a, x) => a + x.s.count, 0) - tn;
  const row = (k, f) => `<tr><th>${k}</th>${cols.map(f).join('')}</tr>`;
  el.innerHTML = `<div class="tray-in"><div class="tray-hd"><b>Compare</b><span class="soft">${cols.length} of 4 · press P to add the hovered or pinned agent</span><button class="x" data-act="cmpclear" aria-label="Clear compare">×</button></div><table class="bk-table cmp"><thead><tr><th></th>${cols.map((x) => `<th><span class="cmpn">${glyph(vState(x.n.a, x.M.fid), 16)}${E(trunc(x.n.name, 20))}</span><button class="scyc" data-cscope="${E(x.c.fid + '|' + x.c.id)}">${x.n.kids.length ? SCOPE_SHORT[x.c.scope] : 'Own'}</button><button class="vx" data-cdel="${E(x.c.fid + '|' + x.c.id)}" aria-label="Remove">×</button></th>`).join('')}<th class="tot">Selection total</th></tr></thead><tbody>
  ${row('Workflow', (x) => `<td class="soft">${E(trunc(x.M.f.title, 18))}</td>`)}
  ${row('Model · effort', (x) => `<td class="soft">${E(modelShort(x.n.a && x.n.a.model) || '—')} · ${E(effortOf(x.n.a) || '—')}</td>`).replace('</tr>', '<td></td></tr>')}
  ${row('Active', (x) => `<td class="num">${x.s.active != null ? fDur(x.s.active) : '—'}</td>`).replace('</tr>', '<td></td></tr>')}
  ${row('Agent work', (x) => `<td class="num">${x.s.work != null ? fDur(x.s.work) : '—'}</td>`).replace('</tr>', `<td class="num tot">${fDur(tw)}</td></tr>`)}
  ${row('Tokens', (x) => `<td class="num">${x.s.tokens ? fTok(x.s.tokens.total) : '—'}</td>`).replace('</tr>', `<td class="num tot">${fTok(tt)}</td></tr>`)}
  ${row('Cost', (x) => `<td class="num">${E(costText(x.s))}</td>`).replace('</tr>', `<td class="num tot">${E(fUsd(tc, { partial: tp, est: te }))}</td></tr>`)}
  </tbody></table>${overlap > 0 ? `<p class="soft tray-note">${overlap} overlapping agent${overlap > 1 ? 's' : ''} counted once in the total.</p>` : ''}</div>`;
  el.querySelector('tbody tr').insertAdjacentHTML('beforeend', '<td></td>');
  el.classList.add('on'); HTML.classList.add('traying');
}
