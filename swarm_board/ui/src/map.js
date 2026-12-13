// ===== map.js · the Orrery / Wider Field: layout, render, drag, pan & zoom, light bus =====
const MAP = {
  M: null, fid: null, sig: '', mode: 'orrery', pos: {}, tidy: {}, view: { s: 1, tx: 0, ty: 0 }, hover: null, pin: null, scope: null,
  exp: new Set(), bodies: {}, edges: [], washes: [], groups: {}, nodeBody: {}, el: {}, drag: null, tow: null, settle: 0, panning: null, perf: { frames: 0, max: 0, sum: 0 },
  /* drill-down: node ids from the overview down to the focused centre (the top node is never listed,
     except with focusOnly, which narrows a centre to the members of one cluster) */
  full: null, focusStack: [], focusOnly: null, levels: {}, rings: [], focusLeaves: 0,
};
const isFocused = () => MAP.focusStack.length > 0 || !!MAP.focusOnly;
let ART = null, WORLD = null;
/* filament curve between two points; k bends to the left of travel */
function filCurve(P, Q, k) { const d = [Q[0] - P[0], Q[1] - P[1]], n = unit(d[1], -d[0]); return [P, [P[0] + d[0] * 0.32 + n[0] * k, P[1] + d[1] * 0.32 + n[1] * k], [P[0] + d[0] * 0.68 + n[0] * 0.55 * k, P[1] + d[1] * 0.68 + n[1] * 0.55 * k], Q]; }
/* scalar cubic eval + bisection: no per-step arrays (drag runs this for every moved edge, each frame) */
function tAtRadius(c, center, R, fromStart) {
  const x0 = c[0][0], y0 = c[0][1], x1 = c[1][0], y1 = c[1][1], x2 = c[2][0], y2 = c[2][1], x3 = c[3][0], y3 = c[3][1], cx = center[0], cy = center[1], R2 = R * R;
  let a = fromStart ? 0 : 1, b = fromStart ? 1 : 0;
  for (let i = 0; i < 16; i++) {
    const m = (a + b) / 2, u = 1 - m, A = u * u * u, B = 3 * u * u * m, C = 3 * u * m * m, D = m * m * m;
    const dx = A * x0 + B * x1 + C * x2 + D * x3 - cx, dy = A * y0 + B * y1 + C * y2 + D * y3 - cy;
    if (dx * dx + dy * dy < R2) a = m; else b = m;
  }
  return (a + b) / 2;
}
/* exact sub-curve [t0,t1] of a cubic as one C segment (de Casteljau) */
function splitR(c, t) { const L = (p, q) => [p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t]; const a = L(c[0], c[1]), b = L(c[1], c[2]), d = L(c[2], c[3]), e = L(a, b), f = L(b, d), g = L(e, f); return [[c[0], a, e, g], [g, f, d, c[3]]]; }
function curveD(c, t0, t1) { const r = splitR(c, t0)[1], k = splitR(r, t0 < 1 ? (t1 - t0) / (1 - t0) : 0)[0]; return `M${pt(k[0][0], k[0][1])}C${pt(k[1][0], k[1][1])} ${pt(k[2][0], k[2][1])} ${pt(k[3][0], k[3][1])}`; }
function hullOf(pts) {
  const P = pts.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  if (P.length < 3) return P;
  const cr = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  const lo = [], up = [];
  P.forEach((p) => { while (lo.length >= 2 && cr(lo[lo.length - 2], lo[lo.length - 1], p) <= 0) lo.pop(); lo.push(p); });
  for (let i = P.length - 1; i >= 0; i--) { const p = P[i]; while (up.length >= 2 && cr(up[up.length - 2], up[up.length - 1], p) <= 0) up.pop(); up.push(p); }
  up.pop(); lo.pop();
  return lo.concat(up);
}

/* ---------- layout ---------- */
function chooseMode(M) { return M.n >= 25 ? 'field' : M.n <= 2 ? 'solo' : 'orrery'; }
function leafCount(M, id) { const k = M.by[id].kids; return k.length ? k.reduce((s, c) => s + leafCount(M, c), 0) : 1; }
function layoutOrrery(M) {
  const P = {}, top = M.top, B = {};
  if (!top) return { P, B };
  P[top] = [0, 0];
  const L1 = M.by[top].kids;
  const R = (id) => { const n = M.by[id]; return n.hub ? KIND_R.hub : KIND_R[n.kind] || 11; };
  if (MAP.mode === 'solo') {
    if (L1.length === 1) { P[top] = [-130, 0]; P[L1[0]] = [130, 0]; }
  } else if (L1.length) {
    const flat = L1.every((k) => !M.by[k].kids.length);
    const w = L1.map((id) => (M.by[id].kids.length ? 1.3 + Math.sqrt(leafCount(M, id)) * 1.15 : 1));
    const W = w.reduce((a, b) => a + b, 0);
    let acc = 0;
    const ringR = MX(150, (L1.length * 46) / (2 * Math.PI));
    const fan = (id, ang, rr, depth) => {
      const ks = M.by[id].kids, k = ks.length; if (!k) return;
      const span = MN(depth > 1 ? 170 : 250, (depth > 1 ? 28 : 36) + (depth > 1 ? 22 : 25) * (k - 1));
      ks.forEach((c, i) => {
        const a = k === 1 ? ang : ang + (i / (k - 1) - 0.5) * span;
        P[c] = polar(rr, a, P[id]);
        fan(c, a, MX(56, rr * 0.6), depth + 1);
      });
    };
    L1.forEach((id, i) => {
      const ang = -150 + 360 * (acc + w[i] / 2) / W; acc += w[i];
      const n = M.by[id];
      const dist = flat ? ringR : n.kids.length ? 215 + 7 * MN(n.kids.length, 12) : 150;
      P[id] = polar(dist, ang);
      fan(id, ang, 112 + 5 * MN(n.kids.length, 14), 1);
    });
    /* relax: push overlapping marks apart, root stays */
    const ids = Object.keys(P);
    for (let it = 0; it < 50; it++) {
      let moved = false;
      for (let i = 0; i < ids.length; i++) for (let j = i + 1; j < ids.length; j++) {
        const a = ids[i], b = ids[j], pa = P[a], pb = P[b], dx = pb[0] - pa[0], dy = pb[1] - pa[1], d = Math.hypot(dx, dy) || 0.01, min = R(a) * 1.1 + R(b) * 1.1 + 18;
        if (d < min) { const push = (min - d) / 2, ux = dx / d, uy = dy / d; if (a !== top) { pa[0] -= ux * push; pa[1] -= uy * push; } if (b !== top) { pb[0] += ux * push; pb[1] += uy * push; } moved = true; }
      }
      if (!moved) break;
    }
  }
  M.list.forEach((n) => { B[n.id] = { id: n.id, type: 'node', node: n.id, tk: n.kids.slice(), R: R(n.id) }; });
  return { P, B };
}
function groupGeom(g, expanded, th) {
  if (th != null) g.th = th;
  const c = GROW.ctx(g, g.th || 0);
  g.c = c; g.rn = c.core; g.rFold = c.Rf; g.rOpen = MX(c.Rf, c.Ro || 0);
  g.rg = expanded ? g.rOpen : g.rFold;
  g.local = {};
  c.order.forEach((w, i) => { g.local[w.id] = expanded ? [c.targets[i].x, c.targets[i].y] : c.fp[i]; });
  return g;
}
/* direction from a cluster's parent to the cluster: the open fan points this way */
function groupTh(gid) {
  const p = MAP.pos[gid]; if (!p) return 0;
  let q = null; for (const k in MAP.bodies) { if (MAP.bodies[k].tk && MAP.bodies[k].tk.includes(gid)) { q = MAP.pos[k]; break; } }
  if (!q) q = [0, 0];
  return p[0] === q[0] && p[1] === q[1] ? 0 : Math.atan2(p[1] - q[1], p[0] - q[0]);
}
function chunkList(arr, n) { const out = []; if (!arr.length) return out; const per = Math.ceil(arr.length / Math.ceil(arr.length / n)); for (let i = 0; i < arr.length; i += per) out.push(arr.slice(i, i + per)); return out; }
function layoutField(M) {
  const P = {}, B = {}, top = M.top, G = {}, sectors = [];
  if (!top) return { P, B, G, sectors };
  P[top] = [0, 0];
  const vs = (id) => vState(M.by[id].a, M.fid);
  let gi = 0;
  const mkGroup = (head, members, si) => {
    const id = 'g:' + gi++;
    const g = { id, head, members, sector: si, exc: members.filter((m) => isExc(vs(m))) };
    G[id] = groupGeom(g, MAP.exp.has(id));
    return id;
  };
  const L1 = M.by[top].kids, loose = [];
  L1.forEach((c) => {
    const n = M.by[c];
    if (!n.kids.length) { loose.push(c); return; }
    const si = sectors.length, s = { head: c, groups: [] }; sectors.push(s);
    const leaves = [];
    n.kids.forEach((g) => { if (M.by[g].kids.length) s.groups.push(mkGroup(g, M.desc(g), si)); else leaves.push(g); });
    chunkList(leaves, 48).forEach((ch) => { if (ch.length) s.groups.push(mkGroup(null, ch, si)); });
  });
  chunkList(loose, 48).forEach((ch) => { if (!ch.length) return; const si = sectors.length; sectors.push({ head: null, groups: [] }); sectors[si].groups.push(mkGroup(null, ch, si)); });
  /* place sectors around the root, wedge ∝ footprint */
  const foot = sectors.map((s) => s.groups.reduce((a, g) => a + G[g].rg * 2 + 16, 0) + (s.head ? 50 : 0));
  const F = foot.reduce((a, b) => a + b, 0) || 1;
  const D = MX(240, (F / (2 * Math.PI)) * 0.95 + 70);
  let acc = 0;
  sectors.forEach((s, si) => {
    const ang = -100 + 360 * (acc + foot[si] / 2) / F; acc += foot[si];
    const maxRg = MX(...s.groups.map((g) => G[g].rg));
    if (s.head) {
      P[s.head] = polar(D * 0.72, ang);
      const k = s.groups.length, rh = KIND_R.fsub + 30 + maxRg;
      const span = MN(230, ((k - 1) * (2 * maxRg + 14) / rh) / D2R);
      s.groups.forEach((g, i) => { P[g] = polar(rh, k === 1 ? ang : ang + (i / (k - 1) - 0.5) * span, P[s.head]); });
    } else s.groups.forEach((g) => { P[g] = polar(D * 0.8 + G[g].rg * 0.4, ang); });
  });
  /* relax groups and heads */
  const ids = Object.keys(P).filter((k) => k !== top), rad = (k) => (G[k] ? G[k].rg : KIND_R.fsub * 1.15);
  for (let it = 0; it < 80; it++) {
    let moved = false;
    for (let i = 0; i < ids.length; i++) {
      const a = ids[i], pa = P[a];
      const dr = Math.hypot(pa[0], pa[1]) || 1, minR = KIND_R.froot * 1.2 + rad(a) + 26;
      if (dr < minR) { pa[0] *= minR / dr; pa[1] *= minR / dr; moved = true; }
      for (let j = i + 1; j < ids.length; j++) {
        const b = ids[j], pb = P[b], dx = pb[0] - pa[0], dy = pb[1] - pa[1], d = Math.hypot(dx, dy) || 0.01, min = rad(a) + rad(b) + 14;
        if (d < min) { const push = (min - d) / 2, ux = dx / d, uy = dy / d; pa[0] -= ux * push; pa[1] -= uy * push; pb[0] += ux * push; pb[1] += uy * push; moved = true; }
      }
    }
    if (!moved) break;
  }
  B[top] = { id: top, type: 'node', node: top, tk: [], R: KIND_R.froot };
  sectors.forEach((s) => {
    if (s.head) { B[s.head] = { id: s.head, type: 'node', node: s.head, tk: s.groups.slice(), R: KIND_R.fsub, sector: s }; B[top].tk.push(s.head); }
    else B[top].tk.push(...s.groups);
    s.groups.forEach((g) => { B[g] = { id: g, type: 'group', g: G[g], tk: [], R: G[g].rg }; });
  });
  return { P, B, G, sectors };
}
/* drilled-down view: the focused node is the centre; its children sit on concentric astrolabe rings,
   each on its own bearing so every straight spoke clears the marks nearer the centre. A child with its
   own team prints as an Astrolabe dial (double-click it to drill again); huge leaf fans fold into dials of 36. */
