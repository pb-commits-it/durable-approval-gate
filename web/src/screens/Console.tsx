import { useEffect, useMemo, useState } from 'preact/hooks';
import { Machine } from '../scene/Machine';
import { animating, beltActions, deriveConsoleView, settling } from '../scene/consoleView';
import type { ViewModel } from '../scene/build';
import { lastSettlement, total, type Action, type LogRow, type Model } from '../lib/model';
import { alerts, approvedBeforeExit, story, view, type View } from '../lib/story';
import type { ConsoleState, ConsoleStore } from '../lib/store';
import { clock, money, opLabel, pad4, span } from '../lib/format';
import { runById } from '../lib/runs';
import { readTicketLink } from '../lib/ticketLink';
import { lineDescription, type SeedProposal, type SeedView } from '../lib/seed';
import type { Route } from '../lib/route';
import { Scramble } from '../ui/Scramble';

function useMedia(q: string): boolean {
  const [w, set] = useState(() => matchMedia(q).matches);
  useEffect(() => {
    const m = matchMedia(q);
    const on = () => set(m.matches);
    m.addEventListener('change', on);
    return () => m.removeEventListener('change', on);
  }, [q]);
  return w;
}

export function useStore(store: ConsoleStore): ConsoleState {
  const [, set] = useState(0);
  useEffect(() => store.subscribe(() => set((v) => v + 1)), [store]);
  return store.s;
}

const LOOPBACK = new Set(['localhost', '127.0.0.1', '::1', '[::1]']);
/** "Local run" only when the page comes from a loopback address; never "live". */
export const isLocalRun = () => LOOPBACK.has(location.hostname);

// ---- parts -------------------------------------------------------------------------------------------------------

/** The decision buttons go away with the decision, so focus moves to what replaced them. */
function focusAfterDecision(id: string) {
  requestAnimationFrame(() => {
    const el = document.getElementById(`tag-${id}`) ?? document.getElementById('gate-h');
    el?.focus();
  });
}

function LockIcon() {
  return (
    <svg class="lock" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false">
      <rect x="2.5" y="7" width="11" height="7.5" fill="currentColor" />
      <path d="M5 7V5a3 3 0 0 1 6 0v2" fill="none" stroke="currentColor" stroke-width="1.8" />
    </svg>
  );
}

const isTicket = (seed: SeedView | null, run: string) => !!seed?.visitor_runs.some((r) => r.run_id === run);

