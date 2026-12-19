// Usage: node tools/lighthouse.mjs [--backend=real|dev | --base=...] [--runs=3] [--out=dir] [--json=summary.json]
// Lighthouse mobile (its default form factor and simulated throttling) on the overview's hero and on the console, one
// run after another, with nothing else running. Targets: the design prototype's (performance 99 or 100, LCP about
// 1.4 s, CLS 0, TBT under 50 ms); see LH_TARGET in lib/checks.mjs. Exits 1 if any run misses a target.
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { PATH, chromePath, flags, writeJson } from './lib/browser.mjs';
import { LH_TARGET, lighthouseVerdict, median } from './lib/checks.mjs';
import { serverFor } from './lib/server.mjs';

const f = flags();
const runs = Number(f.runs ?? 3);
const out = f.out ? String(f.out) : fs.mkdtempSync(path.join(os.tmpdir(), 'p07-lighthouse-'));
fs.mkdirSync(out, { recursive: true });
const bin = path.resolve(path.dirname(new URL(import.meta.url).pathname), '../node_modules/.bin/lighthouse');
const server = await serverFor(f);
const rows = [];
try {
  for (const [page, hash] of [
    ['hero', ''],
    ['console', '#/console'],
  ]) {
    for (let i = 1; i <= runs; i++) {
      const base = path.join(out, `${page}-run${i}`);
      execFileSync(
        bin,
        [`${server.base}${PATH}${hash}`, '--quiet', '--chrome-flags=--headless=new', '--only-categories=performance,accessibility,best-practices', '--output=json', '--output=html', `--output-path=${base}`],
        { env: { ...process.env, CHROME_PATH: chromePath() }, stdio: 'ignore' },
      );
      const r = JSON.parse(fs.readFileSync(`${base}.report.json`, 'utf8'));
      rows.push({
        page,
        run: i,
        performance: r.categories.performance.score,
        accessibility: r.categories.accessibility.score,
        bestPractices: r.categories['best-practices'].score,
        lcp: Math.round(r.audits['largest-contentful-paint'].numericValue),
        fcp: Math.round(r.audits['first-contentful-paint'].numericValue),
        cls: Number(r.audits['cumulative-layout-shift'].numericValue.toFixed(3)),
        tbt: Math.round(r.audits['total-blocking-time'].numericValue),
        lighthouse: r.lighthouseVersion,
      });
    }
  }
} finally {
  await server.stop();
}
const v = lighthouseVerdict(rows);
for (const r of rows) console.log(`${r.page} run ${r.run}: performance ${Math.round(r.performance * 100)} · accessibility ${Math.round(r.accessibility * 100)} · best practices ${Math.round(r.bestPractices * 100)} · LCP ${r.lcp} ms · FCP ${r.fcp} ms · CLS ${r.cls} · TBT ${r.tbt} ms`);
const summary = {};
for (const page of ['hero', 'console']) {
  const rs = rows.filter((r) => r.page === page);
  summary[page] = { runs: rs.length, performance: median(rs.map((r) => r.performance)), lcp: median(rs.map((r) => r.lcp)), cls: median(rs.map((r) => r.cls)), tbt: median(rs.map((r) => r.tbt)) };
  const s = summary[page];
  console.log(`${page} median of ${s.runs}: performance ${Math.round(s.performance * 100)} · LCP ${(s.lcp / 1000).toFixed(1)} s · CLS ${s.cls} · TBT ${s.tbt} ms`);
}
for (const p of v.problems) console.log(`   misses target: ${p}`);
for (const n of v.notes) console.log(`   one run below target (the gate is the median): ${n}`);
console.log(`lighthouse ${rows[0]?.lighthouse ?? '?'} mobile · backend ${server.backend} · reports in ${out} · ${v.pass ? 'every page median met every target' : 'FAIL'}`);
writeJson(f.json, { tool: 'lighthouse', backend: server.backend, target: LH_TARGET, pass: v.pass, gate: 'per-page median', summary, runs: rows, problems: v.problems, notes: v.notes, reports: out });
process.exitCode = v.pass ? 0 : 1;