function layoutFocus(M) {
  const P = {}, B = {}, G = {}, top = M.top;
  if (!top) return { P, B, G, sectors: [], rings: [] };
  P[top] = [0, 0];
  const vs = (id) => vState(M.by[id].a, M.fid);
  let gi = 0;
  const mkGroup = (head, members, label) => { const id = 'g:' + gi++; const g = { id, head, members, sector: 0, label, exc: members.filter((m) => isExc(vs(m))) }; G[id] = groupGeom(g, MAP.exp.has(id)); return id; };
  const kids = M.by[top].kids, leaves = kids.filter((k) => !M.by[k].kids.length), many = leaves.length > 60, items = [];
  kids.forEach((k) => {
    if (M.by[k].kids.length) { const id = mkGroup(k, M.desc(k)); items.push({ id, r: G[id].rFold + 12 }); }
    else if (!many) items.push({ id: k, r: 19 });
  });
  let at = 0;
  if (many) chunkList(leaves, 36).forEach((ch) => { const id = mkGroup(null, ch, 'Workers ' + (at + 1) + '–' + (at + ch.length)); at += ch.length; items.push({ id, r: G[id].rFold + 12 }); });
  MAP.focusLeaves = many ? 99 : leaves.length;
  const n = items.length, K = n <= 14 ? 1 : Math.ceil(n / 13);
  const W = items.reduce((a, it) => a + it.r, 0) || 1;
  let acc = 0;
  items.forEach((it, i) => { it.ang = n === 1 ? 0 : -90 + (360 * (acc + it.r / 2)) / W; acc += it.r; it.ring = K === 1 ? 0 : i % K; });
  const mr = []; for (let k = 0; k < K; k++) mr.push(MX(0, ...items.filter((it) => it.ring === k).map((it) => it.r)));
  const cExt = KIND_R.froot * 1.31 + 2, lw = (MN(18, String(M.by[top].name).length) * 8.6) / 2 + 6, ly0 = cExt + 4, ly1 = cExt + 36;
  const radii = (R0) => { const o = [R0]; for (let k = 1; k < K; k++) o.push(o[k - 1] + mr[k - 1] + mr[k] + 8); return o; };
  const place = (R) => items.forEach((it) => { const q = polar(R[it.ring], it.ang); it.x = q[0]; it.y = q[1]; it.R = R[it.ring]; });
  /* any overlap: two marks, a mark on another's spoke, or a mark on the centre's label */
  const bad = () => {
    for (let i = 0; i < n; i++) {
      const a = items[i], cx = clamp(a.x, -lw, lw), cy = clamp(a.y, ly0, ly1);
      if (Math.hypot(a.x - cx, a.y - cy) < a.r) return true;
      for (let j = 0; j < n; j++) {
        if (i === j) continue;
        const b = items[j];
        if (j > i && Math.hypot(a.x - b.x, a.y - b.y) < a.r + b.r + 4) return true;
        if (b.R < a.R - 1) { const d = (b.ang - a.ang) * D2R, along = b.R * Math.cos(d); if (along > 0 && Math.abs(b.R * Math.sin(d)) < b.r - 1) return true; }
      }
    }
    return false;
  };
  let R0 = cExt + 26 + mr[0], R = radii(R0); place(R);
  for (let it = 0; it < 120 && bad(); it++) { R0 += 5; R = radii(R0); place(R); }
  items.forEach((it) => { P[it.id] = [it.x, it.y]; });
  B[top] = { id: top, type: 'node', node: top, tk: items.map((it) => it.id), R: KIND_R.froot };
  items.forEach((it) => { B[it.id] = G[it.id] ? { id: it.id, type: 'group', g: G[it.id], tk: [], R: G[it.id].rg } : { id: it.id, type: 'node', node: it.id, tk: [], R: KIND_R.worker }; });
  return { P, B, G, sectors: [], rings: R.map((r, k) => ({ r, w: mr[k], ids: items.filter((it) => it.ring === k).map((it) => it.id) })) };
}
/* rotate the composition so it fills the stage's aspect best */
function bestRotation(P, B) {
  const ids = Object.keys(P); if (ids.length < 3 || !ART) return P;
  const { w, h } = stageBox(); let best = 0, bs = -1;
  for (let a = 0; a < 180; a += 15) {
    const c = Math.cos(a * D2R), s = Math.sin(a * D2R);
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    ids.forEach((k) => { const p = P[k], r = (B[k] && B[k].R) || 12, x = p[0] * c - p[1] * s, y = p[0] * s + p[1] * c; x0 = MN(x0, x - r); x1 = MX(x1, x + r); y0 = MN(y0, y - r); y1 = MX(y1, y + r + 30); });
    const sc = MN(w / (x1 - x0), h / (y1 - y0)) - (a ? 0.0005 * a / 15 : 0);
    if (sc > bs) { bs = sc; best = a; }
  }
  if (!best) return P;
  const c = Math.cos(best * D2R), sn = Math.sin(best * D2R), out = {};
  ids.forEach((k) => { const p = P[k]; out[k] = [p[0] * c - p[1] * sn, p[0] * sn + p[1] * c]; });
  return out;
}
function layout(M, keep) {
  MAP.mode = isFocused() ? 'focus' : chooseMode(M);
  const L = MAP.mode === 'focus' ? layoutFocus(M) : MAP.mode === 'field' ? layoutField(M) : layoutOrrery(M);
  if (MAP.mode !== 'focus') L.P = bestRotation(L.P, L.B);
  MAP.bodies = L.B; MAP.groups = L.G || {}; MAP.sectors = L.sectors || []; MAP.rings = L.rings || [];
  MAP.tidy = {}; Object.keys(L.P).forEach((k) => { MAP.tidy[k] = L.P[k].slice(); });
  const old = MAP.pos; MAP.pos = {};
  Object.keys(L.P).forEach((k) => { MAP.pos[k] = keep && old[k] ? old[k] : L.P[k].slice(); });
  /* which body draws each agent */
  MAP.nodeBody = {};
  Object.values(MAP.bodies).forEach((b) => { if (b.type === 'node') MAP.nodeBody[b.node] = b.id; else { b.g.members.forEach((m) => { MAP.nodeBody[m] = b.id; }); if (b.g.head) MAP.nodeBody[b.g.head] = b.id; } });
}

