// Each evidence tool's verdict fails on a bad case. The drivers set their exit code from these verdicts.
import { describe, expect, test } from 'vitest';
import {
  axeVerdict,
  checkConsole,
  checkHero,
  checkLabels,
  inputVerdict,
  lighthouseVerdict,
  overflowVerdict,
  reducedVerdict,
  tracker,
} from '../lib/checks.mjs';

/** A console read that agrees with itself and with the API: worker killed, A-1042 held, five entries. */
function good() {
  const rows = [
    ['#0005', 'A-1040', 'ACCT-2290', '$86.40'],
    ['#0004', 'A-1037', 'ACCT-2290', '$260.00'],
    ['#0003', 'A-1036', 'ACCT-3317', '$75.25'],
    ['#0002', 'A-1034', 'ACCT-1186', '$318.00'],
    ['#0001', 'A-1033', 'ACCT-2290', '$42.10'],
  ];
  return {
    phase: 'live',
    seq: 28,
    generation: 1,
    tone: 'dead',
    head: 'A-1042 is approved. Restart the worker to post its $1,240.00 credit.',
    sub: "Worker pid 700001 was killed. The approval is saved; the ledger hasn't moved since #0005.",
    gateSub: '1 waiting · 1 approved',
    gateShown: true,
    cards: [
      { actions: false, id: 'A-1042', amt: '$1,240.00', state: 'Approved · held for a worker', kind: 'held', note: null },
      { actions: true, id: 'A-1043', amt: '$612.50', state: 'Waiting · needs a person', kind: 'wait', note: null },
    ],
    settled: [{ id: 'A-1040', state: 'Applied', amt: '$86.40', why: 'entry #0005 · by policy' }],
    settledMore: null,
    ledgerShown: true,
    ledgerSub: 'sbx-1 · gen 1 · 5 entries',
    credited: '$781.75',
    next: ['#0006 Not written. A-1042 is approved and holding.'],
    rows,
    more: null,
    balances: [
      ['ACCT-1186', '$318.00'],
      ['ACCT-2290', '$388.50'],
      ['ACCT-3317', '$75.25'],
    ],
    receipts: 'Every balance equals the sum of its entries. Receipts: 6.',
    proc: { state: 'Killed', pid: '700001', started: '00:01.0', inst: 'f-700001', ticks: '700001', last: 'last exit · pid 700001 · killed · up 00:00:01 · technical detail' },
    wk: { k: 'Worker · pid 700001', v: 'killed' },
    gateV: 'HOLD',
    ledgerV: 'last #0005',
    tags: [
      { id: 'A-1043', amt: '$612.50', state: 'Waiting' },
      { id: 'A-1042', amt: '$1,240.00', state: 'Approved · held' },
    ],
    eventsShown: true,
    evSub: 'seq 28 · newest first',
    events: [{ t: '00:03.6', seq: '#28', k: 'action.approved', text: 'A-1042 · by visitor · amount reserved · $1,240.00' }],
    tabs: [],
    api: {
      states: { Waiting: 1, Approved: 1, Applied: 5, DomainConflict: 1, Rejected: 0, Expired: 0 },
      ledger_entries: 5,
      ledger_total_cents: 78175,
      receipts: { applied: 5, rejected_domain_conflict: 1 },
      balances: { 'ACCT-1186': 31800, 'ACCT-2290': 38850, 'ACCT-3317': 7525, 'ACCT-4471': 0 },
      last_event_seq: 28,
    },
  };
}

