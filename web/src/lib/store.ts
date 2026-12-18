import { Api, newRequestId, type ApiAction, type SandboxView, type WorkerView } from './api';
import { openStream, type StreamNote } from './events';
import { money, opLabel } from './format';
import { applyEvent, cloneModel, emptyModel, type ApiEvent, type Model } from './model';
import { solve } from './pow';
import type { SeedView } from './seed';

/**
 * The console's store. Before "Start the demo" it shows the static seed view and holds no session. After it, everything
 * on screen comes from API responses and the event stream: the model is a fold of the generation's committed events,
 * the worker controls come from `GET worker`, and admission from `GET sandbox`. Nothing is predicted, and nothing
 * moves on a timer; the only timers re-read real state (a closing sandbox, a queued lease) or reconnect the stream.
 */

export type Phase = 'seed' | 'live' | 'ended';
export type Busy = 'start' | 'lease' | 'pow' | 'kill' | 'restart' | 'reset' | 'propose' | `approve:${string}` | `reject:${string}`;
export type NoticeTone = 'info' | 'ok' | 'warn' | 'stop';

export interface Notice {
  text: string;
  tone: NoticeTone;
}

/** One change on screen, for the drawing to play as a transition after its commit has arrived. */
export interface Transition {
  kind: 'arrive' | 'approve' | 'apply' | 'conflict' | 'bin' | 'kill' | 'start';
  action: string | null;
  /** performance.now() when the transition starts. */
  start: number;
  dur: number;
}

export interface PendingTicket {
  run: string;
  /** One request id per click intent; a retry of the same intent reuses it. */
  intent: string;
  /** True only when the overview's "Take it to the gate" click sent it here: then it goes without another click. */
  armed: boolean;
}

export interface ConsoleState {
  phase: Phase;
  seed: SeedView | null;
  sandbox: SandboxView | null;
  worker: WorkerView | null;
  model: Model;
  digests: Record<string, string>;
  busy: Busy | null;
  notice: Notice | null;
  /** Whether the event stream is connected; while it isn't, the screen says the view may be behind. */
  stream: 'idle' | 'open' | 'reconnecting' | 'refused';
  ticket: PendingTicket | null;
  transitions: Transition[];
  version: number;
}

type Listener = () => void;

/** Full length of one settlement transition in the drawing (travel, press and eject), as in the design. */
export const SETTLE_MS = 2750;

export class ConsoleStore {
  s: ConsoleState;
  private listeners = new Set<Listener>();
  private queue: ApiEvent[] = [];
  private flushTimer: ReturnType<typeof setTimeout> | null = null;
  private stopStream: (() => void) | null = null;
  private pollTimer: ReturnType<typeof setTimeout> | null = null;
  private catchUp = true;

  constructor(
    readonly api: Api,
    seed: SeedView | null,
    private readonly reduced: () => boolean = () => false,
  ) {
    this.s = {
      phase: 'seed',
      seed,
      sandbox: null,
      worker: null,
      model: emptyModel(1),
      digests: {},
      busy: null,
      notice: null,
      stream: 'idle',
      ticket: null,
      transitions: [],
      version: 0,
    };
  }

