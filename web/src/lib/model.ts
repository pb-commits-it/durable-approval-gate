import { money, opLabel, pad4 } from './format';
import type { Op } from './seed';

/**
 * The console's state for one generation, folded from that generation's committed events in sequence order
 * (`GET api/v1/events`). Every number, tag, ledger row, receipt and log line on screen comes from one fold at one
 * sequence number, so they agree with each other by construction: nothing here is predicted or timed.
 */

export type ActionState = 'Waiting' | 'Approved' | 'Applied' | 'DomainConflict' | 'Rejected' | 'Expired';
export const STATES: ActionState[] = ['Waiting', 'Approved', 'Applied', 'DomainConflict', 'Rejected', 'Expired'];

/** One row of the event stream, as the API sends it in `data:`. */
export interface ApiEvent {
  seq: number;
  at: string;
  kind: string;
  action_id: string | null;
  detail: Record<string, unknown>;
  generation: number;
}

export interface Action {
  id: string;
  run: string;
  ticket: string;
  account: string;
  line: string;
  op: Op;
  cents: number;
  needsPerson: boolean;
  state: ActionState;
  decidedBy: 'visitor' | 'policy' | null;
  reason: string | null;
  entry: number | null;
  /** The worker run that settled it. */
  worker: number | null;
  proposedSeq: number;
  decidedSeq: number | null;
  settledSeq: number | null;
  proposedAt: number;
  decidedAt: number | null;
  settledAt: number | null;
}

export interface WorkerRun {
  id: number;
  instance: string;
  pid: number;
  startTicks: number;
  startedSeq: number;
  startedAt: number;
  exitedSeq: number | null;
  exitedAt: number | null;
  exitSignal: number | null;
  exitCode: number | null;
  why: string | null;
}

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

export interface LogRow {
  seq: number;
  /** Milliseconds since the generation was created, from the events' own timestamps. */
  at: number;
  kind: string;
  action: string | null;
  text: string;
  tone: Tone;
}

export interface Closure {
  id: string;
  reason: string;
  expired: number;
  approvedToDrain: number;
  seq: number;
}

export interface Model {
  generation: number;
  sandbox: string | null;
  /** Epoch milliseconds of `generation.created`; null until it arrives (the file is created lazily). */
  t0: number | null;
  seq: number;
  policy: { version: string; threshold_cents: number } | null;
  seedName: string | null;
  actions: Action[];
  workers: WorkerRun[];
  ledger: Entry[];
  receipts: Receipt[];
  balances: Record<string, number>;
  log: LogRow[];
  closure: Closure | null;
  returnedElsewhere: string[];
  /** Events that broke the fold's rules (out of order, unknown action). Shown, never hidden. */
  problems: string[];
}

export function emptyModel(generation: number): Model {
  return {
    generation,
    sandbox: null,
    t0: null,
    seq: 0,
    policy: null,
    seedName: null,
    actions: [],
    workers: [],
    ledger: [],
    receipts: [],
    balances: {},
    log: [],
    closure: null,
    returnedElsewhere: [],
    problems: [],
  };
}

const num = (v: unknown): number => (typeof v === 'number' ? v : Number(v));
const str = (v: unknown): string => (typeof v === 'string' ? v : String(v ?? ''));

function signalName(sig: number): string {
  return sig === 9 ? 'signal 9 (SIGKILL)' : `signal ${sig}`;
}

