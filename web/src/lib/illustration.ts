import { money, opLabel, pad4 } from './format';
import type { Op } from './seed';
import { HERO, creditOf } from './heroPath';

/**
 * The overview hero's illustration: a scripted loop of one example run's steps (a hold, a kill, an approval while no
 * worker runs, a restart that posts once), drawn and labelled as an illustration. It talks to no service and claims no state; the console runs the real
 * service through API v1. It is the design prototype's simulation, cut down to what the loop uses.
 */

export interface IllustrationRun {
  id: string;
  ticket: string;
  account: string;
  line: string;
  item: string;
  op: Op;
  cents: number;
}

export type ActionState = 'Waiting' | 'Approved' | 'Applied' | 'DomainConflict' | 'Rejected' | 'Expired';
export const THRESHOLD_CENTS = HERO.threshold_cents;
export const needsPerson = (cents: number) => cents >= THRESHOLD_CENTS;

export const TIMING = {
  arrive: 1100,
  policy: 1300,
  gap: 650,
  travel: 1150,
  press: 950,
  eject: 650,
  spawn: 950,
  scan: 450,
};

export interface Action {
  id: string;
  run: string;
  ticket: string;
  account: string;
  line: string;
  item: string;
  op: Op;
  cents: number;
  needsPerson: boolean;
  state: ActionState;
  decidedBy: 'visitor' | 'policy' | null;
  reason: string | null;
  entry: number | null;
  proposedAt: number;
  decidedAt: number | null;
  settledAt: number | null;
  approvedSeq: number | null;
  fromVisitor: boolean;
  conflictAtApply: string | null;
  refuseAtApproval: string | null;
}

export interface WorkerRun {
  id: number;
  instance: string;
  pid: number;
  startTicks: number;
  startedAt: number;
  exitedAt: number | null;
  exitSignal: number | null;
  kind: 'demo' | 'drain';
}

export type WorkerStatus = 'running' | 'dead' | 'starting' | 'closed';

export interface Entry {
  no: number;
  action: string;
  account: string;
  line: string;
  op: Op;
  cents: number;
  at: number;
}

export interface Receipt {
  action: string;
  status: 'applied' | 'rejected_domain_conflict';
  reason: string | null;
  worker: number;
  at: number;
}

export type Tone = 'info' | 'hold' | 'ok' | 'stop' | 'warn';

/** `seq` is set for committed event rows; console notes have `seq: null`. */
export interface Ev {
  seq: number | null;
  at: number;
  kind: string;
  text: string;
  action?: string;
  tone: Tone;
}

export interface Flight {
  action: string;
  worker: number;
  startedAt: number;
  commitAt: number;
}

export interface Rollback {
  action: string;
  at: number;
  progress: number;
}

export interface LastCommit {
  action: string;
  at: number;
  kind: 'applied' | 'conflict';
  entry: number | null;
}

export interface SimState {
  now: number;
  sandbox: string;
  generation: number;
  closing: boolean;
  draining: boolean;
  actions: Action[];
  workers: WorkerRun[];
  worker: { status: WorkerStatus; run: number | null; starting: number | null };
  ledger: Entry[];
  receipts: Receipt[];
  balances: Record<string, number>;
  events: Ev[];
  seq: number;
  approvalSeq: number;
  nextId: number;
  flight: Flight | null;
  rollback: Rollback | null;
  lastCommit: LastCommit | null;
  lastKillAt: number | null;
  lastGateOpen: { action: string; at: number } | null;
  nextPickAt: number;
  kills: number;
  restarts: number;
  version: number;
}

function rng(seed: number) {
  let t = seed >>> 0;
  return () => {
    t = (t + 0x6d2b79f5) >>> 0;
    let x = Math.imul(t ^ (t >>> 15), 1 | t);
    x ^= x + Math.imul(x ^ (x >>> 7), 61 | x);
    return ((x ^ (x >>> 14)) >>> 0) / 4294967296;
  };
}

interface Timer {
  at: number;
  fn: () => void;
}

type Listener = () => void;

function blankAction(partial: Partial<Action> & Pick<Action, 'id' | 'cents' | 'op'>): Action {
  return {
    run: 'R-00',
    ticket: 'T-0000',
    account: 'ACCT-0000',
    line: '00-0000-0',
    item: '',
    needsPerson: needsPerson(partial.cents),
    state: 'Waiting',
    decidedBy: null,
    reason: null,
    entry: null,
    proposedAt: 0,
    decidedAt: null,
    settledAt: null,
    approvedSeq: null,
    fromVisitor: false,
    conflictAtApply: null,
    refuseAtApproval: null,
    ...partial,
  };
}

