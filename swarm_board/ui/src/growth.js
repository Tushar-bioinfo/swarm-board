// ===== growth.js · the Astrolabe: one calibrated dial per worker cluster =====
// prep(c) sets c.order, c.F (one sector per worker), c.fp (folded positions), c.targets (open fan)
// and the frame radii; draw(c, t) prints the cluster at t = 0 (folded) … 1 (open). The dial wears
// the same instrument grammar as every node mark: organic contour rings, a precise graduated limb
// with cardinal ticks, and a cyan orb on the limb while any worker runs.
const GROW = (() => {
  const TAU = Math.PI * 2, PI = Math.PI;
  const lerp = (a, b, t) => a + (b - a) * t;
  const seg = (t, a, b) => clamp((t - a) / (b - a), 0, 1);
  const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
  const wrap = (a) => { while (a > PI) a -= TAU; while (a <= -PI) a += TAU; return a; };
  const F = (n) => (Math.round(n * 10) / 10).toString();
  const arcPath = (x, y, r, a0, a1, steps) => { let d = ''; for (let i = 0; i <= steps; i++) { const a = lerp(a0, a1, i / steps); d += (i ? 'L' : 'M') + F(x + Math.cos(a) * r) + ',' + F(y + Math.sin(a) * r); } return d; };
  function sector(x, y, r1, r2, a0, a1) {
    const lg = a1 - a0 > PI ? 1 : 0, p = (r, a) => F(x + Math.cos(a) * r) + ',' + F(y + Math.sin(a) * r);
    return 'M' + p(r2, a0) + 'A' + F(r2) + ',' + F(r2) + ' 0 ' + lg + ' 1 ' + p(r2, a1) + 'L' + p(r1, a1) + 'A' + F(r1) + ',' + F(r1) + ' 0 ' + lg + ' 0 ' + p(r1, a0) + 'Z';
  }
  /* open layout: a fan of rows pointing away from the parent */
  const FAN = { span: 2.75, r0: 54, gap: 24, sp: 21 };
  function fanTargets(n, th) {
    const out = []; let row = 0, left = n;
    while (left > 0) {
      const r = FAN.r0 + row * FAN.gap, cap = MX(1, FLR((FAN.span * r) / FAN.sp)), k = MN(cap, left);
      for (let j = 0; j < k; j++) { const a = th + (k === 1 ? 0 : (j / (k - 1) - 0.5) * FAN.span * (k / cap)); out.push({ x: Math.cos(a) * r, y: Math.sin(a) * r, r, a, row }); }
      left -= k; row++;
    }
    return out;
  }
  function assignByAngle(angles, T, th) {
    const I = angles.map((a, i) => [wrap(a - th), i]).sort((p, q) => p[0] - q[0]);
    const J = T.map((t) => [wrap(Math.atan2(t.y, t.x) - th), t]).sort((p, q) => p[0] - q[0]);
    const out = new Array(angles.length); I.forEach(([, i], k) => { out[i] = J[k][1]; }); return out;
  }
  const ORD = ['done', 'running', 'waiting', 'error', 'queued'];
  /* one worker, printed with the board's own contour mark once the cluster is open */
  const memb = (w, x, y) => { const a = markFor(w.id, 5.5, 'worker', 0); return `<g class="mem" data-n="${E(w.id)}" transform="translate(${F(x)} ${F(y)})"><g class="inner">${a.html}</g><circle class="hit" data-hit="n:${E(w.id)}" tabindex="0" role="button" aria-label="${E(w.name)}" r="8"/></g>`; };
  const mini = (x, y, r, w) => (r < 0.4 ? '' : `<g class="gm" data-st="${w.st}"><circle class="gm-c" cx="${F(x)}" cy="${F(y)}" r="${F(r)}"/><circle class="gm-n" cx="${F(x)}" cy="${F(y)}" r="${F(r * 0.46)}"/></g>`);
  function prep(c) {
    const n = c.W.length; c.order = c.W.slice().sort((a, b) => ORD.indexOf(a.st) - ORD.indexOf(b.st));
    const nr = Math.ceil(n / 36), caps = []; let left = n;
    for (let k = 0; k < nr; k++) { const q = RD(left / (nr - k)); caps.push(q); left -= q; }
    c.F = []; caps.forEach((cap, k) => { const r1 = c.core + 5 + k * 10, r2 = r1 + 7, rm = (r1 + r2) / 2, gapA = 1.5 / rm; for (let j = 0; j < cap; j++) c.F.push({ k, j, cap, r1, r2, rm, ac: -PI / 2 + ((j + 0.5) / cap) * TAU, span: TAU / cap - gapA }); });
    c.fp = c.F.map((f) => [Math.cos(f.ac) * f.rm, Math.sin(f.ac) * f.rm]);
    c.targets = assignByAngle(c.F.map((f) => f.ac), fanTargets(n, c.th), c.th);
    /* frame: sector band → contour ring → outer contour ring → precise limb with ticks */
    c.R = c.core + 5 + (nr - 1) * 10 + 7 + 3;
    c.limb = c.R + 9; c.Rf = c.limb + 8;
    c.doneFrac = c.W.filter((w) => w.st === 'done').length / MX(1, n);
    c.anyLive = c.W.some((w) => w.st === 'running'); c.outerCap = caps[caps.length - 1];
  }
  function draw(c, t) {
    const { x, y } = c; let s = '', spokes = '';
    const fade = 1 - seg(t, 0, 0.42), A = !STILL;
    if (fade > 0) {
      const L = c.limb; let ticks = '';
      for (let j = 0; j < c.outerCap; j++) { const a = -PI / 2 + (j / c.outerCap) * TAU, ln = j % 5 === 0 ? 4.2 : 2.3; ticks += `M${F(x + Math.cos(a) * L)},${F(y + Math.sin(a) * L)}L${F(x + Math.cos(a) * (L + ln))},${F(y + Math.sin(a) * (L + ln))}`; }
      let card = ''; for (let q = 0; q < 4; q++) { const a = (q * PI) / 2; card += `M${F(x + Math.cos(a) * (L - 1.5))},${F(y + Math.sin(a) * (L - 1.5))}L${F(x + Math.cos(a) * (L + 6.2))},${F(y + Math.sin(a) * (L + 6.2))}`; }
      s += `<g style="opacity:${F(fade)}">` +
        `<path class="hair ac" d="${contourD(c.R + 0.5, c.seed, 0.024)}" stroke-width=".9" stroke-opacity=".62"/>` +
        `<path class="hair ac" d="${contourD(c.R + 4.6, c.seed + 1, 0.042)}" stroke-width=".7" stroke-opacity=".34"/>` +
        `<path class="hair ac" d="${circleD(L)}" stroke-width=".6" stroke-opacity=".4"/>` +
        `<path class="hair ac" d="${ticks}" stroke-width=".7" stroke-opacity=".6"/><path class="hair ac" d="${card}" stroke-width=".9" stroke-opacity=".78"/>`;
      const ha = -PI / 2 + c.doneFrac * TAU;
      s += `<line class="s3-hand" x1="${F(x - Math.cos(ha) * 5)}" y1="${F(y - Math.sin(ha) * 5)}" x2="${F(x + Math.cos(ha) * (c.R + 1))}" y2="${F(y + Math.sin(ha) * (c.R + 1))}"/><circle class="s3-handdot" cx="${F(x + Math.cos(ha) * (c.R + 1))}" cy="${F(y + Math.sin(ha) * (c.R + 1))}" r="2"/>`;
      /* any worker running: the same cyan orb and comet tail the nodes carry, riding the limb */
      if (c.anyLive && t === 0) s += orbitG(L, 2.4, 2.4, (c.seed * 37) % 360, A);
      s += '</g>';
    }
    if (t > 0.6) {
      const as = c.targets.map((tg) => Math.atan2(tg.y, tg.x)), rmax = MX(...c.targets.map((tg) => tg.r)) + 14;
      const rel = as.map((a) => wrap(a - c.th)), a0 = c.th + MN(...rel) - 0.06, a1 = c.th + MX(...rel) + 0.06;
      let tk = ''; as.forEach((a) => { tk += `M${F(x + Math.cos(a) * rmax)},${F(y + Math.sin(a) * rmax)}L${F(x + Math.cos(a) * (rmax + 3))},${F(y + Math.sin(a) * (rmax + 3))}`; });
      s += `<g style="opacity:${F(seg(t, 0.6, 1))}"><path class="hair ac" d="${arcPath(x, y, rmax, a0, a1, 40)}" stroke-width=".8" stroke-opacity=".45"/><path class="hair ac" d="${tk}" stroke-width=".8" stroke-opacity=".6"/></g>`;
    }
    c.F.forEach((f, i) => {
      const w = c.order[i], tg = c.targets[i];
      if (t <= 0.001) {
        /* running sectors pulse in a slow ripple around the dial */
        const pulse = w.st === 'running' && A ? `<animate attributeName="opacity" values="1;.38;1" dur="1.7s" begin="-${F((f.j / f.cap) * 1.7)}s" repeatCount="indefinite"/>` : '';
        s += `<g class="mk" data-st="${w.st}"><path class="s3-sec" d="${sector(x, y, f.r1, f.r2, f.ac - f.span / 2, f.ac + f.span / 2)}">${pulse}</path></g>`;
        return;
      }
      const ae = Math.atan2(tg.y, tg.x), re = Math.hypot(tg.x, tg.y);
      if (t >= 0.999) {
        spokes += `<line class="s3-spoke" x1="${F(x + Math.cos(ae) * (c.core + 3))}" y1="${F(y + Math.sin(ae) * (c.core + 3))}" x2="${F(x + Math.cos(ae) * (re - c.wr * 1.6))}" y2="${F(y + Math.sin(ae) * (re - c.wr * 1.6))}"/>`;
        s += memb(w, x + tg.x, y + tg.y); return;
      }
      const d0 = (f.j / f.cap) * 0.26 + f.k * 0.05, tt = ease(seg(t, d0, d0 + 0.7));
      const a = f.ac + wrap(ae - f.ac) * tt, r = lerp(f.rm, re, tt), k = 1 - seg(tt, 0, 0.5), sp = f.span * k, th = 7 * k, g = seg(tt, 0.4, 1);
      if (tt > 0.12) spokes += `<line class="s3-spoke" style="opacity:${F(seg(tt, 0.12, 0.5))}" x1="${F(x + Math.cos(a) * (c.core + 3))}" y1="${F(y + Math.sin(a) * (c.core + 3))}" x2="${F(x + Math.cos(a) * MX(c.core + 3, r - c.wr * g))}" y2="${F(y + Math.sin(a) * MX(c.core + 3, r - c.wr * g))}"/>`;
      if (sp > 0.004) s += `<g class="mk" data-st="${w.st}"><path class="s3-sec" d="${sector(x, y, r - th / 2, r + th / 2, a - sp / 2, a + sp / 2)}"/></g>`;
      s += mini(x + Math.cos(a) * r, y + Math.sin(a) * r, c.wr * g, w);
    });
    return spokes + s;
  }
  const ST = { running: 'running', waiting: 'waiting', failed: 'error', queued: 'queued' };
  /* build a cluster context from a board group; th = direction away from the parent */
  function ctx(g, th) {
    const M = MAP.M, members = g.members.filter((m) => m !== g.head);
    const W = members.map((id) => { const vs = nodeVS(id); return { id, name: (M.by[id] && M.by[id].name) || id, st: ST[vs] || 'done', vs }; });
    const c = { x: 0, y: 0, core: g.head ? 14 : 7, th: th || 0, seed: hashStr(g.id + (g.head || '')) % 997, W, wr: 5.5 };
    if (!W.length) { c.order = []; c.F = []; c.fp = []; c.targets = []; c.R = c.core + 4; c.limb = c.R; c.Rf = c.R + 2; return c; }
    prep(c);
    c.Ro = MX(...c.targets.map((tg) => Math.hypot(tg.x, tg.y))) + c.wr + 8;
    return c;
  }
  return { ctx, draw: (c, t) => (c.order.length ? draw(c, clamp(t, 0, 1)) : '') };
})();
