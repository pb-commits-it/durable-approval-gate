import fs from 'node:fs';
import path from 'node:path';
import { afterEach, describe, expect, test } from 'vitest';
import { Api } from '../src/lib/api';
import type { ApiEvent } from '../src/lib/model';
import { ConsoleStore, REASONS, plan } from '../src/lib/store';
import { parseSeed } from '../src/lib/seed';
import { alerts, story, view } from '../src/lib/story';

const BASE = '/support/durable-approval-gate/';
const seed = parseSeed(JSON.parse(fs.readFileSync(path.join(import.meta.dirname, '../public/seed/v1/initial.json'), 'utf8')));
const walk = JSON.parse(fs.readFileSync(path.join(import.meta.dirname, 'fixtures/api-v1-walk.json'), 'utf8')) as {
  events: ApiEvent[];
  actions: { action_id: string; payload_digest: string }[];
};

interface Call {
  method: string;
  url: string;
  body: unknown;
  headers: Record<string, string>;
}

const SANDBOX = {
  sandbox_id: 'sbx-test',
  generation: 1,
  status: 'open',
  admission: 'open',
  visitor_deadline: '2999-01-01T00:00:00.000Z',
  breaker: { failures: 0, opened_at: null },
  lease: null,
  policy: { version: 'v1', threshold_cents: 50_000 },
};

/** A fake service: answers from `routes`, streams `events` once, and records every call in order. */
function fakeService(routes: Record<string, (c: Call) => [number, unknown]>, events: ApiEvent[] = walk.events.slice(0, 19)) {
  const calls: Call[] = [];
  const fetcher = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const call = { method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined, headers: (init?.headers ?? {}) as Record<string, string> };
    calls.push(call);
    if (url.includes('/events')) {
      const text = events.map((e) => `id: ${e.generation}:${e.seq}\nevent: ${e.kind}\ndata: ${JSON.stringify(e)}\n\n`).join('');
      return new Response(new ReadableStream({ start: (c) => (c.enqueue(new TextEncoder().encode(text)), undefined) }), { status: 200 });
    }
    const key = `${method} ${url.replace(BASE, '').replace(/\?.*$/, '')}`;
    const h = routes[key];
    const [status, body] = h ? h(call) : [404, { error: 'not_found' }];
    return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  }) as typeof fetch;
  return { calls, fetcher };
}

const base = (): Record<string, (c: Call) => [number, unknown]> => ({
  'POST /session/': () => [201, { expires_ms: 1, created: true }],
  'POST api/v1/sandbox': () => [201, SANDBOX],
  'GET api/v1/sandbox': () => [200, SANDBOX],
  'GET api/v1/worker': () => [200, { lease: null, worker: null, last_exit: null, controls: { available: true } }],
  'GET api/v1/actions': () => [200, { actions: walk.actions, next_cursor: null, generation: 1 }],
});

const stores: ConsoleStore[] = [];
afterEach(() => {
  for (const s of stores.splice(0)) s.stop();
});
function make(routes: Record<string, (c: Call) => [number, unknown]>, events?: ApiEvent[]) {
  const svc = fakeService(routes, events);
  const store = new ConsoleStore(new Api(BASE, svc.fetcher), seed, () => true);
  stores.push(store);
  return { store, calls: svc.calls };
}
const until = async (f: () => boolean) => {
  for (let i = 0; i < 200 && !f(); i++) await new Promise((r) => setTimeout(r, 5));
};

