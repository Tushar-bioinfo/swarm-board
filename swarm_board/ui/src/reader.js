// ===== reader.js · read-only output viewer: markdown, code, JSON, tables, media, citations =====
const VEX2 = /\.(mp4|webm|mov)(\?.*)?$/i, AEX2 = /\.(wav|mp3|ogg|m4a)(\?.*)?$/i, IEX = /\.(png|jpe?g|gif|webp|svg)(\?.*)?$/i;
const RDR = { stack: [] };
function codeView(text, start, hit, sparse) {
  let h = '', prev = 0;
  const rows = sparse ? Object.keys(sparse).map(Number).sort((a, b) => a - b).map((n) => [n, sparse[n]]) : String(text).split('\n').map((l, i) => [start + i, l]);
  rows.forEach(([n, l]) => {
    if (prev && n > prev + 1) h += `<div class="gap">lines ${prev + 1}–${n - 1} not shown</div>`;
    h += `<div class="ln${hit && n >= hit[0] && n <= hit[1] ? ' hit' : ''}"><i>${n}</i><span>${E(l)}</span></div>`;
    prev = n;
  });
  return `<div class="code">${h}</div>`;
}
function jsonTree(v, d) {
  if (v === null || typeof v !== 'object') return typeof v === 'string' ? `<span class="js">"${E(v)}"</span>` : `<span class="jn">${E(String(v))}</span>`;
  const arr = isArr(v), ks = arr ? v.map((_, i) => i) : Object.keys(v), shown = ks.slice(0, 40);
  const li = shown.map((k) => `<li><span class="jk">${arr ? k : E(k)}:</span> ${jsonTree(v[k], d + 1)}</li>`).join('') + (ks.length > 40 ? `<li class="soft">… ${ks.length - 40} more</li>` : '');
  return d < 2 ? `${arr ? '[' : '{'}<ul>${li}</ul>${arr ? ']' : '}'}` : `<details class="jf"><summary>${arr ? ks.length + ' items' : ks.length + ' keys'}</summary><ul>${li}</ul></details>`;
}
function tableView(rows) {
  const keys = [...new Set(rows.flatMap((r) => Object.keys(r || {})))].slice(0, 12), num = keys.map((k) => rows.every((r) => typeof r[k] === 'number' || r[k] == null));
  return `<div class="tw"><table class="bk-table"><thead><tr>${keys.map((k, i) => `<th${num[i] ? ' class="num"' : ''}>${E(k)}</th>`).join('')}</tr></thead><tbody>${rows.slice(0, 400).map((r) => `<tr>${keys.map((k, i) => `<td${num[i] ? ' class="num"' : ''}>${E(r[k] == null ? '' : typeof r[k] === 'object' ? JSON.stringify(r[k]) : r[k])}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
}
function mediaHTML(fid, o) {
  const p = o.path || '', isV = o.kind === 'video' || VEX2.test(p), isA = !isV && (o.kind === 'audio' || AEX2.test(p)), isI = IEX.test(p);
  if (!isV && !isA && !isI) return null;
  if (DEMO) return `<p class="soft">${isV ? 'Video' : isA ? 'Audio' : 'Image'} streams from the board server: <code>${E(p)}</code></p>`;
  const src = rawUrl(fid, p);
  const tag = isV ? `<video ${PRE} src="${E(src)}"></video>` : isA ? `<audio ${PRE} src="${E(src)}"></audio>` : `<img src="${E(src)}" alt="${E(o.title || p)}">`;
  return `<div class="media">${tag}<p class="soft mono">${E(p)}${o.size ? ' · ' + fKB(o.size) : ''} · <a href="${E(src)}" target="_blank" rel="noopener">Open raw ↗</a></p></div>`;
}
function outputBody(f, o) {
  if (o._err) return { html: `<p class="soft">${E(o._err)}</p>`, raw: '' };
  const m = mediaHTML(f.id, o);
  if (m) return { html: m, raw: o.path || '' };
  if (o.body == null && !o.messages && !o._loaded) { loadOutput(f, o).then(() => { if (RDR.cur && RDR.cur.o === o) showReader(); }); return { html: '<p class="soft">Loading output…</p>', raw: '' }; }
  if (o.body == null && !o.messages) return { html: `<p class="soft">${E(o.detail || 'Nothing to show for this output.')}</p>`, raw: '' };
  const b = o.body || '';
  if (o.kind === 'transcript' && isArr(o.messages) && o.messages.length) return { html: msgsHTML(o.messages.slice(-80), 0), raw: b };
  MD_FID = f.id;
  if (/^(markdown|result|brief|post)$/.test(o.kind)) return { html: `<div class="md">${md(b).html}</div>`, raw: b };
  if (o.kind === 'verdict') {
    let j = { response: b }; try { const x = JSON.parse(b); if (x && typeof x.response === 'string') j = x; } catch (e) { /* plain text */ }
    const meta = [j.cli, j.model, j.effort ? j.effort + ' effort' : '', j.duration_seconds != null ? Number(j.duration_seconds).toFixed(1) + ' s' : ''].filter(Boolean).join(' · ');
    return { html: (meta ? `<p class="soft">${E(meta)}</p>` : '') + `<div class="md">${md(j.response).html}</div>`, raw: j.response };
  }
  if (o.kind === 'table') {
    try { const j = JSON.parse(b), rows = isArr(j) ? j : j[o.tableKey || Object.keys(j).find((k) => isArr(j[k]))] || []; return { html: `<p class="soft">${rows.length} rows</p>` + tableView(rows), raw: b }; }
    catch (e) { return { html: codeView(b, 1), raw: b }; }
  }
  if (o.kind === 'json') { try { return { html: `<div class="jt">${jsonTree(JSON.parse(b), 0)}</div>`, raw: b }; } catch (e) { return { html: codeView(b, 1), raw: b }; } }
  return { html: (o.truncated ? `<p class="soft">Showing the first ${fKB(b.length)} of ${fKB(o.size)}.</p>` : '') + codeView(b, 1, o.hit), raw: b };
}
function openReader(fid, oid) {
  const f = flowById(fid); if (!f) return;
  const o = (f.outputs || []).find((x) => x.id === oid); if (!o) return;
  RDR.stack = [{ f, o }]; showReader();
}
function openCitation(fid, p, a, b) {
  const f = flowById(fid); if (!f) return;
  RDR.stack.push({ f, cite: { p, a: +a, b: +b || +a } });
  showReader();
}
function showReader() {
  const top = RDR.stack[RDR.stack.length - 1], el = $('reader');
  if (!top) { el.hidden = true; HTML.classList.remove('reading'); return; }
  RDR.cur = top;
  const f = top.f;
  let kick = '', title = '', meta = '', body = '', raw = '', rawLink = '';
  if (top.cite) {
    const c = top.cite, res = DS.files.get(`${f.id}|${c.p}|${c.a}|12`);
    kick = 'Cited file'; title = c.p + ':' + c.a + (c.b !== c.a ? '–' + c.b : '');
    if (!res) { body = '<p class="soft">Loading file excerpt…</p>'; loadCitation(f.id, c.p, c.a, 12).then(() => { if (RDR.cur === top) showReader(); }); }
    else if (!res.ok) body = `<p class="soft">${E(res.error || 'Not found under this project.')}</p>`;
    else { const sp = {}; (res.lines || []).forEach((l) => { sp[l.num] = l.text; }); body = codeView('', 0, [c.a, c.b], sp); raw = Object.values(sp).join('\n'); meta = E(res.path || c.p); }
    if (!DEMO) rawLink = rawUrl(f.id, c.p);
  } else {
    const o = top.o, M = CUR_M && CUR_M.fid === f.id ? CUR_M : buildModel(f), by = M.by[o.by];
    kick = 'Output · ' + o.kind + (o.size ? ' · ' + fKB(o.size) : '');
    title = o.title || o.id;
    meta = [o.path ? `<span class="mono">${E(o.path)}</span>` : '', by ? 'by ' + E(by.name) : '', o.at ? E(fWhen(o.at)) : ''].filter(Boolean).join(' · ');
    const r = outputBody(f, o); body = r.html; raw = r.raw;
    if (o.path && !DEMO) rawLink = rawUrl(f.id, o.path);
  }
  RDR.raw = raw;
  el.innerHTML = `<div class="rd-scrim" data-act="rclose"></div><article class="rd" role="dialog" aria-label="${E(title)}"><header class="rd-hd"><div class="kick">${E(kick)}</div><h2>${E(title)}</h2>${meta ? `<div class="soft">${meta}</div>` : ''}<div class="rd-acts">${RDR.stack.length > 1 ? '<button class="qbtn" data-act="rback">← Back</button>' : ''}<button class="qbtn" data-act="rcopy">Copy</button>${rawLink ? `<a class="qbtn" href="${E(rawLink)}" target="_blank" rel="noopener">Raw ↗</a>` : ''}<button class="x" data-act="rclose" aria-label="Close reader">×</button></div></header><div class="rd-b" id="rdBody">${body}</div></article>`;
  el.hidden = false; HTML.classList.add('reading');
  const rb = $('rdBody'); if (rb) { cify(rb, f.id); const hit = rb.querySelector('.ln.hit'); if (hit) hit.scrollIntoView({ block: 'center' }); }
}
function closeReader() { RDR.stack = []; RDR.cur = null; showReader(); }
