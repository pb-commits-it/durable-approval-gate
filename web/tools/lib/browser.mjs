// Shared by the evidence tools: flags, the browser, and the page under test.
// The tools drive a page served by the coordinator (`python -m approval_gate.serve ... --web-dir web/dist`) or by the
// development stand-in (`tools/dev_backend.py`). Pass its origin with --base=http://localhost:<port>; the page is at
// <base>/support/durable-approval-gate/. One browser at a time: each tool launches one and closes it before exiting.
import puppeteer from 'puppeteer-core';
import fs from 'node:fs';

export const PATH = '/support/durable-approval-gate/';
export const PROOF_FILE = 'proof/approval-gate.proof.v1.json';

export function flags(argv = process.argv.slice(2)) {
  const out = { _: [] };
  for (const a of argv) {
    if (!a.startsWith('--')) {
      out._.push(a);
      continue;
    }
    const i = a.indexOf('=');
    if (i < 0) out[a.slice(2)] = true;
    else out[a.slice(2, i)] = a.slice(i + 1);
  }
  return out;
}

const CANDIDATES = [
  process.env.CHROME_PATH,
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/usr/bin/google-chrome',
  '/usr/bin/google-chrome-stable',
  '/usr/bin/chromium',
].filter(Boolean);

export function chromePath() {
  const p = CANDIDATES.find((c) => fs.existsSync(c));
  if (!p) throw new Error('no Chrome found; set CHROME_PATH');
  return p;
}

export async function launch() {
  return puppeteer.launch({ executablePath: chromePath(), headless: true, args: ['--hide-scrollbars'] });
}

export function baseUrl(f) {
  const b = f.base ?? process.env.CONSOLE_BASE;
  if (!b) throw new Error('pass --base=http://localhost:<port> (the server under test)');
  return `${String(b).replace(/\/$/, '')}${PATH}`;
}

export const wait = (ms) => new Promise((r) => setTimeout(r, ms));

/** A fresh page with its own cookies (an incognito context), at a size, optionally with reduced motion. */
export async function freshPage(browser, { w = 1440, h = 900, reduced = false } = {}) {
  const ctx = await browser.createBrowserContext();
  const page = await ctx.newPage();
  const mobile = w < 600;
  await page.setViewport({ width: w, height: h, deviceScaleFactor: 1, isMobile: mobile, hasTouch: mobile });
  if (reduced) await page.emulateMediaFeatures([{ name: 'prefers-reduced-motion', value: 'reduce' }]);
  const errors = [];
  const serverErrors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  page.on('console', (m) => {
    // A failed request is reported by its response below, with its URL. The proof file is absent until the CI receipts
    // exist; the proof screen then reads "to be measured", so its 404 is expected.
    if (m.type() === 'error' && !m.text().startsWith('Failed to load resource')) errors.push(m.text());
  });
  page.on('response', (r) => {
    const url = r.url();
    if (r.status() >= 500) serverErrors.push(`${r.status()} ${r.request().method()} ${url.replace(/^https?:\/\/[^/]+/, '')}`);
    else if (r.status() === 404 && !url.endsWith(PROOF_FILE) && !url.includes('/api/')) errors.push(`404 ${url}`);
  });
  return { ctx, page, errors, serverErrors };
}

/** Clicks the first enabled button whose visible text is exactly `text`. Returns whether it found one. */
export function clickText(page, text) {
  return page.evaluate((text) => {
    const b = [...document.querySelectorAll('button')].find(
      (x) => x.textContent.replace(/\s+/g, ' ').trim() === text && !x.disabled && x.getAttribute('aria-disabled') !== 'true' && x.checkVisibility(),
    );
    b?.click();
    return !!b;
  }, text);
}

/** Waits until the console's data-seq stops changing for `quiet` ms (the event stream has caught up). */
export async function settle(page, quiet = 900, timeout = 15000) {
  const t0 = Date.now();
  let last = null;
  let since = Date.now();
  while (Date.now() - t0 < timeout) {
    const now = await page.evaluate(() => {
      const c = document.querySelector('.console');
      return c ? `${c.dataset.phase}:${c.dataset.generation}:${c.dataset.seq}` : null;
    });
    if (now !== last) {
      last = now;
      since = Date.now();
    } else if (Date.now() - since >= quiet) return last;
    await wait(100);
  }
  return last;
}

export async function startDemo(page) {
  await page.waitForSelector('.console');
  if (!(await clickText(page, 'Start the demo'))) throw new Error('no Start the demo button');
  await page.waitForFunction(() => document.querySelector('.console')?.dataset.phase === 'live', { timeout: 15000 });
  await page.waitForFunction(() => Number(document.querySelector('.console')?.dataset.seq) > 0, { timeout: 15000 });
  await settle(page);
}

export function writeJson(path, data) {
  if (path && path !== true) fs.writeFileSync(path, JSON.stringify(data, null, 2) + '\n');
}