describe('the console store', () => {
  test('starts in the seed view and creates nothing until "Start the demo"', () => {
    const { store, calls } = make(base());
    expect(store.s.phase).toBe('seed');
    expect(calls).toEqual([]);
    expect(story(view(store.s)).head).toBe('These are the example proposals. Start the demo to load them.');
  });

  test('"Start the demo" mints the session, then creates the sandbox, then reads only with GET', async () => {
    const { store, calls } = make(base());
    await store.start();
    await until(() => store.s.model.seq === 19);
    expect(calls.slice(0, 2).map((c) => `${c.method} ${c.url}`)).toEqual(['POST /session/', `POST ${BASE}api/v1/sandbox`]);
    expect(calls.slice(2).every((c) => c.method === 'GET')).toBe(true);
    expect(store.s.phase).toBe('live');
    expect(store.s.model.seq).toBe(19);
  });

  test("approval sends the action's payload digest and the generation", async () => {
    const routes = base();
    routes['POST api/v1/actions/A-1042/approve'] = (c) => [200, { outcome: 'approved', generation: 1, action: { action_id: 'A-1042', amount_cents: 124000, ...(c.body as object) } }];
    const { store, calls } = make(routes);
    await store.start();
    await until(() => store.s.model.seq === 19);
    await store.approve('A-1042');
    const post = calls.find((c) => c.url.endsWith('/A-1042/approve'))!;
    expect(post.body).toEqual({ generation: 1, payload_digest: walk.actions.find((a) => a.action_id === 'A-1042')!.payload_digest });
    expect(store.s.notice?.text).toBe('A-1042 approved and saved: $1,240.00 reserved.');
  });

  test('a ticket keeps one request id across retries of the same click', async () => {
    let n = 0;
    const routes = base();
    routes['POST api/v1/actions'] = () => (++n === 1 ? [503, { error: 'busy_retry', retryable: true }] : [201, { generation: 1, action: { action_id: 'A-1044', operation: 'credit', amount_cents: 138000, run_id: 'R-12', state: 'Waiting' } }]);
    const { store, calls } = make(routes);
    await store.start();
    store.setTicket(store.newTicketIntent('R-12'));
    await store.sendTicket();
    expect(store.s.ticket).not.toBeNull();
    await store.sendTicket();
    const sent = calls.filter((c) => c.method === 'POST' && c.url.endsWith('api/v1/actions')).map((c) => c.body as { client_request_id: string; run_id: string; step: number });
    expect(sent).toHaveLength(2);
    expect(sent[0]).toEqual(sent[1]);
    expect(sent[0].run_id).toBe('R-12');
    expect(sent[0].step).toBe(1);
    expect(sent[0].client_request_id).toMatch(/^[A-Za-z0-9_:-]{8,64}$/);
    expect(store.s.ticket).toBeNull();
  });

  test("Start the demo sends a ticket only when the overview's click armed it", async () => {
    const proposed = (calls: { method: string; url: string }[]) => calls.filter((c) => c.method === 'POST' && c.url.endsWith('api/v1/actions')).length;
    const routes = base();
    routes['POST api/v1/actions'] = () => [201, { generation: 1, action: { action_id: 'A-1044', operation: 'credit', amount_cents: 138000, run_id: 'R-12', state: 'Waiting' } }];
    const a = make(routes);
    a.store.setTicket({ run: 'R-12', intent: 'ticket-from-a-link', armed: false });
    await a.store.start();
    expect(proposed(a.calls)).toBe(0);
    expect(a.store.s.ticket?.run).toBe('R-12');
    const b = make(routes);
    b.store.setTicket({ run: 'R-12', intent: 'ticket-click-0001', armed: true });
    await b.store.start();
    expect(proposed(b.calls)).toBe(1);
    expect(b.store.s.ticket).toBeNull();
  });

  test('a demo lease above the watermark solves the proof of work and retries with X-Field-Proof', async () => {
    let n = 0;
    const routes = base();
    routes['POST api/v1/demo-lease'] = (c) =>
      ++n === 1
        ? [401, { error: 'proof_of_work_required', challenge: { nonce: 'ab'.repeat(16), bits: 8 } }]
        : c.headers['X-Field-Proof']?.startsWith(`${'ab'.repeat(16)}:`)
          ? [202, { lease: { state: 'queued', deadline: 'x', generation: 1 }, worker: null }]
          : [401, { error: 'proof_of_work_required' }];
    const { store } = make(routes);
    await store.start();
    await store.startWorker();
    expect(n).toBe(2);
    expect(store.s.notice?.text).toBe('No demo slot is free, so your worker is queued. It starts when a slot frees.');
  });

  test("a lease refused for the address's lease budget says why in plain words", async () => {
    const routes = base();
    routes['POST api/v1/demo-lease'] = () => [429, { error: 'address_lease_budget' }];
    const { store } = make(routes);
    await store.start();
    await store.startWorker();
    expect(store.s.notice?.text).toBe(
      'No worker started: another session from this address already holds a worker lease; try again when it ends (429 address_lease_budget).',
    );
  });

  test('every lease refusal the service sends without a detail has plain words', () => {
    // The service sends these codes from demo-lease and worker/restart with no detail of its own (app.py).
    for (const code of ['address_lease_budget', 'prefix_lease_budget', 'queue_full', 'restart_budget', 'stopping', 'lease_already_active', 'no_active_lease', 'lease_expired', 'worker_already_running']) {
      expect(REASONS[code], code).toMatch(/^[a-z]/);
    }
  });

  test('where worker controls are unavailable, the story says so plainly and offers no worker', async () => {
    const routes = base();
    routes['GET api/v1/worker'] = () => [200, { lease: null, worker: null, last_exit: null, controls: { available: false, reason: 'pidfd_unavailable', detail: 'worker kill and restart need Linux pidfd; this run is on another system' } }];
    const { store } = make(routes);
    await store.start();
    await until(() => store.s.model.seq === 19);
    const st = story(view(store.s));
    expect(st.head).toBe('A-1033, A-1034, A-1036 and 3 more are approved and held. No worker runs on this system.'.replace('A-1033, A-1034, A-1036 and 3 more', '6 credits'));
    expect(st.sub).toMatch(/^Worker controls need Linux \(pidfd\); this run is on another system\./);
  });

  test('a reset answers 202 and the console says what the service said', async () => {
    const routes = base();
    routes['POST api/v1/sandbox/reset'] = () => [202, { ...SANDBOX, status: 'closing', closure_id: 'cl-1' }];
    const { store } = make(routes);
    await store.start();
    await until(() => store.s.model.seq === 19);
    await store.reset();
    expect(store.s.notice?.text).toBe('closing; finishing accepted actions');
    expect(story(view(store.s)).head).toBe('Resetting: closing generation 1.');
  });
});