/* ---------- render ---------- */
const nodeVS = (id) => { const n = MAP.M.by[id]; return n.hub ? 'done' : vState(n.a, MAP.fid); };
function aimOf(id) {
  const n = MAP.M.by[id]; if (!n || !n.kids.length || nodeVS(id) !== 'running') return null;
  const k = n.kids.find((c) => nodeVS(c) === 'failed' || nodeVS(c) === 'waiting') || n.kids.find((c) => nodeVS(c) === 'running');
  const p = MAP.pos[MAP.nodeBody[id] || id], q = k && MAP.pos[MAP.nodeBody[k] || k];
  return p && q && (p[0] !== q[0] || p[1] !== q[1]) ? unit(q[0] - p[0], q[1] - p[1]) : null;
}
function markFor(id, R, kind, level) {
  const n = MAP.M.by[id];
  return assembleMark({ id, kind: n.hub ? 'hub' : kind, state: nodeVS(id), R, aim: aimOf(id), anim: true }, level || 0);
}
const LAB_W = { olab: 10.2, clab: 8.6, glab: 7.8, wlab: 7.2 };
function labelSVG(text, y, cls, max) { max = max || 26; const t = E(trunc(text, max)), w = MN(max, String(text).length) * (LAB_W[cls] || 7.2); return `<g class="lab ${cls}" data-w="${f2(w)}" transform="translate(0 ${f2(y)})"><text text-anchor="middle">${t}</text></g>`; }
function bodySVG(b) {
  const M = MAP.M;
  if (b.type === 'node') {
    const n = M.by[b.node], fm = MAP.mode, wide = fm === 'field' || fm === 'focus', isTop = n.id === M.top;
    const kind = n.hub ? 'hub' : fm === 'field' ? (isTop ? 'root' : 'sub') : fm === 'focus' ? (isTop ? 'root' : n.kids.length ? 'sub' : 'worker') : n.kind;
    const R = n.hub ? KIND_R.hub : wide ? (isTop ? KIND_R.froot : kind === 'worker' ? KIND_R.worker : KIND_R.fsub) : KIND_R[n.kind];
    const a = markFor(n.id, R, kind, 0);
    b.ext = a.ext; b.trim = a.trim;
    const lab = kind === 'worker' ? (M.n <= 6 || (fm === 'focus' && MAP.focusLeaves <= 8) ? labelSVG(n.name, a.ext + 17, 'wlab', 18) : '') : fm === 'focus' && isTop ? labelSVG(n.name, a.ext + 20, 'clab', 18) : labelSVG(n.name, a.ext + 22, 'olab');
    return `<g class="inner">${a.html}</g>${lab}<circle class="hit" data-hit="n:${E(n.id)}" tabindex="0" role="button" aria-label="${E(n.name)}" r="${f2(MX(a.ext + 3, 16))}"/>`;
  }
  const g = b.g, exp = MAP.exp.has(b.id);
  groupGeom(g, exp, groupTh(b.id));
  const c = g.c, t = g.anim != null ? g.anim : exp ? 1 : 0, open = t > 0.5;
  const gLabel = g.head && M.by[g.head] ? M.by[g.head].name + ' cluster' : g.label || 'Cluster of ' + g.members.length + ' agents';
  const rHit = open ? c.core + 13 : g.rFold;
  let s = `<path class="gfocus" d="${contourD(rHit + 5, hashStr(b.id), 0.04)}"/><g class="grow">${GROW.draw(c, t)}</g>`;
  if (g.head) { const a = markFor(g.head, 11, 'sub', 0); s += `<g class="inner" data-n="${E(g.head)}">${a.html}</g>`; }
  else s += `<g class="inner">${coreMark(c.seed)}</g>`;
  /* the cluster hit sits above the whole drawing (every pixel of the disc hovers it) and below the
     exception sectors and the head, which keep their own hover cards */
  s += `<circle class="hit ghit" data-hit="${E(b.id)}" tabindex="0" role="button" aria-label="${E(gLabel)}" r="${f2(rHit)}"/>`;
  if (t === 0) c.order.forEach((w, i) => { if (isExc(w.vs)) { const p = c.fp[i]; s += `<circle class="hit" data-hit="n:${E(w.id)}" tabindex="0" role="button" aria-label="${E(w.name)}" cx="${f2(p[0])}" cy="${f2(p[1])}" r="5.5"/>`; } });
  if (g.head) s += `<circle class="hit" data-hit="n:${E(g.head)}" tabindex="0" role="button" aria-label="${E((M.by[g.head] && M.by[g.head].name) || g.head)}" r="${f2(g.rn - 1)}"/>`;
  b.ext = open ? g.rOpen : g.rFold; b.trim = open ? c.core + 2 : c.R;
  if (MAP.mode === 'focus' && !open) s += labelSVG(g.head && M.by[g.head] ? M.by[g.head].name : g.label || gLabel, b.ext + 16, 'glab', 22);
  /* the opened fan's true bounds, so a fit frames it instead of a whole circle */
  if (open && c.targets.length) { const m = c.wr + 9, xs = c.targets.map((q) => q.x), ys = c.targets.map((q) => q.y); b.box = [MN(-c.core - 4, ...xs) - m, MN(-c.core - 4, ...ys) - m, MX(c.core + 4, ...xs) + m, MX(c.core + 4, ...ys) + m]; } else b.box = null;
  return s;
}
function buildMap(keep) {
  const M = MAP.M;
  if (!ART) return;
  if (!M || !M.top) { WORLD.innerHTML = ''; setHTML('mapEmpty', DS.loaded ? (flowById(CUR) ? 'This workflow has no agents yet.' : 'No multi-agent workflows found yet.') : 'Loading workflows…'); $('mapEmpty').hidden = false; return; }
  $('mapEmpty').hidden = true;
  layout(M, keep);
  const order = Object.values(MAP.bodies).sort((a, b) => (a.type === 'group') - (b.type === 'group') || (MAP.M.by[a.node] ? MAP.M.by[a.node].depth : 9) - (MAP.M.by[b.node] ? MAP.M.by[b.node].depth : 9));
  MAP.edges = [];
  if (MAP.mode === 'field' || MAP.mode === 'focus') {
    const fo = MAP.mode === 'focus';
    Object.values(MAP.bodies).forEach((b) => b.tk.forEach((k) => MAP.edges.push({ from: b.id, to: k, kind: fo ? (MAP.bodies[k].type === 'group' ? 'trunk' : 'spoke') : b.id === M.top ? 'trunk' : 'leaf', queued: fo && MAP.bodies[k].type === 'node' && nodeVS(k) === 'queued' })));
  } else {
    M.list.forEach((n) => { if (n.parent) MAP.edges.push({ from: n.parent, to: n.id, kind: M.by[n.parent].id === M.top ? 'trunk' : 'leaf', queued: nodeVS(n.id) === 'queued' }); });
    M.list.forEach((n) => { const af = n.a && isArr(n.a.after) ? n.a.after : []; af.forEach((d) => { if (M.by[d] && d !== n.parent) MAP.edges.push({ from: String(d), to: n.id, kind: 'after' }); }); });
  }
  let h = '<g id="washes">' + orbitsSVG();
  MAP.washes = []; /* no cloud washes: each cluster is its own sculpted blob */
  MAP.washes.forEach((w) => { h += `<path class="swash" id="sw-${w.i}"/>`; });
  h += '</g><g id="edges">' + MAP.edges.map((e, i) => `<path class="edge e-${e.kind}${e.queued ? ' e-q' : ''}" id="e-${i}"/>`).join('') + '</g><g id="nodes">';
  order.forEach((b) => { h += `<g class="body ${b.type}" id="b-${E(b.id)}" data-b="${E(b.id)}">${bodySVG(b)}</g>`; });
  WORLD.innerHTML = h + '</g>';
  MAP.el = {};
  order.forEach((b) => { MAP.el[b.id] = { g: $('b-' + b.id), fx: null }; });
  MAP.edges.forEach((e, i) => { e.el = $('e-' + i); });
  MAP.washes.forEach((w) => { w.el = $('sw-' + w.i); });
  Object.keys(MAP.bodies).forEach((id) => placeBody(id));
  Object.keys(MAP.bodies).forEach(placeLabel);
  MAP.edges.forEach(drawEdge);
  MAP.washes.forEach(drawWash);
  if (!keep) fitView(false);
  else applyView();
  light();
  renderMapFoot();
}
/* focus mode: the rings the children ride (broken at every mark) and a graduated outer limb */
function orbitsSVG() {
  if (MAP.mode !== 'focus' || !MAP.rings.length || !MAP.M) return '';
  const c = MAP.tidy[MAP.M.top] || [0, 0], TAU = Math.PI * 2;
  let d = '', tk = '', rmax = 0;
  MAP.rings.forEach((rg) => {
    rmax = MX(rmax, rg.r + rg.w);
    const its = rg.ids.filter((id) => MAP.tidy[id]).map((id) => { const p = MAP.tidy[id], b = MAP.bodies[id]; return { a: Math.atan2(p[1] - c[1], p[0] - c[0]), g: ((b.type === 'group' ? b.g.rFold : 17) + 7) / rg.r }; }).sort((x, y) => x.a - y.a);
    its.forEach((it, i) => { const nx = its[(i + 1) % its.length], a0 = it.a + it.g, a1 = (i + 1 < its.length ? nx.a : nx.a + TAU) - nx.g; if (a1 - a0 > 0.03) d += polyD(arcPts([0, 0], rg.r, a0, a1, MX(3, Math.ceil((a1 - a0) / 0.06))), false); });
  });
  const L = rmax + 16;
  for (let i = 0; i < 72; i++) { const a = i * 5 - 90, l = i % 6 === 0 ? 6 : 2.6, p = polar(L, a), q = polar(L + l, a); tk += `M${pt(p[0], p[1])}L${pt(q[0], q[1])}`; }
  return `<g id="orbits" transform="translate(${pt(c[0], c[1])})"><path class="orbit" d="${d}"/><path class="orbit lim" d="${circleD(L)}"/><path class="orbit tk" d="${tk}"/></g>`;
}
function placeBody(id) { const p = MAP.pos[id], el = MAP.el[id]; if (p && el && el.g) el.g.setAttribute('transform', `translate(${pt(p[0], p[1])})`); }
/* neighbours whose filaments meet this body */
function nbrs(id) { const out = []; MAP.edges.forEach((e) => { if (e.kind === 'after') return; if (e.from === id) out.push(e.to); else if (e.to === id) out.push(e.from); }); return out; }
/* label placement: try bearings around the mark, score overlap with other marks and with the filaments,
   keep the cheapest. Below is preferred, then the widest gap between neighbours. */
