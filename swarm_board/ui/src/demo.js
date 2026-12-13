// ===== demo.js · offline showcase data (file:// or ?demo=1); no real paths =====
function demoData() {
  const T = nowS(), iso = (m) => new Date((T - m * 60) * 1000).toISOString();
  const R = mulberry32(0xB0A2D);
  const pick = (arr) => arr[FLR(R() * arr.length)];
  const tok = (k) => ({ in: RD(k * (0.25 + R() * 0.2) * 1000), cache: RD(k * (0.4 + R() * 0.3) * 1000), out: RD(k * (0.08 + R() * 0.06) * 1000) });
  const segs = (m0, m1, coarse) => {
    if (coarse) return null;
    const out = [], s0 = T - m0 * 60, s1 = T - m1 * 60; let t = s0;
    if (R() < 0.35) { const q = 20 + R() * 40; out.push({ kind: 'queued', t0: t - q, t1: t }); }
    while (t < s1 - 5) { const k = R(); const d = MN(s1 - t, 15 + R() * 120); out.push({ kind: k < 0.5 ? 'model' : k < 0.82 ? 'tool' : 'waiting', t0: t, t1: t + d }); t += d; }
    return out;
  };
  const agent = (o) => {
    const m0 = o.t ? o.t[0] : null, m1 = o.t ? o.t[1] : null;
    const live = o.state === 'running' || o.state === 'waiting' || o.state === 'stale';
    const k = o.k != null ? o.k : 40 + R() * 160;
    const a = {
      id: o.id, parent: o.parent || null, name: o.name, label: o.name, task: o.task || null, brief: o.brief || o.task || null,
      role: o.role || (o.parent ? 'worker' : 'root'), lab: o.lab || 'anthropic', model: o.model || 'claude-opus-5-5', effort: o.effort === undefined ? pick(['medium', 'high', 'high', 'low']) : o.effort,
      state: o.state || 'done', startedAt: m0 != null ? iso(m0) : null, endedAt: m1 != null && !live ? iso(m1) : null,
      durS: m0 != null ? ((live ? 0 : m1) != null ? (m0 - (live ? 0 : m1)) * 60 : null) : null,
      tokens: o.state === 'queued' ? null : tok(k), costUsd: o.cost !== undefined ? o.cost : o.state === 'queued' ? null : f2(k * (0.0016 + R() * 0.001)),
      costEstimated: o.measured ? false : true, costClass: o.measured ? 'measured' : 'priced', toolCalls: o.state === 'queued' ? 0 : RD(k / 6),
      errors: o.errors || [], trace: o.trace || [['read_file', 4 + FLR(R() * 9)], ['edit_file', FLR(R() * 6)], ['run_tests', FLR(R() * 4)]],
      last: o.last || null, result: o.result || null, links: o.links || [], outputIds: o.outputIds || [], usageDeduped: !!o.dedup, usageIncludedIn: o.dedup || null,
      after: o.after || null, verdict: o.verdict || null, weight: o.weight || null,
      timelineSegments: o.coarse ? 'coarse_only' : 'measured', segments: m0 != null ? segs(m0, live ? 0 : m1, o.coarse) : null, effortSource: o.effort === null ? 'unavailable' : 'config',
    };
    if (a.durS != null && live) a.durS = null;
    return a;
  };
  const chat = (id) => [{ kind: 'thread', label: 'Open chat', href: 't3-thread://v2/demo/' + id, id }, { kind: 'resume', cmd: 'swarm resume ' + id }];

  /* 1 · Release rehearsal: 15-agent nested orrery */
  const relMd = '# Release rehearsal notes\n\nThe rehearsal dry-runs **v4.2** end to end before the real cut.\n\n## What passed\n- Index and collect finished in under 20 minutes.\n- Atlas parsed all 1,284 changelog entries; see `release/changelog.md:12`.\n\n## Open items\n1. Integration failed on the staging DNS check.\n2. Proof pass waits for a human sign-off.\n\n| Step | Owner | Minutes |\n|---|---|---|\n| Read | Atlas | 6 |\n| Compose | Relay | 30 |\n| Verify | Relay | 9 |\n\n```bash\nmake release-dry-run TAG=v4.2\n```\n\n![Rehearsal map](' + 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="240" height="90"><circle cx="45" cy="45" r="28" fill="none" stroke="#5CCBF2"/><circle cx="45" cy="45" r="9" fill="#5CCBF2"/><path d="M75 45C120 20 150 70 200 45" stroke="#FF4F8B" fill="none"/></svg>') + ')\n';
  const rel = {
    id: 'demo:release', title: 'Release rehearsal', project: 'atlas-web', harness: 't3', kind: 'tree', startedAt: iso(40), updatedAt: iso(0.2), isLive: true,
    goal: 'Dry-run the v4.2 release end to end and report blockers.',
    outputs: [
      { id: 'o-notes', kind: 'markdown', title: 'Rehearsal notes', by: 'control', at: iso(3), size: relMd.length, body: relMd },
      { id: 'o-plan', kind: 'json', title: 'Release plan', by: 'relay', at: iso(20), size: 160, body: JSON.stringify({ tag: 'v4.2', steps: ['index', 'collect', 'compose', 'verify', 'package'], gates: { dns: 'failed', signoff: 'waiting' } }) },
      { id: 'o-diff', kind: 'code', title: 'deploy/config.py', by: 'integration', at: iso(17), size: 220, path: 'deploy/config.py', body: 'STAGING_HOST = "staging.internal"\nDNS_TIMEOUT_S = 4\n\ndef check_dns(host):\n    """Fail fast when staging DNS is not ready."""\n    return resolve(host, timeout=DNS_TIMEOUT_S)\n' },
      { id: 'o-clip', kind: 'video', title: 'Smoke run recording', by: 'verify', at: iso(2), path: 'out/smoke.mp4', size: 4200000 },
    ],
    agents: [
      agent({ id: 'control', name: 'Control', role: 'root', t: [40, 0], state: 'running', effort: 'max', k: 330, task: 'Owns the rehearsal: splits work into Atlas (read) and Relay (build), then signs the report.', last: 'Waiting on Relay to finish verify.', links: chat('control'), outputIds: ['o-notes'] }),
      agent({ id: 'atlas', parent: 'control', name: 'Atlas', role: 'orchestrator', t: [40, 26], state: 'done', effort: 'high', k: 150, task: 'Reads and sorts the changelog and checks each entry against merged PRs.', result: '**Done.** 1,284 entries parsed, 3 duplicates removed, all linked to PRs.', links: chat('atlas') }),
      agent({ id: 'relay', parent: 'control', name: 'Relay', role: 'orchestrator', t: [40, 0], state: 'running', effort: 'high', k: 420, task: 'Builds the release: compose, assemble, verify, package, and runs integration checks.', links: chat('relay'), outputIds: ['o-plan'] }),
      agent({ id: 'read', parent: 'atlas', name: 'Read', t: [40, 34], effort: 'low', task: 'Loads the raw changelog and PR list.' }),
      agent({ id: 'parse', parent: 'atlas', name: 'Parse', t: [38, 31], effort: 'low', task: 'Parses entries into structured records.' }),
      agent({ id: 'sort', parent: 'atlas', name: 'Sort', t: [35, 28], effort: 'medium', task: 'Groups entries by area and severity.', dedup: 'atlas' }),
      agent({ id: 'check', parent: 'atlas', name: 'Check', t: [32, 26], effort: 'medium', task: 'Cross-checks entries against merged PRs.' }),
      agent({ id: 'compose', parent: 'relay', name: 'Compose', t: [30, 0], state: 'running', effort: 'high', k: 240, task: 'Writes release notes from the sorted changelog.', last: 'Drafting the breaking-changes section.', after: ['collect'] }),
      agent({ id: 'assemble', parent: 'relay', name: 'Assemble', t: [20, 0], state: 'running', effort: 'medium', task: 'Assembles build artefacts for every target.', after: ['index'] }),
      agent({ id: 'verify', parent: 'relay', name: 'Verify', t: [9, 0], state: 'running', effort: 'medium', task: 'Runs the smoke suite against the assembled build.', outputIds: ['o-clip'] }),
      agent({ id: 'proof', parent: 'relay', name: 'Proof pass', t: [34, 22], state: 'waiting', effort: 'high', k: 160, task: 'Needs a human sign-off on the legal copy before notes publish.', last: 'Waiting for approval to publish legal copy.', links: chat('proof') }),
      agent({ id: 'integration', parent: 'relay', name: 'Integration', t: [24, 17], state: 'error', effort: null, cost: null, task: 'Runs integration checks against staging.', errors: [{ kind: 'dns_timeout', count: 2, msg: 'staging.internal did not resolve in 4 s', at: iso(17) }], outputIds: ['o-diff'], links: chat('integration') }),
      agent({ id: 'package', parent: 'relay', name: 'Package', state: 'queued', effort: 'low', task: 'Packages signed artefacts once verify passes.', after: ['verify'] }),
      agent({ id: 'index', parent: 'relay', name: 'Index', t: [40, 25], effort: 'low', task: 'Indexes source files for the build.' }),
      agent({ id: 'collect', parent: 'relay', name: 'Collect', t: [37, 20], effort: 'low', task: 'Collects merged PR metadata for the notes.' }),
    ],
  };

  /* 2 · Platform Audit: 128 agents, 4 levels */
  const SECT = ['Atlas', 'Boreal', 'Cygnus', 'Drift', 'Echo', 'Vela'], AREAS = ['auth', 'billing', 'search', 'storage', 'queue', 'edge', 'metrics', 'mail', 'cron', 'cache', 'docs', 'api'];
  const pa = [agent({ id: 'pa-root', name: 'Audit lead', role: 'root', t: [75, 0], state: 'running', effort: 'max', k: 500, task: 'Audits every platform service for security and cost drift, six regions in parallel.', links: chat('pa-root') })];
  let wi = 0;
  const stMix = () => { const x = R(); return x < 0.62 ? 'done' : x < 0.74 ? 'running' : x < 0.84 ? 'stale' : x < 0.88 ? 'interrupted' : x < 0.95 ? 'queued' : 'done'; };
  SECT.forEach((s, si) => {
    const sid = 'pa-' + s.toLowerCase();
    pa.push(agent({ id: sid, parent: 'pa-root', name: s, role: 'orchestrator', t: [74 - si, si % 2 ? 0 : 8], state: si % 2 ? 'running' : 'done', effort: 'high', k: 220, task: 'Runs the ' + s + ' region audit and merges its findings.' }));
    for (let L = 0; L < 3; L++) {
      const lid = sid + '-l' + L, area = AREAS[(si * 3 + L) % AREAS.length];
      pa.push(agent({ id: lid, parent: sid, name: s + ' · ' + area, role: 'lead', t: [72 - si - L, L === 1 ? 0 : 12], state: L === 1 ? 'running' : 'done', effort: pick(['medium', 'high']), k: 120, task: 'Leads the ' + area + ' service audit in ' + s + '.' }));
      const nw = si * 3 + L < 13 ? 6 : 5;
      for (let w = 0; w < nw && pa.length < 128; w++) {
        wi++;
        let st = stMix();
        const t0 = 70 - FLR(R() * 50), t1 = MX(0, t0 - 4 - FLR(R() * 20));
        const o = { id: lid + '-w' + w, parent: lid, name: area + ' check ' + (w + 1), t: st === 'queued' ? null : [t0, t1], effort: wi % 17 === 0 ? null : pick(['low', 'medium', 'high']), k: 20 + R() * 90, task: 'Checks ' + area + ' ' + pick(['IAM policies', 'secret rotation', 'egress rules', 'cost tags', 'TLS config', 'backup jobs']) + ' in ' + s + '.', coarse: R() < 0.2 };
        if (wi === 23) { st = 'waiting'; o.task = 'Needs approval to read production billing exports.'; }
        if (wi === 51 || wi === 77 || wi === 98) { st = 'error'; o.errors = [{ kind: wi === 51 ? 'perm_timeout' : 'usage_limit', count: 1, msg: wi === 51 ? 'stopped waiting 60 s for write approval' : 'usage limit reached', at: iso(10) }]; o.cost = null; }
        if (wi % 15 === 4) o.dedup = lid;
        o.state = st;
        pa.push(agent(o));
      }
    }
  });
  while (pa.length < 128) pa.push(agent({ id: 'pa-extra-' + pa.length, parent: 'pa-vela-l2', name: 'edge check ' + pa.length, t: [30, 12], task: 'Checks edge cache rules in Vela.' }));
  const audit = { id: 'demo:audit', title: 'Platform audit', project: 'platform', harness: 'agy', kind: 'swarm', startedAt: iso(75), updatedAt: iso(0.5), isLive: true, goal: 'Audit all services for security and cost drift.', outputs: [], agents: pa };

  /* 2b · Replication audit: 94 agents; worker clusters of 36 / 18 / 14 / 12 (the growth showcase) */
  const NOW = ['epoch 212 of 300 · loss 0.913', 'reading appendix B of the paper', 'parsing 4.1 GB of training logs', 'writing the results table', 'comparing curves with Figure 3', 'hashing checkpoints · 14 of 40', 'drafting the verdict paragraph', 'running step 31k of 40k'];
  const DONE = ['matched the paper within 0.2 points', 'found 3 duplicate images', 'logged 4 curves to the report', 'no difference found', 'wrote 2 pages to the report', 'all 40 checkpoints load'];
  const nl = [agent({ id: 'nl-root', name: 'root', role: 'root', t: [3960, 0], state: 'running', effort: 'max', k: 2600, task: 'Replicates the ViT paper end to end and audits every reported number against the original.', last: 'Merging Team B ablations into the report.', links: chat('nl-root') })];
  ['Paper reader', 'Env builder', 'Data hasher', 'Report scribe', 'Figure checker', 'Cite checker'].forEach((nm, i) => nl.push(agent({ id: 'nl-c' + i, parent: 'nl-root', name: nm, t: i === 3 ? [180, 0] : [3950 - i * 40, 3700 - i * 90], state: i === 3 ? 'running' : 'done', effort: pick(['medium', 'high']), k: 80 + R() * 140, task: nm + ' for the replication audit.', last: i === 3 ? 'writing the results table' : null, result: i === 3 ? null : pick(DONE) })));
  const TEAMS = [
    { id: 'teamb', name: 'Team B', lead: 'B · ablations', n: 36, st: 'running', w: 'Ablation', mix: { done: 18, running: 9, queued: 5, waiting: 1, error: 1, stale: 2 }, task: 'Runs the 36-way ablation grid over patch size, depth, warmup and augmentation.' },
    { id: 'resume', name: 'Team Resume', lead: 'Resume · reruns', n: 14, st: 'error', w: 'Rerun', mix: { done: 8, running: 2, error: 2, waiting: 1, queued: 1 }, task: 'Resumes the long runs that stopped and checks they continue from the right step.' },
    { id: 'team', name: 'Team', lead: 'Team · eval sweep', n: 18, st: 'done', w: 'Eval', mix: { done: 16, interrupted: 2 }, task: 'Evaluates every checkpoint on the five benchmark splits.' },
    { id: 'miccai', name: 'MICCAI Decision Impact', lead: null, n: 12, st: 'running', w: 'Case', mix: { done: 5, running: 5, queued: 2 }, task: 'Measures how the replicated model changes clinical decisions on 12 case studies.' },
  ];
  const WT = { Ablation: ['patch size 8', 'no warmup', 'label smoothing off', 'stochastic depth 0.2', 'RandAugment off', 'mixup 0.8', 'depth 18', 'lr × 2', 'EMA off'], Rerun: ['run 7 from step 31k', 'run 3 from step 12k', 'seed 2 from step 40k'], Eval: ['ImageNet-val', 'ReaL labels', 'V2 matched', 'ObjectNet', 'Sketch'], Case: ['retina triage', 'skin lesion', 'chest x-ray', 'path slide'] };
  TEAMS.forEach((T, ti) => {
    nl.push(agent({ id: 'nl-' + T.id, parent: 'nl-root', name: T.name, role: 'orchestrator', t: T.st === 'running' ? [3600 - ti * 300, 0] : [3600 - ti * 300, 900 - ti * 100], state: T.st, effort: 'high', k: 420 + R() * 300, task: T.task, links: chat('nl-' + T.id), errors: T.st === 'error' ? [{ kind: 'usage_limit', count: 1, msg: 'usage limit reached', at: iso(240) }] : [] }));
    let par = 'nl-' + T.id;
    if (T.lead) { nl.push(agent({ id: par + '-lead', parent: par, name: T.lead, role: 'lead', t: T.st === 'running' ? [3400 - ti * 300, 0] : [3400 - ti * 300, 950 - ti * 100], state: T.st === 'error' ? 'running' : T.st, effort: 'high', k: 300, task: 'Leads ' + T.lead.split(' · ')[1] + ' for ' + T.name + '.' })); par = par + '-lead'; }
    const states = []; Object.entries(T.mix).forEach(([k, c]) => { for (let i = 0; i < c; i++) states.push(k); });
    for (let i = 0; i < T.n; i++) {
      const st = states[i] || 'done', m0 = 3300 - ti * 300 - FLR(R() * 2400), m1 = MX(0, m0 - 60 - FLR(R() * 700));
      const o = { id: par + '-w' + i, parent: par, name: T.w + ' ' + String(i + 1).padStart(2, '0'), state: st, t: st === 'queued' ? null : st === 'running' || st === 'waiting' || st === 'stale' ? [MN(m0, 400 + FLR(R() * 600)), 0] : [m0, m1], effort: pick(['low', 'medium', 'medium', 'high', 'high']), k: 30 + R() * 190, task: T.w + ' ' + (i + 1) + ': ' + pick(WT[T.w]) + '.' };
      if (st === 'running') o.last = pick(NOW);
      if (st === 'done') o.result = pick(DONE);
      if (st === 'waiting') o.last = pick(['approval to launch 8× H100 for 3 h (≈ $41)', 'your sign-off on the replication verdict', 'a yes / no: drop corrupted shard 17?']);
      if (st === 'error') { o.errors = [{ kind: pick(['oom', 'usage_limit']), count: 1, msg: pick(['CUDA out of memory at batch 512', 'usage limit reached', 'checksum mismatch on ckpt-0400']), at: iso(60) }]; o.cost = null; }
      nl.push(agent(o));
    }
  });
  const nullflow = { id: 'demo:null', title: 'Nullstream ViT replication audit', project: 'nullstream', harness: 't3', kind: 'tree', startedAt: iso(3960), updatedAt: iso(0.3), isLive: true, goal: 'Replicate the ViT paper and audit every reported number.', outputs: [], agents: nl };

  /* 3 · Architecture Council: 5-seat coarse committee */
  const seatResp = (w) => '## Verdict\n**' + w + '**\n\nThe event bus should stay in-process for v4; the queue split adds latency without a measured win.\n\n- Evidence: `docs/arch/bus.md:41`\n- Risk: cross-region fan-out\n';
  const seats = [['Seat 1 · Claude', 'anthropic', 'claude-opus-5-5', 'PASS'], ['Seat 2 · GPT', 'openai', 'gpt-6.2-sol', 'PASS'], ['Seat 3 · Gemini', 'google', 'gemini-4-neon', 'PASS'], ['Seat 4 · Grok', 'xai', 'grok-4.7', 'REVISE'], ['Seat 5 · Haiku', 'anthropic', 'claude-haiku-5-5', 'PASS']];
  const council = {
    id: 'demo:council', title: 'Architecture council', project: 'atlas-web', harness: 'committee', kind: 'committee', startedAt: iso(180), updatedAt: iso(150),
    goal: 'Should the event bus move to a queue for v4?', decision: { word: 'PASS', qualifier: '4 of 5 seats', source: 'docs/arch/bus.md:5' },
    outputs: seats.map((s, i) => ({ id: 'v' + i, kind: 'verdict', title: s[0], by: 'seat' + i, size: 400, body: JSON.stringify({ cli: s[1], model: s[2], effort: 'high', duration_seconds: 60 + i * 21, response: seatResp(s[3]) }) })),
    agents: seats.map((s, i) => agent({ id: 'seat' + i, name: s[0], role: 'reviewer', lab: s[1], model: s[2], t: [180 - i, 172 - i * 2], effort: 'high', coarse: true, verdict: s[3], weight: 0.2, measured: s[1] === 'xai', k: 60 + i * 10, task: 'Reviews the queue proposal and votes PASS or REVISE with evidence.', outputIds: ['v' + i], result: seatResp(s[3]) })),
  };

  /* 4 · Docs sweep: wide 71-agent fan (root + 70 workers) */
  const ds = [agent({ id: 'ds-root', name: 'Docs sweep', role: 'root', t: [55, 4], state: 'done', effort: 'medium', k: 200, task: 'Rewrites every API page to the new style guide, one worker per page.' })];
  for (let i = 0; i < 70; i++) {
    const st = i === 33 ? 'error' : i % 9 === 0 ? 'interrupted' : 'done';
    ds.push(agent({ id: 'ds-' + i, parent: 'ds-root', name: 'page ' + (i + 1), t: [54 - (i % 20), 40 - (i % 20)], state: st, effort: 'low', lab: 'google', model: 'gemini-4-neon', k: 15 + R() * 25, task: 'Rewrites API page ' + (i + 1) + ' to the style guide.', errors: st === 'error' ? [{ kind: 'usage_limit', count: 1, msg: 'usage limit reached' }] : [], cost: st === 'error' ? null : undefined }));
  }
  const sweep = { id: 'demo:sweep', title: 'Docs sweep', project: 'docs', harness: 'agy', kind: 'swarm', startedAt: iso(55), updatedAt: iso(4), goal: 'Restyle all API pages.', outputs: [], agents: ds };

  /* 5 · standalone runs for the fleet */
  const solo = (id, title, o) => ({ id: 'demo:' + id, title, project: o.project || 'atlas-web', harness: o.harness, kind: 'thread', startedAt: iso(o.t[0]), updatedAt: iso(o.t[1]), isLive: o.state === 'running', outputs: [], links: chat(id),
    agents: [agent(Object.assign({ id, name: title, role: 'root', links: chat(id) }, o))] });
  const solos = [
    solo('fix-login', 'Fix flaky login test', { harness: 'claude', lab: 'anthropic', model: 'claude-sonnet-5-5', effort: null, t: [12, 0], state: 'running', k: 90, task: 'Finds why the login e2e test fails one run in ten and fixes it.', last: 'Re-running the suite with tracing on.' }),
    solo('migrate', 'Migrate config to TOML', { harness: 'codex', lab: 'openai', model: 'gpt-6.2-sol', effort: 'xhigh', t: [300, 260], k: 140, task: 'Moves YAML config to TOML and updates loaders.' }),
    solo('research', 'Survey vector stores', { harness: 'grok', lab: 'xai', model: 'grok-4.7', effort: 'high', measured: true, t: [1500, 1440], k: 110, task: 'Compares five vector stores on cost and recall.' }),
    solo('triage', 'Triage nightly failures', { harness: 't3', lab: 'google', model: 'gemini-4-neon', effort: 'medium', t: [3000, 2950], state: 'done', k: 70, task: 'Groups last night\'s CI failures by cause.' }),
  ];
  const flows = [nullflow, rel, audit, council, sweep].concat(solos);
  const threads = solos.map((f) => ({ id: f.agents[0].id, flowId: f.id, title: f.title, harness: f.harness, project: f.project, state: f.agents[0].state, isLive: f.agents[0].state === 'running', model: f.agents[0].model, lab: f.agents[0].lab, startedAt: f.startedAt, updatedAt: f.updatedAt, durS: f.agents[0].durS, last: f.agents[0].last || '', href: 't3-thread://v2/demo/' + f.agents[0].id, links: f.links }));
  threads.unshift({ id: 'control', flowId: rel.id, title: rel.title, harness: 't3', project: rel.project, state: 'running', isLive: true, model: 'claude-opus-5-5', lab: 'anthropic', startedAt: rel.startedAt, updatedAt: rel.updatedAt, last: 'Waiting on Relay to finish verify.', href: 't3-thread://v2/demo/control', links: chat('control') });
  return { flows, threads };
}
const DEMO_MSGS = [
  { role: 'user', createdAt: new Date(Date.now() - 600000).toISOString(), text: 'Please dry-run the release and tell me what blocks it.' },
  { role: 'assistant', createdAt: new Date(Date.now() - 420000).toISOString(), text: 'Started **Atlas** (read) and **Relay** (build). Integration failed on staging DNS; see `deploy/config.py:4`.' },
  { role: 'assistant', createdAt: new Date(Date.now() - 60000).toISOString(), text: 'Proof pass is waiting for your sign-off on the legal copy.' },
];
