import type { SimState, Action } from '../lib/illustration';
import { TIMING } from '../lib/illustration';
import type { V3 } from './iso';
import { lerp3 } from './iso';
import type { Focus, TokenV, ViewModel } from './build';
import { RAM, SHEET, X } from './build';
import type { Fill } from './palette';

export interface ViewOpts {
  reduced: boolean;
  explode?: number;
  focus?: Focus;
  writes?: number | null;
  /** Roll the belt while the worker lives. Only for scenes with a pause control. */
  belt?: boolean;
}

const ease = (t: number) => {
  const x = Math.max(0, Math.min(1, t));
  return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
};
const easeOut = (t: number) => 1 - Math.pow(1 - Math.max(0, Math.min(1, t)), 3);
const clamp01 = (t: number) => Math.max(0, Math.min(1, t));

const BELT_Y = 1.0;

function flightX(elapsed: number): number {
  if (elapsed <= 0) return X.stage0;
  if (elapsed >= TIMING.travel) return X.press;
  return X.stage0 + (X.press - X.stage0) * ease(elapsed / TIMING.travel);
}

function ramAt(elapsed: number): number {
  if (elapsed <= TIMING.travel) return 0;
  return ease((elapsed - TIMING.travel) / TIMING.press);
}

function binSlot(base: V3, k: number): V3 {
  return [base[0] - 0.45 + (k % 2) * 0.9, base[1] + Math.floor(k / 2) * 0.15, base[2]];
}

