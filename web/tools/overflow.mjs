// Usage: node tools/overflow.mjs [--backend=real|dev | --base=...] [--json=out.json]
// At every stop of the visitor walk, at widths from 320 to 1920: no page-level horizontal overflow, no text past the
// viewport edge, no text cut by an overflow:hidden box, and no visible text overlapping other text. The phone walk
// (390 px) is measured at 320 to 899 px and the wide walk (1440 px) at 900 to 1920 px. Exits 1 on any problem.
import { flags, freshPage, launch, wait, writeJson } from './lib/browser.mjs';
import { overflowVerdict } from './lib/checks.mjs';
import { layoutScan } from './lib/inpage.mjs';
import { serverFor } from './lib/server.mjs';
import { walk } from './lib/walk.mjs';

const f = flags();
const WALKS = [
  { w: 390, h: 844, widths: [320, 360, 390, 414, 600, 768, 899] },
  { w: 1440, h: 900, widths: [900, 1000, 1200, 1280, 1440, 1680, 1920] },
];
const server = await serverFor(f);
const browser = await launch();
const results = [];
const errors = [];
try {
  for (const { w, h, widths } of WALKS) {
    const { ctx, page, errors: pageErrors } = await freshPage(browser, { w, h });
    await walk(page, server.base, async (state) => {
      for (const width of widths) {
        await page.setViewport({ width, height: h, deviceScaleFactor: 1, isMobile: w < 600, hasTouch: w < 600 });
        await wait(250);
        const r = await page.evaluate(layoutScan);
        results.push({ state, width, ...r, ...overflowVerdict(r) });
      }
      await page.setViewport({ width: w, height: h, deviceScaleFactor: 1, isMobile: w < 600, hasTouch: w < 600 });
      await wait(250);
    });
    errors.push(...pageErrors.map((e) => `${w}: ${e}`));
    await ctx.close();
  }
} finally {
  await browser.close();
  await server.stop();
}
const failed = results.filter((r) => !r.pass);
for (const r of results) {
  if (!r.pass) {
    console.log(`FAIL ${r.state} ${r.width}px`);
    for (const p of r.problems) console.log(`   ${p}`);
  }
}
for (const e of errors) console.log(`page error: ${e}`);
const states = new Set(results.map((r) => r.state)).size;
console.log(`overflow · backend ${server.backend} · ${results.length - failed.length}/${results.length} measurements pass (${states} states, widths 320 to 1920)`);
writeJson(f.json, { tool: 'overflow', backend: server.backend, pass: !failed.length && !errors.length, measurements: results.length, failed: failed.length, results: results.map(({ problems, pass, state, width, scrollWidth, clientWidth, textBoxes, underStickyLayer }) => ({ state, width, pass, scrollWidth, clientWidth, textBoxes, underStickyLayer, problems })), errors });
process.exitCode = failed.length || errors.length ? 1 : 0;