/** The log line for one event, from its committed detail only. */
export function describe(e: ApiEvent, m: Model): { text: string; tone: Tone } {
  const d = e.detail;
  const a = e.action_id ? m.actions.find((x) => x.id === e.action_id) : undefined;
  switch (e.kind) {
    case 'generation.created':
      return {
        text: `${str(d.sandbox_id)} · generation ${num(d.generation)} · policy ${str(d.policy_version)} · threshold ${money(num(d.threshold_cents))} · synthetic seed ${str(d.seed)} v${num(d.seed_generator_version)}`,
        tone: 'info',
      };
    case 'action.proposed': {
      const needs = d.needs_person === true;
      return {
        text: `${e.action_id} · ${opLabel(str(d.operation) as Op)} ${money(num(d.amount_cents))} to ${str(d.account_id)} · run ${str(d.run_id)} · ${needs ? 'waits for a person' : `under ${money(m.policy?.threshold_cents ?? 50_000)}, policy decides`}`,
        tone: needs ? 'hold' : 'info',
      };
    }
    case 'action.approved':
      return { text: `${e.action_id} · by ${str(d.by)} · amount reserved · ${money(num(d.amount_cents))}`, tone: 'ok' };
    case 'action.rejected':
      return d.at_approval === true
        ? { text: `${e.action_id} · refused at approval · ${str(d.reason)} · nothing reserved`, tone: 'warn' }
        : { text: `${e.action_id} · by ${str(d.by)} · nothing reserved`, tone: 'info' };
    case 'action.expired':
      return { text: `${e.action_id} · closed before anyone decided · ${str(d.reason)}`, tone: 'info' };
    case 'action.applied':
      return {
        text: `${e.action_id} · receipt applied · ledger entry #${pad4(num(d.entry_no))} · ${money(num(d.amount_cents))} ${a ? opLabel(a.op) : 'credit'} to ${str(d.account_id)} · one COMMIT`,
        tone: 'ok',
      };
    case 'action.domain_conflict':
      return {
        text: `${e.action_id} · receipt rejected_domain_conflict · ${str(d.reason)} · reservation released · no ledger change`,
        tone: 'warn',
      };
    case 'worker.started':
      return {
        text: `pid ${num(d.pid)} · instance ${str(d.instance)} · start ticks ${num(d.start_ticks)}`,
        tone: 'ok',
      };
    case 'worker.exited': {
      const how = d.exit_signal != null ? signalName(num(d.exit_signal)) : `exit code ${num(d.exit_code)}`;
      return {
        text: `pid ${num(d.pid)} · start ticks ${num(d.start_ticks)} · ${how} · ${str(d.why)}`,
        tone: d.exit_signal != null ? 'stop' : 'info',
      };
    }
    case 'generation.closed':
      return {
        text: `${str(d.reason)} · generation ${m.generation} · admission closed · ${num(d.expired)} expired · ${num(d.approved_to_drain)} approved to finish`,
        tone: 'warn',
      };
    case 'seed.line_returned_elsewhere':
      return { text: `line ${str(d.line_id)} returned outside this gate (synthetic seed)`, tone: 'info' };
    default:
      return { text: e.kind, tone: 'info' };
  }
}

function at(m: Model, iso: string): number {
  const t = Date.parse(iso);
  if (Number.isNaN(t) || m.t0 == null) return 0;
  return Math.max(0, t - m.t0);
}

/**
 * Applies one committed event. Events must arrive in sequence order for this generation; anything else is recorded in
 * `problems` and skipped, so a gap can never be papered over.
 */
