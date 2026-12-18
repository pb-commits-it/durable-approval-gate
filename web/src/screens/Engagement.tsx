import type { ComponentChildren } from 'preact';
import { useEffect, useMemo, useRef, useState } from 'preact/hooks';
import { Machine } from '../scene/Machine';
import type { TokenV, ViewModel, Focus } from '../scene/build';
import { project, type Frame, type V3 } from '../scene/iso';
import { X } from '../scene/build';
import { ATTRACT_BEATS, THRESHOLD_CENTS } from '../lib/illustration';
import { deriveView } from '../scene/view';
import { newRequestId } from '../lib/api';
import { armTicket } from '../lib/ticketLink';
import { attractAt, attractSettled, beatAt, LOOP_MS, STILL_BEAT } from '../lib/attract';
import { useReducedMotion, useSim } from '../lib/motion';
import { matchRun, RUNS, type ExampleRun } from '../lib/runs';
import { money, opLabel, span } from '../lib/format';
import { href } from '../lib/route';
import { Scramble } from '../ui/Scramble';

// ---- hero -----------------------------------------------------------------------

function useWide(): boolean {
  const q = '(min-width: 900px)';
  const [w, set] = useState(() => matchMedia(q).matches);
  useEffect(() => {
    const m = matchMedia(q);
    const on = () => set(m.matches);
    m.addEventListener('change', on);
    return () => m.removeEventListener('change', on);
  }, []);
  return w;
}

