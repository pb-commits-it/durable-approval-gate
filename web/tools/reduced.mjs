// Usage: node tools/reduced.mjs [--backend=real|dev | --base=...] [--json=out.json]
// With prefers-reduced-motion: reduce, at every stop of the visitor walk at 1440x900 and 390x844: the page is poked as
// a visitor would (pointer, key, scroll), and then no WebGL context exists (none was ever created), every drawing is
// the still SVG frame, no CSS animation or transition is running, and nothing changes by itself over 3 s.
import { flags, freshPage, launch, wait, writeJson } from './lib/browser.mjs';
import { reducedVerdict } from './lib/checks.mjs';
import { countGl, motionSnap } from './lib/inpage.mjs';
import { serverFor } from './lib/server.mjs';
import { walk } from './lib/walk.mjs';

const f = flags();
const server = await serverFor(f);
const browser = await launch();
const results = [];
const errors = [];
try {
  for (const [w, h] of [
    [1440, 900],
    [390, 844],
  ]) {
    const { ctx, page, errors: pageErrors } = await freshPage(browser, { w, h, reduced: true });
    await page.evaluateOnNewDocument(countGl);
    await walk(
      page,
      server.base,
      async (state) => {
        await page.mouse.move(w / 2, h / 2);
        await page.keyboard.press('Shift');
        await page.mouse.wheel({ deltaY: 40 });
        await page.mouse.wheel({ deltaY: -40 });
        await wait(300);
        const a = await page.evaluate(motionSnap);
        await wait(3000);
        const b = await page.evaluate(motionSnap);
        results.push({ state, size: `${w}x${h}`, machines: b.machines, glContexts: b.glContexts, ...reducedVerdict(a, b) });
      },
      { reduced: true },
    );
    errors.push(...pageErrors.map((e) => `${w}x${h}: ${e}`));
    await ctx.close();
  }
  // Control, without reduced motion: the counter does see WebGL, and the upgrade waits for an interaction (D11).
  for (const [route, sel] of [
    ['', '.hero'],
    ['#/console', '.console'],
  ]) {
    const { ctx, page } = await freshPage(browser, { w: 1440, h: 900 });
    await page.evaluateOnNewDocument(countGl);
    await page.goto(`${server.base}/support/durable-approval-gate/${route}`, { waitUntil: 'load' });
    await page.waitForSelector(sel);
    await wait(600);
    const before = await page.evaluate(() => window.__gl);
    await page.mouse.move(700, 450);
    await page.mouse.down();
    await page.mouse.up();
    await wait(1500);
    const after = await page.evaluate(() => ({ gl: window.__gl, upgraded: document.querySelectorAll('.machine.is-gl').length }));
    const problems = [];
    if (before) problems.push(`${before} WebGL context(s) before any interaction`);
    if (!after.gl || !after.upgraded) problems.push('no WebGL after an interaction (the counter or the upgrade is broken)');
    results.push({ state: `control without reduced motion: ${route || 'overview'}`, size: '1440x900', machines: after.upgraded, glContexts: after.gl, pass: !problems.length, problems });
    await ctx.close();
  }
} finally {
  await browser.close();
  await server.stop();
}
let bad = 0;
for (const r of results) {
  if (!r.pass) bad++;
  console.log(`${r.pass ? 'PASS' : 'FAIL'} ${r.size} ${r.state} drawings=${r.machines} webgl=${r.glContexts}`);
  for (const p of r.problems) console.log(`   ${p}`);
}
for (const e of errors) console.log(`page error: ${e}`);
const still = results.filter((r) => !r.state.startsWith('control'));
console.log(`reduced motion · backend ${server.backend} · ${still.filter((r) => r.pass).length}/${still.length} states still, ${still.reduce((n, r) => n + r.glContexts, 0)} WebGL contexts · controls ${results.length - still.length - results.filter((r) => r.state.startsWith('control') && !r.pass).length}/${results.length - still.length} pass`);
writeJson(f.json, { tool: 'reduced', backend: server.backend, pass: !bad && !errors.length, results, errors });
process.exitCode = bad || errors.length ? 1 : 0;