export function applyEvent(m: Model, e: ApiEvent): void {
  if (e.generation !== m.generation) {
    m.problems.push(`event ${e.generation}:${e.seq} belongs to another generation than ${m.generation}`);
    return;
  }
  if (e.seq !== m.seq + 1) {
    m.problems.push(`event #${e.seq} arrived after #${m.seq}`);
    return;
  }
  const d = e.detail;
  if (e.kind === 'generation.created') {
    m.t0 = Date.parse(e.at);
    m.sandbox = str(d.sandbox_id);
    m.policy = { version: str(d.policy_version), threshold_cents: num(d.threshold_cents) };
    m.seedName = str(d.seed);
  }
  const t = at(m, e.at);
  const a = e.action_id ? m.actions.find((x) => x.id === e.action_id) : undefined;
  const needAction = e.kind.startsWith('action.') && e.kind !== 'action.proposed';
  if (needAction && !a) {
    m.problems.push(`event #${e.seq} ${e.kind} names ${e.action_id}, which was never proposed`);
  }
  switch (e.kind) {
    case 'action.proposed':
      m.actions.push({
        id: str(e.action_id),
        run: str(d.run_id),
        ticket: str(d.ticket_id),
        account: str(d.account_id),
        line: str(d.line_id),
        op: str(d.operation) as Op,
        cents: num(d.amount_cents),
        needsPerson: d.needs_person === true,
        state: 'Waiting',
        decidedBy: null,
        reason: null,
        entry: null,
        worker: null,
        proposedSeq: e.seq,
        decidedSeq: null,
        settledSeq: null,
        proposedAt: t,
        decidedAt: null,
        settledAt: null,
      });
      break;
    case 'action.approved':
      if (a) {
        a.state = 'Approved';
        a.decidedBy = str(d.by) as Action['decidedBy'];
        a.decidedSeq = e.seq;
        a.decidedAt = t;
      }
      break;
    case 'action.rejected':
      if (a) {
        a.state = 'Rejected';
        a.decidedBy = str(d.by) as Action['decidedBy'];
        a.reason = d.reason == null ? null : str(d.reason);
        a.decidedSeq = e.seq;
        a.decidedAt = t;
      }
      break;
    case 'action.expired':
      if (a) {
        a.state = 'Expired';
        a.reason = str(d.reason);
        a.settledSeq = e.seq;
        a.settledAt = t;
      }
      break;
    case 'action.applied':
      if (a) {
        const no = num(d.entry_no);
        a.state = 'Applied';
        a.entry = no;
        a.worker = num(d.worker_run_id);
        a.settledSeq = e.seq;
        a.settledAt = t;
        m.ledger.push({ no, action: a.id, account: str(d.account_id), line: a.line, op: a.op, cents: num(d.amount_cents), at: t });
        m.balances[str(d.account_id)] = (m.balances[str(d.account_id)] ?? 0) + num(d.amount_cents);
        m.receipts.push({ action: a.id, status: 'applied', reason: null, worker: num(d.worker_run_id), at: t });
      }
      break;
    case 'action.domain_conflict':
      if (a) {
        a.state = 'DomainConflict';
        a.reason = str(d.reason);
        a.worker = num(d.worker_run_id);
        a.settledSeq = e.seq;
        a.settledAt = t;
        m.receipts.push({ action: a.id, status: 'rejected_domain_conflict', reason: a.reason, worker: a.worker, at: t });
      }
      break;
    case 'worker.started':
      m.workers.push({
        id: num(d.worker_run_id),
        instance: str(d.instance),
        pid: num(d.pid),
        startTicks: num(d.start_ticks),
        startedSeq: e.seq,
        startedAt: t,
        exitedSeq: null,
        exitedAt: null,
        exitSignal: null,
        exitCode: null,
        why: null,
      });
      break;
    case 'worker.exited': {
      const w = m.workers.find((x) => x.id === num(d.worker_run_id));
      if (!w) m.problems.push(`event #${e.seq} worker.exited names worker run ${num(d.worker_run_id)}, which never started`);
      else {
        w.exitedSeq = e.seq;
        w.exitedAt = t;
        w.exitSignal = d.exit_signal == null ? null : num(d.exit_signal);
        w.exitCode = d.exit_code == null ? null : num(d.exit_code);
        w.why = str(d.why);
      }
      break;
    }
    case 'generation.closed':
      m.closure = {
        id: str(d.closure_id),
        reason: str(d.reason),
        expired: num(d.expired),
        approvedToDrain: num(d.approved_to_drain),
        seq: e.seq,
      };
      break;
    case 'seed.line_returned_elsewhere':
      m.returnedElsewhere.push(str(d.line_id));
      break;
  }
  const { text, tone } = describe(e, m);
  m.log.push({ seq: e.seq, at: t, kind: e.kind, action: e.action_id, text, tone });
  m.seq = e.seq;
}

export function fold(generation: number, events: ApiEvent[]): Model {
  const m = emptyModel(generation);
  for (const e of events) applyEvent(m, e);
  return m;
}

/** A deep copy, so the store can hand out one immutable snapshot per sequence number. */
export function cloneModel(m: Model): Model {
  return {
    ...m,
    policy: m.policy && { ...m.policy },
    actions: m.actions.map((a) => ({ ...a })),
    workers: m.workers.map((w) => ({ ...w })),
    ledger: m.ledger.map((x) => ({ ...x })),
    receipts: m.receipts.map((x) => ({ ...x })),
    balances: { ...m.balances },
    log: m.log.slice(),
    closure: m.closure && { ...m.closure },
    returnedElsewhere: m.returnedElsewhere.slice(),
    problems: m.problems.slice(),
  };
}

// ---- queries -------------------------------------------------------------------------------------------------------

export const waiting = (m: Model): Action[] => m.actions.filter((a) => a.state === 'Waiting');
export const approved = (m: Model): Action[] =>
  m.actions.filter((a) => a.state === 'Approved').sort((a, b) => (a.decidedSeq ?? 0) - (b.decidedSeq ?? 0));
export const total = (m: Model): number => m.ledger.reduce((n, e) => n + e.cents, 0);

/** The worker the events say is alive: started in this generation and not yet exited. */
export function liveWorker(m: Model): WorkerRun | undefined {
  for (let i = m.workers.length - 1; i >= 0; i--) if (m.workers[i].exitedSeq == null) return m.workers[i];
  return undefined;
}

export function lastExited(m: Model): WorkerRun | undefined {
  let best: WorkerRun | undefined;
  for (const w of m.workers) if (w.exitedSeq != null && (!best || (best.exitedSeq ?? 0) < w.exitedSeq)) best = w;
  return best;
}

/** The newest settlement (applied or conflict) and whether nothing has happened since. */
export function lastSettlement(m: Model): Action | undefined {
  let best: Action | undefined;
  for (const a of m.actions) {
    if ((a.state === 'Applied' || a.state === 'DomainConflict') && a.settledSeq != null && (!best || (best.settledSeq ?? 0) < a.settledSeq)) best = a;
  }
  return best;
}
