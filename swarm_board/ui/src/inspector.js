// ===== inspector.js · right dock: pinned-agent inspector or the slide-in book table =====
const DOCK = { open: false, mode: null, table: false };
const SCOPE_WORD = { own: 'Own', kids: 'Own + children', sub: 'Whole subtree' };
let WANT = null;  // what to show once the open flow has loaded; any newer choice replaces it
function whenLoaded(loading, show) {
  const fid = CUR, w = (WANT = {});
  loading.then(() => { if (WANT === w && CUR === fid && CUR_M) { WANT = null; show(); } });
}
const pinWhenLoaded = (id, loading) => whenLoaded(loading, () => { if (CUR_M.by[id]) pinAgent(id); });
function pinAgent(id, opts) {
  WANT = null;
  opts = opts || {};
  const M = CUR_M;
  if (id && (!M || !M.by[id])) id = null;
  MAP.pin = id;
  MAP.scope = id && M.by[id].kids.length ? (opts.scope || 'sub') : null;
  if (id && M.by[id].hub) MAP.scope = 'sub';
  writeHash();
  syncDock();
  light();
  if (LENS === 'ledger') syncLedgerMarks();
  if (LENS === 'res') renderResources();
}
function syncDock() {
  const el = $('dock');
  const want = MAP.pin ? 'insp' : DOCK.table && LENS === 'map' ? 'table' : null;
  const was = DOCK.open;
  DOCK.open = !!want && LENS !== 'res'; DOCK.mode = want;
  el.classList.toggle('on', DOCK.open);
  HTML.classList.toggle('docked', DOCK.open);
  if (DOCK.open) { if (want === 'insp') renderInspector(); else renderDockTable(); }
  if (was !== DOCK.open && LENS === 'map' && MAP.M && !(MAP.drag && MAP.drag.moved)) setTimeout(() => fitView(true), 30);
  const pill = $('pillTable'); if (pill) pill.setAttribute('aria-pressed', DOCK.table ? 'true' : 'false');
}
function splitBarHTML(sp) {
  const segs = [['own', sp.own], ['kids', sp.kids], ['deeper', sp.deeper]].filter(([, s]) => s.count);
  const tot = segs.reduce((a, [, s]) => a + (s.cost || 0), 0) || 1;
  const bar = segs.map(([k, s]) => s.cost ? `<i class="sb-${k}" style="flex:${f2(MX(0.02, s.cost / tot))}"${termAttr({ name: k === 'own' ? 'Own' : k === 'kids' ? 'Children' : 'Deeper', tag: s.count + ' agent' + (s.count > 1 ? 's' : ''), value: E(costText(s)), body: k === 'own' ? 'Cost billed to this agent alone.' : k === 'kids' ? 'Direct children only; deeper levels are counted once, below.' : 'Grandchildren and below, counted once.' })}></i>` : `<i class="sb-unk" style="flex:.08"></i>`).join('');
  const lab = segs.map(([k, s]) => `<span><em>${k === 'own' ? 'Own' : k === 'kids' ? 'Children' : 'Deeper'}</em> ${E(costText(s))}</span>`).join('<b>+</b>');
  return `<div class="splitbar">${bar}</div><div class="splitlab">${lab}<b>=</b><span><em>Subtree</em> ${E(costText(sp.sub))}</span></div>`;
}
function notesHTML(M, s) {
  const out = [];
  Object.keys(s.elsewhere).forEach((o) => out.push(`${s.elsewhere[o]} agent${s.elsewhere[o] > 1 ? 's' : ''} billed under ${E((M.by[o] || {}).name || o)}, outside this scope`));
  const inside = s.deduped.length - Object.values(s.elsewhere).reduce((a, b) => a + b, 0);
  if (inside > 0) out.push(`${inside} agent${inside > 1 ? 's share' : ' shares'} a session already counted here (no double count)`);
  if (s.unrated) out.push(`${s.unrated} agent${s.unrated > 1 ? 's have' : ' has'} no price yet, so the total is a floor (≥)`);
  return out.length ? `<ul class="notes">${out.map((x) => `<li>${x}</li>`).join('')}</ul>` : '';
}
function timePairHTML(s) {
  const cells = [];
  cells.push(['Active', s.active != null ? fDur(s.active) : '—', 'Wall-clock time when at least one agent in scope was alive (interval union).']);
  if (s.span != null && s.active != null && s.span > s.active * 1.05) cells.push(['Start to end', fDur(s.span), 'First start to last end, including idle gaps.']);
  cells.push(['Agent work', s.work != null ? fDur(s.work) : '—', 'Sum of every agent\'s own running time.']);
  if (s.par != null && s.par > 1.05) cells.push(['Parallel', '×' + s.par.toFixed(1), 'Agent work divided by Active time.']);
  return `<div class="tpair">${cells.map(([k, v, b]) => `<div${termAttr({ name: k, value: E(v), body: b })}><em>${k}</em><b>${v}</b></div>`).join('')}</div>`;
}
function threadIdOf(a) { const l = (a.links || []).find((x) => x.kind === 'thread' && (x.id || x.href)); return l ? l.id || String(l.href).split('/').pop() : null; }
function renderInspector() {
  const M = CUR_M, id = MAP.pin, n = M && M.by[id];
  if (!n) { setHTML('dock', ''); return; }
  const a = n.a || {}, vs = n.hub ? 'done' : vState(a, M.fid), f = M.f, eff = effortOf(a);
  const scope = MAP.scope || 'own', ids = n.hub ? M.desc(id) : scopeIds(M, id, n.kids.length ? scope : 'own'), s = sumSet(M, ids);
  const outs = (f.outputs || []).filter((o) => o.by === id || (a.outputIds || []).includes(o.id));
  const errs = a.errors || [];
  const tid = threadIdOf(a), chatL = (a.links || []).find((x) => x.kind === 'thread' && safeUrl(x.href)), resume = (a.links || []).find((x) => x.kind === 'resume' && x.cmd);
  const sp = n.kids.length ? splitOf(M, id) : null;
  let h = `<div class="ins">
  <header class="ins-hd"><div class="ins-t">${glyph(vs, 26, n.kind === 'worker' ? 'worker' : 'sub')}<h2>${E(n.name)}</h2><button class="x" data-act="unpin" aria-label="Close inspector">×</button></div>
  <div class="ins-tag">${E(roleTag(M, n))}</div>
  <div class="ins-chips"><span class="chip st-${vs}">${STATE_WORD[vs]}</span><span class="chip">${E(eff || '—')}${eff ? ' effort' : ''}</span>${a.model ? `<span class="chip mono">${E(modelShort(a.model))}</span>` : ''}${a.state === 'running' && parseT(a.startedAt) ? `<span class="chip mono" data-live-t0="${parseT(a.startedAt)}">${fDur(nowS() - parseT(a.startedAt))}</span>` : ''}</div></header>`;
  if (aTask(a) || (n.hub && f.goal)) h += `<p class="ins-task">${E(trunc(aTask(a) || f.goal, 260))}</p>`;
  if (n.kids.length && !n.hub) h += `<div class="stepper" role="radiogroup" aria-label="Scope">${['own', 'kids', 'sub'].map((k) => `<button role="radio" data-scope="${k}" aria-checked="${scope === k}">${SCOPE_WORD[k]}</button>`).join('<i>·</i>')}</div>`;
  /* drill-down: re-root the map at this branch, or step back up from it */
  if (canDrill(id)) h += `<button class="qbtn zoom" data-act="drill" title="Re-root the map at ${E(n.name)} (Enter, or double-click it)">Zoom into branch <kbd>↵</kbd></button>`;
  else if (isFocused() && id === focusRoot()) h += `<button class="qbtn zoom" data-crumb="up" title="Up one level (Backspace)">← Up one level <kbd>⌫</kbd></button>`;
  h += `<div class="ins-cost"><div class="hero-sm">${E(costText(s))}</div><div class="cap">${s.count} agent${s.count > 1 ? 's' : ''} lit · ${s.tokens ? fTok(s.tokens.total) + ' tokens' : 'tokens not recorded'}</div></div>`;
  if (sp) h += splitBarHTML(sp);
  h += notesHTML(M, s);
  if (a.usageDeduped) h += `<p class="note">Usage billed under <b>${E((M.by[a.usageIncludedIn] || {}).name || 'its session owner')}</b>; counted once there.</p>`;
  h += timePairHTML(s);
  const sec = (k, title, body, open) => `<details class="fold" data-sec="${k}"${open ? ' open' : ''}><summary>${title}</summary><div class="fold-b">${body}</div></details>`;
  MD_FID = M.fid;
  if (a.brief && a.brief !== a.task) h += sec('brief', 'Brief', `<div class="md">${md(a.brief).html}</div>`);
  if (a.result || a.verdict) h += sec('result', 'Result' + (a.verdict ? ' · ' + E(a.verdict) : ''), `<div class="md">${md(a.result || a.verdict).html}</div>`);
  if (errs.length) h += sec('errors', `Errors · ${errCount(a)}`, errs.map((e) => `<div class="err"><b>${E(ERR_WORD(e.kind))}</b>${(+e.count || 0) > 1 ? ' ×' + (+e.count) : ''}${e.msg ? `<p>${E(e.msg)}</p>` : ''}</div>`).join('') + `<button class="qbtn" data-act="ack">${isAcked(M.fid, id) ? 'Mark unseen' : 'Acknowledge'}</button><span class="soft"> Local only: calms the pink mark.</span>`, vs === 'failed');
  if ((a.trace || []).length) { const mx = MX(...a.trace.map((t) => +t[1] || 0), 1); h += sec('trace', 'Activity', `<div class="trace">${a.trace.slice(0, 14).map((t) => `<div><span>${E(t[0])}</span><i style="width:${f2(100 * (+t[1] || 0) / mx)}%"></i><b>${E(t[1])}</b></div>`).join('')}</div>`); }
  if (outs.length) h += sec('outputs', `Outputs · ${outs.length}`, `<ul class="outs">${outs.map((o) => `<li><button data-out="${E(o.id)}"><span class="ok">${E(o.kind)}</span>${E(o.title || o.id)}${o.size ? `<em>${fKB(o.size)}</em>` : ''}</button></li>`).join('')}</ul>`);
  if (tid || a.last) h += sec('msgs', 'Last messages', a.last ? `<p class="last">“${E(trunc(a.last, 220))}”</p><div data-msgs="${E(tid || '')}"></div>` : `<div data-msgs="${E(tid)}"></div>`);
  h += `<div class="ins-acts">${chatL ? `<a class="qbtn" href="${E(safeUrl(chatL.href))}">Open chat ↗</a>` : ''}${resume ? `<button class="qbtn" data-copy="${E(resume.cmd)}">Copy resume</button>` : ''}<button class="qbtn" data-act="ctx" title="Y">Copy as context</button><button class="qbtn" data-act="cmp" title="P">Compare</button></div></div>`;
  setHTML('dock', h);
  cify($('dock'), M.fid);
}
function fKB(b) { return b == null ? '' : b >= 1048576 ? (b / 1048576).toFixed(1) + ' MB' : (b / 1024).toFixed(1) + ' KB'; }
function contextMD(M, id) {
  const n = M.by[id]; if (!n) return '';
  const a = n.a || {}, s = sumSet(M, n.kids.length ? scopeIds(M, id, MAP.scope || 'sub') : [id]);
  const L = [`## ${n.name}`, '', `- Workflow: ${M.f.title || M.fid}`, `- Role: ${roleTag(M, n)}`, `- State: ${STATE_WORD[vState(a, M.fid)]}`, `- Model: ${a.model || '—'} · effort ${effortOf(a) || '—'}`,
    `- Cost: ${costText(s)} · Active ${s.active != null ? fDur(s.active) : '—'} · Agent work ${s.work != null ? fDur(s.work) : '—'}`];
  if (aTask(a)) L.push('', '**Task:** ' + aTask(a));
  if (a.last) L.push('', '**Last:** ' + a.last);
  if ((a.errors || []).length) L.push('', '**Errors:** ' + a.errors.map((e) => ERR_WORD(e.kind) + (e.msg ? ' — ' + e.msg : '')).join('; '));
  if (a.result) L.push('', '**Result:**', '', String(a.result).slice(0, 1600));
  return L.join('\n');
}
function renderDockTable() {
  const M = CUR_M;
  if (!M || !M.top) { setHTML('dock', ''); return; }
  setHTML('dock', `<div class="ins"><header class="ins-hd"><div class="ins-t"><h2>${E(M.f.title || 'Workflow')}</h2><button class="x" data-act="untable" aria-label="Close table">×</button></div><div class="ins-tag">Book table · press L to close</div></header>${flowTableHTML(M, { compact: true, root: focusRoot(), only: MAP.focusOnly && MAP.focusOnly.ids })}</div>`);
  syncLedgerMarks();
}
on(DOC, 'toggle', (e) => {
  const d = e.target; if (!d || !d.matches || !d.matches('details.fold[data-sec="msgs"]') || !d.open) return;
  const box = d.querySelector('[data-msgs]'); if (!box || box._done) return;
  box._done = true; box.innerHTML = '<p class="soft">Loading messages…</p>';
  loadMessages(box.dataset.msgs).then((r) => {
    if (!box.isConnected) return;
    if (r.err) { box.innerHTML = `<p class="soft">${E(r.err)}</p>`; return; }
    if (!r.ms.length) { box.innerHTML = '<p class="soft">No messages recorded.</p>'; return; }
    box.innerHTML = msgsHTML(r.ms.slice(-6), 600); cify(box, CUR);
  });
}, true);
function msgsHTML(ms, clip) {
  return `<div class="msgs">${ms.map((m) => { const t = String(m.text || m.content || ''); const at = parseT(m.createdAt || m.at); return `<div class="msg"><div class="msg-hd"><b>${E(m.role || m.createdBy || 'message')}</b>${at ? `<span>${fWhen(at * 1000)}</span>` : ''}</div><div class="md">${md(clip && t.length > clip ? t.slice(0, clip) + '…' : t).html}</div></div>`; }).join('')}</div>`;
}
