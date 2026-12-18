// Usage: node tools/consistency.mjs [--backend=dev|real | --base=...] [--json=out.json] [--only=console,hero]
// Every number, ID, state and log line on a screen agrees with the others on that screen, and with the API's own
// snapshot (GET api/v1/ledger) whenever that snapshot is at the screen's sequence number. The console is read every
// 250 ms while it is driven down the paths a visitor can take on the backend in use:
//   dev  (the in-process stand-in): start a worker, kill it, approve while it's dead, restart, approve while it runs,
//        reject, tickets that wait, are refused and are approved by policy, kill while idle, reset to generation 2;
//   real (on macOS, worker controls refused): approvals, rejections, tickets, the unavailable controls, and a reset.
// It runs at 1440x900 and 390x844 (where the panels sit behind tabs; each read cycles through them). A mismatch must
// last three reads (about 0.75 s) to count; shorter ones are listed as brief. Every screen also carries the three labels
// and none of the claim words. The overview's illustration is read through a loop and at each stage held still.
//
// Each console run is a new visitor, and every visitor here comes from the same loopback address. The service lets one
// address hold one demo lease at a time, and the first run ends with its generation-2 lease still held, so each console
// run gets a server of its own with fresh state, as a visitor from another address would. With --base there is one
// server, and the second console run's "Start a worker" is refused for that address's lease budget.
import { clickText, flags, freshPage, launch, wait, writeJson } from './lib/browser.mjs';
import { checkConsole, checkHero, checkLabels, tracker } from './lib/checks.mjs';
import { consoleSnap, heroSnap, visibleText } from './lib/inpage.mjs';
import { serverFor } from './lib/server.mjs';
import { consoleSays, decide, workerControls } from './lib/walk.mjs';

const f = flags();
const only = f.only ? String(f.only).split(',') : ['console', 'hero', 'static'];
const options = { backend: 'dev', ...f };
const server = await serverFor(options);
const browser = await launch();
const results = [];
const logOf = new Map(); // each result's server log
const SIZES = [
  [1440, 900],
  [390, 844],
];

async function readConsole(page, tr, label, phone) {
  const tabs = phone ? ['gate', 'ledger', 'events'] : [null];
  const P = [];
  for (const tab of tabs) {
    if (tab) {
      await page.evaluate((t) => document.getElementById(`tab-${t}`)?.click(), tab);
      await wait(30);
    }
    const s = await page.evaluate(consoleSnap);
    P.push(...checkConsole(s).map((p) => (tab ? `[${tab}] ${p}` : p)));
  }
  P.push(...checkLabels(await page.evaluate(visibleText)));
  tr.note(label, P);
  if (phone) await page.evaluate(() => document.getElementById('tab-gate')?.click());
}

/** Reads every 250 ms for `ms`, labelling each read. */
async function watch(page, tr, label, phone, ms = 2000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    await readConsole(page, tr, label, phone);
    await wait(250);
  }
}

const noticeId = (page) => page.evaluate(() => /^(?:Already sent: )?(A-\d+) from your ticket/.exec(document.querySelector('.story-note')?.textContent ?? '')?.[1] ?? null);

/** A ticket link puts the ticket on the console; the visitor then presses "Send it to the gate". */
async function ticket(page, run) {
  await page.evaluate((run) => (location.hash = `#/console?run=${run}&intent=ticket-consistency-${run}-${Date.now().toString(36)}`), run);
  await page.waitForSelector('.ticket-pending');
  await page.evaluate(() => document.getElementById('tab-gate')?.click());
  if (!(await clickText(page, 'Send it to the gate'))) throw new Error(`no Send it to the gate for ${run}`);
  for (let i = 0; i < 40; i++) {
    const id = await noticeId(page);
    if (id) return id;
    await wait(100);
  }
  throw new Error(`ticket ${run} got no answer`);
}

async function consoleRuns(w, h) {
  const own = f.base ? server : await serverFor(options);
  try {
    await consoleRun(own, w, h);
  } finally {
    if (own !== server) await own.stop();
  }
}

