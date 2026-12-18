import { money, pad4 } from './format';
import PATH from './hero-path.json';

/**
 * The overview hero's one example run (`hero-path.json`): the steps, and the readouts the hero shows at each stage.
 * `tests/contract/test_hero_path.py` replays exactly these steps against the service and checks every value, and
 * `test/heroPath.test.ts` checks that the hero's illustration shows them, so no number in the hero is typed by hand.
 */

export interface Readouts {
  worker: 'running' | 'killed';
  queue: number;
  held: number;
  ledger_entries: number;
  ledger_total_cents: number;
  kills: number;
  posted?: { entry_no: number; action_id: string; account_id: string; amount_cents: number };
}

export interface Step {
  do: 'start_worker' | 'approve' | 'reject' | 'kill' | 'restart';
  action?: string;
}

export interface HeroPath {
  schema: string;
  threshold_cents: number;
  setup: Step[];
  before: {
    ledger: { entry_no: number; action_id: string; account_id: string; amount_cents: number }[];
    conflicts: { action_id: string; account_id: string; amount_cents: number }[];
    rejected: { action_id: string; account_id: string; amount_cents: number }[];
    waiting: { action_id: string; account_id: string; amount_cents: number }[];
  };
  credit: string;
  stages: { key: 'hold' | 'kill' | 'approve' | 'restart'; steps: Step[]; expect: Readouts }[];
}

export const HERO: HeroPath = PATH as HeroPath;

export const creditOf = (p: HeroPath = HERO) => p.before.waiting.find((w) => w.action_id === p.credit)!;
export const finalReadouts = (p: HeroPath = HERO) => p.stages[p.stages.length - 1].expect;

const phrase = (s: Step) =>
  s.do === 'start_worker' ? 'start a worker' : s.do === 'kill' ? 'kill the worker' : s.do === 'restart' ? 'restart it' : `${s.do} ${s.action}`;

/** The label under the hero: the exact path behind its numbers, and that a visitor's own run will differ. */
export function heroLabel(p: HeroPath = HERO): string {
  const end = finalReadouts(p);
  const steps = [...p.setup, ...p.stages.flatMap((s) => s.steps)].map(phrase);
  return `Illustration of one example run: ${steps.join(', ')}. The ledger then reads #${pad4(end.ledger_entries)} and ${money(end.ledger_total_cents)}. Your run will differ; the console runs the real service.`;
}
