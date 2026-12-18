/**
 * The proof screen's data: `proof/approval-gate.proof.v1.json`, written from the kill-test receipts by the proof tool
 * at build time (the slice 7 build step; this code only reads it). Every result number on the proof screen
 * comes from this file. A missing or unreadable file reads as "to be measured", so the page then shows no results.
 */

export type Expected = 'settled' | 'refused' | 'incomplete';
export type CaseStatus = 'to be measured' | 'failing' | 'passing in CI';

export interface ProofFailure {
  run_id: string;
  finished_at: string;
  ci_url: string | null;
  error: string | null;
  invariant_violations: number;
}

export interface ProofCase {
  case: string;
  title: string;
  expected: Expected;
  runs: number;
  passed: number;
  failed: number;
  status: CaseStatus;
  last_run_at: string | null;
  ci_runs: string[];
  /** The `main` commits the counted runs came from (written by tools.proof; older files may not have it). */
  commits?: string[];
  failures: ProofFailure[];
}

export interface ProofEnvironment {
  kernel: string;
  filesystem: string;
  sqlite: string;
  python: string;
  runs: number;
}

export interface ProofFile {
  schema: 'approval-gate.proof.v1';
  status: 'to be measured' | 'from CI receipts';
  /** Which receipts count, in words, e.g. "push runs on main" (written by tools.proof). */
  counted_from?: string;
  receipts: { ci: number; not_ci: number; invalid: number };
  totals: { runs: number; passed: number; failed: number; acknowledged_approvals: number; invariant_violations: number };
  cases: ProofCase[];
  environments: ProofEnvironment[];
  not_ci: unknown[];
  invalid: unknown[];
}

export const PROOF_PATH = 'proof/approval-gate.proof.v1.json';

/** The 21 cases of the kill-test matrix (tests/killtest/test_matrix.py), in the order the proof file lists them. */
export const PLANNED: { case: string; title: string; expected: Expected; group: 'kill' | 'race' | 'negative' | 'lifecycle' }[] = [
  { case: 'K1', title: 'Kill while the action is Waiting', expected: 'settled', group: 'kill' },
  { case: 'K2', title: 'Kill just after the approval commit', expected: 'settled', group: 'kill' },
  { case: 'K3', title: 'Kill at apply.before_commit', expected: 'settled', group: 'kill' },
  { case: 'K4', title: 'Kill at apply.after_commit, before the response', expected: 'settled', group: 'kill' },
  { case: 'K5', title: 'Full coordinator restart, same database and generation', expected: 'settled', group: 'kill' },
  { case: 'R1', title: 'Two workers apply one action', expected: 'settled', group: 'race' },
  { case: 'R2', title: 'Double-click approve', expected: 'settled', group: 'race' },
  { case: 'R3', title: 'Approve against reset on the old generation', expected: 'settled', group: 'race' },
  { case: 'R4', title: 'Duplicate return reservation', expected: 'refused', group: 'race' },
  { case: 'R5', title: 'Credit over refundable capacity', expected: 'refused', group: 'race' },
  { case: 'R6', title: 'Seeded pre-existing conflict', expected: 'settled', group: 'race' },
  { case: 'R7', title: 'Worker killed, visitor gone past expiry, closed and drained', expected: 'settled', group: 'race' },
  { case: 'N1', title: 'Kill with no running process', expected: 'incomplete', group: 'negative' },
  { case: 'N2', title: 'Exit not observed', expected: 'incomplete', group: 'negative' },
  { case: 'N3', title: 'pidfd unavailable', expected: 'refused', group: 'negative' },
  { case: 'N4', title: 'Lease expired mid-demo', expected: 'incomplete', group: 'negative' },
  { case: 'L1', title: 'Children and descriptors across kills and restarts', expected: 'settled', group: 'lifecycle' },
  { case: 'L2', title: 'Workers inherit no SQLite descriptors', expected: 'settled', group: 'lifecycle' },
  { case: 'L3', title: 'Recovery slots stay available while demo slots are full', expected: 'settled', group: 'lifecycle' },
  { case: 'L4', title: 'One wedged sandbox while another completes', expected: 'settled', group: 'lifecycle' },
  { case: 'L5', title: 'Long reader, then a completed post-drain TRUNCATE', expected: 'settled', group: 'lifecycle' },
];

export interface ProofView {
  /** "from CI receipts" only when the file says so and holds together; otherwise "to be measured". */
  status: 'to be measured' | 'from CI receipts';
  file: ProofFile | null;
  /** Why the file was not used, or where its numbers disagree. Shown on the page, never hidden. */
  problems: string[];
}

const isNum = (v: unknown) => typeof v === 'number' && Number.isInteger(v) && v >= 0;
const isSha = (v: unknown) => typeof v === 'string' && /^[0-9a-f]{40}$/.test(v);
const sum = (cs: ProofCase[], k: 'runs' | 'passed' | 'failed') => cs.reduce((n, c) => n + c[k], 0);

