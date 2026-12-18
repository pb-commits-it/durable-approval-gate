import { describe, expect, test } from 'vitest';
import { LOOP_MS, attractSettled } from '../src/lib/attract';
import { HERO, heroLabel } from '../src/lib/heroPath';
import { ATTRACT_BEATS, Sim } from '../src/lib/illustration';

/** What the hero's strip and drawing show for a settled stage, in hero-path.json's terms. */
function shown(sim: Sim) {
  const s = sim.s;
  const last = s.ledger[s.ledger.length - 1];
  return {
    worker: s.worker.status === 'running' ? 'running' : 'killed',
    queue: s.actions.filter((a) => a.state === 'Waiting').length,
    held: s.actions.filter((a) => a.state === 'Approved').length,
    ledger_entries: s.ledger.length,
    ledger_total_cents: s.ledger.reduce((n, e) => n + e.cents, 0),
    kills: s.kills,
    posted: last ? { entry_no: last.no, action_id: last.action, account_id: last.account, amount_cents: last.cents } : undefined,
  };
}

describe("the overview hero's illustration", () => {
  test('follows the example run, stage by stage', () => {
    expect(ATTRACT_BEATS.map((b) => b.key)).toEqual(HERO.stages.map((s) => s.key));
  });

  test('kills its worker only between settlements, so no settlement is ever cut short on screen', () => {
    const sim = new Sim('attract');
    const kill = sim.kill.bind(sim);
    const settling: (string | null)[] = [];
    sim.kill = () => {
      settling.push(sim.s.flight?.action ?? null);
      return kill();
    };
    Sim.attractScript(sim);
    sim.advance(LOOP_MS);
    expect(settling).toEqual([null]);
  });

  test.each(HERO.stages.map((s, i) => [s.key, i] as const))('shows the readouts the service gave at the %s stage', (_key, i) => {
    const want = HERO.stages[i].expect;
    const { posted, ...got } = shown(attractSettled(i));
    const { posted: wantPosted, ...rest } = want;
    expect(got).toEqual(rest);
    if (wantPosted) expect(posted).toEqual(wantPosted);
  });

  test('starts from the ledger the example run had before its stages', () => {
    const s = attractSettled(0).s;
    expect(s.ledger.map((e) => ({ entry_no: e.no, action_id: e.action, account_id: e.account, amount_cents: e.cents }))).toEqual(HERO.before.ledger);
    expect(s.actions.filter((a) => a.state === 'Waiting').map((a) => ({ action_id: a.id, account_id: a.account, amount_cents: a.cents }))).toEqual(HERO.before.waiting);
  });

  test('says which run its numbers come from, and that a visitor’s run will differ', () => {
    expect(heroLabel()).toBe(
      'Illustration of one example run: start a worker, approve A-1035, approve A-1038, reject A-1041, kill the worker, approve A-1042, restart it. The ledger then reads #0008 and $3,711.75. Your run will differ; the console runs the real service.',
    );
  });
});