const LAB_H = { olab: 22, clab: 18, glab: 16, wlab: 14 };
function segHitsRect(P, Q, R) {
  let t0 = 0, t1 = 1; const dx = Q[0] - P[0], dy = Q[1] - P[1];
  const clip = (p, q) => { if (p === 0) return q >= 0; const r = q / p; if (p < 0) { if (r > t1) return false; if (r > t0) t0 = r; } else { if (r < t0) return false; if (r < t1) t1 = r; } return true; };
  return clip(-dx, P[0] - R.l) && clip(dx, R.r - P[0]) && clip(-dy, P[1] - R.t) && clip(dy, R.b - P[1]) && t0 <= t1;
}
function placeLabel(id) {
  const el = MAP.el[id]; if (!el || !el.g) return;
  if (el.lab === undefined) el.lab = el.g.querySelector(':scope > .lab');
  const lab = el.lab; if (!lab) return;
  const p = MAP.pos[id], b = MAP.bodies[id], ext = (b && b.ext) || 12, w = +lab.getAttribute('data-w') || 40, cls = (lab.getAttribute('class') || '').split(' ')[1], h = LAB_H[cls] || 16;
  const off = (th) => { const c = Math.cos(th * D2R), sn = Math.sin(th * D2R), d = ext + 10 + Math.abs(c) * (w / 2 + 4) + Math.max(0, sn) * 10 + Math.max(0, -sn) * 4; return [c * d, sn * d + 6]; };
  let best = off(90);
  if (!(MAP.mode === 'focus' && id === MAP.M.top)) {
    const angs = nbrs(id).map((k) => { const q = MAP.pos[k]; return q ? (Math.atan2(q[1] - p[1], q[0] - p[0]) / D2R + 360) % 360 : null; }).filter((x) => x != null).sort((a, c) => a - c);
    let gapMid = 270, bestG = -1;
    for (let i = 0; i < angs.length; i++) { const a = angs[i], c = i + 1 < angs.length ? angs[i + 1] : angs[0] + 360; if (c - a > bestG) { bestG = c - a; gapMid = (a + (c - a) / 2) % 360; } }
    const cands = [90, gapMid, 270, 0, 180, 60, 120, 240, 300, 30, 150, 210, 330, 75, 105];
    let bc = Infinity;
    cands.forEach((th, ci) => {
      const o = off(th), x = p[0] + o[0], y = p[1] + o[1], R = { l: x - w / 2, r: x + w / 2, t: y - h * 0.82, b: y + h * 0.28 };
      let cost = ci * 12;
      for (const k in MAP.bodies) {
        if (k === id) continue;
        const q = MAP.pos[k], bk = MAP.bodies[k]; if (!q) continue;
        const r = (bk.box ? MX(-bk.box[0], bk.box[2], -bk.box[1], bk.box[3]) : bk.ext || bk.R || 12) + 4, nx = clamp(q[0], R.l, R.r), ny = clamp(q[1], R.t, R.b), dd = Math.hypot(q[0] - nx, q[1] - ny);
        if (dd < r) cost += 500 + (r - dd) * 30;
      }
      MAP.edges.forEach((e) => { if (e.kind === 'after') return; const P = MAP.pos[e.from], Q = MAP.pos[e.to]; if (P && Q && segHitsRect(P, Q, R)) cost += 260; });
      if (cost < bc) { bc = cost; best = o; }
    });
  }
  lab.setAttribute('transform', `translate(${pt(best[0], best[1])})`);
}
function drawEdge(e) {
  const A = MAP.bodies[e.from], Bb = MAP.bodies[e.to];
  const P = MAP.pos[e.from], Q = MAP.pos[e.to];
  if (!P || !Q || !A || !Bb) { if (e.el) e.el.setAttribute('d', ''); return; }
  const ra = (A.trim || 10) + 3, rb = (Bb.trim || 8) + 3;
  if (Math.hypot(Q[0] - P[0], Q[1] - P[1]) < ra + rb + 6) { e.el.setAttribute('d', ''); return; }
  const c = filCurve(P, Q, MAP.mode === 'focus' ? 0 : e.kind === 'after' ? -46 : e.kind === 'trunk' ? 26 : 12);
  e.el.setAttribute('d', curveD(c, tAtRadius(c, P, ra, true), tAtRadius(c, Q, rb, false)));
}
function drawWash(w) {
  const s = w.s, pts = [];
  const add = (c, r) => { for (let i = 0; i < 10; i++) pts.push(polar(r, i * 36, c)); };
  if (s.head) add(MAP.pos[s.head], KIND_R.fsub + 26);
  s.groups.forEach((g) => add(MAP.pos[g], MAP.groups[g].rg + 16));
  const H = hullOf(pts);
  w.el.setAttribute('d', H.length > 2 ? smoothD(H) : '');
}
function updateGeometry(moved) {
  const t0 = performance.now();
  moved.forEach(placeBody);
  if (MAP.mode === 'focus' && moved.has(MAP.M.top)) { const o = $('orbits'), p = MAP.pos[MAP.M.top]; if (o && p) o.setAttribute('transform', `translate(${pt(p[0], p[1])})`); }
  const labs = new Set(); moved.forEach((id) => { if (MAP.el[id] && MAP.el[id].lab !== null) { labs.add(id); nbrs(id).forEach((k) => labs.add(k)); } });
  labs.forEach(placeLabel);
  MAP.edges.forEach((e) => { if (moved.has(e.from) || moved.has(e.to)) drawEdge(e); });
  MAP.washes.forEach((w) => { if ((w.s.head && moved.has(w.s.head)) || w.s.groups.some((g) => moved.has(g))) drawWash(w); });
  if (!MAP.drag || !MAP.drag.moved) placeCard();
  return performance.now() - t0;
}
function rerenderBody(id) {
  const b = MAP.bodies[id], el = MAP.el[id]; if (!b || !el) return;
  el.g.innerHTML = bodySVG(b); el.fx = null; el.lab = undefined; placeBody(id); placeLabel(id);
}

