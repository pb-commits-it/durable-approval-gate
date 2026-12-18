/**
 * The static first view, `seed/v1/initial.json` (written by `python -m approval_gate.seed.export`). It holds only the
 * synthetic seed and the example proposals with what policy v1 would do with each. Reading it creates nothing, and
 * nothing in it has run. The console paints from it before any session exists.
 */

export type Op = 'credit' | 'return_credit';

export interface SeedProposal {
  action_id: string;
  run_id: string;
  ticket_id: string;
  operation: Op;
  account_id: string;
  line_id: string;
  amount_cents: number;
  needs_person: boolean;
}

export interface VisitorRun {
  run_id: string;
  step: number;
  ticket_id: string;
  operation: Op;
  account_id: string;
  line_id: string;
  amount_cents: number;
}

export interface SeedView {
  schema: 'approval-gate.seed-view.v1';
  labels: string[];
  note: string;
  seed: { name: string; generator_version: number; sha256: string };
  policy: { version: string; threshold_cents: number };
  accounts: { account_id: string; name: string }[];
  order_lines: { line_id: string; account_id: string; description: string; invoiced_cents: number; returned: boolean }[];
  example_proposals: SeedProposal[];
  visitor_runs: VisitorRun[];
}

export const SEED_PATH = 'seed/v1/initial.json';

/** Checks the shape the console relies on, so a wrong or partial file fails loudly instead of painting nonsense. */
export function parseSeed(raw: unknown): SeedView {
  const s = raw as SeedView;
  const ok =
    !!s &&
    s.schema === 'approval-gate.seed-view.v1' &&
    Array.isArray(s.labels) &&
    typeof s.policy?.threshold_cents === 'number' &&
    Array.isArray(s.order_lines) &&
    Array.isArray(s.example_proposals) &&
    Array.isArray(s.visitor_runs);
  if (!ok) throw new Error('seed/v1/initial.json is not an approval-gate.seed-view.v1 document');
  return s;
}

export async function loadSeed(base: string): Promise<SeedView> {
  const r = await fetch(`${base}${SEED_PATH}`);
  if (!r.ok) throw new Error(`seed/v1/initial.json answered ${r.status}`);
  return parseSeed(await r.json());
}

export function lineDescription(seed: SeedView | null, line: string): string {
  return seed?.order_lines.find((l) => l.line_id === line)?.description ?? '';
}

let started: Promise<SeedView> | null = null;
let value: SeedView | null = null;

/** The seed fetch, started once at page load (index.html preloads the file) and shared by every reader. */
export function seedPromise(base: string = import.meta.env.BASE_URL): Promise<SeedView> {
  started ??= loadSeed(base).then((v) => (value = v));
  return started;
}

/** The seed if it has arrived, so a screen painted after it can paint from it at once. */
export const seedNow = (): SeedView | null => value;
