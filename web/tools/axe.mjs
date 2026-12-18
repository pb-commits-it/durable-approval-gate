// Usage: node tools/axe.mjs [--backend=real|dev | --base=http://localhost:<port>] [--reduced] [--json=out.json]
// axe-core (WCAG 2.0, 2.1 and 2.2 A and AA rules, plus best practice) on every screen and every console state of the
// visitor walk (tools/lib/walk.mjs), at 1440x900 and 390x844. Exits 1 on any violation of any impact.
import fs from 'node:fs';
import { createRequire } from 'node:module';
import { flags, freshPage, launch, writeJson } from './lib/browser.mjs';
import { axeVerdict } from './lib/checks.mjs';
import { serverFor } from './lib/server.mjs';
import { walk } from './lib/walk.mjs';

const require = createRequire(import.meta.url);
const AXE = fs.readFileSync(require.resolve('axe-core/axe.min.js'), 'utf8');
const AXE_VERSION = require('axe-core/package.json').version;
const f = flags();
const reduced = !!f.reduced;
const server = await serverFor(f);
const browser = await launch();
const states = [];
const errors = [];
try {
  for (const [w, h] of [
    [1440, 900],
    [390, 844],
  ]) {
    const { ctx, page, errors: pageErrors } = await freshPage(browser, { w, h, reduced });
    await walk(
      page,
      server.base,
      async (state) => {
        await page.evaluate(AXE);
        const r = await page.evaluate(() =>
          window.axe.run(document, { runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'] }, resultTypes: ['violations'] }),
        );
        states.push({
          state,
          size: `${w}x${h}`,
          violations: r.violations.map((v) => ({ id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.map((n) => n.target.join(' ')).slice(0, 5) })),
        });
      },
      { reduced },
    );
    errors.push(...pageErrors.map((e) => `${w}x${h}: ${e}`));
    await ctx.close();
  }
} finally {
  await browser.close();
  await server.stop();
}
const v = axeVerdict(states);
for (const s of states) console.log(`${s.violations.length ? 'FAIL' : 'PASS'} ${s.size} ${s.state}${s.violations.map((x) => ` ${x.impact}:${x.id} ${x.nodes.join(', ')}`).join('')}`);
for (const e of errors) console.log(`page error: ${e}`);
console.log(`axe-core ${AXE_VERSION} · backend ${server.backend}${reduced ? ' · reduced motion' : ''} · ${v.states} states · ${v.violations} violations ${JSON.stringify(v.byImpact)}`);
writeJson(f.json, { tool: 'axe', axe: AXE_VERSION, backend: server.backend, reduced, ...v, states, errors });
process.exitCode = v.pass && !errors.length ? 0 : 1;
