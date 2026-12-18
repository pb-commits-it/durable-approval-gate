// Usage: node tools/inputs.mjs [--backend=real|dev | --base=...] [--json=out.json]
// Unusual input in every input box. The overview's ticket box is the only text input: each case is typed as a visitor
// would, at 1440x900 and 390x844. It must pick the expected example, say when nothing matched, keep to 280 characters,
// never reach the page as markup, raise no page error or dialog, and send nothing: "Show example" makes no request at
// all. Taking an example to the gate sends only {client_request_id, run_id, step} for that example, never the words.
// The console's ?run= and ?intent= link parameters are fed unknown and hostile values the same way.
import { PATH, clickText, flags, freshPage, launch, wait, writeJson } from './lib/browser.mjs';
import { inputVerdict } from './lib/checks.mjs';
import { serverFor } from './lib/server.mjs';

const f = flags();
// [name, text, expected example, "no example matched" shown]
const TICKETS = [
  ['empty (the placeholder example)', '', 'R-12', false],
  ['whitespace only', '   \n  \n ', 'R-12', true],
  ['unrelated words', 'hello there', 'R-12', true],
  ['order number with its prefix', '88-4901', 'R-15', false],
  ['plain request', 'Freight was billed twice', 'R-13', false],
  ['capitals and hyphens', 'the V-BELTS are the wrong size', 'R-14', false],
  ['refused at approval', 'seal kit 88-4777', 'R-16', false],
  ['markup and script', '<img src=x onerror="window.__x=1"><script>window.__y=1</script><b>bold</b>', 'R-12', true],
  ['other scripts and emoji', '退货 😀 שלום café', 'R-12', true],
  ['odd numbers', '-500 $1e9 500,000.00 0.00', 'R-12', true],
  ['query-like text', "Robert'); DROP TABLE actions; --", 'R-12', true],
  ['one long word', 'x'.repeat(400), 'R-12', true],
];
const MARKER = 'wordsmarkerwords'; // typed with every case, so any request carrying the visitor's words is caught

const server = await serverFor(f);
const browser = await launch();
const results = [];

const isSeedOrAsset = (r) => r.method === 'GET' && !r.url.includes('/api/') && !r.url.startsWith('/session/');