function Hero() {
  const reduced = useReducedMotion();
  const wide = useWide();
  const [sim, setSim] = useState(() => attractAt(STILL_BEAT));
  const [glOn, setGlOn] = useState(false);
  const [beat, setBeat] = useState(STILL_BEAT);
  const [paused, setPaused] = useState(false);
  const loopStart = useRef(0);
  // The simulation on screen. A loop tick still running for one that a stage selection replaced stops there, so it
  // can't set the stage back to the old one's.
  const live = useRef(sim);
  const s = useSim(sim);
  const subscribe = useMemo(() => (fn: () => void) => sim.subscribe(fn), [sim]);

  useEffect(() => {
    if (!glOn || reduced || paused) return;
    let raf = 0;
    let last = performance.now();
    let cur = sim;
    const tick = (t: number) => {
      if (cur !== live.current) return;
      const dt = Math.min(100, t - last);
      last = t;
      if (!document.hidden) {
        cur.advance(dt);
        // Every pass replays the same story from the same seed, so the loop only ever proposes A-1042, the ID the
        // console and the architecture section give the $1,240.00 credit.
        if (cur.s.now - loopStart.current >= LOOP_MS) {
          cur = attractAt(0, 0);
          loopStart.current = 0;
          live.current = cur;
          setSim(cur);
        }
        const b = beatAt(cur.s.now - loopStart.current);
        setBeat((x) => (x === b ? x : b));
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [glOn, reduced, sim, paused]);

  const jump = (b: number) => {
    loopStart.current = 0;
    // Playing, a stage starts and the loop runs on from there. Paused, with reduced motion, or before the drawing
    // upgrades (none of which run the loop), it shows the stage's finished frame, which agrees with its caption.
    const still = paused || reduced || !glOn;
    const next = still ? attractSettled(b) : attractAt(b, b === 0 ? 1600 : 1100);
    live.current = next;
    setSim(next);
    setBeat(b);
  };

  const w = sim.currentRun();
  const dead = sim.lastExited();
  const status = s.worker.status;
  const pid = status === 'running' && w ? String(w.pid) : status === 'dead' && dead ? String(dead.pid) : '—';
  const up =
    status === 'running' && w
      ? span(s.now - w.startedAt)
      : status === 'dead' && dead && dead.exitedAt != null
        ? span(dead.exitedAt - dead.startedAt)
        : '00:00:00';
  const held = s.actions.filter((a) => a.state === 'Approved').length;
  const waiting = s.actions.filter((a) => a.state === 'Waiting').length;
  const total = s.ledger.reduce((n, e) => n + e.cents, 0);
  const stateWord = status === 'running' ? 'running' : status === 'starting' ? 'starting' : 'killed';
  const label = `Illustration of the approval gate's steps. ${ATTRACT_BEATS[beat].title}: ${ATTRACT_BEATS[beat].text} Worker ${stateWord}. ${held} approved and held, ${waiting} waiting, ${s.ledger.length} ledger entries.`;

  return (
    <section class="hero" aria-labelledby="hero-h">
      <div class="hero-machine">
        <Machine
          vm={(r) => deriveView(sim.s, { reduced: r, belt: !paused })}
          subscribe={subscribe}
          frame={wide ? 'full' : 'phone'}
          rect={wide ? [0.03, 0.2, 0.97, 0.785] : [0.01, 0.18, 0.99, 0.99]}
          optsKey={paused ? 'p' : 'r'}
          gl
          avoid
          keepOut=".readouts, .sim-plate, .fig"
          onGl={setGlOn}
          label={label}
        >
          {wide && (
            <div data-anchor="agent" class="callout">
              <span class="balloon">1</span>
            </div>
          )}
          <div data-anchor="gate" class="callout">
            <span class="balloon">2</span>
          </div>
          <div data-anchor="worker" class={`callout ${status === 'dead' ? 'is-dead' : ''}`}>
            <span class="balloon">3</span>
            <span class="callout-body callout-short">
              <span class="callout-v">
                {status === 'dead' ? (wide ? 'Worker · killed' : 'Killed') : status === 'starting' ? (wide ? 'Worker · starting' : 'Starting') : 'Worker'}
              </span>
            </span>
          </div>
          <div data-anchor="ledger" class="callout callout-left">
            <span class="balloon">4</span>
          </div>
          {s.actions
            .filter((a) => a.state === 'Waiting' || a.state === 'Approved')
            .map((a) => (
              <div key={a.id} data-token={a.id} class={`tok tok-${a.state === 'Waiting' ? 'wait' : 'held'}`}>
                <span class="tok-id">{a.id}</span>
                <span class="tok-amt">{money(a.cents)}</span>
                <span class="tok-state">{a.state === 'Waiting' ? 'Waiting' : s.flight?.action === a.id ? 'Approved · in the press' : 'Approved · held'}</span>
              </div>
            ))}
        </Machine>
        <p class="sim-plate">
          <span class="sim-plate-dot" aria-hidden="true" />
          Illustration{glOn && !reduced && !paused ? ' · looping' : ' · still frame'}
        </p>
        <p class="fig">
          <span class="fig-no">Fig. 07</span>
          <span class="fig-parts">
            {wide && (
              <span>
                <b class="fig-b">1</b> Agent
              </span>
            )}
            <span>
              <b class="fig-b">2</b> Gate
            </span>
            <span>
              <b class="fig-b">3</b> Worker
            </span>
            <span>
              <b class="fig-b">4</b> Ledger
            </span>
          </span>
        </p>
        <dl class="readouts" aria-label="Illustration readouts">
          <div class={`ro ro-state ro-${status}`}>
            <dt>State</dt>
            <dd>{status === 'running' ? 'Running' : status === 'starting' ? 'Starting' : 'Killed'}</dd>
          </div>
          <div class={`ro ro-pid ${status === 'dead' ? 'ro-dead' : ''}`}>
            <dt>Pid</dt>
            <dd>
              <Scramble value={pid} />
            </dd>
          </div>
          <div class="ro ro-up">
            <dt>{status === 'dead' ? 'Up at kill' : 'Uptime'}</dt>
            <dd>
              <Scramble value={up} />
            </dd>
          </div>
          <div class="ro ro-n">
            <dt>Queue</dt>
            <dd>
              <Scramble value={String(waiting)} />
            </dd>
          </div>
          <div class={`ro ro-n ${held ? 'ro-held' : ''}`}>
            <dt>Held</dt>
            <dd>
              <Scramble value={String(held)} />
            </dd>
          </div>
          <div class="ro ro-ledger">
            <dt>Ledger</dt>
            <dd>
              <Scramble value={String(s.ledger.length).padStart(4, '0')} />
              <span class="ro-sub">
                <Scramble value={money(total)} />
              </span>
            </dd>
          </div>
          <div class="ro ro-n">
            <dt>Events</dt>
            <dd>
              <Scramble value={String(s.seq)} />
            </dd>
          </div>
          <div class="ro ro-n">
            <dt>Kills</dt>
            <dd>
              <Scramble value={String(s.kills)} />
            </dd>
          </div>
        </dl>
      </div>

      <div class="hero-copy">
        <p class="eyebrow mono">Project 07 · Durable approval gate</p>
        <h1 id="hero-h" class="hero-h" tabIndex={-1}>
          Kill the worker. <span class="hero-h-2">The approval holds.</span>
        </h1>
        <p class="hero-lead">
          Cotter &amp; Key's support agent proposes credits and returns. Anything at or over {money(THRESHOLD_CENTS)} waits at
          the gate for a person. Once it's approved, a crash can't lose it, and a restart posts it to the ledger once.
        </p>
        <p class="hero-illus">Illustration of the steps; the console runs the real service.</p>
        <Ticket />
      </div>

      <div class="beats-wrap">
        <ol class="beats" aria-label="The loop, step by step">
          {ATTRACT_BEATS.map((b, i) => (
            <li key={b.key} class={`beat ${i === beat ? 'is-on' : ''} beat-${b.key}`}>
              <button type="button" class="beat-btn" aria-pressed={i === beat} onClick={() => jump(i)}>
                <span class="beat-title">{b.title}</span>
                <span class="sr-only">{b.text}</span>
              </button>
            </li>
          ))}
        </ol>
        <div class={`beat-foot beat-foot-${ATTRACT_BEATS[beat].key}`}>
          <p class="beat-caption" aria-hidden="true">
            {ATTRACT_BEATS[beat].text}
          </p>
          {glOn && !reduced && (
            <button type="button" class="beat-pause" onClick={() => setPaused((x) => !x)} aria-pressed={paused}>
              {paused ? 'Play loop' : 'Pause loop'}
            </button>
          )}
        </div>
      </div>
    </section>
  );
}

// ---- the ticket input: picks an example run and hands it to the console ----------------

const CHIP_ORDER = ['R-12', 'R-15', 'R-14', 'R-16', 'R-13'];

function Ticket() {
  const [text, setText] = useState('');
  const [run, setRun] = useState<ExampleRun | null>(null);
  const [matched, setMatched] = useState(true);
  const [shown, setShown] = useState(0);
  // Counts submissions, so a second ticket that picks the same example still plays it again.
  const [take, setTake] = useState(0);
  const reduced = useReducedMotion();
  const out = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!run) return;
    if (reduced) {
      setShown(run.steps.length + 1);
      return;
    }
    setShown(0);
    let i = 0;
    const id = setInterval(() => {
      i++;
      setShown(i);
      if (i > run.steps.length) clearInterval(id);
    }, 420);
    return () => clearInterval(id);
  }, [run, take, reduced]);

  const submit = (e: Event) => {
    e.preventDefault();
    const m = matchRun(text.trim() || RUNS[0].ask);
    setShown(reduced ? m.run.steps.length + 1 : 0);
    setRun(m.run);
    setMatched(m.matched);
    setTake((t) => t + 1);
    requestAnimationFrame(() => out.current?.focus());
  };

  const verdict = run
    ? run.refuse
      ? `Under ${money(THRESHOLD_CENTS)}, so policy decides, but the gate will refuse it: ${run.refuse}`
      : run.cents >= THRESHOLD_CENTS
        ? `${money(run.cents)} is at or over ${money(THRESHOLD_CENTS)}, so it waits at the gate for a person.`
        : `${money(run.cents)} is under ${money(THRESHOLD_CENTS)}, so policy approves it through the same transaction.`
    : '';

  return (
    <div class="ticket">
      <form class="ticket-form" onSubmit={submit}>
        <div class="ticket-head">
          <label for="ticket-text" class="ticket-label">
            Hand the agent a ticket
          </label>
          <span class="rec-chip mono">
            <span class="rec-dot" aria-hidden="true" />
            Fixed examples · no model runs
          </span>
        </div>
        <div class="ticket-row">
          <textarea
            id="ticket-text"
            class="ticket-text"
            rows={2}
            maxLength={280}
            value={text}
            placeholder="Two housings arrived cracked. Customer wants a credit."
            onInput={(e) => setText((e.target as HTMLTextAreaElement).value)}
            aria-describedby="ticket-note"
            autoComplete="off"
            spellcheck={false}
          />
          <button type="submit" class="btn btn-ink">
            Show example
          </button>
        </div>
        <div class="ticket-chips" role="group" aria-label="Example tickets">
          {CHIP_ORDER.map((id) => {
            const r = RUNS.find((x) => x.id === id)!;
            return (
              <button key={r.id} type="button" class="chip" onClick={() => setText(r.ask)}>
                <span class="chip-amt mono">{money(r.cents)}</span> {r.chip}
              </button>
            );
          })}
        </div>
        <p id="ticket-note" class="ticket-note">
          Your words only pick the closest of five examples. They are never sent or kept; taking an example to the gate sends only its run ID.
        </p>
      </form>

      {run && (
        <div class="playback" ref={out} tabIndex={-1} role="region" aria-labelledby="pb-h">
          <div class="playback-head">
            <h2 id="pb-h" class="playback-h mono">
              Example run {run.id} · ticket {run.ticket}
            </h2>
            <p class="playback-meta mono">Written for this demo; no model ran.</p>
            {!matched && <p class="playback-meta mono">No example matched your words, so this is the first one.</p>}
          </div>
          <ol class="playback-steps" aria-live="polite">
            {run.steps.slice(0, shown).map((st, i) => (
              <li key={i} class="playback-step">
                <span class="mono playback-n">{String(i + 1).padStart(2, '0')}</span>
                {st}
              </li>
            ))}
          </ol>
          {shown > run.steps.length && (
            <div class="proposal">
              <p class="proposal-line">
                <span class="proposal-k mono">Proposal</span>
                <strong>
                  {opLabel(run.op)} {money(run.cents)}
                </strong>{' '}
                to {run.account} · line {run.line}
              </p>
              <p class="proposal-verdict">{verdict}</p>
              <a
                class="btn btn-green"
                href={href('console', { run: run.id })}
                onClick={(e) => {
                  // One request id per click, and this click arms the ticket to go by itself once the console has a
                  // sandbox; a retry of the same click is saved once.
                  e.preventDefault();
                  const intent = newRequestId('ticket');
                  armTicket(run.id, intent);
                  location.hash = href('console', { run: run.id, intent });
                }}
              >
                Take it to the gate
              </a>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// ---- the desk: what the demo is for -------------------------------------------------------

function Desk() {
  return (
    <section class="desk" aria-labelledby="desk-h">
      <h2 id="desk-h" class="sec-h">
        Credits of $500 or more require approval.
      </h2>
      <p class="desk-p">
        Cotter &amp; Key handles credit and return requests. An agent drafts each credit from a ticket, and credits of $500
        or more wait for your approval. The design saves that approval before the worker posts the credit, because a crash
        between the two must not lose the credit or pay it twice.
      </p>
      <a class="link-arrow" href={href('proof')}>
        Planned crash tests
      </a>
    </section>
  );
}

// ---- architecture: the machine, exploded ---------------------------------------------

interface Step {
  focus: Exclude<Focus, null>;
  title: string;
  text: string;
  /** The ADR 001 state transition this step makes, shown with it. */
  code?: string;
  /** Implementation notes, behind a disclosure. */
  tech: string;
}

const STEPS: Step[] = [
  {
    focus: 'agent',
    title: 'The agent proposes',
    text: 'The agent reads a ticket and proposes a credit or a return. Here the proposals are fixed examples written for the demo, and no model runs.',
    tech: 'Each proposal arrives as POST actions { client_request_id, run_id, step }.',
  },
  {
    focus: 'gate',
    title: 'The gate holds $500 or more',
    text: 'A credit of $500.00 or more waits here for a person. Approving it saves the approval, reserves the amount and logs the event together, before the page confirms it.',
    code: 'Waiting → Approved',
    tech: 'Approval is one BEGIN IMMEDIATE transaction: reservation, state and event commit together, and the 200 response goes out only after COMMIT.',
  },
  {
    focus: 'worker',
    title: 'The worker can be killed anytime',
    text: "A worker posts approved credits, and it can be killed at any instruction. Work it hadn't committed leaves nothing behind to undo.",
    tech: 'Each worker is a child of one coordinator, signalled and reaped only through its pidfd: pidfd_send_signal(pidfd, SIGKILL).',
  },
  {
    focus: 'ledger',
    title: 'Six writes in one transaction',
    text: 'The worker re-reads the credit, then uses up the reservation and writes the receipt, the ledger entry, the balance, the event and the new state together. All six land, or none do.',
    code: 'Approved → Applied',
    tech: 'The six writes share one BEGIN IMMEDIATE transaction; none of them is visible until COMMIT.',
  },
  {
    focus: 'coord',
    title: 'A restart posts what was approved',
    text: "The coordinator logs the dead worker's exit and starts a new one. The new worker finds approved credits that haven't posted and posts each one once.",
    tech: 'The coordinator reaps the worker through its pidfd and logs signal 9. The new worker runs a recovery scan (worker.recovery_scan) for committed Approved actions before it takes new work.',
  },
  {
    focus: 'conflict',
    title: 'Order already returned',
    text: 'If the order line has already been returned, the worker writes a conflict receipt and leaves the ledger unchanged.',
    code: 'Approved → DomainConflict',
    tech: 'The worker writes a rejected_domain_conflict receipt. DomainConflict is terminal and never retried.',
  },
];

const WRITES = [
  'reservation → consumed',
  'receipt → applied',
  'ledger_entry #0008',
  'account_balance + $1,240.00',
  'event · action.applied',
  'action.state = Applied',
];

/** Sets a code label, drawing each " → " (the mono face has no arrow glyph); screen readers hear "to". */
function Code({ text }: { text: string }) {
  const out: ComponentChildren[] = [];
  text.split(' → ').forEach((part, i) => {
    if (i) out.push(<span key={`a${i}`} class="arrow" aria-hidden="true" />, <span key={`t${i}`} class="sr-only"> to </span>);
    out.push(part);
  });
  return <>{out}</>;
}

/** The six writes are staged inside one transaction and become visible together at COMMIT. */
function WriteList({ staged, committed }: { staged: number; committed: boolean }) {
  return (
    <div class={`writes ${committed ? 'is-committed' : ''}`}>
      <p class="writes-h mono">
        <span>One transaction</span>
        <span class="writes-state">{committed ? 'COMMIT · all six visible at once' : `${staged} of 6 staged · none visible yet`}</span>
      </p>
      <ol class="writes-list mono">
        {WRITES.map((w, i) => (
          <li key={w} class={i < staged ? 'is-staged' : ''}>
            <Code text={w} />
          </li>
        ))}
      </ol>
    </div>
  );
}

function ArchHead() {
  return (
    <header class="sec-head">
      <h2 id="arch-h" class="sec-h">
        Architecture
      </h2>
      <p class="sec-sub">Follow a credit from proposal to approval, worker restart and ledger entry.</p>
    </header>
  );
}

function StepBody({ s, i, staged, committed }: { s: Step; i: number; staged: number; committed: boolean }) {
  return (
    <>
      <p class="arch-step-p">{s.text}</p>
      {i === 3 && <WriteList staged={staged} committed={committed} />}
      {s.code && (
        <p class="arch-step-code mono">
          <Code text={s.code} />
        </p>
      )}
      <details class="tech arch-tech">
        <summary class="arch-tech-s">Technical detail</summary>
        <p class="tech-p">{s.tech}</p>
      </details>
    </>
  );
}

const smooth = (a: number, b: number, x: number) => {
  const t = Math.max(0, Math.min(1, (x - a) / (b - a)));
  return t * t * (3 - 2 * t);
};

function archVM(step: number, explode: number, writes: number, t: number, reduced: boolean): ViewModel {
  const tokens: TokenV[] = [{ id: 'A-1043', p: [X.queue0, 1, 0], fill: 'hold', style: 0, label: 'A-1043', tag: 'wait', fresh: false }];
  if (step === 3) tokens.push({ id: 'A-1042', p: [X.press, 1, 0], fill: 'enamel', style: 0, label: 'A-1042', tag: 'flight', fresh: false });
  else tokens.push({ id: 'A-1042', p: [X.stage0, 1, 0], fill: 'enamel', style: 0, label: 'A-1042', tag: 'held', fresh: false });
  if (step === 5) tokens.push({ id: 'A-1039', p: [X.press - 0.45, 0.3, 2.5], fill: 'stop', style: 0, label: 'A-1039', tag: 'conflict', fresh: false });
  const cyc = (period: number) => (reduced ? 0.6 : (t % period) / period);
  return {
    t,
    ghost: step === 2 ? 1 : 0,
    killFlash: 0,
    pilot: step === 2 ? 'off' : 'on',
    ram: step === 3 ? 0.55 + 0.45 * writes : 0,
    boom: 0,
    holdLamp: true,
    recLamp: step === 0,
    tokens,
    sheets: 7,
    moving: null,
    newSheet: step === 3 && writes > 0.98 ? 1 : 0,
    rollers: reduced || step === 2 ? 0 : t * 0.45,
    pulses: step === 4 ? [{ path: 'restart', p: cyc(1.6) }] : step === 1 ? [{ path: 'approve', p: cyc(1.4) }] : [],
    explode,
    focus: STEPS[step].focus,
    writes: step === 3 ? writes : null,
    commitFlash: 0,
  };
}

/** Desktop: the drawing stays beside the steps and comes apart as they scroll past. */
function ArchScroll() {
  const reduced = useReducedMotion();
  const [step, setStep] = useState(0);
  const [key, setKey] = useState('');
  const sec = useRef<HTMLElement>(null);
  const live = useRef({ explode: 0, writes: 0, step: 0, t: 0 });

  useEffect(() => {
    const el = sec.current!;
    let raf = 0;
    let near = false;
    const measure = () => {
      raf = 0;
      if (!near) return;
      const steps = Array.from(el.querySelectorAll<HTMLElement>('.arch-step'));
      const vh = innerHeight;
      // Where the reader's eye is: just past mid-screen, beside the diagram.
      const line = vh * 0.55;
      el.dataset.readLine = (line / vh).toFixed(3);
      let best = 0;
      let bestD = Infinity;
      steps.forEach((s, i) => {
        const r = s.getBoundingClientRect();
        const d = Math.abs(r.top + r.height / 2 - line);
        if (d < bestD) {
          bestD = d;
          best = i;
        }
      });
      const r = el.getBoundingClientRect();
      const p = Math.max(0, Math.min(1, (vh * 0.6 - r.top) / Math.max(1, r.height - vh * 0.2)));
      const ex = smooth(0.04, 0.2, p) * (1 - smooth(0.8, 0.96, p));
      const w = steps[3]?.getBoundingClientRect();
      const local = w ? (line - w.top) / Math.max(1, w.height) : 0;
      const q = smooth(0.36, 0.7, local);
      const explode = reduced ? (best === 0 || best === 5 ? 0.35 : 0.85) : ex;
      const writes = reduced ? 1 : q;
      // The scene's clock is the scroll position, so nothing moves unless the reader scrolls.
      const t = reduced ? 0 : -r.top / 420;
      live.current = { explode, writes, step: best, t };
      setStep((x) => (x === best ? x : best));
      const k = `${best}:${Math.round(explode * 16)}:${Math.round(writes * 16)}:${Math.round(t * 8)}`;
      setKey((x) => (x === k ? x : k));
    };
    const on = () => {
      if (!raf) raf = requestAnimationFrame(measure);
    };
    // Away from the viewport the section skips layout, and measuring it would force one.
    const io = new IntersectionObserver(
      (es) => {
        near = es.some((e) => e.isIntersecting);
        if (near) on();
      },
      { rootMargin: '100% 0px' },
    );
    io.observe(el);
    addEventListener('scroll', on, { passive: true });
    addEventListener('resize', on);
    return () => {
      io.disconnect();
      removeEventListener('scroll', on);
      removeEventListener('resize', on);
      cancelAnimationFrame(raf);
    };
  }, [reduced]);

  const vm = (r: boolean) => {
    const l = live.current;
    return archVM(l.step, l.explode, l.writes, l.t, r);
  };
  const cur = STEPS[step];
  const w16 = Number(key.split(':')[2] ?? 0);
  const merged = w16 >= 9;
  const staged = merged ? 6 : Math.floor((w16 * 7) / 9);

  return (
    <section class="arch" ref={sec} aria-labelledby="arch-h">
      <ArchHead />
      <div class="arch-wrap">
        <div class="arch-stage">
          <Machine
            vm={vm}
            frame="arch"
            rect={[0.02, 0.04, 0.96, 0.92]}
            gl
            optsKey={key}
            label={`Exploded view of the machine, part ${step + 1} of 6 highlighted: ${cur.title}.`}
          >
            {STEPS.map((s, i) => (
              <div key={s.focus} data-anchor={s.focus} class={`bln ${i === step ? 'is-on' : ''}`}>
                <span class="bln-n">{i + 1}</span>
              </div>
            ))}
            {step === 3 && merged && (
              <div key="commit" data-anchor="write0" class="write-label write-commit mono">
                COMMIT
              </div>
            )}
          </Machine>
          <p class="arch-caption mono" aria-hidden="true">
            <span class="arch-caption-n">{step + 1}/6</span> <Code text={cur.code ?? cur.title} />
          </p>
        </div>
        <ol class="arch-steps">
          {STEPS.map((s, i) => (
            <li key={s.focus} class={`arch-step ${i === step ? 'is-on' : ''}`}>
              <p class="arch-step-n" aria-hidden="true">
                {i + 1}
              </p>
              <h3 class="arch-step-h">{s.title}</h3>
              <StepBody s={s} i={i} staged={staged} committed={merged} />
            </li>
          ))}
        </ol>
      </div>
    </section>
  );
}

// Each part's extent in the exploded drawing, for the phone's close-up of it (build.ts places the parts).
const STILL_EXPLODE = 0.85;
const PART_BOX: Record<Exclude<Focus, null>, (e: number) => [V3, V3]> = {
  agent: (e) => [[-12.2 - 2.2 * e, 0, -1.3], [-8.6 - 2.2 * e, 2.55, 1.3]],
  gate: (e) => [[-5.3 - 1.1 * e, 0, -1.5], [-3.5 - 1.1 * e, 3.1, 2.95]],
  worker: (e) => [[1.8 + 0.4 * e, 0, -1.45], [4.6 + 0.4 * e, 5.85 + 1.7 * e, 1.45]],
  ledger: (e) => [[5.5 + 2 * e, 0, -1.25], [8.5 + 2 * e, 2.8, 1.25]],
  coord: (e) => [[2.0, 0, -4.4 - 1.6 * e], [4.4, 3.95, -2.9 - 1.6 * e]],
  conflict: (e) => [[2.3 + 0.4 * e, 0, 1.9], [4.1 + 0.4 * e, 0.6, 3.1]],
};

/** The viewBox of a 4:3 close-up around one part of a painted drawing. */
function cropBox(f: Frame, k: Exclude<Focus, null>): string {
  const [lo, hi] = PART_BOX[k](STILL_EXPLODE);
  let x0 = Infinity;
  let y0 = Infinity;
  let x1 = -Infinity;
  let y1 = -Infinity;
  for (const x of [lo[0], hi[0]])
    for (const y of [lo[1], hi[1]])
      for (const z of [lo[2], hi[2]]) {
        const [px, py] = project(f, [x, y, z]);
        x0 = Math.min(x0, px);
        x1 = Math.max(x1, px);
        y0 = Math.min(y0, py);
        y1 = Math.max(y1, py);
      }
  let w = (x1 - x0) * 1.25;
  let h = (y1 - y0) * 1.25;
  if (w / h < 4 / 3) w = (h * 4) / 3;
  else h = (w * 3) / 4;
  const cx = (x0 + x1) / 2;
  const cy = (y0 + y1) / 2;
  return `${(cx - w / 2).toFixed(1)} ${(cy - h / 2).toFixed(1)} ${w.toFixed(1)} ${h.toFixed(1)}`;
}

function archStillVM(): ViewModel {
  return {
    t: 0,
    ghost: 0,
    killFlash: 0,
    pilot: 'on',
    ram: 0,
    boom: 0,
    holdLamp: true,
    recLamp: false,
    tokens: [
      { id: 'A-1043', p: [X.queue0, 1, 0], fill: 'hold', style: 0, label: 'A-1043', tag: 'wait', fresh: false },
      { id: 'A-1042', p: [X.stage0, 1, 0], fill: 'enamel', style: 0, label: 'A-1042', tag: 'held', fresh: false },
      { id: 'A-1039', p: [X.press - 0.45, 0.3, 2.5], fill: 'stop', style: 0, label: 'A-1039', tag: 'conflict', fresh: false },
    ],
    sheets: 7,
    moving: null,
    newSheet: 0,
    rollers: 0,
    pulses: [],
    explode: STILL_EXPLODE,
    focus: null,
    writes: null,
    commitFlash: 0,
  };
}

/** Phone: one compact drawing in the page, then the six steps, each with a close-up of its part from that drawing. */
function ArchPhone() {
  const [paint, setPaint] = useState<{ id: string; f: Frame } | null>(null);
  return (
    <section class="arch" aria-labelledby="arch-h">
      <ArchHead />
      <figure class="arch-fig">
        <div class="arch-still">
          <Machine
            vm={archStillVM}
            frame="arch"
            rect={[0.02, 0.03, 0.98, 0.97]}
            label="Exploded view of the machine with its six parts numbered: agent, gate, worker, ledger, coordinator and conflict tray."
            onPaint={(id, f) => setPaint((p) => (p && p.id === id && p.f.w === f.w && p.f.h === f.h ? p : { id, f }))}
          >
            {STEPS.map((s, i) => (
              <div key={s.focus} data-anchor={s.focus} class="bln">
                <span class="bln-n">{i + 1}</span>
              </div>
            ))}
          </Machine>
        </div>
        <figcaption class="arch-figcap">The numbers on the drawing match the steps below.</figcaption>
      </figure>
      <ol class="arch-steps">
        {STEPS.map((s, i) => (
          <li key={s.focus} class="arch-step">
            <div class="arch-step-top">
              <span class="arch-crop" aria-hidden="true">
                {paint && (
                  <svg viewBox={cropBox(paint.f, s.focus)} focusable="false">
                    <use href={`#${paint.id}-g`} />
                  </svg>
                )}
                <span class="arch-crop-n">{i + 1}</span>
              </span>
              <h3 class="arch-step-h">{s.title}</h3>
            </div>
            <StepBody s={s} i={i} staged={6} committed />
          </li>
        ))}
      </ol>
    </section>
  );
}

function Architecture() {
  return useWide() ? <ArchScroll /> : <ArchPhone />;
}

// ---- your turn -----------------------------------------------------------------------

function TryIt() {
  return (
    <section class="tryit on-dark" aria-labelledby="try-h">
      <div class="tryit-inner">
        <h2 id="try-h" class="tryit-h">
          Restart the worker to post the held credit.
        </h2>
        <p class="tryit-p">
          The console runs the approval gate's service. Start the demo for your own sandbox of example proposals, then start
          a worker, approve a credit, kill the worker and restart it, and watch what reaches the ledger. Where the service
          runs without Linux pidfd, the worker controls say so, and approvals are saved but nothing posts.
        </p>
        <div class="tryit-ctas">
          <a class="btn btn-paper" href={href('console')}>
            Open the console
          </a>
          <a class="btn btn-ghost" href={href('proof')}>
            See the planned tests
          </a>
        </div>
      </div>
    </section>
  );
}

export function Engagement() {
  // The hero paints first and the sections below the fold follow in a task of their own. The hero is at least a screen
  // tall, so nothing on screen moves when they arrive.
  const [below, setBelow] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setBelow(true), 0);
    return () => clearTimeout(t);
  }, []);
  return (
    <>
      <Hero />
      {below && (
        <>
          <Desk />
          <Architecture />
          <TryIt />
        </>
      )}
    </>
  );
}
