import { approved, lastExited, lastSettlement, liveWorker, waiting, type Action, type Model, type WorkerRun } from './model';
import type { ConsoleState } from './store';
import { money, opLabel, pad4 } from './format';

/**
 * What the console is showing, and its plain-language headline. Both read only the committed model (a fold of the
 * generation's events) and the API's own views of the sandbox and the worker controls.
 */

export type WorkerShown = 'none' | 'running' | 'killed' | 'exited' | 'closed' | 'unavailable';

export interface View {
  s: ConsoleState;
  m: Model;
  seedMode: boolean;
  live: WorkerRun | undefined;
  exited: WorkerRun | undefined;
  worker: WorkerShown;
  controlsOff: string | null;
  closing: boolean;
  breaker: boolean;
  held: Action[];
  waits: Action[];
  threshold: number;
}

export function view(s: ConsoleState): View {
  const m = s.model;
  const seedMode = s.phase !== 'live';
  const live = liveWorker(m);
  const exited = lastExited(m);
  const c = s.worker?.controls;
  const controlsOff = c && !c.available ? c.detail : null;
  const closing = s.sandbox?.status === 'closing';
  const breaker = s.sandbox?.status === 'breaker_open';
  const worker: WorkerShown = live
    ? 'running'
    : closing
      ? 'closed'
      : controlsOff
        ? 'unavailable'
        : exited
          ? exited.exitSignal != null
            ? 'killed'
            : 'exited'
          : 'none';
  return {
    s,
    m,
    seedMode,
    live,
    exited,
    worker,
    controlsOff,
    closing,
    breaker,
    held: approved(m),
    waits: waiting(m),
    threshold: s.sandbox?.policy.threshold_cents ?? s.seed?.policy.threshold_cents ?? 50_000,
  };
}

const ids = (as: Action[]) => (as.length <= 3 ? as.map((a) => a.id).join(as.length === 2 ? ' and ' : ', ') : `${as.length} credits`);
const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);

/** True only when this action's approval event comes before the worker exit shown beside it. */
export function approvedBeforeExit(a: Action, exited: WorkerRun | undefined): boolean {
  return a.decidedSeq != null && exited?.exitedSeq != null && a.decidedSeq < exited.exitedSeq;
}

export type Tone = 'dead' | 'live' | 'start' | 'close';

