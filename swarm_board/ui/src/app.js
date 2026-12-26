// ===== app.js · header, switcher, command bar, keys, routing, boot =====
let LENS = 'map', CUR = null, CUR_M = null, SWITCH_OPEN = false, CMD_OPEN = false, NEED_I = -1;
function readHash() { const h = new URLSearchParams(location.hash.slice(1)); return { f: h.get('f'), l: h.get('l'), a: h.get('a'), z: h.get('z') }; }
function writeHash() {
  const p = new URLSearchParams();
  if (CUR) p.set('f', CUR); if (LENS !== 'map') p.set('l', LENS); if (MAP.pin) p.set('a', MAP.pin); if (MAP.focusStack.length && !MAP.focusOnly) p.set('z', MAP.focusStack[MAP.focusStack.length - 1]);
  const h = '#' + p.toString();
  if (location.hash !== h) try { history.replaceState(null, '', h); } catch (e) { /* file:// quirks */ }
}
/* ---------- data arrived ---------- */
function onData(changed) {
  if (!CUR || !DS.flows.has(CUR)) { const h = readHash(); CUR = h.f && DS.flows.has(h.f) ? h.f : DS.order[0] || null; if (CUR) { hydrate(CUR); changed = new Set([CUR]); } }
  if (changed && changed.has && !DS.agentsApi) DS.agents = null;
  renderHeader();
  if (!CUR) { CUR_M = null; refreshLens(); return; }
  if (!changed || changed.has(CUR) || !CUR_M || CUR_M.fid !== CUR) {
    const f = flowById(CUR); CUR_M = buildModel(f);
    if (MAP.pin && !CUR_M.by[MAP.pin]) MAP.pin = null;
    refreshLens();
  } else if (LENS === 'ledger' && LEDGER.sub === 'fleet' && !DS.agentsApi) renderLedger();
  syncClock();
}
function refreshLens() {
  if (LENS === 'map') { if (CUR_M) syncMap(CUR_M); else buildMap(false); }
  else { if (CUR_M) { MAP.M = CUR_M; MAP.fid = CUR_M.fid; } if (LENS === 'ledger') renderLedger(); else renderResources(); }
  if (DOCK.open) syncDock();
  if (CMP.length) renderTray();
}
function selectFlow(id, pin) {
  if (!DS.flows.has(id)) return;
  const same = id === CUR;
  CUR = id; CUR_M = buildModel(flowById(id));
  if (!same) { MAP.pin = null; MAP.scope = null; MAP.hover = null; resetFocus(); hideCard(); }
  const full = hydrate(id);
  refreshLens();
  if (pin && CUR_M.by[pin]) pinAgent(pin);
  else {
    syncDock();  // the summary lists few agents: pin once the full flow is here, unless the user moved on
    if (pin) full.then(() => { if (CUR === id && MAP.pin == null && CUR_M && CUR_M.by[pin]) pinAgent(pin); });
  }
  renderHeader(); writeHash(); syncClock();
}
function setLens(l) {
  if (!/^(map|ledger|res)$/.test(l)) l = 'map';
  if (l === LENS && (l !== 'map' || WORLD.firstChild)) return;
  LENS = l; hideCard();
  ['map', 'ledger', 'res'].forEach((k) => { $(k === 'map' ? 'lensMap' : k === 'ledger' ? 'lensLedger' : 'lensRes').hidden = k !== l; });
  HTML.dataset.lens = l;
  if (l === 'map') { if (CUR_M) { MAP.sig = ''; syncMap(CUR_M, true); } }
  else refreshLens();
  syncDock(); renderHeader(); writeHash();
}
/* ---------- header ---------- */
function allNeeds() {
  const cut = nowS() - 86400, out = [];
  DS.order.forEach((id) => { const f = flowById(id); if (!f || !(isFlowLive(f) || (parseT(f.updatedAt) || 0) > cut || DEMO)) return; out.push(...needsOf(f)); });
  return out;
}
function renderHeader() {
  const f = flowById(CUR), live = f && isFlowLive(f);
  setHTML('wfName', f ? E(f.title || f.id) : DS.loaded ? 'No workflows' : 'Loading…');
  $('wfBtn').classList.toggle('live', !!live);
  qa('button[data-lens]').forEach((b) => b.setAttribute('aria-current', b.dataset.lens === LENS ? 'page' : 'false'));
  const n = allNeeds().length, nb = $('needBtn');
  nb.hidden = !n; setHTML('needN', String(n));
  nb.setAttribute('aria-label', n + ' need you · press N');
  const c = $('conn'), word = { live: 'Live', connecting: 'Connecting', reconnecting: 'Reconnecting', offline: 'Offline', demo: 'Demo data' }[DS.conn] || DS.conn;
  c.className = 'conn c-' + DS.conn; c.title = word + (DS.err ? ' · ' + DS.err : ''); c.setAttribute('aria-label', word);
  $('demoTag').hidden = !DEMO;
}
function themeIcon() { return '<svg width="18" height="18" viewBox="-10 -10 20 20" aria-hidden="true"><circle r="8" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M0 -8A8 8 0 0 1 0 8Z" fill="currentColor"/></svg>'; }
const THEMES = ['night', 'day', 'nocturne'], THEME_WORD = { night: 'Night', day: 'Day', nocturne: 'Nocturne' };
const nextTheme = () => THEMES[(THEMES.indexOf(THEME) + 1) % THEMES.length];
/* applyTheme paints; setTheme also remembers the choice (boot only applies, so a server default still wins until you pick) */
function applyTheme(t) { THEME = t; HTML.dataset.theme = t; paintGrain(); const b = $('themeBtn'); if (b) { b.setAttribute('aria-label', 'Theme: ' + THEME_WORD[t] + ' · switch to ' + THEME_WORD[nextTheme()]); b.title = 'Theme: ' + THEME_WORD[t] + ' → ' + THEME_WORD[nextTheme()] + ' (T)'; } }
function setTheme(t) { applyTheme(t); store.set('theme', t); }
function setStill(v) { STILL = v; store.set('still', v); $('pillStill').querySelector('span').textContent = v ? 'Still' : 'Calm'; if (LENS === 'map' && CUR_M) { MAP.sig = ''; syncMap(CUR_M, true); } }
/* ---------- grain: paper fibre + ink tooth from seeded canvas tiles (no SVG filters or patterns) ---------- */
const GRAIN = {};
function grainTile(night) {
  const N = 220, dpr = MN(2, window.devicePixelRatio || 1), D = RD(N * dpr), cv = DOC.createElement('canvas'); cv.width = cv.height = D;
  const g = cv.getContext('2d'); if (!g) return '';
  const R = mulberry32(night ? 0x5EED02 : 0x5EED01), col = night ? '242,232,213' : '27,23,48', k = night ? 0.5 : 0.85;
  g.scale(dpr, dpr); g.lineCap = 'round';
  for (let i = 0; i < 300; i++) { const x = R() * N, y = R() * N, len = 2 + R() * 4, a = (-14 + (R() - 0.5) * 50) * D2R; g.strokeStyle = `rgba(${col},${((0.016 + R() * 0.026) * k).toFixed(3)})`; g.lineWidth = 0.35 + R() * 0.3; g.beginPath(); g.moveTo(x, y); g.lineTo(x + Math.cos(a) * len, y + Math.sin(a) * len); g.stroke(); }
  for (let i = 0; i < 2600; i++) { g.fillStyle = `rgba(${col},${((0.012 + R() * 0.03) * k).toFixed(3)})`; const s = R() < 0.82 ? 0.5 : 1; g.fillRect(R() * N, R() * N, s, s); }
  return cv.toDataURL('image/png');
}
function paintGrain() {
  const n = THEME !== 'day';
  if (!(THEME in GRAIN)) { try { GRAIN[THEME] = grainTile(n); } catch (e) { GRAIN[THEME] = ''; } }
  const el = $('grain'); if (el && GRAIN[THEME]) el.style.backgroundImage = `url(${GRAIN[THEME]})`;
}
/* ---------- switcher ---------- */
let SW_I = 0;
function switchItems(q) {
  const items = [];
  DS.order.forEach((id) => { const f = flowById(id); const sc = q ? MAX3(fuzzy(q, f.title), fuzzy(q, f.project) * 0.6, fuzzy(q, HARNESS_NAME[f.harness] || f.harness) * 0.5) : 1; if (sc > 0) items.push({ kind: 'flow', id, f, sc, live: isFlowLive(f) }); });
  const flowIds = new Set(DS.order);
  (DS.active || []).forEach((t) => { if (t.flowId && flowIds.has(t.flowId) && items.some((x) => x.id === t.flowId && x.kind === 'flow')) return; const sc = q ? fuzzy(q, t.title) : 1; if (sc > 0) items.push({ kind: 'thread', id: t.flowId || t.id, t, sc, live: !!t.isLive }); });
  if (q) items.sort((a, b) => b.sc - a.sc);
  return items.slice(0, 60);
}
const MAX3 = (a, b, c) => MX(a, b, c);
function renderSwitch() {
  const el = $('switch'); if (!SWITCH_OPEN) { el.hidden = true; return; }
  const q = ($('swQ') && $('swQ').value) || '', items = switchItems(q);
  SW_I = clamp(SW_I, 0, MX(0, items.length - 1));
  let h = '', sec = '';
  items.forEach((it, i) => {
    const s = it.kind === 'thread' ? 'Standalone threads' : it.live ? 'Live' : 'Recent';
    if (s !== sec && !q) { h += `<div class="sw-sec">${s}</div>`; sec = s; }
    const f = it.f, n = f ? (f.agentCount != null ? +f.agentCount : (f.agents || []).length) : 1, need = f ? needsOf(f).length : 0;
    const title = f ? f.title || f.id : it.t.title, sub = f ? `${HARNESS_NAME[f.harness] || f.harness || ''} · ${n} agent${n === 1 ? '' : 's'} · ${it.live ? 'live' : fAge(f.updatedAt || f.startedAt)}` : `${HARNESS_NAME[it.t.harness] || it.t.harness || 'thread'} · ${it.live ? 'live' : fAge(it.t.updatedAt)}`;
    h += `<button class="sw-it${i === SW_I ? ' cur' : ''}${it.id === CUR ? ' sel' : ''}" data-flow="${E(it.id)}" data-i="${i}"><span class="k">${i < 9 ? i + 1 : ''}</span><span class="ldot${it.live ? ' on' : ''}"></span><span class="t">${E(trunc(title, 46))}</span>${need ? `<span class="need-s">${need}</span>` : ''}<span class="s">${E(sub)}</span></button>`;
  });
  if (!items.length) h = `<p class="soft pad">${DS.loaded ? 'No workflow matches.' : 'Loading…'}</p>`;
  setHTML('swList', h);
  const c = el.querySelector('.sw-it.cur'); if (c) c.scrollIntoView({ block: 'nearest' });
}
function openSwitch(onOff) {
  SWITCH_OPEN = onOff; const el = $('switch');
  if (onOff) {
    closeCmd();
    el.innerHTML = `<div class="sw-in"><input id="swQ" placeholder="Find a workflow or thread" autocomplete="off" aria-label="Find a workflow"><div id="swList" class="sw-list"></div><div class="sw-ft">↑↓ move · Enter open · 1–9 jump · Esc close</div></div>`;
    el.hidden = false; SW_I = MX(0, DS.order.indexOf(CUR)); if (!DEMO && !DS.activeLoaded) loadActive();
    renderSwitch(); $('swQ').focus();
  } else { el.hidden = true; el.innerHTML = ''; }
  $('wfBtn').setAttribute('aria-expanded', onOff ? 'true' : 'false');
}
/* ---------- command bar (/) ---------- */
let CMD_I = 0;
const COMMANDS = [
  ['Map lens', '1', () => setLens('map')], ['Ledger lens', '2', () => setLens('ledger')], ['Resources lens', '3', () => setLens('res')],
  ['All agents (fleet)', '', () => { LEDGER.sub = 'fleet'; setLens('ledger'); renderLedger(); }], ['Toggle book table', 'L', () => toggleTable()],
  ['Reset view', 'R', () => { if (LENS === 'map') resetMap(); }], ['Theme: Night / Day / Nocturne', 'T', () => setTheme(nextTheme())], ['Up one level', '⌫', () => focusUp()],
  ['Calm / Still motion', 'S', () => setStill(!STILL)], ['Next that needs you', 'N', () => nextNeed()], ['Switch workflow', 'W', () => openSwitch(true)],
];
function cmdItems(q) {
  const out = [];
  if (CUR_M) CUR_M.list.forEach((n) => { if (n.hub) return; const sc = q ? MX(fuzzy(q, n.name), fuzzy(q, aTask(n.a)) * 0.5) : 0; if (sc > 0) out.push({ t: 'agent', id: n.id, label: n.name, sub: STATE_WORD[vState(n.a, CUR)] + ' · ' + roleTag(CUR_M, n), sc: sc + 5, vs: vState(n.a, CUR) }); });
  DS.order.forEach((id) => { const f = flowById(id), n = f.agentCount != null ? +f.agentCount : (f.agents || []).length, sc = q ? fuzzy(q, f.title) : 0; if (sc > 0) out.push({ t: 'flow', id, label: f.title || id, sub: 'workflow · ' + n + ' agent' + (n === 1 ? '' : 's'), sc }); });
  COMMANDS.forEach((c, i) => { const sc = q ? fuzzy(q, c[0]) : 1; if (sc > 0) out.push({ t: 'cmd', id: String(i), label: c[0], sub: c[1] ? 'key ' + c[1] : 'command', sc: sc - 1 }); });
  return out.sort((a, b) => b.sc - a.sc).slice(0, 14);
}
function renderCmd() {
  const q = ($('cmdQ') && $('cmdQ').value) || '', items = cmdItems(q);
  CMD_I = clamp(CMD_I, 0, MX(0, items.length - 1));
  setHTML('cmdList', items.map((it, i) => `<button class="sw-it${i === CMD_I ? ' cur' : ''}" data-cmd="${it.t}:${E(it.id)}">${it.t === 'agent' ? glyph(it.vs, 16) : `<span class="k">${it.t === 'flow' ? '↗' : '›'}</span>`}<span class="t">${E(trunc(it.label, 44))}</span><span class="s">${E(trunc(it.sub, 48))}</span></button>`).join('') || '<p class="soft pad">Nothing matches.</p>');
}
function openCmd() {
  closeSwitch(); CMD_OPEN = true; const el = $('cmd');
  el.innerHTML = `<div class="sw-in"><input id="cmdQ" placeholder="Search agents, workflows, commands" autocomplete="off" aria-label="Search"><div id="cmdList" class="sw-list"></div><div class="sw-ft">Enter run · Esc close</div></div>`;
  el.hidden = false; CMD_I = 0; renderCmd(); $('cmdQ').focus();
}
function closeCmd() { CMD_OPEN = false; const el = $('cmd'); el.hidden = true; el.innerHTML = ''; }
function closeSwitch() { if (SWITCH_OPEN) openSwitch(false); }
function runCmd(key) {
  const i = key.indexOf(':'), t = key.slice(0, i), id = key.slice(i + 1);
  closeCmd();
  if (t === 'agent') { if (LENS === 'res') setLens('map'); pinAgent(id); }
  else if (t === 'flow') selectFlow(id);
  else if (COMMANDS[+id]) COMMANDS[+id][2]();
}
function toggleTable() { DOCK.table = !DOCK.table; if (LENS !== 'map') setLens('map'); if (DOCK.table && MAP.pin) pinAgent(null); else syncDock(); }
function nextNeed() {
  const L = allNeeds(); if (!L.length) { toast('Nothing needs you'); return; }
  NEED_I = (NEED_I + 1) % L.length;
  const it = L[NEED_I];
  if (LENS === 'res') setLens('map');
  selectFlow(it.f.id, String(it.a.id));
}
function hoveredOrPinned() { return MAP.hover && !MAP.hover.startsWith('g:') ? MAP.hover : MAP.pin; }