function TagCard({ a, v, store }: { a: Action; v: View; store: ConsoleStore }) {
  const { s } = v;
  const item = lineDescription(s.seed, a.line);
  const fresh = isTicket(s.seed, a.run);
  const busy = s.busy === `approve:${a.id}` || s.busy === `reject:${a.id}`;
  if (a.state === 'Waiting') {
    return (
      <li id={`tag-${a.id}`} tabIndex={-1} class={`tag tag-wait ${fresh ? 'is-new' : ''}`}>
        <div class="tag-strip">
          <span class="tag-hole" aria-hidden="true" />
          <span class="tag-state">{a.needsPerson ? 'Waiting · needs a person' : 'Waiting · policy decides'}</span>
          {fresh && <span class="tag-new">From your ticket</span>}
        </div>
        <div class="tag-body">
          <p class="tag-id mono">{a.id}</p>
          <p class="tag-amt">{money(a.cents)}</p>
          <p class="tag-op">
            {opLabel(a.op)} to <span class="mono">{a.account}</span>
          </p>
          <p class="tag-item">{item}</p>
          <p class="tag-meta mono">
            line {a.line} · run {a.run} · {a.ticket}
          </p>
          {!a.needsPerson ? (
            <p class="tag-note">Under {money(v.threshold)}, so policy decides. No person is needed.</p>
          ) : (
            <div class="tag-actions">
              <button
                type="button"
                class="btn btn-ink btn-sm"
                aria-disabled={busy || v.closing || v.breaker}
                onClick={() => {
                  if (busy || v.closing || v.breaker) return;
                  void store.approve(a.id).then(() => focusAfterDecision(a.id));
                }}
                aria-label={`Approve ${a.id}, ${opLabel(a.op)} ${money(a.cents)}`}
              >
                Approve
              </button>
              <button
                type="button"
                class="btn btn-line btn-sm"
                aria-disabled={busy || v.closing || v.breaker}
                onClick={() => {
                  if (busy || v.closing || v.breaker) return;
                  void store.reject(a.id).then(() => focusAfterDecision(a.id));
                }}
                aria-label={`Reject ${a.id}`}
              >
                Reject
              </button>
            </div>
          )}
        </div>
      </li>
    );
  }
  const running = v.worker === 'running';
  return (
    <li id={`tag-${a.id}`} tabIndex={-1} class="tag tag-held">
      <div class="tag-strip">
        <span class="tag-hole" aria-hidden="true" />
        <span class="tag-state">{running ? 'Approved · next for the worker' : 'Approved · held for a worker'}</span>
      </div>
      <div class="tag-body">
        <p class="tag-id mono">{a.id}</p>
        <p class="tag-amt">{money(a.cents)}</p>
        <p class="tag-op">
          {opLabel(a.op)} to <span class="mono">{a.account}</span>
        </p>
        <p class="tag-item">{item}</p>
        <p class="tag-meta mono">by {a.decidedBy} · amount reserved</p>
        {!running && !v.closing && (
          <p class="tag-note">
            <LockIcon />{' '}
            {v.controlsOff
              ? 'Approval saved. No worker runs on this system.'
              : approvedBeforeExit(a, v.exited)
                ? 'Posting interrupted by the kill. The approval is saved; waiting for a worker.'
                : 'Approval saved; waiting for a worker.'}
          </p>
        )}
      </div>
    </li>
  );
}

/** Before the demo starts: the seed's example proposals, with what policy v1 would do. Nothing to press on them. */
function ExampleCard({ p, seed }: { p: SeedProposal; seed: SeedView }) {
  return (
    <li class={`tag ${p.needs_person ? 'tag-wait' : 'tag-held'} tag-example`}>
      <div class="tag-strip">
        <span class="tag-hole" aria-hidden="true" />
        <span class="tag-state">{p.needs_person ? 'Example · will need a person' : 'Example · policy will decide'}</span>
      </div>
      <div class="tag-body">
        <p class="tag-id mono">{p.action_id}</p>
        <p class="tag-amt">{money(p.amount_cents)}</p>
        <p class="tag-op">
          {opLabel(p.operation)} to <span class="mono">{p.account_id}</span>
        </p>
        <p class="tag-item">{lineDescription(seed, p.line_id)}</p>
        <p class="tag-meta mono">
          line {p.line_id} · run {p.run_id} · {p.ticket_id}
        </p>
      </div>
    </li>
  );
}

function StateMark({ state }: { state: Action['state'] }) {
  const d: Record<Action['state'], string> = {
    Waiting: 'M3 3h10v10H3z',
    Approved: 'M2 8l4 4 8-8',
    Applied: 'M2 8l4 4 8-8M2 3h12',
    DomainConflict: 'M8 2l6 12H2z',
    Rejected: 'M3 3l10 10M13 3L3 13',
    Expired: 'M8 2a6 6 0 1 0 0.01 0M8 5v3h3',
  };
  return (
    <svg class="state-mark" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true" focusable="false">
      <path d={d[state]} fill="none" stroke="currentColor" stroke-width="2" />
    </svg>
  );
}