try {
  for (const [w, h] of [
    [1440, 900],
    [390, 844],
  ]) {
    // One visitor per size: each case reloads the page, and Start the demo rejoins the same session and sandbox (the
    // service mints at most 10 sessions per address per hour).
    const { ctx, page, errors: allErrors } = await freshPage(browser, { w, h });
    page.on('dialog', async (d) => {
      allErrors.push(`dialog: ${d.message()}`);
      await d.dismiss();
    });
    const requests = [];
    page.on('request', (r) => requests.push({ method: r.method(), url: r.url().replace(/^https?:\/\/[^/]+/, ''), body: r.postData() ?? null }));
    for (const [name, text, expect, unmatched] of TICKETS) {
      allErrors.splice(0);
      const errors = allErrors;
      await page.goto(`${server.base}${PATH}`, { waitUntil: 'load' });
      await page.waitForSelector('#ticket-text');
      await wait(400);
      requests.splice(0);
      const typed = text ? `${text} ${MARKER}` : '';
      await page.click('#ticket-text');
      // Typed key by key, past the box's 280-character limit for the long case, as a visitor would.
      if (typed) await page.keyboard.type(text.length > 280 ? text : typed, { delay: 0 });
      await page.click('.ticket-row button[type=submit]');
      await page.waitForSelector('.proposal', { timeout: 10000 });
      const r = await page.evaluate(() => ({
        run: /Example run (R-\d+)/.exec(document.querySelector('#pb-h')?.textContent ?? '')?.[1] ?? null,
        matched: ![...document.querySelectorAll('.playback-meta')].some((p) => /No example matched/.test(p.textContent)),
        length: document.getElementById('ticket-text').value.length,
        echoed: !!(window.__x || window.__y || document.querySelector('.playback b, .playback img, .playback script')),
        sideways: document.documentElement.scrollWidth > document.documentElement.clientWidth,
      }));
      const showRequests = requests.splice(0);
      // Take it to the gate: the console opens with the ticket; nothing is sent before Start the demo.
      await page.click('.proposal a.btn');
      await page.waitForSelector('.ticket-pending');
      await wait(300);
      const beforeStart = requests.splice(0);
      if (!(await clickText(page, 'Start the demo'))) errors.push('no Start the demo button');
      await page.waitForFunction(() => document.querySelector('.console')?.dataset.phase === 'live', { timeout: 15000 });
      await page.waitForFunction(() => /from your ticket/.test(document.querySelector('.story-note')?.textContent ?? ''), { timeout: 10000 }).catch(() => errors.push('the ticket was not sent after Start the demo'));
      const afterStart = requests.splice(0);
      const posts = afterStart.filter((x) => x.method === 'POST' && x.url.endsWith('/api/v1/actions'));
      const P = inputVerdict({
        errors,
        expectRun: expect,
        run: r.run,
        expectMatched: !unmatched,
        matched: r.matched,
        echoed: r.echoed,
        requests: [...showRequests, ...beforeStart, ...afterStart],
        allowed: (q) =>
          !(q.body ?? '').includes(MARKER) &&
          !q.url.includes(MARKER) &&
          (isSeedOrAsset(q) ||
            (q.method === 'GET' && q.url.includes('/api/v1/')) ||
            (q.method === 'POST' && (q.url === '/session/' || q.url.endsWith('/api/v1/sandbox'))) ||
            (q.method === 'POST' && q.url.endsWith('/api/v1/actions') && /^\{"client_request_id":"ticket-[0-9a-f]{18}","run_id":"R-1[2-6]","step":1\}$/.test(q.body ?? ''))),
      }).problems;
      if (showRequests.length) P.push(`Show example sent ${showRequests.length} request(s)`);
      if (beforeStart.some((q) => q.method === 'POST')) P.push('a POST went out before Start the demo');
      if (posts.length !== 1) P.push(`${posts.length} proposals sent for one click`);
      else if (!posts[0].body.includes(`"run_id":"${expect}"`)) P.push(`sent ${posts[0].body}, expected run ${expect}`);
      if (r.length > 280) P.push(`the box holds ${r.length} characters`);
      if (r.sideways) P.push('the page scrolls sideways');
      results.push({ where: 'ticket box', size: `${w}x${h}`, name, problems: P });
    }
    await ctx.close();
  }

  // The console's link parameters, with a sandbox already open. A link may only put a ticket on the console: nothing is
  // sent until the visitor presses "Send it to the gate", whatever the link says.
  const LINKS = [
    ['unknown example', '?run=R-99', false],
    ['empty value', '?run=', false],
    ['markup', `?run=${encodeURIComponent('<img src=x onerror=window.__z=1>')}`, false],
    ['very long', `?run=${'R'.repeat(5000)}`, false],
    ['repeated, first wins', '?run=R-15&run=R-13', true],
    ['a link with a well-formed request id, not from a click', '?run=R-13&intent=ticket-0123456789abcdef01', true],
    ['the same link opened again', '?run=R-13&intent=ticket-0123456789abcdef01', true],
    ['hostile intent replaced by a fresh one', `?run=R-13&intent=${encodeURIComponent('"};alert(1)//')}`, true],
    ['intent too short replaced', '?run=R-14&intent=abc', true],
    ['unknown screen', null, false],
  ];
  const { ctx, page, errors } = await freshPage(browser, { w: 1440, h: 900 });
  page.on('dialog', async (d) => {
    errors.push(`dialog: ${d.message()}`);
    await d.dismiss();
  });
  await page.goto(`${server.base}${PATH}#/console`, { waitUntil: 'load' });
  await page.waitForSelector('.console');
  if (!(await clickText(page, 'Start the demo'))) errors.push('no Start the demo button');
  await page.waitForFunction(() => document.querySelector('.console')?.dataset.phase === 'live', { timeout: 15000 });
  // "Start the demo" says its own note after its first reads, which can come well after the console turns live; a link
  // opened before then would have its note replaced, so the links wait for the start to finish.
  await page.waitForFunction(() => /^Sandbox \S+ created with generation \d+\.$/.test(document.querySelector('.story-note')?.textContent ?? ''), { timeout: 15000 });
  await wait(800);
  const requests = [];
  page.on('request', (r) => requests.push({ method: r.method(), url: r.url().replace(/^https?:\/\/[^/]+/, ''), body: r.postData() ?? null }));
  for (const [name, q, sends] of LINKS) {
    // `sends`: whether the link puts a ticket on the console, to be sent by one click.
    requests.splice(0);
    const before = errors.length;
    await page.evaluate((hash) => (location.hash = hash), q == null ? '#/nowhere?run=R-12' : `#/console${q}`);
    await wait(1200);
    const r = await page.evaluate(() => ({ hash: location.hash, main: !!document.querySelector('main'), z: !!window.__z, notice: document.querySelector('.story-note')?.textContent ?? '' }));
    const P = errors.slice(before);
    const unasked = requests.filter((x) => x.method === 'POST');
    if (unasked.length) P.push(`sent without a click: ${unasked.map((x) => `${x.url} ${x.body}`).join(', ')}`);
    const staged = await page.evaluate(() => !!document.querySelector('.ticket-pending'));
    if (staged !== sends) P.push(staged ? 'a ticket was put on the console' : 'the ticket was not put on the console');
    if (staged) {
      requests.splice(0);
      if (!(await clickText(page, 'Send it to the gate'))) P.push('no Send it to the gate button');
      await page.waitForFunction(() => !document.querySelector('.ticket-pending'), { timeout: 8000 }).catch(() => P.push('the ticket stayed after sending'));
    }
    const posts = requests.filter((x) => x.method === 'POST');
    if (staged && posts.length !== 1) P.push(`${posts.length} proposals sent for one click`);
    for (const p of posts) if (!/^\{"client_request_id":"(ticket-[0-9a-f]{18})","run_id":"R-1[2-6]","step":1\}$/.test(p.body ?? '')) P.push(`sent ${p.body}`);
    if (name === 'repeated, first wins' && posts[0] && !posts[0].body.includes('"run_id":"R-15"')) P.push(`sent ${posts[0].body}`);
    if (r.z) P.push('markup from the link ran');
    if (!r.main) P.push('the page lost its main content');
    if (q != null && r.hash.includes('run=')) P.push(`the address keeps ${r.hash}`);
    if (name === 'unknown example' && !/No example run is called R-99/.test(r.notice)) P.push(`notice says "${r.notice}"`);
    results.push({ where: 'console link', size: '1440x900', name, problems: P });
  }
  await ctx.close();
} finally {
  await browser.close();
  await server.stop();
}

let bad = 0;
for (const r of results) {
  if (r.problems.length) bad++;
  console.log(`${r.problems.length ? 'FAIL' : 'PASS'} ${r.where} ${r.size} ${r.name}`);
  for (const p of r.problems) console.log(`   ${p}`);
}
console.log(`unusual input · backend ${server.backend} · ${results.length - bad}/${results.length} cases pass`);
writeJson(f.json, { tool: 'inputs', backend: server.backend, pass: bad === 0, cases: results.length, failed: bad, results });
process.exitCode = bad ? 1 : 0;