async function consoleRun(own, w, h) {
  const phone = w < 600;
  const tr = tracker();
  const { ctx, page, errors, serverErrors } = await freshPage(browser, { w, h });
  const step = async (label, fn, ms) => {
    await fn();
    await watch(page, tr, label, phone, ms);
  };
  await page.goto(`${own.base}/support/durable-approval-gate/#/console`, { waitUntil: 'load' });
  await page.waitForSelector('.console');
  await watch(page, tr, 'seed view', phone, 750);
  await step('start the demo', async () => {
    if (!(await clickText(page, 'Start the demo'))) throw new Error('no Start the demo button');
  }, 3000);
  const controls = await workerControls(page);
  const press = (t) => async () => {
    await page.evaluate(() => document.getElementById('tab-gate')?.click());
    if (!(await clickText(page, t))) throw new Error(`no enabled "${t}" at ${w}x${h}; the console says: ${await consoleSays(page)}`);
  };
  if (controls) {
    await step('start a worker', press('Start a worker'), 4500);
    await step('kill the worker', press('Kill worker'), 2000);
    await step('approve A-1042 while the worker is dead', () => decide(page, 'Approve', 'A-1042'), 2000);
    await step('restart', press('Restart worker'), 4000);
    await step('approve A-1035 while the worker runs', () => decide(page, 'Approve', 'A-1035'), 4000);
    await step('reject A-1041', () => decide(page, 'Reject', 'A-1041'), 1500);
    const t12 = await ticket(page, 'R-12');
    await watch(page, tr, `ticket R-12 (${t12})`, phone, 1500);
    await step(`approve ${t12}`, () => decide(page, 'Approve', t12), 4000);
    await step('ticket R-16 (refused at approval)', () => ticket(page, 'R-16'), 1500);
    await step('ticket R-13 (approved by policy)', () => ticket(page, 'R-13'), 4000);
    await step('kill while idle', press('Kill worker'), 2000);
    const t15 = await ticket(page, 'R-15');
    await step(`approve ${t15} while the worker is dead`, () => decide(page, 'Approve', t15), 2000);
    await step('restart again', press('Restart worker'), 4000);
    await step('reset', () => page.evaluate(() => [...document.querySelectorAll('button')].find((b) => b.textContent.trim() === 'Reset demo')?.click()), 1000);
    await page.waitForFunction(() => document.querySelector('.console')?.dataset.generation === '2', { timeout: 20000 });
    await watch(page, tr, 'generation 2 open', phone, 1500);
    await step('start a worker in generation 2', press('Start a worker'), 4500);
  } else {
    await step('approve A-1035', () => decide(page, 'Approve', 'A-1035'), 1500);
    await step('reject A-1041', () => decide(page, 'Reject', 'A-1041'), 1500);
    await step('approve A-1038', () => decide(page, 'Approve', 'A-1038'), 1500);
    const t12 = await ticket(page, 'R-12');
    await watch(page, tr, `ticket R-12 (${t12})`, phone, 1500);
    await step(`approve ${t12}`, () => decide(page, 'Approve', t12), 1500);
    await step('ticket R-16 (refused at approval)', () => ticket(page, 'R-16'), 1500);
    await step('ticket R-13 (approved by policy, held)', () => ticket(page, 'R-13'), 1500);
    await step('press the unavailable kill', () => page.evaluate(() => document.querySelector('button.estop')?.click()), 1000);
    await step('reset', () => page.evaluate(() => [...document.querySelectorAll('button')].find((b) => b.textContent.trim() === 'Reset demo')?.click()), 6000);
  }
  const r = tr.done();
  results.push({ screen: 'console', size: `${w}x${h}`, backend: own.backend, workerControls: controls, ...r, errors, serverErrors });
  logOf.set(results.at(-1), own.log);
  await ctx.close();
}

