import type { Action, Model } from '../lib/model';
import { liveWorker } from '../lib/model';
import type { Transition } from '../lib/store';
import type { V3 } from './iso';
import { lerp3 } from './iso';
import type { TokenV, ViewModel } from './build';
import { SHEET, X } from './build';
import type { Fill } from './palette';

/**
 * The console's drawing, derived from the committed model. Motion only ever plays a transition between two committed
 * states, after the events that committed it have arrived (see `plan` in lib/store.ts). A settlement's press is drawn
 * after its receipt exists; nothing is drawn in the press while the server hasn't settled it.
 */

const BELT_Y = 1.0;
/** Tokens drawn per lane: the belt has room for this many between the chute and the gate, and the gate and the press. */
export const LANE = { waiting: 2, approved: 3 };

const clamp01 = (t: number) => Math.max(0, Math.min(1, t));
const ease = (t: number) => {
  const x = clamp01(t);
  return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
};
const easeOut = (t: number) => 1 - Math.pow(1 - clamp01(t), 3);

function binSlot(base: V3, k: number): V3 {
  return [base[0] - 0.45 + (k % 2) * 0.9, base[1] + Math.floor(k / 2) * 0.15, base[2]];
}

const tok = (a: Action, p: V3, fill: Fill, tag: TokenV['tag']): TokenV => ({ id: a.id, p, fill, style: 0, label: a.id, tag, fresh: a.run >= 'R-12' });

export interface ConsoleViewInput {
  model: Model;
  transitions: Transition[];
  now: number;
  reduced: boolean;
  closing: boolean;
}

/** Which actions the drawing shows on the belt, in the order the gate column lists them. */
export function beltActions(m: Model): { waiting: Action[]; approved: Action[] } {
  const waiting = m.actions.filter((a) => a.state === 'Waiting').sort((a, b) => a.proposedSeq - b.proposedSeq);
  const approved = m.actions.filter((a) => a.state === 'Approved').sort((a, b) => (a.decidedSeq ?? 0) - (b.decidedSeq ?? 0));
  return { waiting: waiting.slice(0, LANE.waiting), approved: approved.slice(0, LANE.approved) };
}

/** Settlements whose transition hasn't finished: drawn on the way through the press, tagged with their receipt. */
export function settling(m: Model, transitions: Transition[], now: number): { a: Action; t: Transition }[] {
  const out: { a: Action; t: Transition }[] = [];
  for (const t of transitions) {
    if ((t.kind !== 'apply' && t.kind !== 'conflict') || now >= t.start + t.dur) continue;
    const a = m.actions.find((x) => x.id === t.action);
    if (a && (a.state === 'Applied' || a.state === 'DomainConflict')) out.push({ a, t });
  }
  return out;
}

