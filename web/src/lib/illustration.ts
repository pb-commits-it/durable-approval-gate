import { money, opLabel, pad4 } from './format';
import type { Op } from './seed';

/**
 * The overview hero's illustration: a scripted loop of the steps (a hold, an approval, a kill, a restart that posts
 * once), drawn and labelled as an illustration. It talks to no service and claims no state; the console runs the real
 * service through API v1. This is direction 1's browser simulation, cut down to what the loop uses.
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
export const THRESHOLD_CENTS = 50_000;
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
   * The demo's history up to A-1042's proposal: ledger entries #0001 to #0007 (A-1033 to A-1038 and A-1040), A-1039's
   * conflict and A-1041's rejection, 28 events. The console and the hero's loop both start from it, so the overview and
   * the console give the same action the same ID. Returns the worker that ran it, still running.
   */
  private seedHistory(): WorkerRun {
    const s = this.s;
    const at = (m: number, sec: number) => (m * 60 + sec) * 1000;
    s.now = at(0, 0);
    this.event('sandbox.minted', 'sbx-7f3a · generation 1 · policy v1 · threshold $500.00 · synthetic seed', 'info');
    const w1 = this.spawnAt(at(0, 3.1));
    this.event('worker.started', `pid ${w1.pid} · instance ${w1.instance} · start ticks ${w1.startTicks}`, 'ok', undefined, w1.startedAt);
    s.worker = { status: 'running', run: w1.id, starting: null };

    const early: [number, Op, number, 'policy' | 'visitor', string, string][] = [
      [1033, 'credit', 4210, 'policy', 'ACCT-2290', '88-4731-2'],
      [1034, 'return_credit', 31800, 'policy', 'ACCT-1186', '88-4740-1'],
      [1035, 'credit', 105000, 'visitor', 'ACCT-4471', '88-4748-3'],
      [1036, 'credit', 7525, 'policy', 'ACCT-3317', '88-4752-1'],
      [1037, 'return_credit', 26000, 'policy', 'ACCT-2290', '88-4755-4'],
      [1038, 'credit', 64000, 'visitor', 'ACCT-1186', '88-4760-2'],
    ];
    let t = at(0, 9);
    for (const [n, op, cents, by, account, line] of early) {
      const a = blankAction({ id: `A-${n}`, op, cents, account, line, run: `R-${String(n - 1032).padStart(2, '0')}`, proposedAt: t, state: 'Applied', decidedBy: by });
      a.decidedAt = t + 2600;
      a.approvedSeq = ++s.approvalSeq;
      a.settledAt = t + 4800;
      a.entry = s.ledger.length + 1;
      s.actions.push(a);
      this.event('action.proposed', `A-${n} · ${opLabel(op)} ${money(cents)} to ${account}`, 'info', a.id, t);
      this.event('action.approved', `A-${n} · by ${by} · amount reserved`, 'ok', a.id, a.decidedAt);
      s.ledger.push({ no: a.entry, action: a.id, account, line, op, cents, at: a.settledAt });
      s.balances[account] = (s.balances[account] ?? 0) + cents;
      s.receipts.push({ action: a.id, status: 'applied', reason: null, worker: w1.id, at: a.settledAt });
      this.event('action.applied', `A-${n} · receipt applied · ledger entry #${pad4(a.entry)}`, 'ok', a.id, a.settledAt);
      t += at(0, 17);
    }

    const a39 = blankAction({
      id: 'A-1039', run: 'R-07', ticket: 'T-5502', account: 'ACCT-3317', line: '88-4762-4',
      item: 'Shaft seal, 2 in', op: 'return_credit', cents: 21400, proposedAt: at(2, 2.4),
      state: 'DomainConflict', decidedBy: 'policy', decidedAt: at(2, 3.7), approvedSeq: ++s.approvalSeq,
      settledAt: at(2, 6.1), reason: 'line_already_returned',
    });
    const a40 = blankAction({
      id: 'A-1040', run: 'R-08', ticket: 'T-5508', account: 'ACCT-2290', line: '88-4770-F',
      item: 'Freight, LTL', op: 'credit', cents: 8640, proposedAt: at(2, 10.8),
      state: 'Applied', decidedBy: 'policy', decidedAt: at(2, 12.1), approvedSeq: ++s.approvalSeq,
      settledAt: at(2, 14.5), entry: 7,
    });
    const a41 = blankAction({
      id: 'A-1041', run: 'R-09', ticket: 'T-5511', account: 'ACCT-1186', line: '88-4783-1',
      item: 'Gearmotor, 1 hp', op: 'credit', cents: 190000, proposedAt: at(2, 15.2),
      state: 'Rejected', decidedBy: 'visitor', decidedAt: at(2, 21.7),
    });
    s.actions.push(a39, a40, a41);

    this.event('action.proposed', 'A-1039 · return credit $214.00 to ACCT-3317 · run R-07', 'info', 'A-1039', a39.proposedAt);
    this.event('action.approved', 'A-1039 · by policy · amount reserved', 'ok', 'A-1039', a39.decidedAt!);
    this.event('action.domain_conflict', 'A-1039 · receipt rejected_domain_conflict · line_already_returned · no ledger change', 'warn', 'A-1039', a39.settledAt!);
    s.receipts.push({ action: 'A-1039', status: 'rejected_domain_conflict', reason: 'line_already_returned', worker: w1.id, at: a39.settledAt! });

    this.event('action.proposed', 'A-1040 · credit $86.40 to ACCT-2290 · run R-08', 'info', 'A-1040', a40.proposedAt);
    this.event('action.approved', 'A-1040 · by policy · amount reserved', 'ok', 'A-1040', a40.decidedAt!);
    s.ledger.push({ no: 7, action: 'A-1040', account: 'ACCT-2290', line: a40.line, op: 'credit', cents: 8640, at: a40.settledAt! });
    s.balances['ACCT-2290'] = (s.balances['ACCT-2290'] ?? 0) + 8640;
    s.receipts.push({ action: 'A-1040', status: 'applied', reason: null, worker: w1.id, at: a40.settledAt! });
    this.event('action.applied', 'A-1040 · receipt applied · ledger entry #0007 · one COMMIT', 'ok', 'A-1040', a40.settledAt!);

    this.event('action.proposed', 'A-1041 · credit $1,900.00 to ACCT-1186 · waits for a person', 'hold', 'A-1041', a41.proposedAt);
    this.event('action.rejected', 'A-1041 · by visitor · nothing reserved', 'info', 'A-1041', a41.decidedAt!);
    return w1;
  }

  private spawnAt(at: number): WorkerRun {
    const now = this.s.now;
    this.s.now = at;
    const run = this.spawn('demo');
    this.s.now = now;
    return run;
  }

  /**
   * The hero's looping story: a hold, an approval, a kill mid-apply, a restart that posts once. It starts from the
   * console's history (seedHistory), so the credit it proposes is A-1042 and it posts as ledger entry #0008, as in the
   * console and the architecture section. Each pass of the loop starts again from this seed. Times are shifted so the
   * loop starts at 0, which puts A-1042's proposal (600 ms in) at the console's 02:24.9.
   */
  private seedAttract() {
    const s = this.s;
    this.seedHistory();
    const shift = -(2 * 60 + 24.3) * 1000;
    for (const e of s.events) e.at += shift;
    for (const w of s.workers) w.startedAt += shift;
    for (const l of s.ledger) l.at += shift;
    for (const r of s.receipts) r.at += shift;
    for (const a of s.actions) {
      a.proposedAt += shift;
      if (a.decidedAt != null) a.decidedAt += shift;
      if (a.settledAt != null) a.settledAt += shift;
    }
    s.now = 0;
    s.nextId = 1042;
  }

  // ---- attract script ------------------------------------------------------

  /** Beat-by-beat script used by the hero loop. Returns the loop length in ms. */
  static attractScript(sim: Sim): number {
    const run: IllustrationRun = {
      id: 'R-10',
      ticket: 'T-5517',
      account: 'ACCT-4471',
      line: '88-4841-3',
      item: 'Flange bearing housing ×4',
      op: 'credit',
      cents: 124000,
    };
    let id = '';
    const t0 = sim.s.now;
    const at = (ms: number, fn: () => void) => sim.timers.push({ at: t0 + ms, fn });
    at(600, () => {
      id = sim.propose(run).id;
    });
    at(3600, () => {
      sim.approve(id);
    });
    at(3600 + TIMING.gap + TIMING.travel + 520, () => {
      sim.kill();
    });
    at(8800, () => {
      sim.restart();
    });
    return 15600;
  }
}

/**
 * The hero's stages. `at` is when each starts in the loop. `settle` is how long after that its outcome is complete: the
 * frame a stage shows when it's selected while paused or with reduced motion, so the drawing and counters match the
 * caption. "Posted once" settles after the new worker starts, carries the credit through the press and commits it.
 */
export const ATTRACT_BEATS = [
  { at: 600, settle: 1600, key: 'hold', title: 'The hold', text: '$1,240.00 is at or over $500.00, so it waits at the gate for a person.' },
  { at: 3600, settle: 1100, key: 'approve', title: 'Approval saved', text: 'A person approves it. The approval is saved before the worker picks up the credit.' },
  { at: 3600 + TIMING.gap + TIMING.travel + 520, settle: 1100, key: 'kill', title: 'Worker killed', text: 'The worker is killed mid-update. Nothing is half-written, and the credit stays approved.' },
  {
    at: 8800,
    settle: TIMING.spawn + TIMING.travel + TIMING.press + TIMING.eject + 400,
    key: 'restart',
    title: 'Posted once',
    text: 'A new worker finds the saved approval and posts the credit to the ledger once.',
  },
] as const;