/* ---------- view: fit, pan, zoom ---------- */
function stageBox() { const r = ART.getBoundingClientRect(); const dock = DOCK.open ? MN(460, r.width * 0.42) : 0; return { w: r.width - dock, h: r.height - 64, r }; }
function fitView(animate) {
  const ids = Object.keys(MAP.pos); if (!ids.length) return;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  ids.forEach((k) => { const p = MAP.tidy[k] || MAP.pos[k], b = MAP.bodies[k], e = (b && (b.ext || b.R)) || 20; if (b && b.box) { const q = MAP.pos[k]; x0 = MN(x0, q[0] + b.box[0]); y0 = MN(y0, q[1] + b.box[1]); x1 = MX(x1, q[0] + b.box[2]); y1 = MX(y1, q[1] + b.box[3] + 20); return; } x0 = MN(x0, p[0] - e); y0 = MN(y0, p[1] - e); x1 = MX(x1, p[0] + e); y1 = MX(y1, p[1] + e + 30); });
  const { w, r } = stageBox(), pad = 56, top = 72, bot = footReserve(), avail = MX(80, r.height - top - bot);
  const s = clamp(MN((w - pad * 2) / MX(1, x1 - x0), avail / MX(1, y1 - y0)), 0.3, MAP.mode === 'solo' ? 1.6 : MAP.mode === 'focus' ? 1.5 : 1.3);
  const v = { s, tx: w / 2 - s * (x0 + x1) / 2, ty: top + avail / 2 - s * (y0 + y1) / 2 };
  if (animate) animView(v); else { MAP.view = v; applyView(); }
}
/* the two speedometers float bottom-centre; the fit keeps the graph above them while they show */
function gaugesShown() { return !!($('gauges') && MAP.M && MAP.M.top && MAP.M.n >= 3 && !DOCK.open && innerWidth >= 760); }
/* Room fitView keeps clear at the bottom: the gauges share the footer row from 1400px up (base.css), and get a row of their own below that. */
function footReserve() { return gaugesShown() ? (innerWidth >= 1400 ? 104 : 136) : 84; }
function applyView() { if (WORLD) WORLD.setAttribute('transform', `translate(${f2(MAP.view.tx)} ${f2(MAP.view.ty)}) scale(${f2(MAP.view.s * 1000) / 1000})`); }
let VIEW_RAF = 0;
function animView(to) {
  cancelAnimationFrame(VIEW_RAF);
  const from = Object.assign({}, MAP.view), t0 = performance.now(), dur = STILL ? 0 : 420;
  const step = (now) => {
    const k = dur ? MN(1, (now - t0) / dur) : 1, e = k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2;
    MAP.view = { s: from.s + (to.s - from.s) * e, tx: from.tx + (to.tx - from.tx) * e, ty: from.ty + (to.ty - from.ty) * e };
    applyView(); placeCard();
    if (k < 1) VIEW_RAF = requestAnimationFrame(step);
  };
  step(t0);
}
function toWorld(cx, cy) { const r = ART.getBoundingClientRect(), v = MAP.view; return [(cx - r.left - v.tx) / v.s, (cy - r.top - v.ty) / v.s]; }
function toScreen(p) { const r = ART.getBoundingClientRect(), v = MAP.view; return [r.left + v.tx + v.s * p[0], r.top + v.ty + v.s * p[1]]; }
let TIDY_RAF = 0;
function resetMap() {
  cancelAnimationFrame(TIDY_RAF); MAP.tow = null; MAP.settle = 0;
  const from = {}; Object.keys(MAP.pos).forEach((k) => { from[k] = MAP.pos[k].slice(); });
  const all = new Set(Object.keys(MAP.pos)), t0 = performance.now(), dur = STILL ? 0 : 420;
  fitView(true);
  const step = (now) => {
    const k = dur ? MN(1, (now - t0) / dur) : 1, e = k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2;
    all.forEach((id) => { const a = from[id], b = MAP.tidy[id]; if (b) MAP.pos[id] = [a[0] + (b[0] - a[0]) * e, a[1] + (b[1] - a[1]) * e]; });
    updateGeometry(all);
    if (k < 1) TIDY_RAF = requestAnimationFrame(step);
  };
  step(t0);
}

/* ---------- light bus: focus is light ---------- */
function litSet() {
  const M = MAP.M; if (!M) return null;
  if (MAP.pin && MAP.scope && M.by[MAP.pin]) return new Set(scopeIds(M, MAP.pin, MAP.scope).concat(MAP.pin));
  const f = MAP.hover || MAP.pin;
  if (!f) return null;
  if (f.startsWith('g:')) { const g = MAP.groups[f]; return g ? new Set([...(g.head ? M.lineage(g.head) : M.anc(g.members[0])), ...g.members]) : null; }
  return M.by[f] ? M.lineage(f) : null;
}
function light() {
  if (!MAP.M || !WORLD) return;
  const lit = litSet(), M = MAP.M;
  Object.values(MAP.bodies).forEach((b) => {
    const el = MAP.el[b.id]; if (!el || !el.g) return;
    let on, pinkInside = false, lv = 0;
    if (b.type === 'node') { on = !lit || lit.has(b.node); pinkInside = isExc(nodeVS(b.node)); lv = b.node === MAP.pin ? 1 : b.node === MAP.hover ? 0.55 : lit && MAP.scope && lit.has(b.node) && b.node !== M.top ? 0.4 : 0; }
    else { const g = b.g; on = !lit || lit.has(g.head) || g.members.some((m) => lit.has(m)) || MAP.hover === b.id; pinkInside = g.exc.length > 0; lv = MAP.hover === b.id || MAP.pin === b.id ? 1 : 0; }
    el.g.style.opacity = on ? 1 : pinkInside ? 0.5 : 0.3;
    if (b.type === 'node') {
      if (!el.fx) el.fx = qa('.inner > .fx', el.g);
      el.fx.forEach((x) => { x.style.opacity = f2(lv); });
      el.g.classList.toggle('lit', !!lit && lit.has(b.node));
    } else {
      el.g.classList.toggle('glit', lv > 0);
      /* members inside an expanded or exception-bearing group */
      qa('[data-n]', el.g).forEach((m) => { const id = m.dataset.n, l = id === MAP.pin ? 1 : id === MAP.hover ? 0.55 : 0; qa('.fx', m).forEach((x) => { x.style.opacity = f2(l); }); });
    }
  });
  MAP.edges.forEach((e) => {
    if (!e.el) return;
    const a = MAP.bodies[e.from], b = MAP.bodies[e.to];
    const has = (bb) => !lit || (bb.type === 'node' ? lit.has(bb.node) : lit.has(bb.g.head) || bb.g.members.some((m) => lit.has(m)));
    e.el.style.opacity = e.kind === 'after' ? (lit && lit.has(e.to) && (lit.has(e.from) || MAP.pin === e.to || MAP.hover === e.to) ? 1 : 0) : has(a) && has(b) ? 1 : 0.18;
  });
  MAP.washes.forEach((w) => { if (w.el) w.el.style.opacity = !lit ? 1 : 0.55; });
  placeCard();
  syncLedgerMarks();
}