function baseState(now: number, generation: number): SimState {
  return {
    now,
    sandbox: 'sbx-7f3a',
    generation,
    closing: false,
    draining: false,
    actions: [],
    workers: [],
    worker: { status: 'dead', run: null, starting: null },
    ledger: [],
    receipts: [],
    balances: {},
    events: [],
    seq: 0,
    approvalSeq: 0,
    nextId: 1001,
    flight: null,
    rollback: null,
    lastCommit: null,
    lastKillAt: null,
    lastGateOpen: null,
    nextPickAt: now,
    kills: 0,
    restarts: 0,
    version: 0,
  };
}

export type SeedName = 'attract';

export class Sim {
  s: SimState;
  private timers: Timer[] = [];
  private listeners = new Set<Listener>();
  private rand: () => number;
  private pid = 48213;
  private ticks = 9154230;

  constructor(seed: SeedName) {
    this.rand = rng(seed === 'attract' ? 77 : 7);
    this.s = baseState(0, 1);
    this.pid = 31207;
    this.ticks = 5120874;
    this.seedAttract();
  }

  subscribe(fn: Listener): () => void {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  private notify() {
    this.s.version++;
    for (const fn of this.listeners) fn();
  }

  // ---- clock -------------------------------------------------------------

  advance(dt: number) {
    const s = this.s;
    const end = s.now + Math.max(0, dt);
    let changed = false;
    for (;;) {
      this.timers.sort((a, b) => a.at - b.at);
      const next = this.timers[0];
      const flightAt = s.flight ? s.flight.commitAt : Infinity;
      const pickAt = this.canPick() ? Math.max(s.nextPickAt, s.now) : Infinity;
      const t = Math.min(next ? next.at : Infinity, flightAt, pickAt);
      if (t > end) break;
      s.now = Math.max(s.now, t);
      if (s.flight && s.flight.commitAt <= s.now) {
        this.commit();
      } else if (next && next.at <= s.now) {
        this.timers.shift();
        next.fn();
      } else if (pickAt <= s.now) {
        this.pick();
      }
      changed = true;
    }
    s.now = end;
    if (changed) this.notify();
    else this.s.version++;
  }

  private after(ms: number, fn: () => void) {
    this.timers.push({ at: this.s.now + ms, fn });
  }

  // ---- logging -----------------------------------------------------------

  private event(kind: string, text: string, tone: Tone, action?: string, at = this.s.now) {
    this.s.seq++;
    this.s.events.push({ seq: this.s.seq, at, kind, text, tone, action });
  }

  private note(text: string, tone: Tone = 'info', action?: string, at = this.s.now) {
    this.s.events.push({ seq: null, at, kind: 'note', text, tone, action });
  }

  // ---- queries -----------------------------------------------------------

  action(id: string): Action | undefined {
    return this.s.actions.find((a) => a.id === id);
  }

  currentRun(): WorkerRun | undefined {
    const id = this.s.worker.run;
    return id == null ? undefined : this.s.workers.find((w) => w.id === id);
  }

  lastExited(): WorkerRun | undefined {
    for (let i = this.s.workers.length - 1; i >= 0; i--) {
      const w = this.s.workers[i];
      if (w.exitedAt != null && w.kind === 'demo') return w;
    }
    return undefined;
  }

  approved(): Action[] {
    return this.s.actions
      .filter((a) => a.state === 'Approved')
      .sort((a, b) => (a.approvedSeq ?? 0) - (b.approvedSeq ?? 0));
  }

  waiting(): Action[] {
    return this.s.actions.filter((a) => a.state === 'Waiting');
  }

  total(): number {
    return this.s.ledger.reduce((n, e) => n + e.cents, 0);
  }

  canKill(): boolean {
    return !this.s.closing && this.s.worker.status === 'running';
  }

  canRestart(): boolean {
    return !this.s.closing && this.s.worker.status === 'dead';
  }

  private canPick(): boolean {
    const s = this.s;
    if (s.flight) return false;
    const live = s.worker.status === 'running' || (s.closing && s.draining);
    return live && s.actions.some((a) => a.state === 'Approved');
  }

  // ---- worker processes --------------------------------------------------

  private spawn(kind: 'demo' | 'drain'): WorkerRun {
    const pid = this.pid;
    const startTicks = this.ticks + Math.floor(this.s.now / 10);
    this.pid += 97 + Math.floor(this.rand() * 140);
    this.ticks += 9000 + Math.floor(this.rand() * 4000);
    const id = this.s.workers.length + 1;
    const run: WorkerRun = {
      id,
      instance: kind === 'demo' ? `w-${id}` : `d-${id}`,
      pid,
      startTicks,
      startedAt: this.s.now,
      exitedAt: null,
      exitSignal: null,
      kind,
    };
    this.s.workers.push(run);
    return run;
  }

  private pick() {
    const s = this.s;
    const next = this.approved()[0];
    if (!next) return;
    const worker = s.closing ? s.workers[s.workers.length - 1].id : s.worker.run!;
    s.flight = {
      action: next.id,
      worker,
      startedAt: s.now,
      commitAt: s.now + TIMING.travel + TIMING.press,
    };
    s.rollback = null;
  }

  private commit() {
    const s = this.s;
    const f = s.flight!;
    const a = this.action(f.action)!;
    a.settledAt = s.now;
    if (a.conflictAtApply) {
      a.state = 'DomainConflict';
      a.reason = a.conflictAtApply;
      s.receipts.push({ action: a.id, status: 'rejected_domain_conflict', reason: a.reason, worker: f.worker, at: s.now });
      this.event(
        'action.domain_conflict',
        `${a.id} · receipt rejected_domain_conflict · ${a.reason} · reservation released · no ledger change`,
        'warn',
        a.id,
      );
      s.lastCommit = { action: a.id, at: s.now, kind: 'conflict', entry: null };
    } else {
      const no = s.ledger.length + 1;
      a.state = 'Applied';
      a.entry = no;
      s.ledger.push({ no, action: a.id, account: a.account, line: a.line, op: a.op, cents: a.cents, at: s.now });
      s.balances[a.account] = (s.balances[a.account] ?? 0) + a.cents;
      s.receipts.push({ action: a.id, status: 'applied', reason: null, worker: f.worker, at: s.now });
      this.event(
        'action.applied',
        `${a.id} · receipt applied · ledger entry #${pad4(no)} · ${money(a.cents)} ${opLabel(a.op)} to ${a.account} · one COMMIT`,
        'ok',
        a.id,
      );
      s.lastCommit = { action: a.id, at: s.now, kind: 'applied', entry: no };
    }
    s.flight = null;
    s.nextPickAt = s.now + TIMING.gap + TIMING.eject;
  }

  // ---- visitor and policy actions ---------------------------------------

  propose(run: IllustrationRun, fromVisitor = false): Action {
    const s = this.s;
    const a = blankAction({
      id: `A-${s.nextId++}`,
      run: run.id,
      ticket: run.ticket,
      account: run.account,
      line: run.line,
      item: run.item,
      op: run.op,
      cents: run.cents,
      proposedAt: s.now,
      fromVisitor,
      refuseAtApproval: null,
    });
    s.actions.push(a);
    this.event(
      'action.proposed',
      `${a.id} · ${opLabel(a.op)} ${money(a.cents)} to ${a.account} · run ${run.id} · ${a.needsPerson ? 'waits for a person' : 'under $500.00, policy decides'}`,
      a.needsPerson ? 'hold' : 'info',
      a.id,
    );
    if (!a.needsPerson) this.after(TIMING.policy, () => this.decide(a.id, 'policy'));
    this.notify();
    return a;
  }

  approve(id: string): string {
    const msg = this.decide(id, 'visitor');
    this.notify();
    return msg;
  }

  private decide(id: string, by: 'visitor' | 'policy'): string {
    const s = this.s;
    const a = this.action(id);
    if (!a || a.state !== 'Waiting') return '';
    if (s.closing) {
      this.note(`${a.id}: approval refused, generation ${s.generation} is closing (410)`, 'warn', a.id);
      return `${a.id} was not approved: the sandbox is closing.`;
    }
    a.decidedBy = by;
    a.decidedAt = s.now;
    if (a.refuseAtApproval) {
      a.state = 'Rejected';
      a.reason = a.refuseAtApproval;
      this.event('action.rejected', `${a.id} · refused at approval · ${a.reason} · nothing reserved`, 'warn', a.id);
      return `${a.id} rejected at approval. ${a.reason}`;
    }
    a.state = 'Approved';
    a.approvedSeq = ++s.approvalSeq;
    s.lastGateOpen = { action: a.id, at: s.now };
    this.event(
      'action.approved',
      `${a.id} · by ${by} · amount reserved · ${money(a.cents)} · acknowledged after COMMIT`,
      'ok',
      a.id,
    );
    if (s.worker.status !== 'running') {
      this.note(`No worker is running. ${a.id} is approved and held until one starts.`, 'hold', a.id);
      return `${a.id} approved. No worker is running, so it is held until one starts.`;
    }
    if (s.nextPickAt < s.now + TIMING.gap) s.nextPickAt = s.now + TIMING.gap;
    return `${a.id} approved. The worker will apply it.`;
  }

  reject(id: string): string {
    const s = this.s;
    const a = this.action(id);
    if (!a || a.state !== 'Waiting') return '';
    a.state = 'Rejected';
    a.decidedBy = 'visitor';
    a.decidedAt = s.now;
    this.event('action.rejected', `${a.id} · by visitor · nothing reserved`, 'info', a.id);
    this.notify();
    return `${a.id} rejected.`;
  }

  kill(): string {
    if (!this.canKill()) {
      this.note('Kill refused: no running worker (409). The demo shows as incomplete.', 'warn');
      this.notify();
      return 'Kill refused: no worker is running.';
    }
    const run = this.currentRun()!;
    this.exitRun(run, 'killed by the visitor');
    this.notify();
    const held = this.approved().length;
    const still = held === 0 ? 'No approved action is waiting.' : held === 1 ? 'One approved action is still held.' : `${held} approved actions are still held.`;
    return `Worker pid ${run.pid} killed. ${still}`;
  }

  private exitRun(run: WorkerRun, why: string) {
    const s = this.s;
    run.exitedAt = s.now;
    run.exitSignal = 9;
    s.worker.status = 'dead';
    s.lastKillAt = s.now;
    s.kills++;
    this.event(
      'worker.exited',
      `pid ${run.pid} · start ticks ${run.startTicks} · signal 9 (SIGKILL) · ${why} · reaped through pidfd · slot released`,
      'stop',
    );
    if (s.flight) {
      const f = s.flight;
      const progress = Math.min(1, (s.now - f.startedAt) / (f.commitAt - f.startedAt));
      s.rollback = { action: f.action, at: s.now, progress };
      s.flight = null;
      this.note(`${f.action}: settlement never committed, so nothing was written. Still Approved.`, 'hold', f.action);
    }
  }

  restart(): string {
    const s = this.s;
    if (!this.canRestart()) {
      this.note('Restart refused: a worker is already running (409).', 'warn');
      this.notify();
      return 'Restart refused: a worker is already running.';
    }
    s.worker.status = 'starting';
    s.worker.starting = s.now;
    s.restarts++;
    this.note('Restart requested. The coordinator is spawning a new worker.', 'info');
    this.after(TIMING.spawn, () => {
      if (s.worker.status !== 'starting') return;
      const run = this.spawn('demo');
      s.worker.status = 'running';
      s.worker.run = run.id;
      s.worker.starting = null;
      this.event('worker.started', `pid ${run.pid} · instance ${run.instance} · start ticks ${run.startTicks} · own SQLite connection`, 'ok');
      this.after(TIMING.scan, () => {
        // Only this instance scans, and only while it's alive. If it was killed first, it logs nothing more; the
        // next restart's worker runs the scan.
        if (s.worker.status !== 'running' || s.worker.run !== run.id) return;
        const owed = this.approved();
        this.event(
          'worker.recovery_scan',
          owed.length
            ? `found ${owed.length} committed Approved: ${owed.map((a) => a.id).join(', ')}`
            : 'nothing owed',
          'info',
        );
        s.nextPickAt = s.now;
      });
    });
    this.notify();
    return 'Restarting the worker.';
  }

  // ---- seeds -------------------------------------------------------------

  /**
   * The state at the start of the hero's loop, built from the one example run in hero-path.json: its ledger entries,
   * its conflict, its rejection and the two requests still waiting. Nothing here is typed by hand; a contract test
   * replays the same run against the service and checks those values. Returns the worker, running.
   */
  private seedFromPath(): WorkerRun {
    const s = this.s;
    const b = HERO.before;
    s.now = 0;
    const w = this.spawnAt(0);
    s.worker = { status: 'running', run: w.id, starting: null };
    this.event('worker.started', `pid ${w.pid} · instance ${w.instance} · start ticks ${w.startTicks}`, 'ok', undefined, -1);
    const settled = (id: string, cents: number, account: string, state: ActionState) =>
      blankAction({ id, cents, account, op: 'credit', state, proposedAt: -1, decidedAt: -1, settledAt: -1, decidedBy: 'visitor', approvedSeq: ++s.approvalSeq });
    for (const e of b.ledger) {
      const a = settled(e.action_id, e.amount_cents, e.account_id, 'Applied');
      a.entry = e.entry_no;
      s.actions.push(a);
      s.ledger.push({ no: e.entry_no, action: a.id, account: a.account, line: a.line, op: a.op, cents: a.cents, at: -1 });
      s.balances[a.account] = (s.balances[a.account] ?? 0) + a.cents;
      s.receipts.push({ action: a.id, status: 'applied', reason: null, worker: w.id, at: -1 });
    }
    for (const c of b.conflicts) {
      s.actions.push(settled(c.action_id, c.amount_cents, c.account_id, 'DomainConflict'));
      s.receipts.push({ action: c.action_id, status: 'rejected_domain_conflict', reason: null, worker: w.id, at: -1 });
    }
    for (const r of b.rejected) s.actions.push(settled(r.action_id, r.amount_cents, r.account_id, 'Rejected'));
    for (const q of b.waiting) s.actions.push(blankAction({ id: q.action_id, cents: q.amount_cents, account: q.account_id, op: 'credit', proposedAt: -2000 }));
    return w;
  }

  private spawnAt(at: number): WorkerRun {
    const now = this.s.now;
    this.s.now = at;
    const run = this.spawn('demo');
    this.s.now = now;
    return run;
  }

  /** The hero's loop starts from the example run's state, and each pass starts again from it. */
  private seedAttract() {
    this.seedFromPath();
    this.s.now = 0;
  }

  // ---- attract script ------------------------------------------------------

  /** The example run's stages, one after another: the hold, the kill, the approval with no worker, the restart. */
  static attractScript(sim: Sim): number {
    const t0 = sim.s.now;
    const at = (ms: number, fn: () => void) => sim.timers.push({ at: t0 + ms, fn });
    for (let i = 0; i < HERO.stages.length; i++) {
      for (const step of HERO.stages[i].steps) {
        at(ATTRACT_BEATS[i].at, () => {
          if (step.do === 'kill') sim.kill();
          else if (step.do === 'approve' && step.action) sim.approve(step.action);
          else if (step.do === 'restart') sim.restart();
        });
      }
    }
    return 15600;
  }
}

const credit = creditOf();
const STAGE_TEXT: Record<string, { title: string; text: string }> = {
  hold: { title: 'The hold', text: `${money(credit.amount_cents)} is at or over ${money(HERO.threshold_cents)}, so it waits at the gate for a person.` },
  kill: { title: 'Worker killed', text: 'The worker is killed. Nothing was being posted, and no worker runs now.' },
  approve: { title: 'Approval saved', text: 'A person approves it with no worker running. The approval is saved, and it holds.' },
  restart: { title: 'Posted once', text: 'A new worker finds the saved approval and posts the credit to the ledger once.' },
};
const STAGE_AT: Record<string, { at: number; settle: number }> = {
  hold: { at: 0, settle: 600 },
  kill: { at: 3000, settle: 1100 },
  approve: { at: 5200, settle: 1100 },
  restart: { at: 8000, settle: TIMING.spawn + TIMING.scan + TIMING.travel + TIMING.press + TIMING.eject + 400 },
};

/**
 * The hero's stages, in the example run's order (hero-path.json). `at` is when each starts in the loop. `settle` is how
 * long after that its outcome is complete: the frame a stage shows when it's selected while paused or with reduced
 * motion, which test/heroPath.test.ts checks against the readouts the service gave for that stage.
 */
export const ATTRACT_BEATS = HERO.stages.map((s) => ({ key: s.key, ...STAGE_AT[s.key], ...STAGE_TEXT[s.key] }));
