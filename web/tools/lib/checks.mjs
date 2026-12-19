import { readFileSync } from 'node:fs';
// The evidence tools' verdicts, as pure functions of what the browser measured, so each can be shown to fail on a bad
// case without a browser (tools/test/checks.test.mjs). The drivers (axe.mjs, overflow.mjs, ...) measure; these decide.

export const cents = (t) => (t == null ? NaN : Math.round(Number(String(t).replace(/[^0-9.]/g, '')) * 100));
export const money = (c) => `$${String(Math.floor(c / 100)).replace(/\B(?=(\d{3})+$)/g, ',')}.${String(c % 100).padStart(2, '0')}`;
export const pad4 = (n) => String(n).padStart(4, '0');
/** A readout still settling shows the new value's first characters and an empty slot (·) for each of the rest. */
export const agrees = (shown, want) =>
  shown === want || (shown != null && want != null && shown.length === want.length && [...shown].every((c, i) => c === '·' || c === want[i]));
const secs = (clock) => {
  const m = /^(\d+):(\d+)\.(\d)$/.exec(clock ?? '');
  return m ? Number(m[1]) * 60 + Number(m[2]) + Number(m[3]) / 10 : NaN;
};

// ---- honesty --------------------------------------------------------------------------------------------------

export const LABELS = ['Demo · fictional client', 'Synthetic data', 'Example proposals'];
/** Words that need evidence a visitor can check; the console has none to offer, so none may appear. */
export const CLAIM_WORDS = /\b(live|recorded|verified|measured)\b/i;

/** Every screen carries the three labels and none of the claim words, in its visible text. */
export function checkLabels(visibleText) {
  const P = [];
  const flat = visibleText.replace(/\s+/g, ' ');
  for (const l of LABELS) if (!flat.toLowerCase().includes(l.toLowerCase())) P.push(`the label "${l}" is not on the screen`);
  const m = CLAIM_WORDS.exec(flat);
  if (m) P.push(`the word "${m[1]}" is on the screen: "${flat.slice(Math.max(0, m.index - 40), m.index + 40)}"`);
  return P;
}

// ---- the console --------------------------------------------------------------------------------------------------

/**
 * One read of the console against itself and, when the API answered at the same sequence number, against the API's own
 * totals. `s` is what tools/lib/inpage.mjs's consoleSnap returned.
 */