export function deriveView(s: SimState, o: ViewOpts): ViewModel {
  const now = s.now;
  const r = o.reduced;
  const tokens: TokenV[] = [];
  const live = s.worker.status === 'running' || s.draining;

  const waiting = s.actions.filter((a) => a.state === 'Waiting').sort((a, b) => a.proposedAt - b.proposedAt);
  waiting.forEach((a, i) => {
    const slot: V3 = [X.queue0 - i * X.spacing, BELT_Y, 0];
    const age = now - a.proposedAt;
    const p = !r && age < TIMING.arrive ? lerp3([X.chute, BELT_Y, 0], slot, easeOut(age / TIMING.arrive)) : slot;
    tokens.push(tok(a, p, 'hold', 'wait'));
  });

  const approved = s.actions.filter((a) => a.state === 'Approved').sort((a, b) => (a.approvedSeq ?? 0) - (b.approvedSeq ?? 0));
  let j = 0;
  for (const a of approved) {
    if (s.flight && s.flight.action === a.id) {
      const el = now - s.flight.startedAt;
      const x = r ? (el >= TIMING.travel ? X.press : X.stage0) : flightX(el);
      tokens.push(tok(a, [x, BELT_Y, 0], 'enamel', 'flight'));
      continue;
    }
    const slot: V3 = [X.stage0 - j * X.spacing, BELT_Y, 0];
    j++;
    let p = slot;
    let tag: TokenV['tag'] = 'held';
    if (!r && a.decidedAt != null && now - a.decidedAt < 1000 && now - a.decidedAt >= 0) {
      p = lerp3([X.queue0, BELT_Y, 0], slot, ease((now - a.decidedAt - 150) / 850));
    }
    if (s.rollback && s.rollback.action === a.id) {
      const since = now - s.rollback.at;
      if (!r && since < 750) {
        const fx = flightX(s.rollback.progress * (TIMING.travel + TIMING.press));
        p = lerp3([fx, BELT_Y, 0], slot, easeOut((since - 120) / 630));
      }
      if (since < 4000) tag = 'rollback';
    }
    tokens.push(tok(a, p, 'enamel', tag));
  }

  const trayBase: V3 = [X.press, 0.3, 2.5];
  const conflicts = s.actions.filter((a) => a.state === 'DomainConflict').sort((a, b) => (a.settledAt ?? 0) - (b.settledAt ?? 0)).slice(-4);
  conflicts.forEach((a, k) => {
    const slot = binSlot(trayBase, k);
    const since = now - (a.settledAt ?? 0);
    const p = !r && since < TIMING.eject ? lerp3([X.press, BELT_Y, 0], slot, ease(since / TIMING.eject)) : slot;
    tokens.push(tok(a, p, 'stop', 'conflict'));
  });

  const binBase: V3 = [-4.4, 0.3, 2.35];
  const binned = s.actions
    .filter((a) => a.state === 'Rejected' || a.state === 'Expired')
    .sort((a, b) => (a.decidedAt ?? a.settledAt ?? 0) - (b.decidedAt ?? b.settledAt ?? 0))
    .slice(-4);
  binned.forEach((a, k) => {
    const slot = binSlot(binBase, k);
    const t0 = a.state === 'Expired' ? a.settledAt ?? 0 : a.decidedAt ?? 0;
    const since = now - t0;
    const p = !r && since < 700 ? lerp3([X.queue0, BELT_Y, 0], slot, ease(since / 700)) : slot;
    const tk = tok(a, p, 'paper', a.state === 'Expired' ? 'expired' : 'rejected');
    if (a.state === 'Expired') tk.style = 2;
    tokens.push(tk);
  });

  // ledger sheets
  let sheets = s.ledger.length;
  let moving: ViewModel['moving'] = null;
  let newSheet = 0;
  const lc = s.lastCommit;
  if (lc && lc.kind === 'applied') {
    const since = now - lc.at;
    if (!r && since < TIMING.eject && since >= 0) {
      sheets = Math.max(0, sheets - 1);
      const to: V3 = [X.ledger, SHEET.y0 + sheets * SHEET.step, 0];
      moving = { from: [X.press, BELT_Y + 0.02, 0], to, p: ease(since / TIMING.eject) };
    } else if (since < TIMING.eject + 1800) {
      newSheet = 1;
    }
  }

  // ram
  let ram = 0;
  if (s.flight) ram = r ? (now - s.flight.startedAt >= TIMING.travel ? 1 : 0) : ramAt(now - s.flight.startedAt);
  else if (lc && !r && now - lc.at < 450) ram = 1 - easeOut((now - lc.at) / 450);
  else if (!live && s.rollback) ram = ramAt(s.rollback.progress * (TIMING.travel + TIMING.press));

  // boom
  let boom = 0;
  if (!r && s.lastGateOpen) {
    const t = now - s.lastGateOpen.at;
    if (t >= 0 && t < 1100) boom = t < 220 ? easeOut(t / 220) : t < 760 ? 1 : 1 - ease((t - 760) / 340);
  }

  const pulses: ViewModel['pulses'] = [];
  if (!r && s.worker.status === 'starting' && s.worker.starting != null) {
    pulses.push({ path: 'restart', p: clamp01((now - s.worker.starting) / TIMING.spawn) });
  }
  if (!r && s.lastGateOpen && now - s.lastGateOpen.at < 700) {
    pulses.push({ path: 'approve', p: clamp01((now - s.lastGateOpen.at) / 700) });
  }

  const recent = s.actions.some((a) => now - a.proposedAt < TIMING.arrive + 400 && now >= a.proposedAt);
  const frozenAt = live ? now : s.lastKillAt ?? now;

  return {
    t: now / 1000,
    ghost: s.worker.status === 'dead' || (s.worker.status === 'closed' && !s.draining) ? 1 : 0,
    killFlash: !r && s.lastKillAt != null && now - s.lastKillAt < 520 ? 1 : 0,
    pilot: live ? 'on' : s.worker.status === 'starting' ? 'blink' : 'off',
    ram: Math.max(0, Math.min(1, ram)) * (RAM.top > RAM.bottom ? 1 : 0),
    boom,
    holdLamp: waiting.length > 0,
    recLamp: recent,
    tokens,
    sheets,
    moving,
    newSheet,
    rollers: r || !o.belt ? 0 : frozenAt * 0.0007,
    pulses,
    explode: o.explode ?? 0,
    focus: o.focus ?? null,
    writes: o.writes ?? null,
    commitFlash: !r && lc && now - lc.at < 320 && now >= lc.at ? 1 : 0,
  };
}

function tok(a: Action, p: V3, fill: Fill, tag: TokenV['tag']): TokenV {
  return { id: a.id, p, fill, style: 0, label: a.id, tag, fresh: a.fromVisitor };
}