describe('the story', () => {
  test('after a kill, names the approval saved after it without claiming it came first', async () => {
    const { store } = make(base(), walk.events.slice(0, 28));
    await store.start();
    await until(() => store.s.model.seq === 28);
    const st = story(view(store.s));
    expect(st.head).toBe('A-1042 is approved. Restart the worker to post its $1,240.00 credit.');
    expect(st.sub).toMatch(/^Worker pid \d+ was killed\. The approval is saved; the ledger hasn't moved since #0005\.$/);
  });

  test('after a settlement, says it posted once with its entry', async () => {
    const { store } = make(base(), walk.events.slice(0, 30));
    await store.start();
    await until(() => store.s.model.seq === 30);
    expect(story(view(store.s)).head).toBe('A-1042 posted once: ledger entry #0006.');
  });
});

describe('the banner', () => {
  const unavailable = () => {
    const routes = base();
    routes['GET api/v1/worker'] = () => [200, { lease: null, worker: null, last_exit: null, controls: { available: false, reason: 'pidfd_unavailable', detail: 'worker kill and restart need Linux pidfd; this run is on another system' } }];
    return routes;
  };

  test('says when the event log broke its order and when the stream is down, whatever tab is open', async () => {
    const { store } = make(base(), walk.events.slice(0, 19));
    await store.start();
    await until(() => store.s.model.seq === 19);
    expect(alerts(view(store.s))).toEqual([]);
    store.s.model.problems.push('event #21 arrived after #19');
    store.s.stream = 'reconnecting';
    expect(alerts(view(store.s))).toEqual([
      "The event log can't be read in order (event #21 arrived after #19), so the screen stays at event #19. Reload the page to read it again.",
      'The event stream dropped. Reconnecting; until it is back, the screen may be behind the service.',
    ]);
  });

  test("says why a reset can't finish where no worker can run, instead of only 'resetting'", async () => {
    const routes = unavailable();
    routes['POST api/v1/sandbox/reset'] = () => [202, { ...SANDBOX, status: 'closing', closure_id: 'cl-1' }];
    const { store } = make(routes);
    await store.start();
    await until(() => store.s.model.seq === 19);
    await store.reset();
    const st = story(view(store.s));
    expect(st.head).toBe("Resetting: generation 1 is closing and can't finish on this system.");
    expect(st.sub).toMatch(/^Its 6 approved credits need a worker to finish, and worker controls need Linux \(pidfd\)/);
  });
});

describe('the drawing transitions', () => {
  const ev = (seq: number, kind: string, action_id: string | null, detail = {}): ApiEvent => ({ seq, at: '', kind, action_id, detail, generation: 1 });

  test('play only for committed events, and a batch of settlements plays in turn', () => {
    const t = plan([ev(1, 'action.applied', 'A-1'), ev(2, 'action.applied', 'A-2'), ev(3, 'action.domain_conflict', 'A-3')], new Map(), 1000);
    expect(t.map((x) => x.kind)).toEqual(['apply', 'apply', 'conflict']);
    expect(t[1].start).toBe(t[0].start + t[0].dur);
    expect(t[2].start + t[2].dur - 1000).toBeLessThanOrEqual(3600);
  });

  test('a kill flashes only when the worker exited on a signal', () => {
    expect(plan([ev(1, 'worker.exited', null, { exit_signal: 9 })], new Map(), 0).map((x) => x.kind)).toEqual(['kill']);
    expect(plan([ev(1, 'worker.exited', null, { exit_signal: null, exit_code: 0 })], new Map(), 0)).toEqual([]);
  });
});