/* ---------- pointer: hover, pin, drag (>5px), pan, wheel zoom ---------- */
let HOV_T = 0, OUT_T = 0;
function hitOf(t) { const h = t && t.closest && t.closest('[data-hit]'); return h ? h.getAttribute('data-hit') : null; }
function hoverId(hit) { return hit ? (hit.startsWith('n:') ? hit.slice(2) : hit) : null; }
function bodyOfHit(hit) {
  if (!hit) return null;
  if (hit.startsWith('g:')) return hit;
  const id = hit.slice(2), b = MAP.nodeBody[id];
  return b || null;
}
function setHover(id) { if (MAP.hover !== id) { MAP.hover = id; light(); } }
function wireMap() {
  ART = $('art'); WORLD = $('world');
  on(ART, 'pointerover', (e) => {
    const h = hitOf(e.target); if (!h || (MAP.drag && MAP.drag.moved) || MAP.panning) return;
    clearTimeout(OUT_T); clearTimeout(HOV_T);
    HOV_T = setTimeout(() => setHover(hoverId(h)), 70);
  });
  on(ART, 'pointerout', (e) => {
    const h = hitOf(e.target); if (!h) return;
    const to = hitOf(e.relatedTarget); if (to === h) return;
    clearTimeout(HOV_T); clearTimeout(OUT_T);
    OUT_T = setTimeout(() => { if (!(MAP.drag && MAP.drag.moved) && MAP.hover === hoverId(h)) setHover(null); }, 110);
  });
  on(ART, 'pointerdown', (e) => {
    if (e.button !== 0) return;
    const h = hitOf(e.target), bid = bodyOfHit(h);
    ART.setPointerCapture(e.pointerId);
    if (bid && MAP.pos[bid]) {
      e.preventDefault();
      const w = toWorld(e.clientX, e.clientY), p = MAP.pos[bid];
      MAP.drag = { id: bid, hit: h, pid: e.pointerId, sx: e.clientX, sy: e.clientY, grab: [w[0] - p[0], w[1] - p[1]], moved: false, target: p.slice() };
      const rel = {}, depth = {};
      const walk = (k, d) => { (MAP.bodies[k] ? MAP.bodies[k].tk : []).forEach((c) => { if (!MAP.pos[c]) return; rel[c] = [MAP.pos[c][0] - p[0], MAP.pos[c][1] - p[1]]; depth[c] = d; walk(c, d + 1); }); };
      walk(bid, 1);
      MAP.tow = { id: bid, rel, depth, shift: e.shiftKey };
    } else {
      MAP.panning = { pid: e.pointerId, sx: e.clientX, sy: e.clientY, tx: MAP.view.tx, ty: MAP.view.ty, moved: false };
    }
  });
  on(ART, 'pointermove', (e) => {
    const d = MAP.drag;
    if (d && e.pointerId === d.pid) {
      if (!d.moved && Math.hypot(e.clientX - d.sx, e.clientY - d.sy) > 5) { d.moved = true; ART.classList.add('dragging'); hideCard(); clearTimeout(OUT_T); }
      if (d.moved) { const w = toWorld(e.clientX, e.clientY); d.target = [w[0] - d.grab[0], w[1] - d.grab[1]]; MAP.tow.shift = e.shiftKey; kick(); }
      return;
    }
    const p = MAP.panning;
    if (p && e.pointerId === p.pid) {
      const dx = e.clientX - p.sx, dy = e.clientY - p.sy;
      if (!p.moved && Math.hypot(dx, dy) > 3) { p.moved = true; ART.classList.add('panning'); hideCard(); }
      if (p.moved) { const t0 = performance.now(); MAP.view.tx = p.tx + dx; MAP.view.ty = p.ty + dy; applyView(); perfNote(performance.now() - t0); }
    }
  });
  const end = (e) => {
    const d = MAP.drag;
    if (d && e.pointerId === d.pid) {
      MAP.drag = null; ART.classList.remove('dragging');
      if (!d.moved) clickHit(d.hit, e);
      else { MAP.settle = 90; kick(); light(); }
      return;
    }
    const p = MAP.panning;
    if (p && e.pointerId === p.pid) { MAP.panning = null; ART.classList.remove('panning'); if (!p.moved && e.type === 'pointerup') { if (MAP.pin) pinAgent(null); } placeCard(); }
  };
  on(ART, 'pointerup', end); on(ART, 'pointercancel', end);
  on(ART, 'dblclick', (e) => { if (performance.now() - LAST_DRILL < 800 || hitOf(DOC.elementFromPoint(e.clientX, e.clientY)) || hitOf(e.target)) return; resetMap(); });
  on(ART, 'wheel', (e) => {
    e.preventDefault();
    const t0 = performance.now();
    const r = ART.getBoundingClientRect(), v = MAP.view, k = Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0016)), s = clamp(v.s * k, 0.2, 3.2), mx = e.clientX - r.left, my = e.clientY - r.top;
    MAP.view = { s, tx: mx - (mx - v.tx) * (s / v.s), ty: my - (my - v.ty) * (s / v.s) };
    applyView(); placeCard(); perfNote(performance.now() - t0);
  }, { passive: false });
  on(ART, 'keydown', (e) => {
    const h = e.target && e.target.getAttribute && e.target.getAttribute('data-hit');
    if (!h || (e.key !== 'Enter' && e.key !== ' ')) return;
    e.preventDefault();
    /* Enter on the pinned branch zooms into it; otherwise Enter and Space act as a click */
    if (e.key === 'Enter' && h.startsWith('n:') && MAP.pin === h.slice(2) && canDrill(MAP.pin)) { drill({ id: MAP.pin }, bodyScreen(bodyOfHit(h))); return; }
    clickHit(h);
  });
}
let CLICK = null, LAST_DRILL = 0;
function clickHit(h) {
  if (!h) return;
  const now = performance.now(), L = CLICK;
  if (L && L.h === h && now - L.t < 380) {
    CLICK = null;
    const t = drillOf(h);
    /* a quick second click on a leaf keeps what the first click did */
    if (t) { restoreSnap(L.snap); drill(t, L.from); }
    return;
  }
  const pos = {}; Object.keys(MAP.pos).forEach((k) => { pos[k] = MAP.pos[k].slice(); });
  CLICK = { h, t: now, from: bodyScreen(bodyOfHit(h)), snap: { exp: Array.from(MAP.exp), pos, view: Object.assign({}, MAP.view), pin: MAP.pin, scope: MAP.scope } };
  if (h.startsWith('g:')) { toggleCluster(h); return; }
  const id = h.slice(2);
  pinAgent(MAP.pin === id ? null : id);
}
/* undo the first click of a double-click (its fold or pin) so the level is saved as it was */
function restoreSnap(sn) {
  Object.keys(GROW_RAF).forEach((k) => cancelAnimationFrame(GROW_RAF[k])); cancelAnimationFrame(VIEW_RAF);
  Object.values(MAP.groups).forEach((g) => { g.anim = null; });
  MAP.exp = new Set(sn.exp); MAP.pos = sn.pos; MAP.view = sn.view;
  if (MAP.pin !== sn.pin) { MAP.pin = sn.pin; MAP.scope = sn.scope; writeHash(); syncDock(); }
}

