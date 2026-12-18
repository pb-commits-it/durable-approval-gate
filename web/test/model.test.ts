import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, test } from 'vitest';
import { applyEvent, approved, emptyModel, fold, lastExited, liveWorker, total, waiting, type ApiEvent, type ActionState } from '../src/lib/model';

/** One visitor's walk through API v1, captured by tools/capture_events_fixture.py with the API's own totals. */
const walk = JSON.parse(fs.readFileSync(path.join(import.meta.dirname, 'fixtures/api-v1-walk.json'), 'utf8')) as {
  events: ApiEvent[];
  totals: {
    states: Record<ActionState, number>;
    ledger_entries: number;
    ledger_total_cents: number;
    receipts: { applied: number; rejected_domain_conflict: number };
    balances: Record<string, number>;
    last_event_seq: number;
  };
  actions: { action_id: string; state: ActionState; reason: string | null }[];
};

describe('the fold of committed events', () => {
  const m = fold(1, walk.events);

  test('reaches the same sequence number as the API snapshot it is checked against', () => {
    expect(m.problems).toEqual([]);
    expect(m.seq).toBe(walk.totals.last_event_seq);
  });

  test("agrees with GET ledger's totals: states, entries, total, receipts and balances", () => {
    const states = Object.fromEntries(['Waiting', 'Approved', 'Applied', 'DomainConflict', 'Rejected', 'Expired'].map((s) => [s, m.actions.filter((a) => a.state === s).length]));
    expect(states).toEqual(walk.totals.states);
    expect(m.ledger.length).toBe(walk.totals.ledger_entries);
    expect(total(m)).toBe(walk.totals.ledger_total_cents);
    expect(m.receipts.filter((r) => r.status === 'applied').length).toBe(walk.totals.receipts.applied);
    expect(m.receipts.filter((r) => r.status === 'rejected_domain_conflict').length).toBe(walk.totals.receipts.rejected_domain_conflict);
    const nonzero = Object.fromEntries(Object.entries(walk.totals.balances).filter(([, v]) => v !== 0));
    expect(m.balances).toEqual(nonzero);
  });

  test("agrees with GET actions on every action's state and reason", () => {
    for (const a of walk.actions) {
      const mine = m.actions.find((x) => x.id === a.action_id);
      expect(mine?.state, a.action_id).toBe(a.state);
      if (a.state === 'Rejected' || a.state === 'DomainConflict') expect(mine?.reason ?? null, a.action_id).toBe(a.reason);
    }
  });

  test('numbers ledger entries in order and ties each to one applied receipt', () => {
    expect(m.ledger.map((e) => e.no)).toEqual(m.ledger.map((_, i) => i + 1));
    for (const e of m.ledger) expect(m.receipts.filter((r) => r.action === e.action && r.status === 'applied')).toHaveLength(1);
  });

  test('tracks workers from their own events: the last kill, and no live worker after it', () => {
    expect(liveWorker(m)).toBeUndefined();
    expect(lastExited(m)?.exitSignal).toBe(9);
    expect(approved(m).map((a) => a.id)).toEqual(['A-1045']);
    expect(waiting(m).every((a) => a.needsPerson)).toBe(true);
  });

  test('writes log lines from the committed detail only', () => {
    const applied = m.log.find((l) => l.kind === 'action.applied' && l.action === 'A-1042');
    expect(applied?.text).toBe('A-1042 · receipt applied · ledger entry #0006 · $1,240.00 credit to ACCT-4471 · one COMMIT');
    const refused = m.log.find((l) => l.kind === 'action.rejected' && l.action === 'A-1044');
    expect(refused?.text).toBe('A-1044 · refused at approval · line_already_returned · nothing reserved');
    const killed = m.log.filter((l) => l.kind === 'worker.exited').at(-1);
    expect(killed?.text).toMatch(/^pid \d+ · start ticks \d+ · signal 9 \(SIGKILL\) · killed by the visitor$/);
  });

  test('refuses an event out of order rather than skipping a gap', () => {
    const x = emptyModel(1);
    applyEvent(x, walk.events[0]);
    applyEvent(x, walk.events[2]);
    expect(x.seq).toBe(1);
    expect(x.problems).toEqual(['event #3 arrived after #1']);
  });

  test('refuses an event from another generation', () => {
    const x = emptyModel(2);
    applyEvent(x, walk.events[0]);
    expect(x.seq).toBe(0);
    expect(x.problems[0]).toMatch(/another generation/);
  });
});
