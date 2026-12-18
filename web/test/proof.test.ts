import { describe, expect, test } from 'vitest';
import { ciLink, PLANNED, readProof, type ProofCase, type ProofFile } from '../src/lib/proof';

/** A made-up proof file for these tests only: no receipt behind it. */
function file(over: (c: ProofCase, i: number) => Partial<ProofCase> = () => ({}), status: ProofFile['status'] = 'from CI receipts'): ProofFile {
  const cases = PLANNED.map((p, i) => {
    const c: ProofCase = { case: p.case, title: p.title, expected: p.expected, runs: 2, passed: 2, failed: 0, status: 'passing in CI', last_run_at: '2026-01-01T00:00:00Z', ci_runs: ['https://github.com/o/r/actions/runs/1'], failures: [] };
    return { ...c, ...over(c, i) };
  });
  const sum = (k: 'runs' | 'passed' | 'failed') => cases.reduce((n, c) => n + c[k], 0);
  return {
    schema: 'approval-gate.proof.v1',
    status,
    receipts: { ci: sum('runs'), not_ci: 0, invalid: 0 },
    totals: { runs: sum('runs'), passed: sum('passed'), failed: sum('failed'), acknowledged_approvals: 7, invariant_violations: 0 },
    cases,
    environments: [{ kernel: '6.8', filesystem: 'ext4', sqlite: '3.50.4', python: '3.12.12', runs: sum('runs') }],
    not_ci: [],
    invalid: [],
  };
}

describe('the proof file', () => {
  test('missing reads as "to be measured", with no results and no problem', () => {
    expect(readProof(null, 404)).toEqual({ status: 'to be measured', file: null, problems: [] });
  });

  test('of another shape reads as "to be measured", and says why', () => {
    const v = readProof({ schema: 'approval-gate.proof.v0' });
    expect(v.status).toBe('to be measured');
    expect(v.problems).toEqual(['the proof file is not an approval-gate.proof.v1 document']);
  });

  test('that says "to be measured" is used as such, with no runs', () => {
    const v = readProof(file(() => ({ runs: 0, passed: 0, failed: 0, status: 'to be measured', ci_runs: [], last_run_at: null }), 'to be measured'));
    expect(v.status).toBe('to be measured');
    expect(v.problems).toEqual([]);
  });

  test('from CI receipts that holds together gives results, failures included', () => {
    const v = readProof(
      file((c) =>
        c.case === 'K3'
          ? { runs: 3, passed: 2, failed: 1, status: 'failing', failures: [{ run_id: '9', finished_at: 'x', ci_url: null, error: 'boom', invariant_violations: 1 }] }
          : {},
      ),
    );
    expect(v.problems).toEqual([]);
    expect(v.status).toBe('from CI receipts');
  });

  test('whose numbers disagree is not used as results, and every disagreement is listed', () => {
    const f = file();
    const r2 = f.cases.find((c) => c.case === 'R2')!;
    r2.failed = 1;
    r2.status = 'failing';
    const v = readProof(f);
    expect(v.status).toBe('to be measured');
    expect(v.problems).toContain('total failed is 0 but the cases add up to 1');
    expect(v.problems).toContain('R2: 2 passed and 1 failed of 2 runs');
    expect(v.problems).toContain('R2: 1 failed runs but 0 listed');
  });

  test('must list the 21 matrix cases in order', () => {
    const f = file();
    f.cases.reverse();
    expect(readProof(f).problems[0]).toMatch(/^the proof file lists cases L5/);
  });

  test('links only GitHub Actions run URLs', () => {
    expect(ciLink('https://github.com/o/r/actions/runs/123')).toBe('https://github.com/o/r/actions/runs/123');
    expect(ciLink('javascript:alert(1)')).toBeNull();
    expect(ciLink('https://example.com/actions/runs/1')).toBeNull();
  });

  test('the matrix has 21 cases: K1–K5, R1–R7, N1–N4, L1–L5', () => {
    expect(PLANNED.map((c) => c.case).join(' ')).toBe('K1 K2 K3 K4 K5 R1 R2 R3 R4 R5 R6 R7 N1 N2 N3 N4 L1 L2 L3 L4 L5');
    expect(PLANNED.find((c) => c.case === 'N1')?.title).toBe('Kill with no running process');
  });
});