/* ---------- drill-down: double-click re-roots the map around a branch ---------- */
/* what a double-click focuses: a node with children, a cluster's head, or a cluster's parent */
function drillOf(h) {
  const M = MAP.M, F = MAP.full || M; if (!h || !M || !F) return null;
  if (h.startsWith('g:')) {
    const g = MAP.groups[h]; if (!g) return null;
    if (g.head) return F.by[g.head] ? { id: g.head } : null;
    const p = F.by[g.members[0]] && F.by[g.members[0]].parent;
    if (!p || !F.by[p]) return null;
    /* a cluster of the centre's own workers narrows the centre to that cluster */
    return p === M.top ? { id: p, only: g.members.slice() } : { id: p };
  }
  const id = h.slice(2), n = F.by[id];
  return n && n.kids.length && !n.hub && id !== M.top ? { id } : null;
}
const canDrill = (id) => !!drillOf('n:' + id);
function drill(t, from) {
  const F = MAP.full || CUR_M; if (!t || !F || !F.by[t.id]) return false;
  const path = F.anc(t.id).reverse().filter((k) => k !== F.top && !(F.by[k] && F.by[k].hub)).concat([t.id]);
  setFocus(path, t.only ? { ids: t.only } : null, from);
  return true;
}
function focusUp() {
  if (!isFocused()) return false;
  const st = MAP.focusStack.slice(), F = MAP.full || CUR_M;
  if (MAP.focusOnly) { if (st.length && F && st[st.length - 1] === F.top) st.pop(); } else st.pop();
  setFocus(st, null);
  return true;
}
function crumbGo(k) {
  if (k === 'up') { focusUp(); return; }
  const i = +k; if (!isF(i)) return;
  setFocus(i < 0 ? [] : MAP.focusStack.slice(0, i + 1), null);
}
function resetFocus() { MAP.focusStack = []; MAP.focusOnly = null; MAP.levels = {}; }
const levelKey = () => MAP.focusStack.join('\u203a') + (MAP.focusOnly ? '|' + MAP.focusOnly.ids.join(',') : '');
function saveLevel() {
  if (!MAP.M || !WORLD || !WORLD.firstChild || LENS !== 'map') return;
  const pos = {}; Object.keys(MAP.pos).forEach((k) => { pos[k] = MAP.pos[k].slice(); });
  MAP.levels[levelKey()] = { exp: Array.from(MAP.exp), pos, view: Object.assign({}, MAP.view) };
}
function bodyScreen(id) { const p = id && MAP.pos[id]; if (!p || !ART) return null; const q = toScreen(p), r = ART.getBoundingClientRect(); return [q[0] - r.left, q[1] - r.top]; }
const zoomAt = (v, x, y, k) => ({ s: v.s * k, tx: x - (x - v.tx) * k, ty: y - (y - v.ty) * k });
/* move to a level: save the one we leave, rebuild, and zoom out of (or back into) the node we came from */
function setFocus(stack, only, from) {
  const F = MAP.full || CUR_M; if (!F) return;
  const depth = () => MAP.focusStack.length + (MAP.focusOnly ? 0.5 : 0), before = depth(), prevId = MAP.focusStack[MAP.focusStack.length - 1];
  saveLevel();
  cancelAnimationFrame(TIDY_RAF); Object.keys(GROW_RAF).forEach((k) => cancelAnimationFrame(GROW_RAF[k]));
  MAP.focusStack = stack.slice(); MAP.focusOnly = only || null;
  MAP.hover = null; MAP.drag = null; MAP.tow = null; CLICK = null; hideCard(); LAST_DRILL = performance.now();
  const after = depth(), lv = MAP.levels[levelKey()];
  MAP.exp = new Set(lv ? lv.exp : []);
  if (LENS === 'map') {
    if (lv) { MAP.pos = {}; Object.keys(lv.pos).forEach((k) => { MAP.pos[k] = lv.pos[k].slice(); }); }
    syncMap(F, true, !!lv);
    const target = lv ? Object.assign({}, lv.view) : Object.assign({}, MAP.view);
    let start = null;
    if (!STILL && after > before && from) start = { s: target.s * 0.3, tx: from[0], ty: from[1] };
    else if (!STILL && after < before && prevId) { MAP.view = target; const sp = bodyScreen(MAP.nodeBody[prevId] || prevId); if (sp) start = zoomAt(target, sp[0], sp[1], 2.2); }
    MAP.view = start || target; applyView();
    if (start) { WORLD.classList.remove('enter'); void WORLD.getBoundingClientRect(); WORLD.classList.add('enter'); animView(target); }
  } else { MAP.full = F; renderCrumb(); }
  writeHash();
  if (LENS === 'ledger') renderLedger(); else if (LENS === 'res') renderResources();
  if (DOCK.open) { if (DOCK.mode === 'table') renderDockTable(); else renderInspector(); }
}
/* the editorial breadcrumb, top-left, only while drilled down */
function renderCrumb() {
  const el = $('crumb'); if (!el) return;
  const F = MAP.full, V = MAP.M;
  if (!F || !F.top || !V || !isFocused() || LENS !== 'map' || V.fid !== F.fid) { el.hidden = true; setHTML(el, ''); return; }
  const items = [['-1', F.by[F.top].name]];
  MAP.focusStack.forEach((id, i) => { if (id !== F.top && F.by[id]) items.push([String(i), F.by[id].name]); });
  if (MAP.focusOnly) items.push(['', 'own workers']);  /* the count is in the stat beside it */
  const cen = V.by[V.top], kids = V.n - (cen && !cen.hub ? 1 : 0), leafy = cen && cen.kids.every((k) => !V.by[k].kids.length), s = sumSet(V, V.list.filter((n) => !n.hub).map((n) => n.id));
  const path = items.map(([k, nm], j) => (j === items.length - 1 ? `<b class="cr-cur">${E(trunc(nm, 30))}</b>` : `<button class="cr-it" data-crumb="${k}">${E(trunc(nm, 24))}</button>`)).join('<i class="cr-sep">›</i>');
  setHTML(el, `<span class="cr-path">${path}</span><span class="cr-st">${kids} ${leafy ? 'worker' : 'agent'}${kids === 1 ? '' : 's'} · ${E(costText(s))}</span><button class="cr-btn" data-crumb="up" title="Up one level (Backspace)">← Back</button><button class="cr-btn" data-crumb="-1" title="Back to the whole workflow">Root</button>`);
  el.hidden = false;
}
/* the subtree a lens should show while drilled down: the centre id (and the cluster it narrows to) */
function focusRoot() { const F = CUR_M; if (!F || !isFocused()) return null; const id = MAP.focusStack[MAP.focusStack.length - 1]; return id && F.by[id] ? id : null; }
function focusIds(M) {
  const id = focusRoot(); if (!id || !M.by[id]) return null;
  if (!MAP.focusOnly) return [id].concat(M.desc(id));
  const out = M.by[id].hub ? [] : [id]; MAP.focusOnly.ids.forEach((k) => { if (M.by[k]) out.push(k, ...M.desc(k)); }); return out;
}
/* the model the map draws: the whole flow, or the focused branch re-rooted at its centre */
function focusModel(M) {
  const st = MAP.focusStack, bad = st.findIndex((id) => !M.by[id]);
  if (bad >= 0) { st.length = bad; MAP.focusOnly = null; }
  while (st.length && !MAP.focusOnly && !M.by[st[st.length - 1]].kids.length) st.pop();
  if (MAP.focusOnly) { const c = st[st.length - 1], ok = c ? MAP.focusOnly.ids.filter((x) => M.by[x] && M.by[x].parent === c) : []; if (ok.length) MAP.focusOnly.ids = ok; else MAP.focusOnly = null; }
  if (!st.length) { MAP.focusOnly = null; return M; }
  const id = st[st.length - 1], keep = new Set(focusIds(M) || []); keep.add(id);
  const agents = [];
  M.list.forEach((n) => { if (n.a && keep.has(n.id)) agents.push(Object.assign({}, n.a, { parent: n.id === id ? null : n.parent })); });
  const S = buildModel(Object.assign({}, M.f, { agents }));
  S.focus = id;
  return S;
}
const GROW_RAF = {};
function toggleCluster(gid) {
  const g = MAP.groups[gid]; if (!g) return;
  const open = !MAP.exp.has(gid);
  if (open) MAP.exp.add(gid); else MAP.exp.delete(gid);
  groupGeom(g, open);
  MAP.bodies[gid].R = g.rg;
  /* nudge neighbours so the opened fan has room */
  const p = MAP.pos[gid], moved = new Set([gid]);
  Object.keys(MAP.bodies).forEach((k) => {
    const bb = MAP.bodies[k]; if (k === gid || !MAP.pos[k] || k === MAP.M.top || (bb.type === 'node' && bb.tk.length)) return;
    const q = MAP.pos[k], d = Math.hypot(q[0] - p[0], q[1] - p[1]) || 1, min = g.rg + (bb.type === 'group' ? MAP.groups[k].rg : bb.ext || 14) + 12;
    if (d < min) { const u = [(q[0] - p[0]) / d, (q[1] - p[1]) / d]; MAP.pos[k] = [p[0] + u[0] * min, p[1] + u[1] * min]; moved.add(k); }
  });
  updateGeometry(moved);
  MAP.hover = null; light();
  /* play the fold / unfold: the style eases each worker on its own clock */
  cancelAnimationFrame(GROW_RAF[gid]);
  const from = g.anim != null ? g.anim : open ? 0 : 1, to = open ? 1 : 0, dur = STILL ? 0 : 1150 * Math.abs(to - from), t0 = performance.now();
  const step = (now) => {
    const k = dur ? MN(1, (now - t0) / dur) : 1;
    g.anim = k < 1 ? from + (to - from) * k : null;
    rerenderBody(gid);
    MAP.edges.forEach((e) => { if (e.to === gid || e.from === gid) drawEdge(e); });
    if (k < 1) GROW_RAF[gid] = requestAnimationFrame(step);
    else { light(); if (open) { const r = MAP.el[gid].g.getBoundingClientRect(), A = ART.getBoundingClientRect(); if (r.left < A.left + 12 || r.right > A.right - 12 || r.top < A.top + 70 || r.bottom > A.bottom - (gaugesShown() ? footReserve() : 60)) fitView(true); } }
  };
  step(t0);
}
function perfNote(ms) { MAP.perf.frames++; MAP.perf.sum += ms; MAP.perf.max = MX(MAP.perf.max, ms); }
let MRAF = 0, LAST_T = 0;
function kick() { if (!MRAF) MRAF = requestAnimationFrame(frame); }
function frame(t) {
  MRAF = 0;
  const dt = LAST_T && t - LAST_T < 80 ? t - LAST_T : 16.67; LAST_T = t;
  const t0 = performance.now(), moved = new Set(), d = MAP.drag;
  let maxStep = 0;
  if (d && d.moved) { const op = MAP.pos[d.id]; maxStep = Math.hypot(d.target[0] - op[0], d.target[1] - op[1]); if (maxStep > 0.01) { MAP.pos[d.id] = d.target.slice(); moved.add(d.id); } }
  const tw = MAP.tow;
  if (tw && !tw.shift && MAP.pos[tw.id]) {
    const base = MAP.pos[tw.id];
    for (const k in tw.rel) {
      const f = 1 - Math.pow(1 - (tw.depth[k] === 1 ? 0.32 : 0.22), dt / 16.67), q = MAP.pos[k]; if (!q) continue;
      const tg = [base[0] + tw.rel[k][0], base[1] + tw.rel[k][1]], st = [(tg[0] - q[0]) * f, (tg[1] - q[1]) * f], sl = Math.hypot(st[0], st[1]);
      if (sl > 0.005) { MAP.pos[k] = [q[0] + st[0], q[1] + st[1]]; moved.add(k); maxStep = MX(maxStep, sl); }
    }
  }
  if (moved.size) updateGeometry(moved);
  if (d && d.moved) { perfNote(performance.now() - t0); kick(); }
  else if (MAP.settle > 0 && maxStep > 0.04) { MAP.settle--; kick(); }
  else { MAP.settle = 0; MAP.tow = null; placeCard(); }
}

