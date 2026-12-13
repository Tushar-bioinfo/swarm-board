// ===== card.js · the Fable Lecture hoverable: tinted glass, ink rule toward the agent, pink plate away =====
const CARD = { src: null, key: '', el: null };
const EFF_N = { low: 1, medium: 2, high: 3, xhigh: 4, max: 4 };
/* hero number: honest prefixes (≥ ~) print small, the figure prints big */
function heroHTML(txt, sub) {
  const t = String(txt || '—').replace('⌜Unknown⌟', 'unknown'), m = t.match(/^([≥~]+)(.*)$/);
  return `<span class="g-num">${m ? `<span class="pre">${E(m[1])}</span>${E(m[2])}` : E(t)}${sub ? `<small>${E(sub)}</small>` : ''}</span>`;
}
function cardHTML(o) {
  if (!o.grid) {
    /* term cards: name, one value line, meaning */
    return `<i class="g-caret"></i><div class="g-hd">${o.glyph || ''}<b class="g-nm">${E(o.name)}</b>${o.tag ? `<span class="g-tag">${E(o.tag)}</span>` : ''}</div>` +
      (o.value || o.chip ? `<div class="g-val"><span class="g-line">${E(o.value || '')}</span>${o.chip ? `<span class="g-chip${o.alarm ? ' alarm' : ''}">${E(o.chip)}</span>` : ''}</div>` : '') +
      (o.body ? `<p class="g-body">${E(o.body)}</p>` : '') + (o.foot ? `<div class="g-ft"><span>${E(o.foot)}</span></div>` : '');
  }
  const n = EFF_N[o.eff] || 0;
  const eff = o.eff !== undefined ? `<span class="g-eff">${E(o.eff || 'effort ?')} ${[1, 2, 3, 4].map((i) => `<i${i <= n ? ' class="on"' : ''}></i>`).join('')}</span>` : o.chip ? `<span class="g-chip${o.alarm ? ' alarm' : ''}">${E(o.chip)}</span>` : '';
  const now = o.now ? `<p class="g-now">${o.now.word ? `<b${o.alarm ? ' class="pk"' : ''}>${E(o.now.word)}</b> ` : ''}${E(o.now.text)}</p>` : '';
  return `<i class="g-caret"></i><div class="g-hd">${o.glyph || ''}<b class="g-nm">${E(o.name)}</b><span class="g-tag">${E(o.tag || '')}</span></div>` +
    `<div class="g-val">${heroHTML(o.hero, o.heroSub)}${eff}</div>` +
    `<div class="g-grid">${o.grid.map(([k, v]) => `<span><em>${E(k)}</em>${E(v)}</span>`).join('')}</div>` +
    (o.body ? `<p class="g-body">${E(o.body)}</p>` : '') + now +
    `<div class="g-ft"><span>${E(o.model || '')}${o.state ? ` · <span class="st${o.alarm ? ' pk' : ''}">${E(o.state)}</span>` : ''}</span><span>${E(o.foot || '')}</span></div>`;
}
function valueStrip(s, extra) {
  const parts = [];
  parts.push(costText(s).replace('⌜Unknown⌟', 'cost unknown'));
  if (s.active != null) parts.push(fDur(s.active));
  if (s.tokens) parts.push(fTok(s.tokens.total) + ' tok');
  if (extra) parts.push(extra);
  return parts.join(' · ');
}
const tokOf = (s) => (s.tokens ? fTok(s.tokens.total) : '—');
function agentCardData(M, id, foot) {
  if (!M || !M.by[id]) return null;
  const n = M.by[id]; if (!n) return null;
  if (n.hub) {
    const s = sumSet(M, M.desc(id)), f = M.f;
    return { glyph: glyph('done', 22, 'sub'), name: n.name, tag: roleTag(M, n), hero: costText(s), heroSub: 'all seats', chip: f.decision && f.decision.qualifier ? f.decision.qualifier : null,
      grid: [['Seats', String(n.kids.length)], ['Time', s.active != null ? fDur(s.active) : '—'], ['Tokens', tokOf(s)]], body: f.goal || 'The seats vote together; the decision sits at the centre.', model: 'committee', foot: foot || 'drag · move' };
  }
  const a = n.a, vs = vState(a, M.fid), sub = n.kids.length > 0;
  const s = sumSet(M, sub ? scopeIds(M, id, 'sub') : [id]);
  let now = null;
  if (vs === 'waiting') now = { word: 'Needs you:', text: a.last || 'waiting on a decision.' };
  else if (vs === 'failed' || vs === 'calm') { const er = (a.errors || [])[0]; now = { word: 'Stopped:', text: er ? ERR_WORD(er.kind) + (er.msg ? ' — ' + er.msg : '') : 'see the inspector.' }; }
  else if (vs === 'running') now = a.last ? { word: 'Now:', text: a.last } : null;
  else if (vs === 'queued') now = { word: 'Queued', text: 'starts when its inputs finish.' };
  else if (a.result) now = { word: 'Done:', text: String(a.result).replace(/[*_#`]/g, '').replace(/\s+/g, ' ') };
  if (a.usageDeduped && !sub) now = { word: 'Billed under', text: ((M.by[a.usageIncludedIn] || {}).name || 'its session owner') + '.' };
  const kids = sub ? M.desc(id).length : 0;
  return {
    glyph: glyph(vs, 22, n.kind === 'worker' ? 'worker' : 'sub'), name: n.name, tag: String(roleTag(M, n)).split(' · ')[0], hero: s.cost == null ? '—' : costText(s), heroSub: s.cost == null ? (a.usageDeduped ? 'billed elsewhere' : 'cost unknown') : sub ? 'subtree' : '',
    eff: effortOf(a) || null, alarm: isExc(vs), state: STATE_WORD[vs], model: modelShort(a.model) || HARNESS_NAME[M.f.harness] || '',
    grid: sub ? [['Agents', String(kids + 1)], ['Time', s.active != null ? fDur(s.active) : '—'], ['Tokens', tokOf(s)]] : [['Time', s.active != null ? fDur(s.active) : '—'], ['Tokens', tokOf(s)], ['Tools', s.calls ? String(s.calls) : '—']],
    body: trunc(aTask(a).replace(/\s+/g, ' '), 150), now, foot: foot || 'click · pin',
  };
}
function groupCardData(gid) {
  const g = MAP.groups[gid], M = MAP.full || MAP.M; if (!g) return null;
  const ids = g.members.concat(g.head ? [g.head] : []), s = sumSet(M, ids), cnt = {};
  g.members.forEach((m) => { const v = vState(M.by[m].a, M.fid); cnt[v] = (cnt[v] || 0) + 1; });
  const parts = Object.keys(cnt).sort((a, b) => STATE_ORDER[a] - STATE_ORDER[b]).map((k) => cnt[k] + ' ' + STATE_WORD[k].toLowerCase());
  const head = g.head ? M.by[g.head] : null, parent = head ? M.by[head.parent] : M.by[M.by[g.members[0]].parent];
  const exc = g.members.filter((m) => isExc(vState(M.by[m].a, M.fid))).map((m) => M.by[m].name);
  return {
    glyph: glyph(exc.length ? 'waiting' : cnt.running ? 'running' : 'done', 22, 'sub'), name: head ? head.name : 'Cluster of ' + g.members.length,
    tag: parent ? 'in ' + trunc(parent.name, 24) : 'cluster', hero: costText(s), heroSub: 'cluster', chip: exc.length ? 'needs you' : cnt.running ? cnt.running + ' live' : null, alarm: exc.length > 0,
    grid: [['Workers', String(g.members.length)], ['Running', String(cnt.running || 0)], ['Need you', String(exc.length)]],
    body: head && aTask(head.a) ? trunc(aTask(head.a), 120) : parts.join(', ') + '.',
    now: exc.length ? { word: 'Needs you:', text: trunc(exc.join(', '), 70) } : { word: '', text: parts.slice(0, 3).join(' · ') },
    model: fTok(s.tokens ? s.tokens.total : null) + ' tok', foot: (MAP.exp.has(gid) ? 'click fold' : 'click open') + ' · dblclick · focus',
  };
}
function rowCardData(r) {
  const vs = r.vs;
  return { glyph: glyph(vs, 22), name: r.name, tag: r.role || 'worker', hero: r.cost != null ? fUsd(r.cost, { est: r.est }) : r.deduped ? 'billed elsewhere' : 'unknown', eff: r.effort || null,
    grid: [['Time', r.work != null ? fDur(r.work) : '—'], ['Tokens', r.tokens != null ? fTok(r.tokens) : '—'], ['Flow', trunc(r.flowTitle || '', 14)]],
    alarm: isExc(vs), state: STATE_WORD[vs], model: modelShort(r.model), body: trunc(r.task || '', 150), foot: 'click · open' };
}
/* placement: try four sides × three slides; score overlap with the agent, its neighbours and the chrome */
const ovl = (a, b) => MX(0, MN(a.r, b.r) - MX(a.l, b.l)) * MX(0, MN(a.b, b.b) - MX(a.t, b.t));
function showCard(data, anchor, src, key) {
  const el = CARD.el || (CARD.el = $('gloss'));
  if (!data || !el) return hideCard();
  if (CARD.key !== key) {
    el.innerHTML = cardHTML(data); CARD.key = key; el.classList.toggle('term', !data.grid);
    /* a header too tight for the name on one line and the whole chip moves the chip to a row of its own (base.css .g-hd.wrap) */
    const nm = el.querySelector ? el.querySelector('.g-nm') : null, tg = nm && nm.nextElementSibling;
    if (nm && (nm.offsetHeight > 26 || (tg && tg.scrollWidth > tg.clientWidth + 1))) nm.parentNode.classList.add('wrap');
  }
  CARD.src = src;
  const w = el.offsetWidth, h = el.offsetHeight, W = innerWidth, H = innerHeight, gap = anchor.gap != null ? anchor.gap : 26, top0 = 60;
  const ax = anchor.cx, ay = anchor.cy, self = { l: anchor.l - 2, t: anchor.t - 2, r: anchor.r + 2, b: anchor.b + 2 };
  let blocks = [];
  if (src === 'map') {
    qa('#world .body').forEach((b) => { if (b.id === anchor.bid) return; const r = b.getBoundingClientRect(); if (r.right > 0 && r.left < W && r.bottom > 0 && r.top < H) blocks.push({ l: r.left, t: r.top, r: r.right, b: r.bottom, w: 1 }); });
    /* inside an opened cluster the other workers are obstacles too */
    if (anchor.zone && $(anchor.bid)) qa('.mem', $(anchor.bid)).forEach((m) => { if (m.dataset.n === anchor.id) return; const r = m.getBoundingClientRect(); blocks.push({ l: r.left - 3, t: r.top - 3, r: r.right + 3, b: r.bottom + 3, w: 2.5 }); });
    ['hdr', 'mapFoot', 'gauges'].forEach((id) => { const n = $(id); if (n) { const r = n.getBoundingClientRect(); if (r.width) blocks.push({ l: r.left, t: r.top, r: r.right, b: r.bottom, w: 3 }); } });
  }
  const o = anchor.out || [ax < W / 2 ? 1 : -1, 0];
  const cands = [];
  ['e', 'w', 's', 'n'].forEach((d) => {
    [0.5, 0.2, 0.8].forEach((f, fi) => {
      let l, t;
      if (d === 'e') { l = anchor.r + gap; t = ay - h * f; } else if (d === 'w') { l = anchor.l - gap - w; t = ay - h * f; }
      else if (d === 's') { l = (anchor.px != null ? anchor.px : ax) - w * f; t = anchor.b + gap; } else { l = (anchor.px != null ? anchor.px : ax) - w * f; t = anchor.t - gap - h; }
      const lc = clamp(l, 8, W - w - 8), tc = clamp(t, top0, H - h - 8);
      if (d === 'e' || d === 'w') { if (Math.abs(lc - l) > 1) return; l = lc; t = tc; } else { if (Math.abs(tc - t) > 1) return; l = lc; t = tc; }
      const box = { l, t, r: l + w, b: t + h }, dv = { e: [1, 0], w: [-1, 0], n: [0, -1], s: [0, 1] }[d];
      let sc = ovl(box, self) * 60;
      blocks.forEach((r) => { sc += ovl(box, r) * r.w; });
      sc -= (dv[0] * o[0] + dv[1] * o[1]) * (src === 'map' ? 2600 : 900) + (src === 'map' ? 0 : d === 'e' ? 400 : d === 'w' ? 300 : 0);
      sc += fi ? 260 : 0;
      cands.push({ d, l, t, sc });
    });
  });
  /* second ring of candidates: clear the whole cluster, joined back by the leader */
  const z = anchor.zone;
  if (z) ['e', 'w', 's', 'n'].forEach((d) => [0.5, 0.2, 0.8].forEach((f) => {
    let l, t;
    if (d === 'e') { l = z.right + gap; t = ay - h * f; } else if (d === 'w') { l = z.left - gap - w; t = ay - h * f; } else if (d === 's') { l = ax - w * f; t = z.bottom + gap; } else { l = ax - w * f; t = z.top - gap - h; }
    const lc = clamp(l, 8, W - w - 8), tc = clamp(t, top0, H - h - 8);
    if (d === 'e' || d === 'w') { if (Math.abs(lc - l) > 1) return; l = lc; t = tc; } else { if (Math.abs(tc - t) > 1) return; l = lc; t = tc; }
    const box = { l, t, r: l + w, b: t + h }, dv = { e: [1, 0], w: [-1, 0], n: [0, -1], s: [0, 1] }[d];
    let sc = ovl(box, self) * 60 + 380; blocks.forEach((r) => { sc += ovl(box, r) * r.w; }); sc -= (dv[0] * o[0] + dv[1] * o[1]) * 2600;
    cands.push({ d, l, t, sc });
  }));
  if (!cands.length) cands.push({ d: 'e', l: clamp(anchor.r + gap, 8, W - w - 8), t: clamp(ay - h / 2, top0, H - h - 8), sc: 0 });
  cands.sort((p, q) => p.sc - q.sc);
  const c = cands[0], was = el.classList.contains('on') && el.dataset.side === c.d;
  el.dataset.side = c.d; el.style.left = RD(c.l) + 'px'; el.style.top = RD(c.t) + 'px';
  /* the card slides in from 8px off its side: shorten the slide near a screen edge so it never crosses the 8px margin */
  const room = { e: c.l - 8, w: W - 8 - w - c.l, n: H - 8 - h - c.t, s: c.t - 8 }[c.d], sl = RD(MX(0, MN(8, room))) * (c.d === 'e' || c.d === 's' ? -1 : 1);
  el.style.setProperty('--dx', (c.d === 'e' || c.d === 'w' ? sl : 0) + 'px'); el.style.setProperty('--dy', (c.d === 'n' || c.d === 's' ? sl : 0) + 'px');
  el.style.setProperty('--cy', RD(clamp(ay - c.t, 14, h - 14)) + 'px'); el.style.setProperty('--cx', RD(clamp(ax - c.l, 16, w - 16)) + 'px');
  /* dotted leader from the agent's edge to the caret, pink dot on the agent */
  const ld = $('leader');
  if (ld) {
    if (src === 'map') {
      const tip = c.d === 'e' ? [c.l - 12, clamp(ay, c.t + 14, c.t + h - 14)] : c.d === 'w' ? [c.l + w + 12, clamp(ay, c.t + 14, c.t + h - 14)] : c.d === 's' ? [clamp(ax, c.l + 16, c.l + w - 16), c.t - 12] : [clamp(ax, c.l + 16, c.l + w - 16), c.t + h + 12];
      const ar = (anchor.r - anchor.l) / 2, ux = tip[0] - ax, uy = tip[1] - ay, ul = Math.hypot(ux, uy) || 1, sx = ax + (ux / ul) * (ar + 1), sy = ay + (uy / ul) * (ar + 1);
      ld.innerHTML = ul > ar + 6 ? `<line x1="${f2(sx)}" y1="${f2(sy)}" x2="${f2(tip[0])}" y2="${f2(tip[1])}"/><circle cx="${f2(sx)}" cy="${f2(sy)}" r="2.2"/>` : '';
    } else ld.innerHTML = '';
  }
  if (!was) { el.classList.remove('on'); void el.offsetWidth; }
  el.classList.add('on');
}
function hideCard() { const el = CARD.el || $('gloss'); if (el) el.classList.remove('on'); const ld = $('leader'); if (ld) ld.innerHTML = ''; CARD.src = null; CARD.key = ''; }
/* the map drives its own card from the light bus (hover only; the pin lives in the inspector) */
function placeCard() {
  if (LENS !== 'map' || !MAP.M) { if (CARD.src === 'map') hideCard(); return; }
  const id = MAP.hover;
  if (!id || (MAP.drag && MAP.drag.moved) || MAP.panning) { if (CARD.src === 'map') hideCard(); return; }
  let data, p, ext, bid, par = null, zone = null;
  if (id.startsWith('g:')) { data = groupCardData(id); p = MAP.pos[id]; bid = id; const g = MAP.groups[id]; ext = g ? (MAP.exp.has(id) ? g.rn + 12 : g.rFold) : 20; }
  else {
    data = agentCardData(MAP.full || MAP.M, id, canDrill(id) ? 'click pin · dblclick · focus' : isFocused() && id === MAP.M.top ? 'centre · ⌫ up' : '');
    bid = MAP.nodeBody[id]; const b = MAP.bodies[bid];
    if (!b) return;
    p = MAP.pos[bid]; ext = b.type === 'group' ? 12 : b.ext || 12;
    if (b.type === 'group') { const g = b.g, loc = g.head === id ? [0, 0] : g.local[id] || [0, 0]; par = p; p = [p[0] + loc[0], p[1] + loc[1]]; ext = g.head === id ? g.rn + 2 : 8; if (g.head !== id && MAP.exp.has(bid) && MAP.el[bid]) zone = MAP.el[bid].g.getBoundingClientRect(); }
  }
  if (!p || !data) return;
  if (!par) { const n = MAP.M.by[id.startsWith('g:') ? (MAP.groups[id] && (MAP.groups[id].head || MAP.groups[id].members[0])) : id]; const pb = n && n.parent && MAP.nodeBody[n.parent]; par = pb && MAP.pos[pb] && pb !== bid ? MAP.pos[pb] : [0, 0]; }
  const c = toScreen(p), e = ext * MAP.view.s, q = toScreen(par), ol = Math.hypot(c[0] - q[0], c[1] - q[1]);
  const out = ol > 2 ? [(c[0] - q[0]) / ol, (c[1] - q[1]) / ol] : null;
  showCard(data, { l: c[0] - e, r: c[0] + e, t: c[1] - e, b: c[1] + e, cx: c[0], cy: c[1], bid: 'b-' + bid, id, zone, out, gap: 22 }, 'map', 'm:' + id + ':' + (MAP.M.f.updatedAt || ''));
}
/* table crosshair: the row prints a pink wash, the column a second-ink wash, the cell a solid plate */
let XH = null;
function xhClear() { if (!XH) return; qa('.is-col,.is-cell', XH).forEach((n) => n.classList.remove('is-col', 'is-cell')); XH = null; }
/* any element with data-term / data-row / data-agent shows the card on hover */
function wireCards() {
  let t = 0, cur = null;
  on(DOC, 'pointerover', (e) => {
    const cell = e.target.closest && e.target.closest('.bk-table td, .bk-table thead th');
    if (cell) {
      const tb = cell.closest('table'), ci = cell.cellIndex;
      if (XH !== tb || !cell.classList.contains('is-col') || !cell.classList.contains('is-cell')) { xhClear(); XH = tb; qa('tr', tb).forEach((tr) => { const x = tr.cells[ci]; if (x) x.classList.add('is-col'); }); if (cell.tagName === 'TD') cell.classList.add('is-cell'); }
    } else xhClear();
    const el = e.target.closest && e.target.closest('[data-card]');
    if (!el || el === cur) return;
    cur = el; clearTimeout(t);
    t = setTimeout(() => {
      const d = cardFor(el); if (!d) return;
      const r = el.getBoundingClientRect();
      showCard(d, { l: r.left, r: r.right, t: r.top, b: r.bottom, cx: r.left + r.width / 2, cy: r.top + r.height / 2, px: e.clientX, gap: el.dataset.card === 'row' ? 18 : 24 }, 'ui', el.dataset.card + ':' + (el.dataset.id || el.textContent));
      if (el.dataset.card === 'row' || el.dataset.card === 'agent') hoverRow(el.dataset.id, true);
    }, 80);
  });
  on(DOC, 'pointerout', (e) => {
    const el = e.target.closest && e.target.closest('[data-card]');
    if (!el) return;
    const to = e.relatedTarget && e.relatedTarget.closest && e.relatedTarget.closest('[data-card]');
    if (to === el) return;
    cur = null; clearTimeout(t);
    if (CARD.src === 'ui') hideCard();
    if (el.dataset.card === 'row' || el.dataset.card === 'agent') hoverRow(el.dataset.id, false);
  });
}
function cardFor(el) {
  const k = el.dataset.card, id = el.dataset.id;
  if (k === 'row' || k === 'agent') { const M = CUR_M; return M && M.by[id] ? agentCardData(M, id, k === 'row' ? 'click · pin' : 'click · pin') : null; }
  if (k === 'fleet') { const r = (DS.agents || []).find((x) => x.flowId + '|' + x.id === id); return r ? rowCardData(r) : null; }
  if (k === 'term') { try { return JSON.parse(el.dataset.term); } catch (e) { return null; } }
  return null;
}
const termAttr = (o) => ` data-card="term" data-term="${E(JSON.stringify(o))}"`;
