// ===== marks.js · Topographic Contour Cores (Option E), zero halftone =====
const unit = (x, y) => { const l = Math.hypot(x, y) || 1; return [x / l, y / l]; };
const polar = (r, deg, c) => [(c ? c[0] : 0) + r * Math.cos(deg * D2R), (c ? c[1] : 0) + r * Math.sin(deg * D2R)];
const mulv = (a, k) => [a[0] * k, a[1] * k];
function circleD(r, cx = 0, cy = 0) { return `M${pt(cx - r, cy)}A${f2(r)} ${f2(r)} 0 1 0 ${pt(cx + r, cy)}A${f2(r)} ${f2(r)} 0 1 0 ${pt(cx - r, cy)}Z`; }
function polyD(P, closed = true) { return 'M' + P.map((q) => pt(q[0], q[1])).join('L') + (closed ? 'Z' : ''); }
function smoothD(P) {
  const n = P.length;
  if (n < 3) return polyD(P);
  let d = `M${pt(P[0][0], P[0][1])}`;
  for (let i = 0; i < n; i++) {
    const p0 = P[(i - 1 + n) % n], p1 = P[i], p2 = P[(i + 1) % n], p3 = P[(i + 2) % n];
    d += `C${pt(p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)} ${pt(p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)} ${pt(p2[0], p2[1])}`;
  }
  return d + 'Z';
}
function arcPts(c, r, a0, a1, n) { const P = []; for (let i = 0; i <= n; i++) { const a = a0 + (a1 - a0) * i / n; P.push([c[0] + r * Math.cos(a), c[1] + r * Math.sin(a)]); } return P; }
function arcLineD(r, a0, a1, c = [0, 0]) { const n = MX(6, Math.ceil(Math.abs(a1 - a0) / 4)); return polyD(arcPts(c, r, a0 * D2R, a1 * D2R, n), false); }
function taperArcD(r, a0, a1, w0, w1) {
  const n = MX(8, Math.ceil(Math.abs(a1 - a0) / 3)), O = [], I = [];
  for (let i = 0; i <= n; i++) { const a = (a0 + (a1 - a0) * i / n) * D2R, w = (w0 + (w1 - w0) * i / n) / 2; O.push([(r + w) * Math.cos(a), (r + w) * Math.sin(a)]); I.push([(r - w) * Math.cos(a), (r - w) * Math.sin(a)]); }
  return polyD(O.concat(I.reverse()));
}
const CONTOUR_CACHE = new Map();
function contourPts(r, seed, amp, c, N = 48) {
  c = c || [0, 0];
  const R = mulberry32(seed), H = [[2, amp], [3, amp * 0.55], [5, amp * 0.22]].map(([k, a]) => [k, a * (0.75 + 0.5 * R()), R() * 2 * Math.PI]);
  const P = [];
  for (let i = 0; i < N; i++) { const t = 2 * Math.PI * i / N; let rr = r; H.forEach(([k, a, p]) => { rr += r * a * Math.sin(k * t + p); }); P.push([c[0] + rr * Math.cos(t), c[1] + rr * Math.sin(t)]); }
  return P;
}
function contourD(r, seed, amp, c) {
  const k = r.toFixed(1) + '|' + seed + '|' + amp + '|' + (c ? f2(c[0]) + ',' + f2(c[1]) : '');
  let d = CONTOUR_CACHE.get(k);
  if (!d) { d = smoothD(contourPts(r, seed, amp, c)); if (CONTOUR_CACHE.size > 3000) CONTOUR_CACHE.clear(); CONTOUR_CACHE.set(k, d); }
  return d;
}
/* markup atoms */
const mInk = (d) => `<path d="${d}" class="ink"/>`;
const mWash = (d, t) => `<path d="${d}" class="wash" fill-opacity="${f2(t)}"/>`;
const mPink = (d) => `<path d="${d}" class="pink"/>`;
const mHair = (d, w, o, x = '') => `<path d="${d}" class="hair" stroke-width="${w}" stroke-opacity="${f2(MN(1, o))}"${x}/>`;
const mHairPk = (d, w, o = 1) => `<path d="${d}" class="hairpk" stroke-width="${w}" stroke-opacity="${o}"/>`;
const mDot = (c, r, cls = 'ink') => `<circle cx="${f2(c[0])}" cy="${f2(c[1])}" r="${f2(r)}" class="${cls}"/>`;
const EASE = 'calcMode="spline" keyTimes="0;.5;1" keySplines=".45 0 .55 1;.45 0 .55 1"';
const aRot = (dur) => `<animateTransform attributeName="transform" type="rotate" from="0" to="360" dur="${dur}s" repeatCount="indefinite"/>`;
const aSc = (k, dur) => `<animateTransform attributeName="transform" type="scale" values="1;${k};1" ${EASE} dur="${dur}s" repeatCount="indefinite"/>`;
const spinG = (start, dur, inner, anim) => `<g transform="rotate(${f2(start)})"><g>${inner}${anim ? aRot(dur) : ''}</g></g>`;
const liveG = (inner, anim, a) => (anim ? `<g>${inner}${a}</g>` : inner);
function pauseCuts(h, w, g) { const y = -h / 2, r = f2(w * 0.2); return `<rect x="${f2(-g / 2 - w)}" y="${f2(y)}" width="${f2(w)}" height="${f2(h)}" rx="${r}" class="cut"/><rect x="${f2(g / 2)}" y="${f2(y)}" width="${f2(w)}" height="${f2(h)}" rx="${r}" class="cut"/>`; }
function slashCut(len, w) { const a = polar(len, -52), b = polar(len, 128); return `<line x1="${f2(a[0])}" y1="${f2(a[1])}" x2="${f2(b[0])}" y2="${f2(b[1])}" class="cutline" stroke-width="${w}"/>`; }
const DEF_AIM = unit(0.86, 0.5);
const KIND_R = { root: 44, sub: 29, worker: 11, hub: 36, fsub: 21, froot: 38, member: 6.5 };
/* precise graduated limb: n radial ticks from radius r, every `every`-th one long (the first is north) */
function limbTicks(r, n, minor, major, every) {
  let d = '';
  for (let i = 0; i < n; i++) { const a = (i / n) * 360 - 90, L = i % every === 0 ? major : minor; if (L <= 0) continue; const p = polar(r, a), q = polar(r + L, a); d += `M${pt(p[0], p[1])}L${pt(q[0], q[1])}`; }
  return d;
}
/* running: a crisp orb on its orbit with a glow and a comet tail; one revolution every `dur` seconds */
function orbitG(r, dur, size, start, anim) {
  const tail = `<path d="${taperArcD(r, -52, -4, 0.1, size * 1.15)}" class="tail"/><path d="${taperArcD(r, -22, -3, 0.15, size * 1.6)}" class="tail2"/>`;
  const orb = `<circle cx="${f2(r)}" cy="0" r="${f2(size * 2.2)}" class="halo"/><circle cx="${f2(r)}" cy="0" r="${f2(size)}" class="orb"/>`;
  return spinG(start, dur, tail + orb, anim);
}
/* the headless cluster's centre: a small ringed contour core with cardinal ticks */
function coreMark(seed) { return mHair(contourD(5.2, seed, 0.05), 0.9, 0.7) + mHair(limbTicks(6.8, 4, 0, 2.2, 1), 0.8, 0.6) + mDot([0, 0], 2.5, 'ink'); }