/** The plain-language headline. It reads only the committed model and the API's own views. */
export function story(v: View): { tone: Tone; head: string; sub: string } {
  const { s, m, held, waits, exited, threshold } = v;
  const asks = waits.filter((a) => a.needsPerson);
  const last = m.ledger.length ? `#${pad4(m.ledger[m.ledger.length - 1].no)}` : 'the start';
  if (s.busy === 'start') return { tone: 'start', head: 'Starting the demo.', sub: 'Asking the service for a visitor session and a sandbox.' };
  if (v.seedMode) {
    return {
      tone: 'close',
      head: 'These are the example proposals. Start the demo to load them.',
      sub: s.phase === 'ended' && s.notice ? s.notice.text : (s.seed?.note ?? 'Nothing here has been approved, applied or run.'),
    };
  }
  if (v.breaker) {
    return {
      tone: 'dead',
      head: "This sandbox's drain is failing; its accepted work is kept.",
      sub: v.controlsOff
        ? `Approved credits need a worker to finish, and worker controls need Linux (pidfd); this run is on another system. ${held.length} approved ${plural(held.length, 'credit stays', 'credits stay')} held.`
        : `The service retries the drain on its next tick. ${held.length} approved ${plural(held.length, 'credit stays', 'credits stay')} held.`,
    };
  }
  if (v.closing && v.controlsOff && held.length) {
    return {
      tone: 'close',
      head: `Resetting: generation ${m.generation} is closing and can't finish on this system.`,
      sub: `Its ${held.length} approved ${plural(held.length, 'credit needs', 'credits need')} a worker to finish, and worker controls need Linux (pidfd); this run is on another system. Requests that were waiting have expired. The approved ${plural(held.length, 'credit is', 'credits are')} kept, and the generation stays closing.`,
    };
  }
  if (v.closing) {
    return {
      tone: 'close',
      head: `Resetting: closing generation ${m.generation}.`,
      sub: 'closing; finishing accepted actions. Requests still waiting expire; approved credits settle before the next generation opens.',
    };
  }
  if (m.seq === 0) {
    return s.stream === 'open'
      ? {
          tone: 'close',
          head: `Generation ${m.generation} is open and empty.`,
          sub: 'Its ledger is created, with a fresh copy of the synthetic seed, by your next action: start a worker or send a ticket from the overview.',
        }
      : { tone: 'start', head: 'Reading your sandbox.', sub: 'Loading its committed events.' };
  }
  if (v.controlsOff) {
    return held.length
      ? {
          tone: 'dead',
          head: `${ids(held)} ${plural(held.length, 'is', 'are')} approved and held. No worker runs on this system.`,
          sub: `Worker controls need Linux (pidfd); this run is on another system. The ${plural(held.length, 'approval is', 'approvals are')} saved; the ledger hasn't moved since ${last}.`,
        }
      : {
          tone: 'dead',
          head: asks.length ? `${asks[0].id} waits for a person. No worker runs on this system.` : 'Nothing is waiting. No worker runs on this system.',
          sub: 'Worker controls need Linux (pidfd); this run is on another system. Approvals and rejections are saved here; nothing posts.',
        };
  }
  if (!v.live) {
    const who = exited ? `Worker pid ${exited.pid}` : null;
    if (held.length) {
      const one = held.length === 1;
      const head = !exited
        ? `${ids(held)} ${plural(held.length, 'is', 'are')} approved and held. Start a worker to post ${plural(held.length, 'it', 'them')}.`
        : one
          ? `${held[0].id} is approved. Restart the worker to post its ${money(held[0].cents)} ${opLabel(held[0].op)}.`
          : `${ids(held)} are approved. Restart the worker to post them.`;
      const kill = !who
        ? 'No worker has run in this generation.'
        : exited?.exitSignal == null
          ? `${who} exited (${exited?.why}).`
          : held.every((a) => approvedBeforeExit(a, exited))
            ? `${who} was killed after ${one ? 'that approval' : 'those approvals'}; the posting was interrupted.`
            : `${who} was killed.`;
      return { tone: 'dead', head, sub: `${kill} ${one ? 'The approval is' : 'The approvals are'} saved; the ledger hasn't moved since ${last}.` };
    }
    return {
      tone: 'dead',
      head: exited ? 'The worker is stopped. Nothing approved is waiting.' : 'No worker is running. Nothing approved is waiting.',
      sub: `${who ? (exited?.exitSignal != null ? `${who} was killed.` : `${who} exited.`) : 'Start a worker to post approved credits.'} ${asks.length ? `${asks[0].id} still waits for a person.` : ''}`.trim(),
    };
  }
  const settled = lastSettlement(m);
  const newest = m.log[m.log.length - 1];
  if (settled && newest && settled.settledSeq === newest.seq) {
    return settled.state === 'Applied'
      ? { tone: 'live', head: `${settled.id} posted once: ledger entry #${pad4(settled.entry ?? 0)}.`, sub: 'Its receipt, ledger entry, balance and event were written in one transaction.' }
      : { tone: 'live', head: `${settled.id} settled as DomainConflict.`, sub: `${settled.reason}: the worker wrote a conflict receipt and left the ledger unchanged.` };
  }
  if (held.length) return { tone: 'live', head: `Worker running. ${held.length} approved, posting in order.`, sub: 'Each credit posts in its own transaction.' };
  if (asks.length) return { tone: 'live', head: `Worker running. ${asks[0].id} waits for a person.`, sub: `${money(asks[0].cents)} is at or over ${money(threshold)}. Approve or reject it at the gate.` };
  return { tone: 'live', head: 'Worker running and idle.', sub: 'Everything approved has posted.' };
}


/**
 * What may leave the screen behind or wrong, said in the banner so no tab and no viewport hides it: events that broke
 * the fold's order (the screen then stays at the last good sequence number) and an event stream that isn't open.
 */
export function alerts(v: View): string[] {
  const out: string[] = [];
  const m = v.m;
  if (m.problems.length) {
    out.push(`The event log can't be read in order (${m.problems[0]}), so the screen stays at event #${m.seq}. Reload the page to read it again.`);
  }
  if (!v.seedMode && v.s.stream === 'reconnecting') out.push('The event stream dropped. Reconnecting; until it is back, the screen may be behind the service.');
  if (!v.seedMode && v.s.stream === 'refused') out.push('The event stream was refused. Retrying; until it opens, the screen may be behind the service.');
  return out;
}