  subscribe(fn: Listener): () => void {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  private set(patch: Partial<ConsoleState>) {
    this.s = { ...this.s, ...patch, version: this.s.version + 1 };
    for (const fn of this.listeners) fn();
  }

  private say(text: string, tone: NoticeTone = 'info') {
    this.set({ notice: { text, tone } });
  }

  /** A message for the visitor (shown under the story and read by screen readers). */
  note(text: string, tone: NoticeTone = 'info') {
    this.say(text, tone);
  }

  setSeed(seed: SeedView) {
    this.set({ seed });
  }

  // ---- lifecycle ------------------------------------------------------------------------------------------------

  /** Reopens the event stream when the console screen comes back while a sandbox is live. */
  resume() {
    if (this.s.phase === 'live' && !this.stopStream) {
      this.catchUp = true;
      this.set({ model: emptyModel(this.s.model.generation), transitions: [] });
      this.openEvents();
    }
  }

  stop() {
    this.stopStream?.();
    this.stopStream = null;
    if (this.flushTimer) clearTimeout(this.flushTimer);
    if (this.pollTimer) clearTimeout(this.pollTimer);
    this.flushTimer = this.pollTimer = null;
  }

  /** "Start the demo": mint the visitor session, then create (or rejoin) the sandbox. */
  async start(): Promise<void> {
    if (this.s.busy) return;
    this.set({ busy: 'start', notice: null });
    try {
      const m = await this.api.mintSession();
      if (!m.ok) return this.refused('The demo could not start', m.status, m.body.error);
      const sb = await this.api.createSandbox();
      if (!sb.ok) return this.refused('The demo could not start', sb.status, sb.body.error, sb.body.detail);
      await this.enterLive(sb.body);
      this.say(
        sb.status === 201
          ? `Sandbox ${sb.body.sandbox_id} created with generation ${sb.body.generation}.`
          : `Back in sandbox ${sb.body.sandbox_id}, generation ${sb.body.generation}.`,
        'ok',
      );
    } catch {
      this.say('The demo could not start: the service did not answer.', 'stop');
    } finally {
      this.set({ busy: null });
    }
    // Only a ticket the visitor's click armed goes by itself; any other waits for "Send it to the gate".
    if (this.s.ticket?.armed && this.s.phase === 'live') await this.sendTicket();
  }

  private async enterLive(sandbox: SandboxView) {
    this.stop();
    this.catchUp = true;
    this.set({ phase: 'live', sandbox, model: emptyModel(sandbox.generation), digests: {}, transitions: [], stream: 'idle' });
    await Promise.all([this.refreshWorker(), this.refreshDigests()]);
    this.openEvents();
    this.watchClosing();
  }

  private ended(text: string) {
    this.stop();
    this.set({ phase: 'ended', stream: 'idle', notice: { text, tone: 'warn' } });
  }

  // ---- reads ------------------------------------------------------------------------------------------------------

  private async refreshSandbox(): Promise<SandboxView | null> {
    const r = await this.api.sandbox();
    if (r.status === 401) {
      this.ended('Your visitor session has ended. Start the demo again for a new sandbox.');
      return null;
    }
    if (!r.ok) return null;
    this.set({ sandbox: r.body });
    return r.body;
  }

  async refreshWorker(): Promise<void> {
    const r = await this.api.worker();
    if (r.ok) this.set({ worker: r.body });
  }

  /** Payload digests for approvals come from `GET actions`; the events don't carry them. */
  async refreshDigests(): Promise<void> {
    const r = await this.api.actions();
    if (!r.ok) return;
    const digests = { ...this.s.digests };
    for (const a of r.body.actions as ApiAction[]) digests[a.action_id] = a.payload_digest;
    this.set({ digests });
  }

  /**
   * While a reset is closing the generation, re-read the sandbox until it opens again or stops: once a second, or every
   * ten seconds where no worker can finish the closure (the banner says why it can't).
   */
  private watchClosing() {
    if (this.pollTimer) clearTimeout(this.pollTimer);
    this.pollTimer = null;
    const sb = this.s.sandbox;
    const queued = this.s.worker?.lease?.state === 'queued';
    if (!sb || (sb.status !== 'closing' && !queued) || this.s.phase !== 'live') return;
    this.pollTimer = setTimeout(async () => {
      this.pollTimer = null;
      await this.refreshSandbox();
      await this.refreshWorker();
      this.watchClosing();
    }, sb.status === 'closing' && this.s.worker?.controls.available === false ? 10_000 : 1000);
  }

  // ---- the event stream ------------------------------------------------------------------------------------------

  private openEvents() {
    this.stopStream?.();
    this.stopStream = openStream({
      url: (after) => this.api.url(`events?after=${after}`),
      prepare: async () => {
        if (this.s.phase !== 'live') return null;
        const sb = await this.refreshSandbox();
        if (!sb) return this.s.phase === 'live' ? Promise.reject(new Error('no sandbox view')) : null;
        if (sb.generation !== this.s.model.generation) this.newGeneration(sb.generation);
        return this.s.model.seq;
      },
      onNote: (n) => this.onNote(n),
      fetcher: this.api.fetcher,
    });
  }

  private onNote(n: StreamNote) {
    switch (n.kind) {
      case 'open':
        this.set({ stream: 'open' });
        break;
      case 'dropped':
        this.flush();
        this.set({ stream: 'reconnecting' });
        break;
      case 'status':
        if (n.status === 401) this.ended('Your visitor session has ended. Start the demo again for a new sandbox.');
        else if (n.status === 404) this.ended('This sandbox is gone. Start the demo again for a new one.');
        else this.set({ stream: 'refused', notice: { text: `The event stream was refused (${n.status} ${n.error}); retrying.`, tone: 'warn' } });
        break;
      case 'end':
        this.flush();
        this.ended('The event stream ended: your session or sandbox has closed. Start the demo again for a new one.');
        break;
      case 'generation':
        this.flush();
        this.newGeneration(n.generation);
        void this.refreshSandbox().then(() => this.refreshWorker());
        this.say(`Generation ${n.generation} is open. Its ledger is created, from the same synthetic seed, by your next action.`, 'ok');
        break;
      case 'event':
        this.queue.push(n.event);
        if (!this.flushTimer) this.flushTimer = setTimeout(() => this.flush(), 16);
        break;
    }
  }

  private newGeneration(g: number) {
    this.queue = [];
    this.catchUp = true;
    this.set({ model: emptyModel(g), digests: {}, transitions: [] });
  }

  /** Applies every queued event at once, so all numbers on screen change together, then plans the drawing's transitions. */
  flush() {
    if (this.flushTimer) clearTimeout(this.flushTimer);
    this.flushTimer = null;
    if (!this.queue.length) return;
    const events = this.queue;
    this.queue = [];
    let model = cloneModel(this.s.model);
    if (model.seq === 0 && events[0].generation !== model.generation) model = emptyModel(events[0].generation);
    const before = new Map(model.actions.map((a) => [a.id, a.state]));
    for (const e of events) applyEvent(model, e);
    const live = !this.catchUp;
    this.catchUp = false;
    const transitions = live && !this.reduced() ? plan(events, before, performance.now()) : [];
    const needDigests = model.actions.some((a) => a.state === 'Waiting' && !this.s.digests[a.id]);
    const workerChanged = events.some((e) => e.kind.startsWith('worker.') || e.kind === 'generation.closed');
    this.set({ model, transitions: live ? [...this.s.transitions.filter((t) => t.start + t.dur > performance.now()), ...transitions] : [] });
    if (needDigests) void this.refreshDigests();
    if (workerChanged) void this.refreshWorker();
    if (events.some((e) => e.kind === 'generation.closed')) void this.refreshSandbox().then(() => this.watchClosing());
  }

  // ---- visitor actions ---------------------------------------------------------------------------------------------

  private refused(what: string, status: number, error?: string, detail?: string) {
    const why = detail ?? REASONS[error ?? ''] ?? error ?? 'unknown error';
    this.say(`${what}: ${why} (${status}${error ? ` ${error}` : ''}).`, 'stop');
  }

  private async run(busy: Busy, fn: () => Promise<void>) {
    if (this.s.busy) return;
    this.set({ busy });
    try {
      await fn();
    } catch {
      this.say('The service did not answer. Nothing on screen changed; try again.', 'stop');
    } finally {
      this.set({ busy: null });
    }
  }

  private async digestOf(id: string): Promise<string | null> {
    if (!this.s.digests[id]) await this.refreshDigests();
    return this.s.digests[id] ?? null;
  }

  approve(id: string) {
    return this.run(`approve:${id}`, async () => {
      const digest = await this.digestOf(id);
      if (!digest) return this.say(`${id} isn't in this generation's actions.`, 'warn');
      const r = await this.api.approve(id, this.s.model.generation, digest);
      const a = r.body.action;
      if (r.status === 200) {
        this.say(
          r.body.outcome === 'repeat' ? `${id} was already approved; nothing changed.` : `${id} approved and saved: ${money(a?.amount_cents ?? 0)} reserved.`,
          'ok',
        );
      } else if (r.status === 409 && r.body.error === 'rejected') {
        this.say(`${id} was refused at approval: ${r.body.reason}. Nothing was reserved.`, 'warn');
      } else if (r.status === 409 && r.body.error === 'stale_generation') {
        await this.refreshSandbox();
        this.say(`${id} belongs to an earlier generation; the view has moved on.`, 'warn');
      } else this.refused(`${id} was not approved`, r.status, r.body.error, r.body.detail);
      await this.refreshWorker();
    });
  }

  reject(id: string) {
    return this.run(`reject:${id}`, async () => {
      const r = await this.api.reject(id, this.s.model.generation);
      if (r.status === 200) this.say(r.body.outcome === 'repeat' ? `${id} was already rejected; nothing changed.` : `${id} rejected. Nothing was reserved.`, 'ok');
      else this.refused(`${id} was not rejected`, r.status, r.body.error, r.body.detail);
    });
  }

  /** Starts a demo worker under a lease; solves the proof of work when the server asks for one. */
  startWorker() {
    return this.run('lease', async () => {
      let r = await this.api.demoLease();
      if (r.status === 401 && r.body.error === 'proof_of_work_required' && r.body.challenge) {
        this.set({ busy: 'pow' });
        this.say(`The service is busy, so a worker needs a small proof of work first (${r.body.challenge.bits} bits). Solving it in this page.`, 'info');
        const solution = await solve(r.body.challenge.nonce, r.body.challenge.bits);
        r = await this.api.demoLease(`${r.body.challenge.nonce}:${solution}`);
      }
      if (r.status === 200 && r.body.worker) this.say(`Worker started: pid ${r.body.worker.pid}.`, 'ok');
      else if (r.status === 202) this.say('No demo slot is free, so your worker is queued. It starts when a slot frees.', 'info');
      else this.refused('No worker started', r.status, r.body.error, r.body.detail);
      await this.refreshWorker();
      this.watchClosing();
    });
  }

  kill() {
    return this.run('kill', async () => {
      const r = await this.api.kill();
      if (r.status === 202) {
        const pid = r.body.exit?.pid;
        this.say(`Worker pid ${String(pid)} killed with signal 9 and reaped.`, 'stop');
      } else if (r.status === 503 && r.body.error === 'exit_not_observed') {
        this.say("The kill was sent, but the worker's exit wasn't observed in time. The demo shows as incomplete.", 'stop');
      } else if (r.body.demo === 'incomplete' && r.status === 409) {
        this.say(`Kill refused: ${REASONS[r.body.error ?? ''] ?? r.body.error}. The demo shows as incomplete.`, 'warn');
      } else this.refused('Kill refused', r.status, r.body.error, r.body.detail);
      await this.refreshWorker();
    });
  }

  restart() {
    return this.run('restart', async () => {
      const r = await this.api.restart();
      if (r.status === 202) this.say(`New worker started: pid ${r.body.worker.pid}.`, 'ok');
      else if (r.status === 409 && r.body.demo === 'incomplete') this.say(`Restart refused: ${REASONS[r.body.error ?? ''] ?? r.body.error}. The demo shows as incomplete.`, 'warn');
      else this.refused('Restart refused', r.status, r.body.error, r.body.detail);
      await this.refreshWorker();
    });
  }

  reset() {
    return this.run('reset', async () => {
      const r = await this.api.reset();
      if (r.status === 202) {
        this.set({ sandbox: { ...(this.s.sandbox as SandboxView), ...r.body } });
        if (r.body.closure_id === 'nothing-to-close') this.say(`Nothing to reset: generation ${r.body.generation} has no ledger yet.`, 'info');
        else this.say('closing; finishing accepted actions', 'info');
        this.watchClosing();
      } else this.refused('Reset refused', r.status, r.body.error, r.body.detail);
    });
  }

  /** A ticket from the overview: one example run, sent with its click intent's request id. */
  setTicket(t: PendingTicket | null) {
    this.set({ ticket: t });
  }

  sendTicket() {
    const t = this.s.ticket;
    if (!t) return Promise.resolve();
    return this.run('propose', async () => {
      const r = await this.api.propose(t.intent, t.run, 1);
      if (r.ok) {
        const a = r.body.action;
        const what = `${a.action_id} from your ticket: ${opLabel(a.operation)} ${money(a.amount_cents)} (example run ${a.run_id})`;
        const state =
          a.state === 'Waiting'
            ? 'It waits for a person.'
            : a.state === 'Rejected'
              ? `Policy refused it at approval: ${a.reason}. Nothing was reserved.`
              : `Under ${money(this.s.sandbox?.policy.threshold_cents ?? 50_000)}, so policy approved it.`;
        this.say(`${r.status === 200 ? 'Already sent: ' : ''}${what}. ${state}`, a.state === 'Rejected' ? 'warn' : 'ok');
        this.set({ ticket: null });
      } else this.refused('Your ticket was not sent', r.status, r.body.error, r.body.detail);
    });
  }

  newTicketIntent(run: string): PendingTicket {
    return { run, intent: newRequestId('ticket'), armed: false };
  }
}

/** Plain words for the API's refusal codes (ADR 0017). */
export const REASONS: Record<string, string> = {
  no_session: 'there is no visitor session',
  no_sandbox: 'there is no sandbox',
  origin_not_allowed: 'the request came from another origin',
  address_budget_spent: 'this address has started too many sessions this hour',
  prefix_budget_spent: 'this network has started too many sessions this hour',
  aggregate_budget_spent: 'the service has started too many sessions this hour',
  high_water: 'the service is refusing new sandboxes for now',
  closing: 'closing; finishing accepted actions',
  breaker_open: "this sandbox's drain is failing; its accepted work is kept",
  sandbox_expired: 'this sandbox has expired',
  generation_closed: 'this generation is closed',
  deadline_passed: "the sandbox's deadline has passed",
  stale_generation: 'the request named an earlier generation',
  conflicting_decision: 'a different decision was already made',
  digest_mismatch: 'the payload does not match',
  no_active_lease: 'no worker lease is active; start a worker first',
  lease_expired: 'the worker lease has expired; start a worker again',
  lease_already_active: 'a worker lease is already active',
  address_lease_budget: 'another session from this address already holds a worker lease; try again when it ends',
  prefix_lease_budget: 'sessions from this network already hold as many worker leases as they may; try again when one ends',
  queue_full: 'every demo slot is taken and the queue for one is full; try again later',
  restart_budget: 'this lease has started as many workers as it may',
  stopping: 'the service is stopping',
  worker_already_running: 'a worker is already running',
  no_live_worker: 'no worker is running',
  no_worker_slot: 'no worker slot is free; approvals stay held',
  worker_control_unavailable: 'worker kill and restart need Linux pidfd; this run is on another system',
  busy_retry: 'the service was busy and acknowledged nothing; try again',
  unknown_run: 'no example run with that id',
  too_many_streams: 'too many open event streams',
  proof_of_work_required: 'the proof of work was not accepted',
};

/**
 * Plans the drawing's transitions for one batch of committed events. Each plays after its commit arrived, between the
 * committed state before the batch and the one after it. Several settlements in one batch play one after another,
 * shortened so the whole batch takes about as long as one.
 */
export function plan(events: ApiEvent[], before: Map<string, string>, now: number): Transition[] {
  const out: Transition[] = [];
  const settles = events.filter((e) => e.kind === 'action.applied' || e.kind === 'action.domain_conflict');
  const per = settles.length > 1 ? Math.max(700, Math.round(3600 / settles.length)) : SETTLE_MS;
  let k = 0;
  for (const e of events) {
    switch (e.kind) {
      case 'action.proposed':
        out.push({ kind: 'arrive', action: e.action_id, start: now, dur: 1100 });
        break;
      case 'action.approved':
        if (before.has(e.action_id ?? '')) out.push({ kind: 'approve', action: e.action_id, start: now, dur: 1100 });
        break;
      case 'action.rejected':
      case 'action.expired':
        out.push({ kind: 'bin', action: e.action_id, start: now, dur: 700 });
        break;
      case 'action.applied':
      case 'action.domain_conflict':
        out.push({ kind: e.kind === 'action.applied' ? 'apply' : 'conflict', action: e.action_id, start: now + k * per, dur: per });
        k++;
        break;
      case 'worker.exited':
        if (e.detail.exit_signal != null) out.push({ kind: 'kill', action: null, start: now, dur: 520 });
        break;
      case 'worker.started':
        out.push({ kind: 'start', action: null, start: now, dur: 950 });
        break;
    }
  }
  return out;
}