function Settled({ m }: { m: Model }) {
  const order = (a: Action) => a.settledSeq ?? a.decidedSeq ?? 0;
  const done = m.actions.filter((a) => a.state !== 'Waiting' && a.state !== 'Approved').sort((a, b) => order(b) - order(a));
  if (!done.length) return null;
  const shown = done.slice(0, 5);
  const more = done.length - shown.length;
  return (
    <div class="settled">
      <h3 class="col-k">Settled</h3>
      <ul class="settled-list">
        {shown.map((a) => (
          <li key={a.id} class={`settled-row st-${a.state}`}>
            <span class="mono settled-id">{a.id}</span>
            <span class="settled-state">
              <StateMark state={a.state} />
              {a.state}
            </span>
            <span class="mono settled-amt">{money(a.cents)}</span>
            <span class="settled-why">
              {a.state === 'Applied'
                ? `entry #${pad4(a.entry ?? 0)} · by ${a.decidedBy}`
                : a.state === 'DomainConflict'
                  ? a.reason
                  : a.state === 'Rejected'
                    ? (a.reason ?? `by ${a.decidedBy}`)
                    : 'closed before a decision'}
            </span>
          </li>
        ))}
      </ul>
      {more > 0 && <p class="settled-more mono">+ {more} earlier, all settled</p>}
    </div>
  );
}

function ProcessCard({ v }: { v: View }) {
  const { live, exited, worker: st } = v;
  const pid = live ? String(live.pid) : exited ? String(exited.pid) : '—';
  const stateText = {
    none: 'Not started',
    running: 'Running',
    killed: 'Killed',
    exited: 'Exited',
    closed: 'Closed for reset',
    unavailable: 'Unavailable here',
  }[st];
  const shown = live ?? exited;
  const lamp = st === 'running' ? 'running' : st === 'killed' ? 'dead' : 'off';
  return (
    <div class={`proc proc-${st === 'killed' ? 'dead' : st}`}>
      <div class="proc-head">
        <span class={`lamp lamp-${lamp}`} aria-hidden="true" />
        <h2 class="proc-h">Worker</h2>
        <span class="proc-state">{v.seedMode ? 'No sandbox yet' : stateText}</span>
      </div>
      <dl class="proc-grid">
        <div>
          <dt>pid</dt>
          <dd class="mono">
            <Scramble value={pid} />
          </dd>
        </div>
        <div>
          <dt>started at</dt>
          <dd class="mono">{shown ? clock(shown.startedAt) : '—'}</dd>
        </div>
        <div>
          <dt>instance</dt>
          <dd class="mono">{shown ? shown.instance : '—'}</dd>
        </div>
        <div>
          <dt>start ticks</dt>
          <dd class="mono">
            <Scramble value={shown ? String(shown.startTicks) : '—'} />
          </dd>
        </div>
      </dl>
      <details class="tech proc-tech">
        <summary class="proc-last mono">
          {exited
            ? `last exit · pid ${exited.pid} · ${exited.exitSignal != null ? 'killed' : `exit ${exited.exitCode}`} · up ${span((exited.exitedAt ?? 0) - exited.startedAt)}`
            : 'no exits yet'}
          {' · '}
          <span class="tech-k">technical detail</span>
        </summary>
        <p class="tech-p">
          {exited ? `pid ${exited.pid} ${exited.exitSignal != null ? `exited on signal ${exited.exitSignal}` : `exited with code ${exited.exitCode}`} (${exited.why}). ` : ''}
          Kill sends SIGKILL through the worker's pidfd, and the coordinator reaps it through the same pidfd. With no live
          worker, the kill request answers 409 and the demo shows as incomplete. A new worker settles every committed
          Approved action, oldest first. Times are in this generation's clock, from its own events.
          {v.controlsOff ? ` On this system: ${v.controlsOff}.` : ''}
        </p>
      </details>
    </div>
  );
}

interface Ctl {
  label: string;
  why: string;
  can: boolean;
  act: () => void;
  kind: 'estop' | 'start';
  owed?: boolean;
}