/** Reads the proof file. Anything it can't accept whole reads as "to be measured", with the reason. */
export function readProof(raw: unknown, httpStatus = 200): ProofView {
  if (httpStatus === 404) return { status: 'to be measured', file: null, problems: [] };
  if (httpStatus !== 200) return { status: 'to be measured', file: null, problems: [`the proof file answered ${httpStatus}`] };
  const f = raw as ProofFile;
  const shapeOk =
    !!f &&
    f.schema === 'approval-gate.proof.v1' &&
    (f.status === 'to be measured' || f.status === 'from CI receipts') &&
    !!f.totals &&
    ['runs', 'passed', 'failed', 'acknowledged_approvals', 'invariant_violations'].every((k) => isNum((f.totals as unknown as Record<string, unknown>)[k])) &&
    !!f.receipts &&
    ['ci', 'not_ci', 'invalid'].every((k) => isNum((f.receipts as unknown as Record<string, unknown>)[k])) &&
    Array.isArray(f.cases) &&
    (f.counted_from === undefined || typeof f.counted_from === 'string') &&
    f.cases.every(
      (c) =>
        typeof c.case === 'string' &&
        isNum(c.runs) &&
        isNum(c.passed) &&
        isNum(c.failed) &&
        Array.isArray(c.failures) &&
        Array.isArray(c.ci_runs) &&
        (c.commits === undefined || (Array.isArray(c.commits) && c.commits.every(isSha))),
    ) &&
    Array.isArray(f.environments);
  if (!shapeOk) return { status: 'to be measured', file: null, problems: ['the proof file is not an approval-gate.proof.v1 document'] };
  const problems: string[] = [];
  const ids = f.cases.map((c) => c.case);
  const want = PLANNED.map((c) => c.case);
  if (ids.join() !== want.join()) problems.push(`the proof file lists cases ${ids.join(', ')}; the matrix has ${want.join(', ')}`);
  for (const k of ['runs', 'passed', 'failed'] as const) {
    if (sum(f.cases, k) !== f.totals[k]) problems.push(`total ${k} is ${f.totals[k]} but the cases add up to ${sum(f.cases, k)}`);
  }
  for (const c of f.cases) {
    if (c.passed + c.failed !== c.runs) problems.push(`${c.case}: ${c.passed} passed and ${c.failed} failed of ${c.runs} runs`);
    if (c.failures.length !== c.failed) problems.push(`${c.case}: ${c.failed} failed runs but ${c.failures.length} listed`);
    const st: CaseStatus = c.runs === 0 ? 'to be measured' : c.failed > 0 ? 'failing' : 'passing in CI';
    if (c.status !== st) problems.push(`${c.case} says "${c.status}" with ${c.runs} runs and ${c.failed} failed`);
  }
  if (f.receipts.ci !== f.totals.runs) problems.push(`${f.receipts.ci} CI receipts for ${f.totals.runs} runs`);
  if (f.status === 'from CI receipts' && f.totals.runs === 0) problems.push('the file says "from CI receipts" but holds no runs');
  if (f.status === 'to be measured' && f.totals.runs > 0) problems.push('the file says "to be measured" but holds runs');
  const status = f.status === 'from CI receipts' && !problems.length ? 'from CI receipts' : 'to be measured';
  return { status, file: f, problems };
}

export async function loadProof(base: string): Promise<ProofView> {
  try {
    const r = await fetch(`${base}${PROOF_PATH}`, { cache: 'no-store' });
    if (r.status !== 200) return readProof(null, r.status);
    return readProof(await r.json());
  } catch {
    return { status: 'to be measured', file: null, problems: ['the proof file could not be read'] };
  }
}

/** Only CI run links on GitHub Actions are shown as links. */
export function ciLink(url: string | null | undefined): string | null {
  return url && /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/actions\/runs\/\d+(\/[\w/-]*)?$/.test(url) ? url : null;
}

/** The words the proof screen shows about the results. Every number comes from the proof file; nothing is typed in. */
export interface ProofWords {
  lead: string;
  status: string;
  /** The receipts line, only when there are counted results. */
  receipts: string | null;
  /** The commits and CI runs the counted results came from, only when there are counted results. */
  source: { countedFrom: string; commits: string[]; ciRuns: string[] } | null;
}

export const NO_RESULTS = 'No counted results yet: results come from the receipts of push runs on main.';

const uniq = (xs: string[]) => [...new Set(xs)].sort();

export function describeProof(view: ProofView): ProofWords {
  const f = view.status === 'from CI receipts' ? view.file : null;
  if (!f) {
    return {
      lead: "The console runs the approval gate's service. These crash tests need Linux pidfds, so they run only in Linux CI.",
      status: 'No counted results yet',
      receipts: null,
      source: null,
    };
  }
  const t = f.totals;
  const countedFrom = f.counted_from ?? 'CI runs';
  const ciRuns = uniq(f.cases.flatMap((c) => c.ci_runs));
  return {
    lead: `Every number below is computed from the kill-test receipts of ${countedFrom}, by the proof tool. Failed runs are listed, not hidden.`,
    status: `${t.passed} of ${t.runs} case runs passed, ${t.failed} failed, from ${ciRuns.length} CI ${ciRuns.length === 1 ? 'run' : 'runs'}`,
    receipts:
      `Receipts: ${f.receipts.ci} counted (${countedFrom}), ${f.receipts.not_ci} not counted (pull-request, local or older runs), ` +
      `${f.receipts.invalid} invalid (not counted).`,
    source: { countedFrom, commits: uniq(f.cases.flatMap((c) => c.commits ?? [])), ciRuns },
  };
}