/* ---------- events ---------- */
function wireEvents() {
  on(DOC, 'click', (e) => {
    const t = e.target, c = (s) => t.closest && t.closest(s);
    let el;
    if ((el = c('button[data-lens]'))) { setLens(el.dataset.lens); return; }
    if ((el = c('#wfBtn'))) { openSwitch(!SWITCH_OPEN); return; }
    if ((el = c('#srchBtn'))) { openCmd(); return; }
    if ((el = c('#needBtn'))) { nextNeed(); return; }
    if ((el = c('#themeBtn'))) { setTheme(nextTheme()); return; }
    if ((el = c('[data-crumb]'))) { crumbGo(el.dataset.crumb); return; }
    if ((el = c('[data-flow]'))) { closeSwitch(); selectFlow(el.dataset.flow); return; }
    if ((el = c('[data-cmd]'))) { runCmd(el.dataset.cmd); return; }
    if (SWITCH_OPEN && !c('#switch')) closeSwitch();
    if (CMD_OPEN && !c('#cmd')) closeCmd();
    if ((el = c('button.cite'))) { openCitation(el.dataset.flow, el.dataset.p, el.dataset.a, el.dataset.b); return; }
    if ((el = c('[data-copy]'))) { copyText(el.dataset.copy); return; }
    if ((el = c('[data-copy-pre]'))) { const pre = el.closest('pre'); copyText(pre ? pre.getAttribute('data-raw') || pre.textContent : ''); return; }
    if ((el = c('[data-out]'))) { openReader(CUR, el.dataset.out); return; }
    if ((el = c('[data-scope]'))) { MAP.scope = el.dataset.scope; renderInspector(); light(); if (LENS === 'ledger') renderLedger(); return; }
    if ((el = c('[data-sort]'))) { const k = el.dataset.sort; LEDGER.sort = LEDGER.sort.k === k ? (LEDGER.sort.dir > 0 ? { k, dir: -1 } : { k: null, dir: 1 }) : { k, dir: k === 'agent' || k === 'state' ? 1 : -1 }; rerenderTables(); return; }
    if ((el = c('[data-fsort]'))) { const k = el.dataset.fsort; LEDGER.fsort = LEDGER.fsort.k === k ? { k, dir: -LEDGER.fsort.dir } : { k, dir: k === 'agent' || k === 'flow' || k === 'model' ? 1 : -1 }; renderLedger(); return; }
    if ((el = c('[data-collapse]'))) { const k = el.dataset.collapse; if (LEDGER.collapsed.has(k)) LEDGER.collapsed.delete(k); else LEDGER.collapsed.add(k); rerenderTables(); return; }
    if ((el = c('[data-rscope]'))) { const k = el.dataset.rscope; LEDGER.rowScope[k] = SCOPE_CYC[LEDGER.rowScope[k] || 'own']; rerenderTables(); return; }
    if ((el = c('[data-lsub]'))) { LEDGER.sub = el.dataset.lsub; LEDGER.pop = false; renderLedger(); return; }
    if ((el = c('[data-facet]'))) { const k = el.dataset.facet, v = el.dataset.val, s = LEDGER.facets[k] || (LEDGER.facets[k] = new Set()); if (s.has(v)) s.delete(v); else s.add(v); LEDGER.limit = 300; renderLedger(); return; }
    if ((el = c('[data-view]'))) { useSavedView(SAVED[+el.dataset.view]); renderLedger(); return; }
    if ((el = c('[data-vdel]'))) { SAVED.splice(+el.dataset.vdel, 1); store.set('views', SAVED); renderLedger(); return; }
    if ((el = c('[data-cscope]'))) { const [fid, id] = splitKey(el.dataset.cscope), x = CMP.find((q) => q.fid === fid && q.id === id); if (x) { x.scope = SCOPE_CYC[x.scope]; renderTray(); } return; }
    if ((el = c('[data-cdel]'))) { const [fid, id] = splitKey(el.dataset.cdel); toggleCompare(fid, id); return; }
    if ((el = c('[data-rsub]'))) { RES.sub = el.dataset.rsub; renderResources(); return; }
    if ((el = c('[data-rrng]'))) { RES.rng = el.dataset.rrng; renderResources(); return; }
    if ((el = c('[data-rmet]'))) { RES.metric = el.dataset.rmet; renderResources(); return; }
    if ((el = c('[data-rscore]'))) { RES.score = el.dataset.rscore === '1'; store.set('score', RES.score); renderResources(); return; }
    if ((el = c('[data-jump]'))) { const [fid, id] = splitKey(el.dataset.jump); selectFlow(fid, id); return; }
    if ((el = c('[data-act]'))) { act(el.dataset.act, el); return; }
    if ((el = c('tr[data-card="fleet"]'))) { const [fid, id] = splitKey(el.dataset.id); LEDGER.sub = 'flow'; selectFlow(fid, id); if (LENS === 'ledger') renderLedger(); return; }
    if ((el = c('tr[data-id], .link-word[data-id], .costbar i[data-id], .srow[data-id]'))) { const id = el.dataset.id; pinAgent(MAP.pin === id && !el.matches('.link-word') ? null : id); return; }
    if (LEDGER.pop && !c('.fpop') && LENS === 'ledger') { LEDGER.pop = false; renderLedger(); }
  });
  on(DOC, 'input', (e) => {
    const id = e.target.id;
    if (id === 'swQ') { SW_I = 0; renderSwitch(); }
    else if (id === 'cmdQ') { CMD_I = 0; renderCmd(); }
    else if (id === 'fleetQ') { LEDGER.q = e.target.value; LEDGER.limit = 300; clearTimeout(LEDGER._t); LEDGER._t = setTimeout(renderLedger, 60); }
    else if (id === 'fMinCost') { LEDGER.minCost = e.target.value; clearTimeout(LEDGER._t); LEDGER._t = setTimeout(renderLedger, 200); }
    else if (id === 'fMinDur') { LEDGER.minDur = e.target.value; clearTimeout(LEDGER._t); LEDGER._t = setTimeout(renderLedger, 200); }
  });
  on(DOC, 'keydown', (e) => {
    const t = e.target, typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable);
    if (SWITCH_OPEN || CMD_OPEN) {
      const sw = SWITCH_OPEN, list = qa(sw ? '#swList .sw-it' : '#cmdList .sw-it');
      if (e.key === 'Escape') { e.preventDefault(); sw ? closeSwitch() : closeCmd(); return; }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); const d = e.key === 'ArrowDown' ? 1 : -1; if (sw) { SW_I = clamp(SW_I + d, 0, list.length - 1); renderSwitch(); } else { CMD_I = clamp(CMD_I + d, 0, list.length - 1); renderCmd(); } return; }
      if (e.key === 'Enter') { e.preventDefault(); const it = list[sw ? SW_I : CMD_I]; if (it) it.click(); return; }
      if (sw && /^[1-9]$/.test(e.key) && !($('swQ').value)) { e.preventDefault(); const it = list[+e.key - 1]; if (it) it.click(); return; }
      return;
    }
    if (e.key === 'Escape') {
      if (!$('reader').hidden) { closeReader(); return; }
      if (LEDGER.pop) { LEDGER.pop = false; renderLedger(); return; }
      if (MAP.pin) { pinAgent(null); return; }
      if (DOCK.table) { toggleTable(); return; }
      if (typing) { t.blur(); return; }
      if (LENS === 'map' && focusUp()) return;
      return;
    }
    if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
    if (!$('reader').hidden) return;
    const k = e.key;
    if (k === 'Backspace') { if (LENS === 'map' && isFocused()) { e.preventDefault(); focusUp(); } return; }
    /* Enter zooms into the pinned branch (the inspector's "Zoom into branch ↵") */
    if (k === 'Enter' && LENS === 'map' && MAP.pin && canDrill(MAP.pin) && !(t && t.closest && t.closest('button, a, input, textarea, tr, [data-hit], [data-card]'))) { e.preventDefault(); drill({ id: MAP.pin }); return; }
    if (k === 'Enter' && t && t.matches && t.matches('tr[data-id], tr[data-card="fleet"], tr[data-jump], .link-word')) { e.preventDefault(); t.click(); return; }
    if (k === '1' || k === '2' || k === '3') { setLens(['map', 'ledger', 'res'][+k - 1]); return; }
    if (k === '/') { e.preventDefault(); openCmd(); return; }
    const K = k.toLowerCase();
    if (K === 'l') toggleTable();
    else if (K === 'r') { if (LENS === 'map') resetMap(); }
    else if (K === 'n') nextNeed();
    else if (K === 't') setTheme(nextTheme());
    else if (K === 's') setStill(!STILL);
    else if (K === 'w') { e.preventDefault(); openSwitch(true); }
    else if (K === 'p') { const id = hoveredOrPinned(); if (id && CUR_M && CUR_M.by[id] && !CUR_M.by[id].hub) { toggleCompare(CUR, id); toast(CMP.some((c) => c.id === id) ? 'Pinned to compare' : 'Removed from compare'); } else toast('Hover or pin an agent first'); }
    else if (K === 'y') { const id = hoveredOrPinned(); if (id && CUR_M && CUR_M.by[id]) copyText(contextMD(CUR_M, id)); else toast('Hover or pin an agent first'); }
  });
  on(window, 'resize', () => { if (LENS === 'map' && MAP.M) { clearTimeout(MAP._rz); MAP._rz = setTimeout(() => fitView(false), 120); } hideCard(); });
  on(window, 'hashchange', () => { const h = readHash(); if (h.f && h.f !== CUR && DS.flows.has(h.f)) selectFlow(h.f, h.a); if (h.l && h.l !== LENS) setLens(h.l); });
}
const splitKey = (s) => { const i = s.lastIndexOf('|'); return [s.slice(0, i), s.slice(i + 1)]; };
function rerenderTables() { if (LENS === 'ledger') renderLedger(); if (DOCK.open && DOCK.mode === 'table') renderDockTable(); }
function act(a, el) {
  if (a === 'unpin') pinAgent(null);
  else if (a === 'untable') toggleTable();
  else if (a === 'ack') { setAck(CUR, MAP.pin, !isAcked(CUR, MAP.pin)); CUR_M = buildModel(flowById(CUR)); refreshLens(); renderHeader(); }
  else if (a === 'ctx') copyText(contextMD(CUR_M, MAP.pin));
  else if (a === 'cmp') toggleCompare(CUR, MAP.pin);
  else if (a === 'rclose') closeReader();
  else if (a === 'rback') { RDR.stack.pop(); showReader(); }
  else if (a === 'rcopy') copyText(RDR.raw || '');
  else if (a === 'facets') { LEDGER.pop = !LEDGER.pop; renderLedger(); }
  else if (a === 'flive') { LEDGER.live = !LEDGER.live; renderLedger(); }
  else if (a === 'vsave') { const n = ($('fViewName').value || '').trim(); if (!n) { toast('Name the view first'); return; } saveView(n); renderLedger(); toast('View saved'); }
  else if (a === 'vclear') { useSavedView({}); renderLedger(); }
  else if (a === 'fmore') { LEDGER.limit += 300; renderLedger(); }
  else if (a === 'cmpclear') { CMP.length = 0; renderTray(); }
  else if (a === 'table') toggleTable();
  else if (a === 'still') setStill(!STILL);
  else if (a === 'reset') resetMap();
  else if (a === 'drill') { if (LENS !== 'map') setLens('map'); drill({ id: MAP.pin }); }
}
/* ---------- boot ---------- */
function enterDemo(h) {
  DEMO = true;
  if (SSE) { try { SSE.close(); } catch (e) { /* closed */ } SSE = null; }
  clearTimeout(SSE_R);
  DS.conn = 'demo';
  const d = demoData();
  mergeFlows(d.flows, true); DS.active = d.threads; DS.activeLoaded = true; DS.loaded = true; DS.err = null; sortFlows();
  const hh = h || readHash();
  CUR = hh.f && DS.flows.has(hh.f) ? hh.f : 'demo:null';
  onData(new Set([CUR]));
  if (hh.a && CUR_M && CUR_M.by[hh.a]) pinAgent(hh.a);
  focusFromHash(hh);
}
/* a shared link can open drilled into a branch (#z=<agent id>) */
function focusFromHash(h) { if (h && h.z && CUR_M && CUR_M.by[h.z] && CUR_M.by[h.z].kids.length && !isFocused()) drill({ id: h.z }); }
function boot() {
  setHTML('legend', ['running', 'done', 'queued', 'waiting', 'failed'].map((s) => `<span class="it">${glyph(s, 22)}${STATE_WORD[s]}</span>`).join(''));
  $('themeBtn').innerHTML = themeIcon();
  setStill(STILL);
  applyTheme(THEME);
  wireMap(); wireCards(); wireEvents();
  const h = readHash();
  if (h.l) { LENS = ''; setLens(h.l); } else { LENS = ''; setLens('map'); }
  if (DEMO) {
    enterDemo(h);
  } else {
    renderHeader(); buildMap(false);
    loadFlows(false).then(() => hydrate(CUR)).then(() => { if (h.a && MAP.pin == null && CUR_M && CUR_M.by[h.a]) pinAgent(h.a); focusFromHash(h); });
    connectSSE();
  }
  window.SB = { MAP, DS, selectFlow, setLens, pinAgent, resetMap, toggleCluster, setTheme, placeCard, showCard, light, drill, focusUp, crumbGo, fitView, applyView };
}
boot();