/* ---------- incremental live sync: re-print only bodies whose state changed ---------- */
function syncMap(F, force, keep) {
  if (MAP.full && MAP.full.fid !== F.fid) resetFocus();
  MAP.full = F;
  const M = focusModel(F), prev = MAP.M, sameFlow = prev && prev.fid === M.fid;
  MAP.M = M; MAP.fid = M.fid;
  const sig = levelKey() + '#' + M.list.map((n) => n.id + '>' + (n.parent || '')).join(',');
  if (!force && sameFlow && sig === MAP.sig && WORLD && WORLD.firstChild) {
    /* structure unchanged: re-print changed marks only */
    const changed = new Set();
    M.list.forEach((n) => { const o = prev.by[n.id]; const a = o && o.a, b = n.a; if (!o || (a && b && (a.state !== b.state || isAcked(M.fid, b.id) !== !!o.ack))) changed.add(n.id); n.ack = b ? isAcked(M.fid, b.id) : false; });
    if ((MAP.mode === 'field' || MAP.mode === 'focus') && changed.size) {
      const gs = new Set(); changed.forEach((id) => { const b = MAP.nodeBody[id]; if (b) gs.add(b); });
      gs.forEach((bid) => { const b = MAP.bodies[bid]; if (b && b.type === 'group') { b.g.exc = b.g.members.filter((m) => isExc(nodeVS(m))); groupGeom(b.g, MAP.exp.has(bid)); } rerenderBody(bid); });
    } else changed.forEach((id) => { if (MAP.bodies[id]) rerenderBody(id); });
    MAP.edges.forEach((e) => { if (changed.has(e.to) && e.el) { e.queued = nodeVS(e.to) === 'queued'; e.el.classList.toggle('e-q', !!e.queued); } });
    if (changed.size) light();
    renderMapFoot();
    return;
  }
  CLICK = null;
  MAP.sig = sig;
  M.list.forEach((n) => { n.ack = n.a ? isAcked(M.fid, n.a.id) : false; });
  if (!sameFlow) { MAP.exp.clear(); MAP.hover = null; }
  buildMap(keep != null ? keep : sameFlow && !force);
}
function renderMapFoot() {
  const M = MAP.M, el = $('mapStat'); if (!el) return;
  if (!M || !M.top) { setHTML(el, ''); return; }
  const s = sumSet(M, M.list.filter((n) => !n.hub).map((n) => n.id));
  renderGauges(M); renderCrumb();
  setHTML(el, `${isFocused() ? 'branch · ' : ''}${M.n} agent${M.n === 1 ? '' : 's'}${M.maxDepth > 1 ? ' · ' + (M.maxDepth + (M.by[M.top].hub ? 0 : 1)) + ' levels' : ''} · ${s.active != null ? fDur(s.active) + ' active' : 'not started'} · ${costText(s)}`);
}

/* ---------- live gauges: running now (against the busiest moment) and token spend rate ---------- */
function niceMax(v) { if (!(v > 0)) return 1; const e = Math.pow(10, FLR(Math.log10(v * 1.25))); for (const m of [1, 2, 2.5, 5, 10]) if (m * e >= v * 1.25) return m * e; return 10 * e; }
function liveRates(M) {
  const now = nowS(), ids = M.list.filter((n) => !n.hub).map((n) => n.id);
  let run = 0, tok = 0, usd = 0;
  ids.forEach((id) => {
    if (nodeVS(id) !== 'running') return; run++;
    const a = M.by[id].a, t0 = parseT(a.startedAt); if (!t0) return;
    const el = MX(60, now - t0), k = a.tokens ? (+a.tokens.in || 0) + (+a.tokens.cache || 0) + (+a.tokens.out || 0) : 0;
    tok += (k / el) * 60; if (a.costUsd != null && !a.usageDeduped) usd += (+a.costUsd / el) * 3600;
  });
  const peak = concurrency(M, ids).reduce((m, x) => MX(m, x[1]), 0);
  return { run, peak: MX(peak, run, 1), tok, usd };
}
function gaugeSVG(frac) {
  const r = 25, a0 = 150, a1 = 390, a = a0 + (a1 - a0) * clamp(frac, 0, 1);
  let tk = ''; for (let i = 0; i <= 12; i++) { const t = a0 + ((a1 - a0) * i) / 12, L = i % 3 === 0 ? 4.5 : 2.2, p = polar(r + 4, t), q = polar(r + 4 + L, t); tk += `M${pt(p[0], p[1])}L${pt(q[0], q[1])}`; }
  const nd = polar(r - 6, a);
  return `<svg class="gauge" viewBox="-36 -36 72 57" aria-hidden="true"><path class="g-track" d="${arcLineD(r, a0, a1)}"/><path class="g-fill" d="${arcLineD(r, a0, MX(a0 + 1, a))}"/><path class="g-ticks" d="${tk}"/>` +
    `<line class="g-needle" x1="0" y1="0" x2="${f2(nd[0])}" y2="${f2(nd[1])}"/><circle class="g-hub" r="3.4"/><circle class="g-hubc" r="1.3"/></svg>`;
}
/* Two dials in the footer's centre column, one short line each: "3 / 6 active" and "32k tok/min". The detail (peak, $/h) is in the hover card. */
function renderGauges(M) {
  const el = $('gauges'); if (!el) return;
  if (!M || !M.top || M.n < 3) { setHTML(el, ''); return; }
  const r = liveRates(M), tmax = niceMax(r.tok), br = isFocused() ? ' in this branch' : '';
  const t1 = termAttr({ name: 'Active now', tag: 'live gauge', value: r.run + ' running' + br + ' · peak ' + r.peak + ' at once', body: 'Agents working at this moment. The dial ends at the busiest moment this workflow has had.' });
  const t2 = termAttr({ name: 'Token rate', tag: 'live gauge', value: fTok(r.tok) + ' tokens / min' + br + ' · ~$' + r.usd.toFixed(2) + ' / h', body: 'Tokens per minute across the running agents, from each one\'s tokens over its time so far. The dial ends at ' + fTok(tmax) + '.' });
  setHTML(el, `<div class="gz run"${t1}>${gaugeSVG(r.run / r.peak)}<div class="gz-t">${r.run}<small>/ ${r.peak} active</small></div></div>` +
    `<div class="gz tok"${t2}>${gaugeSVG(r.tok / tmax)}<div class="gz-t">${fTok(r.tok)}<small>tok/min</small></div></div>`);
}
