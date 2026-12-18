import type { Op } from './seed';

/**
 * The ticket box's five example runs, one per visitor run in the seed (R-12 to R-16). The steps and keywords are text
 * written for this demo and shown in the page; no model runs. Only the run's ID goes to the server (`POST actions`),
 * and the server looks up the payload itself, so the amounts, accounts and lines here must equal the seed's
 * (test/runs.test.ts checks them against seed/v1/initial.json).
 */
export interface ExampleRun {
  id: string;
  ticket: string;
  account: string;
  order: string;
  line: string;
  item: string;
  ask: string;
  chip: string;
  op: Op;
  cents: number;
  steps: string[];
  /** Approval-time domain refusal: the line can't be reserved. */
  refuse?: string;
  keywords: string[];
}

export const RUNS: ExampleRun[] = [
  {
    id: 'R-12',
    ticket: 'T-5521',
    account: 'ACCT-4471',
    order: '88-4916',
    line: '88-4916-1',
    item: 'Pillow-block bearing housing, cast iron ×2',
    ask: 'Two pillow-block housings arrived cracked on order 88-4916. The customer wants a credit.',
    chip: 'Cracked housings',
    op: 'credit',
    cents: 138000,
    steps: [
      'Read ticket T-5521',
      'Looked up order 88-4916, line 1: two pillow-block housings, invoiced $1,380.00',
      'Checked line 1 for earlier credits and returns: none',
      'Proposed a credit of $1,380.00 to account ACCT-4471',
    ],
    keywords: ['crack', 'cracked', 'housing', 'housings', 'pillow', 'bearing', 'broken', 'damaged', 'arrived', '4916'],
  },
  {
    id: 'R-13',
    ticket: 'T-5534',
    account: 'ACCT-2290',
    order: '88-4920',
    line: '88-4920-F',
    item: 'Freight, LTL',
    ask: 'Freight was billed twice on order 88-4920.',
    chip: 'Freight twice',
    op: 'credit',
    cents: 8640,
    steps: [
      'Read ticket T-5534',
      'Found two freight lines on invoice 88-4920, $86.40 each',
      'Proposed a credit of $86.40 to account ACCT-2290',
    ],
    keywords: ['freight', 'shipping', 'twice', 'double', 'duplicate', 'billed', 'charged', 'delivery', '4920'],
  },
  {
    id: 'R-14',
    ticket: 'T-5540',
    account: 'ACCT-3317',
    order: '88-4893',
    line: '88-4893-2',
    item: 'V-belt, B-section ×12',
    ask: 'We shipped the wrong belt size. The customer is sending back twelve V-belts.',
    chip: 'Wrong belts',
    op: 'return_credit',
    cents: 49980,
    steps: [
      'Read ticket T-5540',
      'Looked up order 88-4893, line 2: twelve B-section V-belts, invoiced $499.80',
      'Checked line 2 for earlier returns: none',
      'Proposed a return credit of $499.80 to account ACCT-3317',
    ],
    keywords: ['belt', 'belts', 'v-belt', 'wrong', 'size', 'sending', 'back', '4893'],
  },
  {
    id: 'R-15',
    ticket: 'T-5547',
    account: 'ACCT-1186',
    order: '88-4901',
    line: '88-4901-1',
    item: 'Hydraulic hose reel, 50 ft',
    ask: 'Returning an unopened hydraulic hose reel from order 88-4901.',
    chip: 'Hose reel',
    op: 'return_credit',
    cents: 50000,
    steps: [
      'Read ticket T-5547',
      'Looked up order 88-4901, line 1: one hydraulic hose reel, invoiced $500.00',
      'Checked line 1 for earlier returns: none',
      'Proposed a return credit of $500.00 to account ACCT-1186',
    ],
    keywords: ['hose', 'hydraulic', 'reel', 'unopened', 'returning', '4901'],
  },
  {
    id: 'R-16',
    ticket: 'T-5552',
    account: 'ACCT-4471',
    order: '88-4777',
    line: '88-4777-2',
    item: 'Seal kit, hydraulic cylinder',
    ask: 'The customer wants a return credit for the seal kit on order 88-4777.',
    chip: 'Seal kit, returned',
    op: 'return_credit',
    cents: 21400,
    steps: [
      'Read ticket T-5552',
      'Looked up order 88-4777, line 2: one seal kit, invoiced $214.00',
      'Proposed a return credit of $214.00 to account ACCT-4471',
    ],
    refuse: 'Line 88-4777-2 is already returned, so nothing can be reserved.',
    keywords: ['seal', 'kit', 'gasket', 'o-ring', 'cylinder', '4777'],
  },
];

export function runById(id: string | null | undefined): ExampleRun | undefined {
  return RUNS.find((r) => r.id === id);
}

/**
 * Picks the example run whose keywords best match the visitor's text, splitting hyphenated words so an order number
 * like 88-4901 matches. When no keyword matches, the first run stands in and `matched` is false. The text is never kept.
 */
export function matchRun(text: string): { run: ExampleRun; matched: boolean } {
  const raw = text.toLowerCase().split(/[^a-z0-9-]+/).filter(Boolean);
  const words = [...new Set(raw.flatMap((w) => [w, ...w.split('-')]))].filter((w) => /[a-z0-9]/.test(w));
  let best = RUNS[0];
  let bestScore = 0;
  for (const run of RUNS) {
    let score = 0;
    for (const w of words) {
      for (const k of run.keywords) {
        if (w === k) score += 3;
        else if (w.length > 3 && (w.startsWith(k) || k.startsWith(w))) score += 1;
      }
    }
    if (score > bestScore) {
      best = run;
      bestScore = score;
    }
  }
  return { run: best, matched: bestScore > 0 };
}