/*
  contourMark(m) → {body, sil, focus, ext, trim}
  m = {id, kind: root|sub|worker|hub, state, R, aim, anim, lite}
  Every mark shares one instrument grammar: organic contour rings around a core, a precise graduated
  limb with cardinal ticks (lite glyphs skip it), and a cyan orb with a comet tail riding the limb while
  the agent runs. body: the print · sil: Second-Plate silhouette · focus: pink contour plate when lit
*/
function contourMark(m) {
  const R = m.R, st = m.state, run = st === 'running', A = !!m.anim && !STILL, sd = hashStr((m.id || 'x') + 'c'), lite = !!m.lite;
  let body = '', sil, ext, trim, focus;
  const start = hashStr((m.id || 'x') + 'o') % 360;
  if (m.kind === 'hub') {
    const C = [0.6, 0.86, 1.06].map((x, i) => contourD(x * R, sd + i, [0.02, 0.04, 0.06][i]));
    const lim = R * 1.2;
    body = mHair(C[2], 0.7, 0.3) + mHair(C[1], 0.8, 0.46) + mHair(C[0], 0.9, 0.66) + mDot([0, 0], 2.4, 'ink');
    if (!lite) body += mHair(circleD(lim), 0.6, 0.3) + mHair(limbTicks(lim, 24, R * 0.05, R * 0.14, 6), 0.75, 0.5);
    ext = (lite ? R * 1.12 : lim + R * 0.14) + 2; trim = lite ? R * 1.06 : lim;
    sil = `<path d="${C[2]}" class="pks" stroke-width="1.4"/>`;
    focus = mHairPk(contourD(ext + 6, sd + 9, 0.035), 0.9, 0.7);
    return { body, sil, focus, ext, trim };
  }
  if (m.kind !== 'worker') {
    const root = m.kind === 'root', dir = m.aim || DEF_AIM, k = run ? R / 48 : 0;
    const radii = [0.56, 0.79, 1.02].map((x) => x * R), amps = [0.018, 0.036, 0.058], shifts = [1.6, 3.4, 5.4].map((s) => mulv(dir, s * k));
    const ws = run ? [1.5, 1, 0.8] : [0.9, 0.8, 0.7];
    const ts = run ? [1, 0.72, 0.46] : st === 'queued' ? [0.66, 0.38, 0.2] : [0.72, 0.5, 0.32];
    const C = radii.map((r, i) => contourD(r, sd + i, amps[i], run ? shifts[i] : null));
    const pkRing = st === 'waiting' || st === 'failed';
    if (pkRing) body += mHairPk(C[2], 0.9, 0.55) + mHair(C[1], 0.8, 0.3) + mHairPk(C[0], 1.1, 0.8);
    else body += mHair(C[2], ws[2], ts[2]) + mHair(C[1], ws[1], ts[1]) + liveG(mHair(C[0], ws[0], ts[0]), run && A, aSc(1.05, 2.6));
    const rn = R * 0.3;
    if (run) body += mInk(circleD(rn));
    else if (st === 'done' || st === 'stale') body += mWash(circleD(rn), st === 'stale' ? 0.45 : 0.85);
    else if (st === 'queued') body += mHair(circleD(rn), 1.25, 0.8);
    else if (st === 'waiting') body += mPink(circleD(rn * 1.4)) + pauseCuts(rn * 1.1, rn * 0.28, rn * 0.36);
    else if (st === 'failed') body += mPink(circleD(rn * 1.4)) + slashCut(rn * 1.5, 2.6);
    else body += mWash(circleD(rn * 1.3), 0.45) + slashCut(rn * 1.4, 2.2);
    /* limb: root reads degrees (24 ticks, cardinals long), orchestrators read a finer compass (16) */
    const lim = R * 1.16, maj = R * (root ? 0.15 : 0.12), vis = run ? 1 : st === 'queued' ? 0.6 : 0.8;
    if (!lite) {
      body += mHair(circleD(lim), 0.6, 0.34 * vis) + (pkRing ? mHairPk(limbTicks(lim, root ? 24 : 16, R * 0.05, maj, root ? 6 : 4), 0.7, 0.6) : mHair(limbTicks(lim, root ? 24 : 16, R * 0.05, maj, root ? 6 : 4), root ? 0.8 : 0.65, 0.62 * vis));
      if (run) body += orbitG(lim, root ? 2.6 : 2.3, root ? 3.3 : 2.9, start, A);
    }
    ext = lite ? radii[2] * 1.07 + 5.4 * k + 2 : MX(radii[2] * 1.07 + 5.4 * k, lim + maj) + 2; trim = lite ? radii[2] : lim;
    sil = `<path d="${circleD(rn)}" class="pk"/><path d="${C[2]}" class="pks" stroke-width="1.7"/>`;
    focus = mHairPk(contourD(ext + 6, sd + 9, 0.035), 0.9, 0.75);
    return { body, sil, focus, ext, trim };
  }
  const r = R, rn = r * 0.4, c1 = contourD(r * 0.72, sd, 0.035), c2 = contourD(r * 1.04, sd + 1, 0.07);
  /* cardinal ticks just outside the outer contour: the worker's share of the limb grammar */
  const tk = lite ? '' : limbTicks(r * 1.17, 4, 0, r * 0.22, 1), tkO = st === 'queued' ? 0.32 : run ? 0.72 : 0.46;
  if (run) {
    body += mHair(c2, 0.8, 0.45) + liveG(mHair(c1, 1.15, 0.9), A, aSc(1.08, 1.9)) + mInk(circleD(rn));
    if (!lite) body += mHair(tk, 0.8, tkO) + orbitG(r * 1.2, 1.9, MX(1.6, r * 0.19), start, A);
  } else if (st === 'done') body += mHair(c2, 0.7, 0.32) + mHair(c1, 0.8, 0.6) + mWash(circleD(rn), 0.85) + (tk ? mHair(tk, 0.7, tkO) : '');
  else if (st === 'stale') body += mHair(c2, 0.7, 0.28, ' stroke-dasharray="1.4 2.2"') + mHair(c1, 0.8, 0.4) + mWash(circleD(rn), 0.3) + (tk ? mHair(tk, 0.7, 0.3) : '');
  else if (st === 'queued') body += mHair(c2, 0.7, 0.4) + mHair(circleD(rn), 1.2, 0.9) + (tk ? mHair(tk, 0.7, tkO) : '');
  else if (st === 'waiting') body += mHairPk(c2, 1.1, 0.85) + mPink(circleD(r * 0.66)) + pauseCuts(r * 0.5, r * 0.14, r * 0.17) + (tk ? mHairPk(tk, 0.8, 0.75) : '');
  else if (st === 'failed') {
    const brk = arcLineD(r * 1.04, 28, 158) + arcLineD(r * 1.04, 176, 340, [1.3, -1.3]);
    body += mHairPk(brk, 1.1, 0.85) + mPink(circleD(r * 0.66)) + slashCut(r * 0.8, 2) + (tk ? mHairPk(tk, 0.8, 0.75) : '');
  } else {
    /* stopped / acknowledged failure: calm structural ink */
    const brk = arcLineD(r * 1.04, 28, 158) + arcLineD(r * 1.04, 176, 340, [1.3, -1.3]);
    body += mHair(brk, 0.9, 0.5) + mWash(circleD(r * 0.6), 0.45) + slashCut(r * 0.75, 1.8) + (tk ? mHair(tk, 0.7, 0.4) : '');
  }
  ext = (lite ? r * 1.1 : r * 1.39) + 2; trim = r * 1.04;
  sil = `<path d="${circleD(isExc(st) ? r * 0.66 : rn)}" class="pk"/><path d="${c2}" class="pks" stroke-width="1.4"/>`;
  focus = mHairPk(contourD(ext + 4, sd + 9, 0.05), 0.9, 0.75);
  return { body, sil, focus, ext, trim };
}
/* assemble: pink bodies get a violet plate under; violet bodies get a pink plate over */
function assembleMark(m, level) {
  const r = contourMark(m), pinkBody = isExc(m.state);
  const o = m.kind === 'root' ? [5, -4] : m.kind === 'worker' ? [3.5, -3] : [4, -3];
  const plate = `<g class="fx plate ${pinkBody ? 'vplate' : 'pplate'}" transform="translate(${o[0]} ${o[1]})" style="opacity:${f2(level)}">${r.sil}</g>`;
  const html = (pinkBody ? plate : '') + r.body + (pinkBody ? '' : plate) + `<g class="fx focusmark" style="opacity:${f2(level)}">${r.focus}</g>`;
  return { html, ext: r.ext, trim: r.trim };
}
/* small inline glyph for tables, cards, legend */
function glyph(state, size = 20, kind = 'worker') {
  const a = contourMark({ id: 'g-' + state + kind, kind, state, R: kind === 'worker' ? 8 : 14, anim: false, lite: true });
  const k = MN(1, 13 / a.ext);
  return `<svg class="glyph" width="${size}" height="${size}" viewBox="-15 -15 30 30" aria-hidden="true"><g transform="scale(${f2(k)})">${a.body}</g></svg>`;
}