export function checkConsole(s) {
  if (!s) return ['console not rendered'];
  const P = [];
  const cardOf = (id) => s.cards.find((c) => c.id === id);
  const amountOf = (id) => cardOf(id)?.amt ?? s.settled.find((x) => x.id === id)?.amt ?? s.rows.find((r) => r[1] === id)?.[3] ?? null;
  const live = s.phase === 'live';
  // Before the demo starts the cards are the seed's examples: nothing is held or waiting yet.
  const held = live && s.gateShown ? s.cards.filter((c) => c.kind === 'held') : live ? null : [];
  const waiting = live && s.gateShown ? s.cards.filter((c) => c.kind === 'wait') : live ? null : [];
  const procState = s.proc?.state ?? null;
  const running = procState === 'Running';

  if (live && s.gateShown) {
    const m = /(\d+) waiting · (\d+) approved/.exec(s.gateSub ?? '');
    if (!m) P.push(`gate header unreadable: ${s.gateSub}`);
    else if (Number(m[1]) !== waiting.length || Number(m[2]) !== held.length)
      P.push(`gate header says "${s.gateSub}" but shows ${waiting.length} waiting and ${held.length} approved cards`);
    for (const c of held) {
      const want = running ? 'next for the worker' : 'held for a worker';
      if (!c.state.includes(want)) P.push(`${c.id} card says "${c.state}" while the worker is ${procState}`);
    }
    for (const w of waiting) {
      const person = /needs a person/.test(w.state);
      if (person !== cents(w.amt) >= 50000) P.push(`${w.id} at ${w.amt} says "${w.state}"`);
      if (w.actions !== person) P.push(`${w.id} says "${w.state}" ${w.actions ? 'but offers' : 'without'} Approve and Reject`);
    }
    const tab = s.tabs.find((t) => t.startsWith('Gate'));
    if (tab && Number(tab.split('·')[1]) !== s.cards.length) P.push(`tab "${tab}" but the gate shows ${s.cards.length} cards`);
  }
  if (!live && s.gateShown) {
    if (s.cards.some((c) => c.actions)) P.push('before the demo starts, an example card offers Approve or Reject');
    if (s.rows.length || s.events.length) P.push('before the demo starts, the ledger or event log shows rows');
  }

  let n = null;
  if (s.ledgerShown) {
    n = Number(/(\d+) entries/.exec(s.ledgerSub ?? '')?.[1]);
    const hidden = Number(/(\d+)/.exec(s.more ?? '')?.[1] ?? 0);
    if (s.rows.length + hidden !== n) P.push(`ledger says ${n} entries; the table shows ${s.rows.length} and ${hidden} older`);
    s.rows.forEach((r, i) => {
      if (r[0] !== `#${pad4(n - i)}`) P.push(`ledger row ${i + 1} is ${r[0]}, expected #${pad4(n - i)}`);
    });
    const credited = cents(s.credited);
    const sumBal = s.balances.reduce((t, b) => t + cents(b[1]), 0);
    if (s.credited && !Number.isNaN(credited) && sumBal !== credited) P.push(`credited ${s.credited} but balances sum to ${money(sumBal)}`);
    if (!hidden) {
      const sumRows = s.rows.reduce((t, r) => t + cents(r[3]), 0);
      if (s.credited && !Number.isNaN(credited) && sumRows !== credited) P.push(`credited ${s.credited} but the entries sum to ${money(sumRows)}`);
      for (const [acct, bal] of s.balances) {
        const sum = s.rows.filter((r) => r[2] === acct).reduce((t, r) => t + cents(r[3]), 0);
        if (sum !== cents(bal)) P.push(`${acct} balance ${bal} but its entries sum to ${money(sum)}`);
      }
    }
    const tab = s.tabs.find((t) => t.startsWith('Ledger'));
    if (tab && Number(tab.split('·')[1]) !== n) P.push(`tab "${tab}" but the ledger has ${n} entries`);
    for (const t of s.next) {
      const m = /^#(\d{4}) Not written\. (A-\d+) is approved and (next|holding)\.$/.exec(t);
      if (!m) P.push(`pending ledger row unreadable: ${t}`);
      else {
        if (Number(m[1]) !== n + 1) P.push(`pending row is #${m[1]} after ${n} entries`);
        if (held && !held.some((c) => c.id === m[2])) P.push(`pending row names ${m[2]}, which isn't an approved card`);
        if (procState && (m[3] === 'next') !== running) P.push(`pending row says "${m[3]}" while the worker is ${procState}`);
      }
    }
    if (held && held.length && !s.next.length) P.push('approved credits are held but the ledger shows no pending row');
    if (held && !held.length && s.next.length) P.push('the ledger shows a pending row with nothing approved');
    const R = Number(/Receipts: (\d+)/.exec(s.receipts ?? '')?.[1]);
    if (R < n) P.push(`${R} receipts for ${n} ledger entries`);
    if (s.ledgerV) {
      const m = /last #([\d·]{4})/.exec(s.ledgerV);
      if (!m || !agrees(m[1], pad4(n))) P.push(`ledger callout says "${s.ledgerV}" with ${n} entries`);
    }
  }

  for (const x of s.settled) {
    const m = /entry #(\d{4})/.exec(x.why ?? '');
    if (/Applied/.test(x.state)) {
      if (!m) P.push(`${x.id} Applied without an entry number`);
      else {
        const row = s.rows.find((r) => r[0] === `#${m[1]}`);
        if (row && (row[1] !== x.id || row[3] !== x.amt)) P.push(`${x.id} settled as entry #${m[1]} ${x.amt}; the ledger row is ${row.join(' ')}`);
      }
    }
  }

  if (s.proc && s.wk) {
    const want = { Running: 'running', Killed: 'killed', Exited: 'exited', 'Not started': 'none', 'Closed for reset': 'closed', 'Unavailable here': 'unavailable', 'No sandbox yet': 'none' }[procState];
    if (s.wk.v !== want) P.push(`process card says ${procState}; the drawing's callout says ${s.wk.v}`);
    const cp = /pid (\S+)/.exec(s.wk.k ?? '')?.[1];
    if (!agrees(cp, s.proc.pid)) P.push(`process card pid ${s.proc.pid}; callout pid ${cp}`);
  }
  if (s.proc && live) {
    // While a reset closes the generation the story says so; the worker runs until the closure reaps it.
    if (running && s.tone !== 'live' && s.tone !== 'close') P.push(`story tone ${s.tone} while the worker is running`);
    if (procState === 'Killed' && s.tone === 'live') P.push('story reads live while the worker is killed');
    const last = /last exit · pid (\d+) · killed/.exec(s.proc.last ?? '');
    if (procState === 'Killed' && last && last[1] !== s.proc.pid) P.push(`killed card shows pid ${s.proc.pid} but last exit pid ${last[1]}`);
    if (s.eventsShown && running) {
      const st = s.events.find((e) => e.k === 'worker.started');
      const ex = s.events.find((e) => e.k === 'worker.exited');
      const newestWorker = s.events.find((e) => e.k === 'worker.started' || e.k === 'worker.exited');
      if (newestWorker?.k === 'worker.exited' && ex && st && Number(ex.seq.slice(1)) > Number(st.seq.slice(1))) P.push('the card says Running but the newest worker event is an exit');
      if (st) {
        const m = /^pid (\d+) · instance (\S+) · start ticks (\d+)/.exec(st.text);
        if (m && (m[1] !== s.proc.pid || m[2] !== s.proc.inst || m[3] !== s.proc.ticks))
          P.push(`newest worker.started says pid ${m[1]} ${m[2]} ticks ${m[3]}; card says pid ${s.proc.pid} ${s.proc.inst} ticks ${s.proc.ticks}`);
      }
    }
  }

  // the story
  const all = `${s.head} ${s.sub}`;
  if (live && s.gateShown && s.ledgerShown) {
    for (const id of new Set(all.match(/A-\d{4}/g) ?? [])) if (!amountOf(id)) P.push(`story names ${id}, which isn't on the screen`);
  }
  const one = /^(A-\d+) is approved\. Restart the worker to post its (\$[\d,.]+)/.exec(s.head ?? '');
  if (one && amountOf(one[1]) != null && amountOf(one[1]) !== one[2]) P.push(`story says ${one[1]} is ${one[2]}; the screen says ${amountOf(one[1])}`);
  if (one && held && held.length !== 1) P.push(`story names one approved credit; ${held.length} are approved`);
  const count = /^(\d+) credits are approved and held/.exec(s.head ?? '');
  if (count && held && Number(count[1]) !== held.length) P.push(`story says ${count[1]} approved and held; the gate shows ${held.length}`);
  const since = /hasn't moved since #(\d{4})/.exec(s.sub ?? '');
  if (since && s.ledgerShown && s.rows[0] && s.rows[0][0] !== `#${since[1]}`) P.push(`story says the ledger hasn't moved since #${since[1]}; newest entry is ${s.rows[0][0]}`);
  if (/hasn't moved since the start/.test(s.sub ?? '') && s.rows.length) P.push('story says the ledger has not moved since the start, but it has entries');
  const posted = /^(A-\d+) posted once: ledger entry #(\d{4})/.exec(s.head ?? '');
  if (posted && s.ledgerShown) {
    const row = s.rows.find((r) => r[0] === `#${posted[2]}`);
    if (!row || row[1] !== posted[1]) P.push(`story says ${posted[1]} is entry #${posted[2]}; the ledger row is ${row?.join(' ')}`);
  }
  const killed = /Worker pid (\d+) was killed/.exec(s.sub ?? '');
  if (killed && s.proc && procState === 'Killed' && killed[1] !== s.proc.pid) P.push(`story says pid ${killed[1]} was killed; the card says ${s.proc.pid}`);
  const nApproved = /Worker running\. (\d+) approved/.exec(s.head ?? '');
  if (nApproved && held && Number(nApproved[1]) !== held.length) P.push(`story says ${nApproved[1]} approved; the gate shows ${held.length}`);
  const waits = /^(?:Worker running\. )?(A-\d+) waits for a person/.exec(s.head ?? '');
  if (waits && waiting && !waiting.some((c) => c.id === waits[1] && /needs a person/.test(c.state))) P.push(`story says ${waits[1]} waits for a person; its card doesn't`);
  if (/No worker runs on this system/.test(s.head ?? '') && running) P.push('story says no worker runs here while the card says Running');
  if (s.gateV && waiting && (s.gateV === 'HOLD') !== waiting.length > 0) P.push(`gate callout says ${s.gateV} with ${waiting.length} waiting`);

  // the drawing's tags against the cards and the ledger
  if (live && s.gateShown) {
    for (const t of s.tags) {
      const applied = /^Applied · #(\d{4})$/.exec(t.state ?? '');
      if (applied) {
        const row = s.rows.find((r) => r[0] === `#${applied[1]}`);
        if (s.ledgerShown && row && row[1] !== t.id) P.push(`tag ${t.id} says ${t.state}; ledger row #${applied[1]} is ${row[1]}`);
        if (s.ledgerShown && !row && n != null && Number(applied[1]) > n) P.push(`tag ${t.id} says ${t.state}, past the ledger's ${n} entries`);
        continue;
      }
      if (t.state === 'DomainConflict') {
        if (s.settled.length && !s.settled.some((x) => x.id === t.id && /DomainConflict/.test(x.state)) && !s.settledMore) P.push(`tag ${t.id} says DomainConflict; the settled list doesn't`);
        continue;
      }
      const c = cardOf(t.id);
      if (!c) {
        P.push(`tag ${t.id} on the drawing has no card at the gate`);
        continue;
      }
      if (t.amt && t.amt !== c.amt) P.push(`tag ${t.id} says ${t.amt}; its card says ${c.amt}`);
      const ok = c.kind === 'wait' ? t.state === 'Waiting' : /next for the worker/.test(c.state) ? t.state === 'Approved · next' : t.state === 'Approved · held';
      if (!ok) P.push(`tag ${t.id} says "${t.state}"; its card says "${c.state}"`);
    }
  }

  // the event log
  if (s.eventsShown && s.events.length) {
    const top = Number(/seq (\d+)/.exec(s.evSub ?? '')?.[1]);
    const seqs = s.events.map((e) => Number(e.seq.slice(1)));
    if (Math.max(...seqs) !== top) P.push(`event log says seq ${top}; newest event is #${Math.max(...seqs)}`);
    if (live && top !== s.seq) P.push(`event log says seq ${top}; the console is at ${s.seq}`);
    for (let i = 1; i < s.events.length; i++) {
      if (secs(s.events[i].t) > secs(s.events[i - 1].t)) P.push(`event log out of order: ${s.events[i - 1].t} above ${s.events[i].t}`);
      if (seqs[i] >= seqs[i - 1]) P.push(`event seq out of order: #${seqs[i - 1]} above #${seqs[i]}`);
    }
    for (const e of s.events) {
      const id = /^(A-\d+)/.exec(e.text)?.[1];
      const amt = /(\$[\d,]+\.\d\d)/.exec(e.text.replace(/\$500\.00/g, ''))?.[1];
      if (id && amt && amountOf(id) && amountOf(id) !== amt) P.push(`event "${e.text}" says ${amt}; the screen says ${id} is ${amountOf(id)}`);
      const ap = /^(A-\d+) · receipt applied · ledger entry #(\d{4}) · (\$[\d,.]+) \S+(?: \S+)? to (ACCT-\d+)/.exec(e.text);
      if (ap && s.ledgerShown) {
        const row = s.rows.find((r) => r[0] === `#${ap[2]}`);
        if (row && (row[1] !== ap[1] || row[3] !== ap[3] || row[2] !== ap[4])) P.push(`event says entry #${ap[2]} is ${ap[1]} ${ap[3]} ${ap[4]}; the ledger row is ${row.join(' ')}`);
      }
      const pr = /^(A-\d+) · .* (\$[\d,]+\.\d\d) to ACCT-\d+ · run R-\d+ · (waits for a person|under \$500\.00, policy decides)/.exec(e.text);
      if (pr && (cents(pr[2]) >= 50000) !== (pr[3] === 'waits for a person')) P.push(`event "${e.text}" routes ${pr[2]} the wrong way`);
    }
  }

  // the screen against the API's own snapshot at the same sequence number
  const a = s.api;
  if (live && a && a.last_event_seq === s.seq) {
    if (s.ledgerShown) {
      if (a.ledger_entries !== n) P.push(`screen shows ${n} ledger entries; GET ledger says ${a.ledger_entries}`);
      if (s.credited && cents(s.credited) !== a.ledger_total_cents) P.push(`screen credits ${s.credited}; GET ledger says ${money(a.ledger_total_cents)}`);
      const R = Number(/Receipts: (\d+)/.exec(s.receipts ?? '')?.[1]);
      const want = a.receipts.applied + a.receipts.rejected_domain_conflict;
      if (R !== want) P.push(`screen shows ${R} receipts; GET ledger says ${want}`);
      for (const [acct, bal] of s.balances) if (a.balances[acct] !== cents(bal)) P.push(`screen shows ${acct} at ${bal}; GET ledger says ${money(a.balances[acct] ?? 0)}`);
      const shownAccts = new Set(s.balances.map((b) => b[0]));
      for (const [acct, v] of Object.entries(a.balances)) if (v && !shownAccts.has(acct)) P.push(`GET ledger credits ${acct} ${money(v)}; the screen doesn't show it`);
    }
    if (s.gateShown) {
      if (waiting.length !== a.states.Waiting) P.push(`screen shows ${waiting.length} waiting; GET ledger says ${a.states.Waiting}`);
      if (held.length !== a.states.Approved) P.push(`screen shows ${held.length} approved; GET ledger says ${a.states.Approved}`);
    }
  }
  return P;
}

/** Tracks problems across reads: one that survives three reads in a row (about 0.75 s) counts; shorter ones are listed. */
export function tracker() {
  const streak = new Map();
  const found = new Map();
  const brief = new Map();
  let reads = 0;
  return {
    note(label, problems) {
      reads++;
      const now = new Set(problems);
      for (const [k, s] of [...streak]) {
        if (now.has(k)) continue;
        if (s.n < 3 && !brief.has(k)) brief.set(k, `${s.at} (${s.n} read${s.n > 1 ? 's' : ''})`);
        streak.delete(k);
      }
      for (const p of now) {
        const s = streak.get(p) ?? { n: 0, at: label };
        s.n++;
        streak.set(p, s);
        if (s.n === 3 && !found.has(p)) found.set(p, s.at);
      }
    },
    /** Problems still open at the end count too: a state that persists to the last read is not brief. */
    done() {
      for (const [k, s] of streak) if (!found.has(k)) found.set(k, `${s.at} (to the end, ${s.n} reads)`);
      const list = (m) => [...m].map(([p, at]) => `${at}: ${p}`);
      return { reads, problems: list(found), brief: list(brief) };
    },
  };
}

// ---- axe, overflow, reduced motion, inputs, Lighthouse ------------------------------------------------------------

/** axe: zero violations of any impact. */
export function axeVerdict(states) {
  const violations = states.flatMap((s) => s.violations.map((v) => ({ state: s.state, size: s.size, id: v.id, impact: v.impact, nodes: v.nodes })));
  return { pass: violations.length === 0, states: states.length, violations: violations.length, byImpact: count(violations.map((v) => v.impact)), list: violations };
}

/** Overflow: no page-level horizontal scroll, no text past the viewport, cut by a box, or overlapping other text. */
export function overflowVerdict(r) {
  const problems = [];
  if (r.scrollWidth > r.clientWidth) problems.push(`page scrolls sideways: ${r.scrollWidth} > ${r.clientWidth}`);
  for (const o of r.offscreen) problems.push(`offscreen: ${o}`);
  for (const o of r.cut) problems.push(`cut: ${o}`);
  for (const o of r.overlaps) problems.push(`overlap: ${o}`);
  return { pass: problems.length === 0, problems };
}

/** Reduced motion: no WebGL context, every drawing still SVG, no running animation, nothing changing by itself. */
export function reducedVerdict(a, b) {
  const problems = [];
  if (a.glContexts || b.glContexts) problems.push(`${Math.max(a.glContexts, b.glContexts)} WebGL context(s) created`);
  if (b.glMachines) problems.push(`${b.glMachines} drawing(s) upgraded to WebGL`);
  if (b.running.length) problems.push(`running animations: ${b.running.join('; ')}`);
  if (a.frames.join() !== b.frames.join()) problems.push('a drawing changed by itself');
  if (a.readouts !== b.readouts) problems.push('a readout changed by itself');
  return { pass: problems.length === 0, problems };
}

/** Unusual input: the page stays up, says what it did, and sends nothing it shouldn't. */
export function inputVerdict(c) {
  const problems = [];
  if (c.errors.length) problems.push(`page errors: ${c.errors.join(' | ')}`);
  if (c.expectRun && c.run !== c.expectRun) problems.push(`picked ${c.run}, expected ${c.expectRun}`);
  if (c.expectMatched != null && c.matched !== c.expectMatched) problems.push(`"no example matched" note ${c.matched ? 'missing' : 'shown'}`);
  for (const r of c.requests) if (!c.allowed(r)) problems.push(`sent ${r.method} ${r.url}${r.body ? ` ${r.body.slice(0, 80)}` : ''}`);
  if (c.echoed) problems.push('the typed text reached the page as markup');
  return { pass: problems.length === 0, problems };
}

/** Lighthouse mobile targets: the design prototype scored 99 or 100, with LCP about 1.4 s, CLS 0 and TBT under 50 ms. */
export const LH_TARGET = { performance: 0.99, lcpMs: 2500, cls: 0.01, tbtMs: 50 };
/**
 * The gate is each page's median across its runs, so one cold run on a shared runner can't fail the check alone.
 * Every run is still kept and printed; a run that misses a target is listed in `notes`, which never gate.
 */
export function lighthouseVerdict(runs, target = LH_TARGET) {
  const miss = (label, r) => {
    const m = [];
    if (r.performance < target.performance) m.push(`${label}: performance ${Math.round(r.performance * 100)}`);
    if (r.lcp > target.lcpMs) m.push(`${label}: LCP ${r.lcp} ms`);
    if (r.cls > target.cls) m.push(`${label}: CLS ${r.cls}`);
    if (r.tbt >= target.tbtMs) m.push(`${label}: TBT ${r.tbt} ms`);
    return m;
  };
  const problems = [];
  for (const page of [...new Set(runs.map((r) => r.page))]) {
    const rs = runs.filter((r) => r.page === page);
    const med = { performance: median(rs.map((r) => r.performance)), lcp: median(rs.map((r) => r.lcp)), cls: median(rs.map((r) => r.cls)), tbt: median(rs.map((r) => r.tbt)) };
    problems.push(...miss(`${page} median of ${rs.length}`, med));
  }
  const notes = runs.flatMap((r) => miss(`${r.page} run ${r.run}`, r));
  return { pass: runs.length > 0 && problems.length === 0, problems, notes };
}

export const median = (xs) => {
  const s = [...xs].sort((a, b) => a - b);
  return s.length ? (s.length % 2 ? s[(s.length - 1) / 2] : (s[s.length / 2 - 1] + s[s.length / 2]) / 2) : NaN;
};
const count = (xs) => xs.reduce((m, x) => ((m[x] = (m[x] ?? 0) + 1), m), {});

// ---- the overview hero: an illustration of one example run (src/lib/hero-path.json) ---------------------------

/** The example run behind the hero: its IDs and amounts, and the readouts the service gave at each stage. */
export const HERO = JSON.parse(readFileSync(new URL('../../src/lib/hero-path.json', import.meta.url), 'utf8'));
const heroAmounts = () => Object.fromEntries([...HERO.before.waiting, ...HERO.before.conflicts, ...HERO.before.rejected].map((a) => [a.action_id, money(a.amount_cents)]));

/** One read of the hero against itself and against the example run. `stage` is set for a stage held still. */
export function checkHero(s, ctx, stage = null) {
  const P = [];
  const end = HERO.stages[HERO.stages.length - 1].expect;
  if (!/^Illustration · (looping|still frame)$/.test(s.plate ?? '')) P.push(`the hero's plate says "${s.plate}", not that it is an illustration`);
  const label = s.illus ?? '';
  if (!/^Illustration of one example run: /.test(label) || !label.includes('Your run will differ')) P.push(`the hero's label doesn't name its example run: "${label}"`);
  if (!label.includes(`#${pad4(end.ledger_entries)}`) || !label.includes(money(end.ledger_total_cents))) P.push(`the hero's label doesn't give the run's ledger #${pad4(end.ledger_entries)} and ${money(end.ledger_total_cents)}`);
  const ids = heroAmounts();
  for (const t of s.tags) {
    if (ids[t.id] && t.amt && t.amt !== ids[t.id]) P.push(`hero tag ${t.id} shows ${t.amt}; the example run has ${t.id} at ${ids[t.id]}`);
    if (!ids[t.id]) P.push(`hero tag ${t.id} isn't an action of the example run`);
  }
  const callout = { Running: ['Worker'], Killed: ['Worker · killed', 'Killed'], Starting: ['Worker · starting', 'Starting'] }[s.state];
  if (!callout || !callout.includes(s.worker)) P.push(`strip says ${s.state}; the worker callout says ${s.worker}`);
  const appr = s.tags.filter((t) => /^Approved/.test(t.state)).length;
  const wait = s.tags.filter((t) => t.state === 'Waiting').length;
  if (Number(s.held) !== appr) P.push(`strip says held ${s.held}; the drawing shows ${appr} approved tag(s)`);
  if (Number(s.queue) !== wait) P.push(`strip says queue ${s.queue}; the drawing shows ${wait} waiting tag(s)`);
  if (s.state === 'Killed' && Number(s.kills) < 1) P.push('strip says Killed with 0 kills');
  if (s.ledgerTotal) {
    const n = Number(s.ledgerN);
    const known = [{ n: HERO.before.ledger.length, total: HERO.stages[0].expect.ledger_total_cents }, { n: end.ledger_entries, total: end.ledger_total_cents }];
    const k = known.find((x) => x.n === n);
    if (!k) P.push(`strip shows ledger ${s.ledgerN}, which the example run never reads`);
    else if (cents(s.ledgerTotal) !== k.total) P.push(`strip shows ledger ${s.ledgerN} at ${s.ledgerTotal}; the example run has ${money(k.total)}`);
  }
  if (s.archEntry && end.posted && s.archEntry !== `#${pad4(end.posted.entry_no)}`) P.push(`the architecture section writes ${s.archEntry}; the example run posts #${pad4(end.posted.entry_no)}`);
  if (s.archAmt && end.posted && s.archAmt !== money(end.posted.amount_cents)) P.push(`the architecture section adds ${s.archAmt}; the example run posts ${money(end.posted.amount_cents)}`);
  if (stage != null) {
    const want = HERO.stages[stage].expect;
    const got = { worker: s.state === 'Running' ? 'running' : 'killed', queue: Number(s.queue), held: Number(s.held), ledger_entries: Number(s.ledgerN), kills: Number(s.kills) };
    for (const [k, v] of Object.entries(got)) if (want[k] !== v) P.push(`stage ${HERO.stages[stage].key}: the hero shows ${k} ${v}; the service gave ${want[k]}`);
    if (s.ledgerTotal && cents(s.ledgerTotal) !== want.ledger_total_cents) P.push(`stage ${HERO.stages[stage].key}: the hero shows ${s.ledgerTotal}; the service gave ${money(want.ledger_total_cents)}`);
  }
  void ctx;
  return P;
}