async function heroRuns(w, h) {
  const tr = tracker();
  const { ctx, page, errors } = await freshPage(browser, { w, h });
  await page.goto(`${server.base}/support/durable-approval-gate/`, { waitUntil: 'load' });
  await page.waitForSelector('.hero-machine .machine[data-placed]');
  const t0 = Date.now();
  while (Date.now() - t0 < 16500) {
    const s = await page.evaluate(heroSnap);
    tr.note(`loop, stage ${s.beat + 1}`, [...checkHero(s, null), ...checkLabels(await page.evaluate(visibleText))]);
    await wait(250);
  }
  const beats = await page.$$eval('.beat-btn', (b) => b.length);
  for (let i = 0; i < beats; i++) {
    await page.evaluate((i) => {
      const pause = document.querySelector('.beat-pause');
      if (pause && pause.getAttribute('aria-pressed') !== 'true') pause.click();
      document.querySelectorAll('.beat-btn')[i].click();
    }, i);
    // Held still, each stage shows exactly the readouts the service gave for it (src/lib/hero-path.json).
    for (let k = 0; k < 4; k++) {
      await wait(250);
      const s = await page.evaluate(heroSnap);
      tr.note(`stage ${i + 1} held`, checkHero(s, null, i));
    }
  }
  results.push({ screen: 'hero', size: `${w}x${h}`, backend: server.backend, ...tr.done(), errors, serverErrors: [] });
  logOf.set(results.at(-1), server.log);
  await ctx.close();
}

async function staticRuns() {
  const tr = tracker();
  const { ctx, page, errors } = await freshPage(browser, {});
  await page.goto(`${server.base}/support/durable-approval-gate/#/proof`, { waitUntil: 'load' });
  await page.waitForSelector('.proof');
  await wait(600);
  const P = checkLabels(await page.evaluate(visibleText));
  const pr = await page.evaluate(() => ({
    status: document.querySelector('.proof')?.dataset.proofStatus,
    rows: document.querySelectorAll('.report-table tbody tr').length,
    statusText: document.querySelector('.title-block dd:not(.mono)')?.textContent ?? '',
    results: document.querySelectorAll('[data-k="CI runs"]').length,
  }));
  if (pr.rows !== 21) P.push(`the proof page lists ${pr.rows} cases; the matrix has 21`);
  if (pr.status === 'to be measured' && (pr.results || pr.statusText !== 'Not run')) P.push(`proof says "${pr.statusText}" with ${pr.results} result cells while to be measured`);
  for (let k = 0; k < 3; k++) tr.note('proof', P);
  results.push({ screen: 'proof', size: '1440x900', backend: server.backend, ...tr.done(), errors, serverErrors: [] });
  logOf.set(results.at(-1), server.log);
  await ctx.close();
}

try {
  for (const [w, h] of SIZES) {
    if (only.includes('console')) await consoleRuns(w, h);
    if (only.includes('hero')) await heroRuns(w, h);
  }
  if (only.includes('static')) await staticRuns();
} finally {
  await browser.close();
  await server.stop();
}

let bad = 0;
for (const r of results) {
  const fail = r.problems.length || r.errors.length;
  if (fail) bad++;
  console.log(`${fail ? 'FAIL' : 'PASS'} ${r.screen} ${r.size} backend=${r.backend} reads=${r.reads} mismatches=${r.problems.length} brief=${r.brief.length}${r.workerControls != null ? ` workerControls=${r.workerControls}` : ''}`);
  for (const p of r.problems) console.log(`   ${p}`);
  for (const p of r.brief) console.log(`   brief: ${p}`);
  for (const e of r.errors) console.log(`   page error: ${e}`);
  // A server error the console survived is the API's to fix, not a screen mismatch; it is listed, never hidden.
  for (const e of r.serverErrors) console.log(`   server error (the console kept a consistent screen): ${e}`);
}
// A run's own server log is shown when that run had an error; runs that shared a server share its log.
const logs = [...new Set(results.filter((r) => r.errors.length || r.serverErrors.length).map((r) => logOf.get(r)))].map((l) => l.join(''));
for (const l of logs) console.log(`server log (last 40 lines):\n${l.split('\n').slice(-40).join('\n')}`);
const reads = results.reduce((n, r) => n + r.reads, 0);
console.log(`consistency · backend ${server.backend} · ${results.length} runs · ${reads} reads · ${results.reduce((n, r) => n + r.problems.length, 0)} mismatches`);
writeJson(f.json, {
  tool: 'consistency',
  backend: server.backend,
  pass: bad === 0,
  reads,
  serverErrors: results.flatMap((r) => r.serverErrors),
  serverLog: logs.length ? logs.join('\n') : null,
  results,
});
process.exitCode = bad ? 1 : 0;