export function deriveConsoleView(i: ConsoleViewInput): ViewModel {
  const { model: m, now, reduced: r } = i;
  const trans = r ? [] : i.transitions.filter((t) => now < t.start + t.dur + 50);
  const of = (id: string, kind: Transition['kind']) => trans.find((t) => t.action === id && t.kind === kind);
  const tokens: TokenV[] = [];
  const live = liveWorker(m) != null;
  const { waiting, approved } = beltActions(m);

  waiting.forEach((a, k) => {
    const slot: V3 = [X.queue0 - k * X.spacing, BELT_Y, 0];
    const t = of(a.id, 'arrive');
    const p = t ? lerp3([X.chute, BELT_Y, 0], slot, easeOut((now - t.start) / t.dur)) : slot;
    tokens.push(tok(a, p, 'hold', 'wait'));
  });

  approved.forEach((a, k) => {
    const slot: V3 = [X.stage0 - k * X.spacing, BELT_Y, 0];
    const t = of(a.id, 'approve');
    const p = t ? lerp3([X.queue0, BELT_Y, 0], slot, ease((now - t.start - 150) / (t.dur - 250))) : slot;
    tokens.push(tok(a, p, 'enamel', 'held'));
  });

  // A settlement's transition: wait its turn at the stage, travel to the press, the ram comes down, then the sheet
  // leaves for the ledger (applied) or the token drops to the conflict tray.
  let ram = 0;
  let inFlight = 0;
  let moving: ViewModel['moving'] = null;
  let commitFlash = 0;
  const trayBase: V3 = [X.press, 0.3, 2.5];
  const set = settling(m, trans, now);
  for (const { a, t } of set) {
    const k = (now - t.start) / t.dur;
    if (k < 0) {
      tokens.push(tok(a, [X.stage0, BELT_Y, 0], 'enamel', 'flight'));
      if (a.state === 'Applied') inFlight++;
      continue;
    }
    const travel = 0.42;
    const press = 0.76;
    if (k < travel) {
      tokens.push(tok(a, lerp3([X.stage0, BELT_Y, 0], [X.press, BELT_Y, 0], ease(k / travel)), a.state === 'Applied' ? 'enamel' : 'stop', 'flight'));
      if (a.state === 'Applied') inFlight++;
    } else if (k < press) {
      tokens.push(tok(a, [X.press, BELT_Y, 0], a.state === 'Applied' ? 'enamel' : 'stop', 'flight'));
      ram = Math.max(ram, ease((k - travel) / (press - travel)));
      if (a.state === 'Applied') inFlight++;
    } else {
      const e = (k - press) / (1 - press);
      commitFlash = Math.max(commitFlash, e < 0.25 ? 1 : 0);
      ram = Math.max(ram, 1 - easeOut(e * 2));
      if (a.state === 'Applied') {
        const below = m.ledger.filter((x) => x.no < (a.entry ?? 0)).length - set.filter((s) => s.a.state === 'Applied' && (s.a.entry ?? 0) < (a.entry ?? 0) && now < s.t.start + s.t.dur * press).length;
        moving = { from: [X.press, BELT_Y + 0.02, 0], to: [X.ledger, SHEET.y0 + Math.max(0, below) * SHEET.step, 0], p: ease(e) };
        inFlight++;
      } else {
        const conflicts = m.actions.filter((x) => x.state === 'DomainConflict' && (x.settledSeq ?? 0) <= (a.settledSeq ?? 0)).length;
        tokens.push(tok(a, lerp3([X.press, BELT_Y, 0], binSlot(trayBase, Math.min(3, conflicts - 1)), ease(e)), 'stop', 'conflict'));
      }
    }
  }

  // Conflicts already in the tray, and the bin of rejected and expired ones.
  const inSet = new Set(set.map((x) => x.a.id));
  m.actions
    .filter((a) => a.state === 'DomainConflict' && !inSet.has(a.id))
    .sort((a, b) => (a.settledSeq ?? 0) - (b.settledSeq ?? 0))
    .slice(-4)
    .forEach((a, k) => tokens.push(tok(a, binSlot(trayBase, k), 'stop', 'conflict')));
  const binBase: V3 = [-4.4, 0.3, 2.35];
  m.actions
    .filter((a) => a.state === 'Rejected' || a.state === 'Expired')
    .sort((a, b) => (a.decidedSeq ?? a.settledSeq ?? 0) - (b.decidedSeq ?? b.settledSeq ?? 0))
    .slice(-4)
    .forEach((a, k) => {
      const slot = binSlot(binBase, k);
      const t = of(a.id, 'bin');
      const p = t ? lerp3([X.queue0, BELT_Y, 0], slot, ease((now - t.start) / t.dur)) : slot;
      const tk = tok(a, p, 'paper', a.state === 'Expired' ? 'expired' : 'rejected');
      if (a.state === 'Expired') tk.style = 2;
      tokens.push(tk);
    });

  const kill = trans.find((t) => t.kind === 'kill' && now >= t.start);
  const start = trans.find((t) => t.kind === 'start' && now >= t.start);
  const appr = trans.find((t) => t.kind === 'approve' && now >= t.start);
  let boom = 0;
  if (appr) {
    const t = now - appr.start;
    boom = t < 220 ? easeOut(t / 220) : t < 760 ? 1 : 1 - ease((t - 760) / 340);
  }
  const pulses: ViewModel['pulses'] = [];
  if (start) pulses.push({ path: 'restart', p: clamp01((now - start.start) / start.dur) });
  if (appr && now - appr.start < 700) pulses.push({ path: 'approve', p: clamp01((now - appr.start) / 700) });

  return {
    t: now / 1000,
    ghost: live ? 0 : 1,
    killFlash: kill ? 1 : 0,
    pilot: live ? 'on' : 'off',
    ram: clamp01(ram),
    boom: clamp01(boom),
    holdLamp: m.actions.some((a) => a.state === 'Waiting'),
    recLamp: trans.some((t) => t.kind === 'arrive' && now >= t.start),
    tokens,
    sheets: Math.max(0, m.ledger.length - inFlight),
    moving,
    newSheet: 0,
    rollers: 0,
    pulses,
    explode: 0,
    focus: null,
    writes: null,
    commitFlash,
  };
}

/** True while any transition is still playing: the drawing keeps repainting until then, and no longer. */
export function animating(transitions: Transition[], now: number): boolean {
  return transitions.some((t) => now < t.start + t.dur + 50);
}
