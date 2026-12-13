// ===== core.js · shared helpers, formatting, theme =====
const QS = new URLSearchParams(location.search);
let DEMO = (location.protocol !== 'http:' && location.protocol !== 'https:') || QS.get('demo') === '1';
const DOC = document, HTML = document.documentElement;
const $ = (id) => document.getElementById(id);
const qa = (s, r = document) => Array.from(r.querySelectorAll(s));
const EU = encodeURIComponent;
const MX = Math.max, MN = Math.min, RD = Math.round, FLR = Math.floor, isF = Number.isFinite, isArr = Array.isArray;
const E = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const clamp = (v, a, b) => MX(a, MN(b, v));
const f2 = (n) => Math.round(n * 100) / 100;
const pt = (x, y) => f2(x) + ' ' + f2(y);
const D2R = Math.PI / 180;
const REDUCED = !!(window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches);
const OKU = /^(https?:\/\/|t3-thread:\/\/)/i;
const safeUrl = (u) => (u && OKU.test(u) ? u : '');
const nowS = () => Date.now() / 1000;
const trunc = (s, n) => ((s = String(s == null ? '' : s)).length > n ? s.slice(0, n - 1) + '…' : s);
const store = {
  get(k, d) { try { const v = localStorage.getItem('cb.' + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem('cb.' + k, JSON.stringify(v)); } catch (e) { /* private mode */ } },
};
function mulberry32(a) { return function () { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
function hashStr(s) { let h = 2166136261 >>> 0; s = String(s); for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); } return h >>> 0; }

/* ---------- time + number formatting ---------- */
function parseT(x) {
  if (x == null || x === '') return null;
  if (typeof x === 'number') return x > 1e12 ? x / 1000 : x;
  const t = Date.parse(x);
  return isF(t) ? t / 1000 : null;
}
function fDur(s) {
  if (s == null || !isF(+s)) return '';
  s = MX(0, +s);
  if (s < 60) return RD(s) + 's';
  if (s < 3600) { const m = FLR(s / 60), r = FLR(s % 60); return m < 10 && r ? m + 'm ' + String(r).padStart(2, '0') + 's' : m + 'm'; }
  const h = FLR(s / 3600), m = FLR((s % 3600) / 60);
  return h < 48 ? h + 'h ' + String(m).padStart(2, '0') + 'm' : FLR(h / 24) + 'd ' + (h % 24) + 'h';
}
function fClock(s) { if (s == null || !isF(+s)) return '—'; s = MX(0, RD(+s)); const h = FLR(s / 3600), m = FLR((s % 3600) / 60), r = s % 60; return h ? h + ':' + String(m).padStart(2, '0') + ':' + String(r).padStart(2, '0') : m + ':' + String(r).padStart(2, '0'); }
function fTok(n) {
  if (n == null || !isF(+n)) return '—';
  n = +n;
  return n >= 1e9 ? (n / 1e9).toFixed(n >= 1e10 ? 0 : 1) + 'B' : n >= 1e6 ? (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + 'M' : n >= 1e3 ? (n / 1e3).toFixed(n >= 1e4 ? 0 : 1) + 'k' : String(RD(n));
}
/* cost text with honest prefixes: ≥ partial sum, ~ priced estimate, — unknown */
function fUsd(c, o) {
  o = o || {};
  if (c == null || !isF(+c)) return o.zeroDash === false ? '$0.00' : '—';
  c = +c;
  const pre = (o.partial ? '≥' : '') + (o.est ? '~' : '');
  return pre + '$' + (c >= 100 ? c.toFixed(0) : c.toFixed(2));
}
function fAge(t) {
  const s = parseT(t);
  if (s == null) return '';
  const d = MX(0, nowS() - s);
  return d < 60 ? 'now' : d < 3600 ? RD(d / 60) + 'm ago' : d < 86400 ? FLR(d / 3600) + 'h ago' : FLR(d / 86400) + 'd ago';
}
const MO = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ');
function fWhen(t) { const s = parseT(t); if (s == null) return ''; const d = new Date(s * 1000); return d.getDate() + ' ' + MO[d.getMonth()] + ' ' + String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); }

/* ---------- agent state vocabulary ---------- */
const LIVE_STATES = { running: 1, waiting: 1, queued: 1 };
const STATE_WORD = { running: 'Running', done: 'Done', queued: 'Queued', waiting: 'Waiting', failed: 'Failed', stopped: 'Stopped', stale: 'Quiet', calm: 'Failed · seen' };
const STATE_ORDER = { failed: 0, waiting: 1, running: 2, stale: 3, queued: 4, stopped: 5, calm: 6, done: 7 };
const LAB_NAME = { google: 'Google', openai: 'OpenAI', anthropic: 'Anthropic', xai: 'xAI', t3: 'T3 Code', other: 'Other' };
const HARNESS_NAME = { agy: 'Antigravity', t3: 'T3', committee: 'Committee', orchestrate: 'Orchestrate', delegate: 'Delegate', claude: 'Claude', codex: 'Codex', grok: 'Grok' };
const ERR_WORD = (k) => String(k || 'error').replace('perm_timeout', 'permission timeout').replace(/_/g, ' ');
let ACK = store.get('ack', {});
const ackKey = (fid, aid) => fid + '|' + aid;
const isAcked = (fid, aid) => !!ACK[ackKey(fid, aid)];
function setAck(fid, aid, on) { if (on) ACK[ackKey(fid, aid)] = 1; else delete ACK[ackKey(fid, aid)]; store.set('ack', ACK); }
/* visual state: what the mark should print */
function vState(a, fid) {
  const s = (a && a.state) || 'done';
  if (s === 'killed' || s === 'error') return fid && isAcked(fid, a.id) ? 'calm' : 'failed';
  if (s === 'interrupted') return 'stopped';
  if (s === 'stale') return 'stale';
  return STATE_WORD[s] ? s : 'done';
}
const isExc = (vs) => vs === 'waiting' || vs === 'failed';
const errCount = (a) => ((a && a.errors) || []).reduce((s, e) => s + (e.count || 1), 0);
const aName = (a) => (a && (a.label || a.name || a.id)) || '';
const aTask = (a) => (a && (a.task || a.brief || '')) || '';
const effortOf = (a) => {
  if (!a) return null;
  const e = a.effort || a.reasoningEffort || (a.meta && a.meta.reasoningEffort);
  if (e) return String(e).toLowerCase();
  const m = String(a.model || '').match(/-(low|medium|high|xhigh|max)$/i);
  return m ? m[1].toLowerCase() : null;
};
const modelShort = (m) => String(m || '').replace(/^(anthropic|openai|google|xai)\//, '').replace(/-(low|medium|high|xhigh|max)$/i, '');
const isFlowLive = (f) => !!f && (!!f.isLive || ((f.agents || []).some((a) => LIVE_STATES[a.state])));

/* ---------- theme: ?theme > saved > server default > night ---------- */
function resolveTheme() {
  const q = (QS.get('theme') || '').toLowerCase();
  if (q === 'day' || q === 'night' || q === 'nocturne') return q;
  const s = store.get('theme', null);
  if (s === 'day' || s === 'night' || s === 'nocturne') return s;
  const d = (HTML.dataset.defaultTheme || '').toLowerCase();
  return d === 'day' || d === 'night' || d === 'nocturne' ? d : 'night';
}
let THEME = resolveTheme();
HTML.dataset.theme = THEME;
let STILL = REDUCED || store.get('still', false);

/* ---------- tiny DOM helpers ---------- */
function on(el, t, fn, o) { if (el) el.addEventListener(t, fn, o); }
function setHTML(id, h) { const el = typeof id === 'string' ? $(id) : id; if (el && el._h !== h) { el.innerHTML = h; el._h = h; } return el; }
function copyText(t) {
  const done = () => toast('Copied');
  try { if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(t).then(done, () => fallbackCopy(t)); return; } } catch (e) { /* fall through */ }
  fallbackCopy(t);
}
function fallbackCopy(t) { const ta = DOC.createElement('textarea'); ta.value = t; ta.style.position = 'fixed'; ta.style.opacity = '0'; DOC.body.appendChild(ta); ta.select(); try { DOC.execCommand('copy'); toast('Copied'); } catch (e) { toast('Copy failed'); } ta.remove(); }
let TOAST_T = 0;
function toast(msg) { const el = $('toast'); if (!el) return; el.textContent = msg; el.classList.add('on'); clearTimeout(TOAST_T); TOAST_T = setTimeout(() => el.classList.remove('on'), 1400); }
function fuzzy(q, s) {
  q = q.toLowerCase(); s = String(s || '').toLowerCase();
  if (!q) return 1;
  const i = s.indexOf(q);
  if (i >= 0) return 100 - i;
  let j = 0, score = 0, last = -2;
  for (let k = 0; k < s.length && j < q.length; k++) if (s[k] === q[j]) { score += last === k - 1 ? 3 : 1; last = k; j++; }
  return j === q.length ? score : 0;
}
