// A visitor's walk through every screen and console state, calling onState(name) at each stop. axe, the overflow
// scan and the reduced-motion check all take the same walk. One page (one visitor session) per walk: the service mints
// at most 10 sessions per address per hour, so the walk moves along one path instead of starting over at each state.
import { PATH, clickText, wait } from './browser.mjs';

const seqOf = (page) => page.evaluate(() => Number(document.querySelector('.console')?.dataset.seq ?? -1));

/** After an action that commits events: waits for the sequence number to move, then for it to stay still. */
export async function afterEvents(page, before, { quiet = 700, timeout = 10000 } = {}) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout && (await seqOf(page)) <= before) await wait(50);
  let last = await seqOf(page);
  let since = Date.now();
  while (Date.now() - t0 < timeout) {
    await wait(100);
    const now = await seqOf(page);
    if (now !== last) {
      last = now;
      since = Date.now();
    } else if (Date.now() - since >= quiet) break;
  }
  return last;
}

/** What the console tells the visitor: its latest note and why each worker control is or isn't available. */
export const consoleSays = (page) =>
  page.evaluate(() =>
    [document.querySelector('.story-note'), ...document.querySelectorAll('.ctl-why')]
      .map((e) => e?.textContent?.trim())
      .filter(Boolean)
      .join(' | '),
  );

export async function press(page, text) {
  const before = await seqOf(page);
  if (!(await clickText(page, text))) throw new Error(`no enabled "${text}" button; the console says: ${await consoleSays(page)}`);
  return before;
}

/** Approve or reject one action from its card at the gate (on phones, the gate tab is shown first). */
export async function decide(page, verb, id) {
  await page.evaluate(() => document.getElementById('tab-gate')?.click());
  await wait(150);
  const before = await seqOf(page);
  // A card appears once its proposal's event has arrived, which can be just after the proposal's response.
  await page.waitForSelector(`#tag-${id} button[aria-label^="${verb} ${id}"]`, { timeout: 8000 }).catch(() => {});
  const ok = await page.evaluate(
    (verb, id) => {
      const b = document.querySelector(`#tag-${id} button[aria-label^="${verb} ${id}"]`);
      b?.click();
      return !!b;
    },
    verb,
    id,
  );
  if (!ok) throw new Error(`no ${verb} button for ${id}`);
  await afterEvents(page, before);
}

export const workerControls = (page) =>
  page.evaluate(() => {
    const b = [...document.querySelectorAll('button.start')].find((x) => /Start a worker|Restart worker/.test(x.textContent ?? ''));
    return !!b && b.getAttribute('aria-disabled') !== 'true';
  });

async function openAll(page) {
  await page.evaluate(() => document.querySelectorAll('details').forEach((d) => (d.open = true)));
  await wait(250);
}

export async function walk(page, base, onState, { reduced = false } = {}) {
  const url = `${base}${PATH}`;
  const go = async (hash) => {
    await page.evaluate((h) => (location.hash = h), hash);
    await wait(500);
  };
  await page.goto(url, { waitUntil: 'load' });
  await page.waitForSelector('main .hero');
  await wait(900);
  await onState('home');

  await page.click('.chip');
  await page.click('.ticket-row button[type=submit]');
  await page.waitForSelector('.proposal', { timeout: 8000 });
  await wait(reduced ? 200 : 500);
  await onState('home-ticket');

  await page.evaluate(() => (document.querySelectorAll('.arch-step')[3] ?? document.querySelector('.arch'))?.scrollIntoView({ block: 'center' }));
  await wait(700);
  await onState('home-architecture');
  await openAll(page);
  await onState('home-open');
  await page.evaluate(() => scrollTo(0, 0));

  await go('#/proof');
  await page.waitForSelector('.proof');
  await onState('proof');
  await openAll(page);
  await onState('proof-open');

  await go('#/console');
  await page.waitForSelector('.console');
  await onState('console-seed');

  if (!(await clickText(page, 'Start the demo'))) throw new Error('no Start the demo button');
  await page.waitForFunction(() => document.querySelector('.console')?.dataset.phase === 'live', { timeout: 15000 });
  await afterEvents(page, 0);
  await onState('console-live');
  await openAll(page);
  await onState('console-open');
  for (const tab of ['ledger', 'events']) {
    const found = await page.evaluate((t) => {
      const b = document.getElementById(`tab-${t}`);
      b?.click();
      return !!b;
    }, tab);
    if (found) {
      await wait(250);
      await onState(`console-${tab}-tab`);
    }
  }

  await decide(page, 'Approve', 'A-1035');
  await onState('console-approved');
  await decide(page, 'Reject', 'A-1041');
  await onState('console-rejected');

  if (await workerControls(page)) {
    await afterEvents(page, await press(page, 'Start a worker'));
    await onState('console-worker-running');
    await afterEvents(page, await press(page, 'Kill worker'));
    await onState('console-killed');
    await decide(page, 'Approve', 'A-1042');
    await onState('console-held');
    await afterEvents(page, await press(page, 'Restart worker'));
    await onState('console-restarted');
  } else {
    await page.evaluate(() => document.querySelector('button.estop')?.click());
    await wait(300);
    await onState('console-controls-unavailable');
  }

  // A link only puts the ticket on the console; the visitor sends it.
  await go(`#/console?run=R-12&intent=ticket-walk-${Date.now().toString(36)}`);
  await page.waitForSelector('.ticket-pending');
  await onState('console-ticket-staged');
  const before = await press(page, 'Send it to the gate');
  await afterEvents(page, before);
  await onState('console-ticket');

  await page.evaluate(() => [...document.querySelectorAll('button')].find((b) => b.textContent.trim() === 'Reset demo')?.click());
  await wait(3500);
  await onState('console-after-reset');
}