function controls(v: View, store: ConsoleStore): [Ctl, Ctl] {
  const { s, held } = v;
  const owed = held.length;
  const lease = s.worker?.lease?.state ?? null;
  const unavailable = (label: string, kind: Ctl['kind'], why: string): Ctl => ({ label, why, can: false, act: () => {}, kind });
  if (v.seedMode) {
    const starting = s.busy === 'start';
    return [
      unavailable('Kill worker', 'estop', 'There is no worker before the demo starts.'),
      {
        label: 'Start the demo',
        why: starting ? 'Starting…' : 'Creates your visitor session and sandbox. Nothing exists until you press it.',
        can: !starting,
        act: () => void store.start(),
        kind: 'start',
        owed: !starting,
      },
    ];
  }
  const blocked = v.controlsOff
    ? 'Needs Linux (pidfd); this run is on another system.'
    : v.closing
      ? 'Unavailable while the demo resets.'
      : v.breaker
        ? "Unavailable: this sandbox's drain is failing."
        : v.m.seq === 0 && s.stream !== 'open'
          ? 'Loading…'
          : null;
  if (blocked) return [unavailable('Kill worker', 'estop', blocked), unavailable(v.controlsOff ? 'Start a worker' : 'Restart worker', 'start', blocked)];
  const busy = s.busy;
  const kill: Ctl =
    v.worker === 'running'
      ? {
          label: 'Kill worker',
          why: busy === 'kill' ? 'Killing…' : 'Stop the worker during a credit update.',
          can: busy !== 'kill',
          act: () => void store.kill(),
          kind: 'estop',
        }
      : unavailable('Kill worker', 'estop', v.worker === 'none' ? 'No worker is running yet.' : 'The worker is stopped. Restart it to process approved credits.');
  const owedWhy = owed
    ? owed === 1
      ? 'The new worker will post the approved credit once.'
      : `The new worker will post the ${owed} approved credits, once each.`
    : 'Nothing approved is waiting; the new worker will idle.';
  let second: Ctl;
  if (v.worker === 'running') second = unavailable('Restart worker', 'start', 'The worker is already running.');
  else if (lease === 'queued') second = unavailable('Start a worker', 'start', 'Queued: your worker starts when a demo slot frees.');
  else if (lease === 'active' && v.exited) {
    second = {
      label: 'Restart worker',
      why: busy === 'restart' ? 'Restarting…' : owedWhy,
      can: busy !== 'restart',
      act: () => void store.restart(),
      kind: 'start',
      owed: owed > 0,
    };
  } else {
    second = {
      label: 'Start a worker',
      why: busy === 'lease' ? 'Starting a worker…' : busy === 'pow' ? 'Solving the proof of work…' : `Takes a demo lease and starts a worker process. ${owedWhy}`,
      can: busy !== 'lease' && busy !== 'pow',
      act: () => void store.startWorker(),
      kind: 'start',
      owed: owed > 0,
    };
  }
  return [kill, second];
}

function Controls({ v, store }: { v: View; store: ConsoleStore }) {
  const [kill, second] = controls(v, store);
  // Unavailable buttons stay focusable (aria-disabled rather than disabled), so pressing one never drops keyboard
  // focus. Pressing one while it's unavailable repeats the reason and changes nothing.
  const press = (c: Ctl) => () => {
    if (c.can) c.act();
    else store.note(`${c.label} is unavailable. ${c.why}`);
  };
  return (
    <div class="controls">
      <div class="ctl">
        <button type="button" class="estop" onClick={press(kill)} aria-disabled={!kill.can} aria-describedby="kill-why">
          <span class="estop-collar" aria-hidden="true">
            <span class="estop-cap" />
          </span>
          <span class="estop-label">{kill.label}</span>
        </button>
        <p id="kill-why" class="ctl-why">
          {kill.why}
        </p>
      </div>
      <div class="ctl">
        <button
          type="button"
          class={`start ${second.can && second.owed ? 'is-owed' : ''}`}
          onClick={press(second)}
          aria-disabled={!second.can}
          aria-describedby="restart-why"
        >
          <span class="start-cap" aria-hidden="true" />
          <span class="start-label">{second.label}</span>
        </button>
        <p id="restart-why" class="ctl-why">
          {second.why}
        </p>
      </div>
    </div>
  );
}

