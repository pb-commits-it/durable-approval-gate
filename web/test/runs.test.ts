import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, test } from 'vitest';
import { matchRun, RUNS } from '../src/lib/runs';
import { parseSeed } from '../src/lib/seed';

const seed = parseSeed(JSON.parse(fs.readFileSync(path.join(import.meta.dirname, '../public/seed/v1/initial.json'), 'utf8')));

describe("the ticket box's five examples", () => {
  test('are exactly the seed’s visitor runs R-12 to R-16, with the seed’s payloads', () => {
    expect(RUNS.map((r) => r.id).sort()).toEqual(seed.visitor_runs.map((r) => r.run_id).sort());
    for (const r of RUNS) {
      const v = seed.visitor_runs.find((x) => x.run_id === r.id)!;
      expect({ ticket: r.ticket, account: r.account, line: r.line, op: r.op, cents: r.cents }, r.id).toEqual({
        ticket: v.ticket_id,
        account: v.account_id,
        line: v.line_id,
        op: v.operation,
        cents: v.amount_cents,
      });
    }
  });

  test('mark as refused only the one whose line the seed already returned', () => {
    const returned = new Set(seed.order_lines.filter((l) => l.returned).map((l) => l.line_id));
    for (const r of RUNS) expect(!!r.refuse, r.id).toBe(r.op === 'return_credit' && returned.has(r.line));
  });

  test('match words to an example, and say when nothing matched', () => {
    expect(matchRun('the hose reel is unopened').run.id).toBe('R-15');
    expect(matchRun('freight billed twice').run.id).toBe('R-13');
    expect(matchRun('zzz qqq')).toEqual({ run: RUNS[0], matched: false });
    expect(matchRun('').matched).toBe(false);
    expect(matchRun('<script>alert(1)</script>').matched).toBe(false);
    expect(matchRun('x'.repeat(10_000)).matched).toBe(false);
  });
});

describe('the static first view', () => {
  test('is the export’s schema with the three labels', () => {
    expect(seed.schema).toBe('approval-gate.seed-view.v1');
    expect(seed.labels).toEqual(['Demo · fictional client', 'Synthetic data', 'Example proposals']);
  });

  test('refuses a document of another shape', () => {
    expect(() => parseSeed({ schema: 'other' })).toThrow();
    expect(() => parseSeed(null)).toThrow();
  });
});