describe('consistency', () => {
  test('a read that agrees with itself and the API passes', () => {
    expect(checkConsole(good())).toEqual([]);
  });

  test.each([
    ['the gate header miscounts', (s) => (s.gateSub = '2 waiting · 1 approved'), /gate header says/],
    ['a balance disagrees with its entries', (s) => (s.balances[1][1] = '$400.00'), /balance/],
    ['a tag shows another amount than its card', (s) => (s.tags[1].amt = '$1,204.00'), /tag A-1042 says \$1,204\.00/],
    ['the story names an action not on screen', (s) => (s.head = 'A-1099 is approved. Restart the worker to post its $9.00 credit.'), /story names A-1099/],
    ['the pending ledger row has the wrong number', (s) => (s.next = ['#0007 Not written. A-1042 is approved and holding.']), /pending row is #0007/],
    ['the drawing says running while the card says killed', (s) => (s.wk.v = 'running'), /callout says running/],
    ['the screen disagrees with GET ledger at the same sequence', (s) => (s.api.ledger_total_cents = 80000), /GET ledger says \$800\.00/],
    ['the log is ahead of the screen', (s) => (s.evSub = 'seq 29 · newest first'), /event log says seq 29/],
    ['a waiting card under $500 offers a decision', (s) => (s.cards[1].amt = '$12.50'), /A-1043 at \$12\.50/],
  ])('fails when %s', (_name, spoil, message) => {
    const s = good();
    spoil(s);
    expect(checkConsole(s).join('\n')).toMatch(message);
  });

  test('before the demo starts, example cards may not offer decisions', () => {
    const s = { ...good(), phase: 'seed', api: null, rows: [], events: [], next: [], balances: [], credited: '$0.00', ledgerSub: 'no sandbox yet · 0 entries', ledgerV: 'last #0000', head: 'x', sub: 'y' };
    s.cards = [{ ...s.cards[1], actions: true }];
    expect(checkConsole(s).join('\n')).toMatch(/example card offers Approve/);
  });

  test('a mismatch counts once it lasts three reads, or lasts to the end; shorter ones are listed as brief', () => {
    const t = tracker();
    t.note('a', ['x']);
    t.note('b', ['x']);
    t.note('c', []);
    t.note('d', ['y']);
    t.note('e', ['y']);
    t.note('f', ['y']);
    t.note('g', ['z']);
    const r = t.done();
    expect(r.problems).toEqual(['d: y', 'g (to the end, 1 reads): z']);
    expect(r.brief).toEqual(['a (2 reads): x']);
  });

  test('every screen needs the three labels and no claim words', () => {
    expect(checkLabels('Demo · fictional client · Synthetic data · Example proposals')).toEqual([]);
    expect(checkLabels('Demo · fictional client · Synthetic data')).toEqual(['the label "Example proposals" is not on the screen']);
    expect(checkLabels('Demo · fictional client Synthetic data Example proposals · a live run').join()).toMatch(/the word "live"/);
    expect(checkLabels('Demo · fictional client Synthetic data Example proposals · verified results').join()).toMatch(/"verified"/);
  });

  const hero = () => ({
    state: 'Killed',
    worker: 'Worker · killed',
    held: '1',
    queue: '1',
    kills: '1',
    ledgerN: '0007',
    ledgerTotal: '$2,471.75',
    tags: [
      { id: 'A-1043', amt: '$612.50', state: 'Waiting' },
      { id: 'A-1042', amt: '$1,240.00', state: 'Approved · held' },
    ],
    plate: 'Illustration · still frame',
    illus: 'Illustration of one example run: start a worker, approve A-1035, approve A-1038, reject A-1041, kill the worker, approve A-1042, restart it. The ledger then reads #0008 and $3,711.75. Your run will differ; the console runs the real service.',
    archEntry: '#0008',
    archAmt: '$1,240.00',
  });

  test("the hero's approval stage, held still, shows what the service gave", () => {
    expect(checkHero(hero(), null, 2)).toEqual([]);
  });

  test.each([
    ['its plate says simulation', (s) => (s.plate = 'Browser simulation · looping'), /not that it is an illustration/],
    ['its label names no run', (s) => (s.illus = 'Illustration of the steps; the console runs the real service.'), /doesn't name its example run/],
    ['a stage shows another count than the service gave', (s) => (s.queue = '2'), /stage approve: the hero shows queue 2; the service gave 1|strip says queue 2/],
    ['the strip shows a total the run never reads', (s) => (s.ledgerTotal = '$2,471.00'), /the example run has \$2,471\.75/],
    ['a tag shows another amount', (s) => (s.tags[1].amt = '$1,204.00'), /A-1042 shows \$1,204\.00/],
    ['the architecture writes another entry', (s) => (s.archEntry = '#0006'), /writes #0006/],
  ])('the hero fails when %s', (_n, spoil, message) => {
    const s = hero();
    spoil(s);
    expect(checkHero(s, null, 2).join('\n')).toMatch(message);
  });
});

describe('axe, overflow, reduced motion, unusual input and Lighthouse', () => {
  test('axe fails on any violation of any impact', () => {
    expect(axeVerdict([{ state: 'home', size: '390x844', violations: [] }]).pass).toBe(true);
    expect(axeVerdict([{ state: 'home', size: '390x844', violations: [{ id: 'region', impact: 'moderate', nodes: ['.x'] }] }]).pass).toBe(false);
  });

  test('overflow fails on sideways scroll, offscreen, cut or overlapping text', () => {
    const ok = { scrollWidth: 320, clientWidth: 320, offscreen: [], cut: [], overlaps: [] };
    expect(overflowVerdict(ok).pass).toBe(true);
    expect(overflowVerdict({ ...ok, scrollWidth: 369 }).pass).toBe(false);
    expect(overflowVerdict({ ...ok, offscreen: ['a.ck-tab "Tests"'] }).pass).toBe(false);
    expect(overflowVerdict({ ...ok, cut: ['x'] }).pass).toBe(false);
    expect(overflowVerdict({ ...ok, overlaps: ['x × y'] }).pass).toBe(false);
  });

  test('reduced motion fails on WebGL, a running animation, or a frame that changes by itself', () => {
    const a = { glContexts: 0, glMachines: 0, running: [], frames: ['f1'], readouts: 'r' };
    expect(reducedVerdict(a, a).pass).toBe(true);
    expect(reducedVerdict(a, { ...a, glContexts: 1 }).pass).toBe(false);
    expect(reducedVerdict(a, { ...a, running: ['blink on lamp'] }).pass).toBe(false);
    expect(reducedVerdict(a, { ...a, frames: ['f2'] }).pass).toBe(false);
    expect(reducedVerdict(a, { ...a, readouts: 'r2' }).pass).toBe(false);
  });

  test('unusual input fails when the words leave the page, markup runs, or the wrong example is picked', () => {
    const base = { errors: [], expectRun: 'R-12', run: 'R-12', expectMatched: true, matched: true, echoed: false, requests: [], allowed: (r) => !r.body?.includes('secret') };
    expect(inputVerdict(base).pass).toBe(true);
    expect(inputVerdict({ ...base, requests: [{ method: 'POST', url: '/x', body: 'secret words' }] }).pass).toBe(false);
    expect(inputVerdict({ ...base, echoed: true }).pass).toBe(false);
    expect(inputVerdict({ ...base, run: 'R-13' }).pass).toBe(false);
    expect(inputVerdict({ ...base, errors: ['TypeError'] }).pass).toBe(false);
  });

  test('Lighthouse gates on each page median, fails with no runs, and lists single misses as notes', () => {
    const run = { page: 'hero', run: 1, performance: 1, lcp: 1400, cls: 0, tbt: 0 };
    expect(lighthouseVerdict([run]).pass).toBe(true);
    expect(lighthouseVerdict([{ ...run, performance: 0.92 }]).pass).toBe(false);
    expect(lighthouseVerdict([{ ...run, tbt: 50 }]).pass).toBe(false);
    expect(lighthouseVerdict([{ ...run, cls: 0.05 }]).pass).toBe(false);
    expect(lighthouseVerdict([{ ...run, lcp: 2600 }]).pass).toBe(false);
    expect(lighthouseVerdict([]).pass).toBe(false);
    // One cold run below target among five: the median holds, so it passes, and the run is still reported.
    const five = [0.91, 1, 0.99, 0.99, 0.99].map((performance, i) => ({ ...run, run: i + 1, performance, tbt: i ? 0 : 385 }));
    const v = lighthouseVerdict(five);
    expect(v.pass).toBe(true);
    expect(v.notes).toEqual(['hero run 1: performance 91', 'hero run 1: TBT 385 ms']);
    // A bad median fails, whichever page it is on.
    const slow = [0.9, 0.9, 1].map((performance, i) => ({ ...run, page: 'console', run: i + 1, performance }));
    expect(lighthouseVerdict([...five, ...slow]).pass).toBe(false);
    expect(lighthouseVerdict([...five, ...slow]).problems).toEqual(['console median of 3: performance 90']);
  });
});