function Ledger({ v }: { v: View }) {
  const { m, held } = v;
  const sum = total(m);
  const accounts = Object.entries(m.balances).sort((a, b) => a[0].localeCompare(b[0]));
  const rows = m.ledger.slice(-9).reverse();
  const fresh = lastSettlement(m);
  return (
    <div class="ledger">
      <div class="ledger-head">
        <h2 class="col-h">Synthetic ledger</h2>
        <p class="ledger-sub mono">
          {v.seedMode ? 'no sandbox yet' : `${m.sandbox ?? v.s.sandbox?.sandbox_id ?? ''} · gen ${m.generation}`} · {m.ledger.length} entries
        </p>
      </div>
      <div class="ledger-total">
        <span class="ledger-total-k">Credited</span>
        <span class="ledger-total-v mono">
          <Scramble value={money(sum)} />
        </span>
      </div>
      <table class="greenbar">
        <caption class="sr-only">Ledger entries, newest first</caption>
        <thead>
          <tr>
            <th scope="col">No.</th>
            <th scope="col">Action</th>
            <th scope="col">Account</th>
            <th scope="col" class="num">
              Amount
            </th>
          </tr>
        </thead>
        <tbody>
          {held.slice(0, 1).map((a) => (
            <tr key={`next-${a.id}`} class="gb-next">
              <td class="mono">#{pad4(m.ledger.length + 1)}</td>
              <td colSpan={3}>
                <span class="gb-next-text">
                  Not written. <span class="mono">{a.id}</span> is approved and {v.worker === 'running' ? 'next' : 'holding'}.
                </span>
              </td>
            </tr>
          ))}
          {rows.map((e) => (
            <tr key={e.no} class={fresh && fresh.entry === e.no ? 'gb-fresh' : ''}>
              <td class="mono">#{pad4(e.no)}</td>
              <td class="mono">{e.action}</td>
              <td class="mono">{e.account}</td>
              <td class="mono num">{money(e.cents)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {m.ledger.length > rows.length && <p class="gb-more mono">+ {m.ledger.length - rows.length} older entries</p>}
      <div class="balances">
        <h3 class="col-k">Balances</h3>
        {accounts.length ? (
          <ul>
            {accounts.map(([k, val]) => (
              <li key={k}>
                <span class="mono">{k}</span>
                <span class="mono">{money(val)}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p class="balances-empty">No credits posted yet.</p>
        )}
        <p class="balances-note">Every balance equals the sum of its entries. Receipts: {m.receipts.length}.</p>
      </div>
    </div>
  );
}

function EventLog({ v, rows = 14 }: { v: View; rows?: number }) {
  const evs = v.m.log.slice(-rows).reverse();
  return (
    <div class="events">
      <div class="events-head">
        <h2 class="col-h">Event log</h2>
        <p class="events-sub mono">
          seq {v.m.seq} · newest first{v.s.stream === 'reconnecting' ? ' · reconnecting' : ''}
        </p>
      </div>
      {evs.length ? (
        <ol class="events-list">
          {evs.map((e: LogRow) => (
            <li key={e.seq} class={`ev ev-${e.tone}`}>
              <span class="ev-t mono">{clock(e.at)}</span>
              <span class="ev-seq mono">#{e.seq}</span>
              <span class="ev-k mono">{e.kind}</span>
              <span class="ev-text">{e.text}</span>
            </li>
          ))}
        </ol>
      ) : (
        <p class="empty">{v.seedMode ? 'No events yet. Your sandbox writes them once it exists.' : 'No events in this generation yet.'}</p>
      )}
    </div>
  );
}

function TicketCard({ v, store }: { v: View; store: ConsoleStore }) {
  const t = v.s.ticket;
  const run = t ? runById(t.run) : undefined;
  if (!t || !run) return null;
  return (
    <div class="ticket-pending" role="group" aria-labelledby="tp-h">
      <p id="tp-h" class="ticket-pending-h mono">
        Your ticket · example run {run.id} · {run.ticket}
      </p>
      <p class="ticket-pending-p">
        {opLabel(run.op)} {money(run.cents)} to <span class="mono">{run.account}</span> · line {run.line}.{' '}
        {v.seedMode ? (t.armed ? 'Start the demo and it goes to the gate.' : 'Start the demo, then send it to the gate.') : 'Only its run ID is sent; the service looks up the rest.'}
      </p>
      {!v.seedMode && (
        <button type="button" class="btn btn-green btn-sm" aria-disabled={v.s.busy === 'propose'} onClick={() => v.s.busy !== 'propose' && void store.sendTicket()}>
          {v.s.busy === 'propose' ? 'Sending…' : 'Send it to the gate'}
        </button>
      )}
    </div>
  );
}

function MachineLabels({ v, compact, now }: { v: View; compact?: boolean; now: number }) {
  const { m } = v;
  const st = v.worker;
  const pid = v.live ? String(v.live.pid) : v.exited ? String(v.exited.pid) : '—';
  const { waiting: w, approved: a } = beltActions(m);
  const moving = settling(m, v.s.transitions, now);
  const lastEntry = m.ledger.length ? m.ledger[m.ledger.length - 1].no : 0;
  const word = { none: 'none', running: 'running', killed: 'killed', exited: 'exited', closed: 'closed', unavailable: 'unavailable' }[st];
  return (
    <>
      <div data-anchor="worker" class={`callout callout-worker ${st === 'running' ? '' : 'is-dead'}`}>
        <span class="callout-body">
          <span class="callout-k">
            {compact ? 'pid ' : 'Worker · pid '}
            <Scramble value={pid} sr={false} />
          </span>
          <span class="callout-v">{v.seedMode ? 'none' : word}</span>
        </span>
      </div>
      {!compact && (
        <div data-anchor="gate" class="callout">
          <span class="callout-body">
            <span class="callout-k">Gate</span>
            <span class="callout-v">{v.waits.length ? 'HOLD' : 'clear'}</span>
          </span>
        </div>
      )}
      {!compact && (
        <div data-anchor="ledger" class="callout">
          <span class="callout-body">
            <span class="callout-k">Ledger</span>
            <span class="callout-v">
              last #<Scramble value={pad4(lastEntry)} sr={false} />
            </span>
          </span>
        </div>
      )}
      {/* A compact drawing has room for fewer tags; tokens past these still show, untagged. */}
      {[...(compact ? w.slice(0, 1) : w), ...(compact ? a.slice(0, 1) : a)].map((x) => (
        <div key={x.id} data-token={x.id} class={`tok tok-${x.state === 'Waiting' ? 'wait' : 'held'}`}>
          <span class="tok-id">{x.id}</span>
          {!compact && <span class="tok-amt">{money(x.cents)}</span>}
          <span class="tok-state">{x.state === 'Waiting' ? 'Waiting' : st === 'running' ? 'Approved · next' : 'Approved · held'}</span>
        </div>
      ))}
      {moving.map(({ a: x }) => (
        <div key={`s-${x.id}`} data-token={x.id} class={`tok ${x.state === 'Applied' ? 'tok-held' : 'tok-conflict'}`}>
          <span class="tok-id">{x.id}</span>
          {!compact && <span class="tok-amt">{money(x.cents)}</span>}
          <span class="tok-state">{x.state === 'Applied' ? `Applied · #${pad4(x.entry ?? 0)}` : 'DomainConflict'}</span>
        </div>
      ))}
    </>
  );
}

// ---- the console -------------------------------------------------------------------------------------------------

export function Console({ route, store }: { route: Route; store: ConsoleStore }) {
  const s = useStore(store);
  const wide = useMedia('(min-width: 1000px)');
  // Below 1200 px the drawing sits in a narrow centre column, so it takes the phone's compact labels.
  const roomy = useMedia('(min-width: 1200px)');
  const [tab, setTab] = useState<'gate' | 'ledger' | 'events'>('gate');
  const [, tick] = useState(0);
  const local = useMemo(isLocalRun, []);

  // A ticket arrives as ?run=R-12&intent=<request id>. A link only puts it on the console; it goes by itself only when
  // the overview's "Take it to the gate" click armed it (lib/ticketLink.ts). Every new address is read once, so the
  // same link opened again is read again.
  useEffect(() => {
    if (route.name !== 'console' || !route.query.has('run')) return;
    history.replaceState(null, '', '#/console');
    const { ticket, note } = readTicketLink(route.query);
    if (note) store.note(note);
    if (!ticket) return;
    store.setTicket(ticket);
    if (ticket.armed && store.s.phase === 'live') void store.sendTicket();
  }, [route]);

  // Re-render once the drawing's transitions have finished, so their tags leave with them.
  useEffect(() => {
    const end = Math.max(0, ...s.transitions.map((t) => t.start + t.dur));
    const wait = end - performance.now();
    if (wait <= 0) return;
    const id = setTimeout(() => tick((n) => n + 1), wait + 60);
    return () => clearTimeout(id);
  }, [s.transitions]);

  const v = view(s);
  const st = story(v);
  const now = performance.now();
  const queue = v.seedMode ? [] : [...v.held, ...v.waits];
  const label = v.seedMode
    ? 'Machine view. No sandbox yet: the belt is empty and no worker runs.'
    : `Machine view. ${st.head} ${v.waits.length} waiting at the gate, ${v.held.length} approved, ${v.m.ledger.length} ledger entries.`;
  // The drawing reads the store when it paints, so a paint that a change triggers draws that change.
  const vm = useMemo(
    () =>
      (r: boolean): ViewModel =>
        deriveConsoleView({ model: store.s.model, transitions: store.s.transitions, now: performance.now(), reduced: r, closing: store.s.sandbox?.status === 'closing' }),
    [store],
  );
  const moving = useMemo(() => () => animating(store.s.transitions, performance.now()), [store]);
  const sub = useMemo(() => (fn: () => void) => store.subscribe(fn), [store]);
  const resetWhy = v.seedMode
    ? 'Nothing to reset before the demo starts.'
    : v.closing
      ? 'Resetting…'
      : v.breaker
        ? "This sandbox's drain is failing."
        : v.m.seq === 0
          ? 'This generation has no ledger yet.'
          : null;

  const gate = (
    <div class="gate-col">
      <div class="col-head">
        <h2 id="gate-h" class="col-h" tabIndex={-1}>
          At the gate
        </h2>
        <p class="col-sub mono">{v.seedMode ? `${s.seed?.example_proposals.length ?? 0} examples · not loaded` : `${v.waits.length} waiting · ${v.held.length} approved`}</p>
      </div>
      <TicketCard v={v} store={store} />
      {v.seedMode ? (
        s.seed ? (
          <ul class="tags">
            {s.seed.example_proposals.map((p) => (
              <ExampleCard key={p.action_id} p={p} seed={s.seed!} />
            ))}
          </ul>
        ) : null
      ) : queue.length ? (
        <ul class="tags">
          {queue.map((a) => (
            <TagCard key={a.id} a={a} v={v} store={store} />
          ))}
        </ul>
      ) : (
        <p class="empty">Nothing at the gate. New proposals come from the example runs.</p>
      )}
      {!v.seedMode && <Settled m={v.m} />}
      <p class="policy mono">policy v1 · threshold {money(v.threshold)} · at or over waits for a person</p>
    </div>
  );

  const machine = (frame: 'story' | 'phone', rect: [number, number, number, number], compact: boolean) => (
    <Machine vm={vm} subscribe={sub} moving={moving} frame={frame} rect={rect} gl avoid label={label}>
      <MachineLabels v={v} compact={compact} now={now} />
    </Machine>
  );

  return (
    <div class={`console tone-${st.tone}`} data-phase={s.phase} data-seq={v.m.seq} data-generation={v.m.generation}>
      <p class="sr-only" aria-live="polite" aria-atomic="true">
        {s.notice?.text ?? ''}
      </p>
      <div class="story">
        <div class="story-lamp" aria-hidden="true" />
        <div class="story-text">
          <h1 class="story-h" tabIndex={-1}>
            {st.head}
          </h1>
          <p class="story-sub">{st.sub}</p>
          {alerts(v).map((t) => (
            <p key={t} class="story-alert" role="status">
              {t}
            </p>
          ))}
          {s.notice && s.phase !== 'ended' && <p class={`story-note note-${s.notice.tone}`}>{s.notice.text}</p>}
        </div>
        <div class="story-side">
          <p class="sim-plate sim-plate-inline">
            <span class="sim-plate-dot" aria-hidden="true" />
            {local ? 'Local run' : 'Synthetic ledger'}
            {local && <span class="plate-long"> · synthetic ledger</span>}
          </p>
          <button
            type="button"
            class="btn btn-line btn-sm"
            aria-disabled={!!resetWhy || s.busy === 'reset'}
            aria-describedby="reset-why"
            onClick={() => (resetWhy ? store.note(`Reset is unavailable. ${resetWhy}`) : void store.reset())}
          >
            Reset demo
          </button>
          <p id="reset-why" class="sr-only">
            {resetWhy ?? 'Closes this generation, finishes its approved credits, then opens the next one.'}
          </p>
        </div>
      </div>

      {wide ? (
        <div class="console-grid">
          <div class="scroll-col" role="region" aria-label="At the gate" tabIndex={0}>
            {gate}
          </div>
          <div class="center-col">
            <div class="console-machine">{machine('story', [0.02, 0.2, 0.98, 0.98], !roomy)}</div>
            <div class="center-low">
              <ProcessCard v={v} />
              <Controls v={v} store={store} />
            </div>
            <div class="log-row" role="region" aria-label="Event log" tabIndex={0}>
              <EventLog v={v} rows={14} />
            </div>
          </div>
          <div class="right-col scroll-col" role="region" aria-label="Synthetic ledger" tabIndex={0}>
            <Ledger v={v} />
          </div>
        </div>
      ) : (
        <div class="console-phone">
          <div class="console-machine">{machine('phone', [0, 0.16, 1, 1], true)}</div>
          <Controls v={v} store={store} />
          <ProcessCard v={v} />
          <div class="tabs" role="tablist" aria-label="Console panels">
            {(
              [
                ['gate', `Gate · ${v.seedMode ? (s.seed?.example_proposals.length ?? 0) : queue.length}`],
                ['ledger', `Ledger · ${v.m.ledger.length}`],
                ['events', 'Events'],
              ] as const
            ).map(([k, l]) => (
              <button
                key={k}
                type="button"
                role="tab"
                id={`tab-${k}`}
                aria-selected={tab === k}
                aria-controls={`panel-${k}`}
                tabIndex={tab === k ? 0 : -1}
                class="tab"
                onClick={() => setTab(k)}
                onKeyDown={(e) => {
                  const order = ['gate', 'ledger', 'events'] as const;
                  const i = order.indexOf(k);
                  if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
                    const n = order[(i + (e.key === 'ArrowRight' ? 1 : 2)) % 3];
                    setTab(n);
                    (document.getElementById(`tab-${n}`) as HTMLElement | null)?.focus();
                  }
                }}
              >
                {l}
              </button>
            ))}
          </div>
          <div class="tab-panel" role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
            {tab === 'gate' ? gate : tab === 'ledger' ? <Ledger v={v} /> : <EventLog v={v} rows={14} />}
          </div>
        </div>
      )}
    </div>
  );
}
