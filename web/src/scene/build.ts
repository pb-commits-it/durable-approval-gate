import type { V3 } from './iso';
import { add, lerp3 } from './iso';
import type { Fill } from './palette';

/** Drawing style: solid engraving, phantom (dead worker), or faint (out of focus). */
export type Style = 0 | 1 | 2;
export type LineKind = 'ink' | 'ghost' | 'faint' | 'stop' | 'pulse' | 'roller' | 'okpulse';

export interface Face {
  pts: V3[];
  n: V3;
  fill: Fill;
  style: Style;
  hatch: boolean;
}

export interface Line {
  a: V3;
  b: V3;
  kind: LineKind;
}

export interface Solid {
  faces: Face[];
  lines: Line[];
  key: V3;
  layer: number;
}

export type Focus = 'agent' | 'gate' | 'worker' | 'ledger' | 'coord' | 'conflict' | null;

export interface TokenV {
  id: string;
  p: V3;
  fill: Fill;
  style: Style;
  label: string;
  tag: 'wait' | 'held' | 'flight' | 'conflict' | 'rejected' | 'expired' | 'rollback';
  fresh: boolean;
}

export interface ViewModel {
  t: number;
  ghost: number;
  killFlash: number;
  pilot: 'on' | 'off' | 'blink';
  ram: number;
  boom: number;
  holdLamp: boolean;
  recLamp: boolean;
  tokens: TokenV[];
  sheets: number;
  moving: { from: V3; to: V3; p: number } | null;
  newSheet: number;
  rollers: number;
  pulses: { path: 'restart' | 'approve'; p: number }[];
  explode: number;
  focus: Focus;
  writes: number | null;
  commitFlash: number;
}

export const X = {
  chute: -8.6,
  queue0: -5.25,
  gate: -4.0,
  stage0: 1.05,
  press: 3.2,
  ledger: 7.0,
  spacing: 1.12,
};

export const SHEET = { y0: 0.9, step: 0.085, h: 0.07 };
export const RAM = { top: 3.15, bottom: 1.17, h: 0.85 };

const TOKEN_MIN: V3 = [-0.42, 0, -0.32];
const TOKEN_MAX: V3 = [0.42, 0.14, 0.32];

// ---- primitives -------------------------------------------------------------

function box(min: V3, max: V3, fill: Fill, style: Style = 0, xf?: (p: V3) => V3, hatch = true): Face[] {
  const [x0, y0, z0] = min;
  const [x1, y1, z1] = max;
  const c = (x: number, y: number, z: number): V3 => (xf ? xf([x, y, z]) : [x, y, z]);
  const v = [
    c(x0, y0, z0), c(x1, y0, z0), c(x1, y1, z0), c(x0, y1, z0),
    c(x0, y0, z1), c(x1, y0, z1), c(x1, y1, z1), c(x0, y1, z1),
  ];
  const q = (a: number, b: number, cc: number, d: number): V3[] => [v[a], v[b], v[cc], v[d]];
  const quads: V3[][] = [
    q(4, 5, 6, 7), // +z
    q(1, 0, 3, 2), // -z
    q(5, 1, 2, 6), // +x
    q(0, 4, 7, 3), // -x
    q(7, 6, 2, 3), // +y
    q(0, 1, 5, 4), // -y
  ];
  return quads.map((pts) => ({ pts, n: faceNormal(pts), fill, style, hatch }));
}

function faceNormal(pts: V3[]): V3 {
  const [a, b, c] = pts;
  const u: V3 = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
  const w: V3 = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
  const n: V3 = [u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]];
  const l = Math.hypot(n[0], n[1], n[2]) || 1;
  return [n[0] / l, n[1] / l, n[2] / l];
}

/** Prism along +y with an n-gon section (counter-clockwise seen from above). */
function cyl(center: V3, r: number, h: number, fill: Fill, style: Style = 0, n = 10): Face[] {
  const [cx, cy, cz] = center;
  const ring = (y: number) =>
    Array.from({ length: n }, (_, i) => {
      const a = (i / n) * Math.PI * 2 + Math.PI / n;
      return [cx + Math.cos(a) * r, y, cz - Math.sin(a) * r] as V3;
    });
  const lo = ring(cy);
  const hi = ring(cy + h);
  const faces: Face[] = [];
  const top = hi.slice();
  faces.push({ pts: top, n: [0, 1, 0], fill, style, hatch: true });
  faces.push({ pts: lo.slice().reverse(), n: [0, -1, 0], fill, style, hatch: true });
  for (let i = 0; i < n; i++) {
    const j = (i + 1) % n;
    const pts = [lo[i], lo[j], hi[j], hi[i]];
    faces.push({ pts, n: faceNormal(pts), fill, style, hatch: true });
  }
  return faces;
}

function center(min: V3, max: V3): V3 {
  return [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2, (min[2] + max[2]) / 2];
}

class Builder {
  solids: Solid[] = [];

  box(min: V3, max: V3, fill: Fill, style: Style = 0, layer = 1, lines: Line[] = [], hatch = true): Solid {
    const s: Solid = { faces: box(min, max, fill, style, undefined, hatch), lines, key: center(min, max), layer };
    this.solids.push(s);
    return s;
  }

  xbox(min: V3, max: V3, xf: (p: V3) => V3, fill: Fill, style: Style = 0, layer = 1): Solid {
    const s: Solid = { faces: box(min, max, fill, style, xf), lines: [], key: xf(center(min, max)), layer };
    this.solids.push(s);
    return s;
  }

  cyl(c: V3, r: number, h: number, fill: Fill, style: Style = 0, layer = 1, n = 10): Solid {
    const s: Solid = { faces: cyl(c, r, h, fill, style, n), lines: [], key: [c[0], c[1] + h / 2, c[2]], layer };
    this.solids.push(s);
    return s;
  }

  lines(lines: Line[], layer = 1, key?: V3): Solid {
    const k = key ?? lerp3(lines[0].a, lines[lines.length - 1].b, 0.5);
    const s: Solid = { faces: [], lines, key: k, layer };
    this.solids.push(s);
    return s;
  }
}

function polyline(points: V3[], kind: LineKind): Line[] {
  const out: Line[] = [];
  for (let i = 0; i + 1 < points.length; i++) out.push({ a: points[i], b: points[i + 1], kind });
  return out;
}

function along(points: V3[], p: number): V3 {
  const lens: number[] = [];
  let total = 0;
  for (let i = 0; i + 1 < points.length; i++) {
    const a = points[i], b = points[i + 1];
    const l = Math.hypot(b[0] - a[0], b[1] - a[1], b[2] - a[2]);
    lens.push(l);
    total += l;
  }
  let d = Math.max(0, Math.min(1, p)) * total;
  for (let i = 0; i < lens.length; i++) {
    if (d <= lens[i]) return lerp3(points[i], points[i + 1], lens[i] ? d / lens[i] : 0);
    d -= lens[i];
  }
  return points[points.length - 1];
}

export const CABLES: Record<'restart' | 'approve', V3[]> = {
  restart: [[3.2, 3.0, -2.9], [3.2, 3.0, -2.25], [3.2, 4.7, -2.25], [3.2, 4.7, -1.45]],
  approve: [[2.0, 0.03, -3.65], [-4.0, 0.03, -3.65], [-4.0, 0.03, -1.47]],
};

export interface Anchors {
  agent: V3;
  gate: V3;
  worker: V3;
  ledger: V3;
  coord: V3;
  conflict: V3;
  reject: V3;
  queue: V3;
  stage: V3;
  writes: V3[];
}

/** Build the machine for one view model. Returns solids for the renderers and anchors for HTML callouts. */
export function buildScene(vm: ViewModel): { solids: Solid[]; anchors: Anchors } {
  const B = new Builder();
  const e = vm.explode;
  const faint = (k: Exclude<Focus, null>): Style => (vm.focus && vm.focus !== k ? 2 : 0);

  // ---- conveyor --------------------------------------------------------------
  const convStyle: Style = vm.focus && vm.focus !== 'gate' && vm.focus !== 'worker' && vm.focus !== 'agent' ? 2 : 0;
  for (let x = -8.8; x < 1.8 - 1e-6; x += 1.0) {
    const x1 = Math.min(1.8, x + 1.0);
    B.box([x, 0.78, -0.7], [x1, 1.0, 0.7], 'steel', convStyle, 0);
  }
  for (const lx of [-8.4, -6.2, -2.6, 0.8]) {
    B.box([lx - 0.11, 0, -0.62], [lx + 0.11, 0.78, -0.44], 'steel', 0, 0);
    B.box([lx - 0.11, 0, 0.44], [lx + 0.11, 0.78, 0.62], 'steel', 0, 0);
  }
  const rollerLines: Line[] = [];
  const phase = ((vm.rollers % 0.5) + 0.5) % 0.5;
  for (let x = -8.7 + phase; x < 1.75; x += 0.5) {
    rollerLines.push({ a: [x, 1.001, -0.68], b: [x, 1.001, 0.68], kind: 'roller' });
  }
  B.lines(rollerLines, 0, [-3.5, 0.5, 0]);

  // ---- agent: example-run feeder -------------------------------------------
  {
    const st = faint('agent');
    const dx = -2.2 * e;
    const o = (p: V3): V3 => [p[0] + dx, p[1], p[2]];
    B.box(o([-12.2, 0, -1.3]), o([-9.0, 2.0, 1.3]), 'paper', st, 1, [
      { a: o([-12.2, 1.35, 1.301]), b: o([-9.0, 1.35, 1.301]), kind: st === 2 ? 'faint' : 'ink' },
      { a: o([-9.0 + 0.001, 1.35, 1.3]), b: o([-9.0 + 0.001, 1.35, -1.3]), kind: st === 2 ? 'faint' : 'ink' },
    ]);
    B.box(o([-12.0, 2.0, -1.1]), o([-9.2, 2.25, 1.1]), 'steel', st, 2);
    B.cyl(o([-11.2, 2.25, 0]), 0.55, 0.2, 'ink', st, 3);
    B.cyl(o([-9.95, 2.25, 0]), 0.55, 0.2, 'ink', st, 3);
    B.cyl(o([-11.2, 2.45, 0]), 0.16, 0.05, 'paper', st, 4, 8);
    B.cyl(o([-9.95, 2.45, 0]), 0.16, 0.05, 'paper', st, 4, 8);
    B.box(o([-9.75, 2.25, 0.78]), o([-9.4, 2.55, 1.08]), vm.recLamp ? 'stop' : 'paper', st, 3);
    B.box(o([-9.0, 0.92, -0.56]), o([-8.6, 1.22, 0.56]), 'steel', st, 0);
  }

  // ---- gate --------------------------------------------------------------------
  {
    const st = faint('gate');
    const dx = -1.1 * e;
    const o = (p: V3): V3 => [p[0] + dx, p[1], p[2]];
    B.box(o([-4.22, 0, -1.47]), o([-3.78, 2.7, -1.03]), 'steel', st);
    B.box(o([-4.18, 0, 1.08]), o([-3.82, 1.52, 1.42]), 'steel', st);
    B.box(o([-4.24, 2.7, -1.49]), o([-3.76, 3.08, -1.01]), vm.holdLamp ? 'hold' : 'paper', st, 2);
    const a = vm.boom * (Math.PI / 180) * 82;
    const pivot = o([-4.0, 1.72, -1.25]);
    const rot = (p: V3): V3 => {
      const y = p[1], z = p[2];
      return [pivot[0] + p[0], pivot[1] + y * Math.cos(a) + z * Math.sin(a), pivot[2] - y * Math.sin(a) + z * Math.cos(a)];
    };
    const len = 2.95;
    const n = 6;
    for (let i = 0; i < n; i++) {
      const z0 = (i / n) * len;
      const z1 = ((i + 1) / n) * len;
      B.xbox([-0.1, -0.1, z0], [0.1, 0.1, z1], rot, i % 2 ? 'ink' : 'hold', st);
    }
    B.xbox([-0.16, -0.16, -0.5], [0.16, 0.16, -0.05], rot, 'ink', st);
    B.box(o([-5.3, 0, 1.75]), o([-3.5, 0.3, 2.95]), 'steel', faint('gate'), 0);
  }

  // ---- worker: the press -------------------------------------------------------
  const ghost = vm.ghost > 0.5;
  {
    const st: Style = ghost ? 1 : faint('worker');
    const dx = 0.4 * e;
    const lift = (k: number) => (p: V3): V3 => [p[0] + dx, p[1] + k * e, p[2]];
    const o0 = lift(0);
    const oc = lift(0.45);
    const otop = lift(1.7);
    const oram = lift(0.9);
    const enamel: Fill = 'enamel';
    const red = vm.killFlash > 0;
    const pressStart = B.solids.length;
    B.box(o0([1.8, 0, -1.45]), o0([4.6, 1.0, 1.45]), enamel, st, 0);
    for (const [x0, z0] of [[1.95, -1.35], [4.05, -1.35], [1.95, 0.95], [4.05, 0.95]] as const) {
      B.box(oc([x0, 1.0, z0]), oc([x0 + 0.4, 4.3, z0 + 0.4]), enamel, st);
    }
    B.box(otop([1.8, 4.3, -1.45]), otop([4.6, 5.1, 1.45]), enamel, st, 2);
    B.box(otop([3.3, 5.1, -1.0]), otop([4.4, 5.85, 0.2]), enamel, st, 3);
    const lamp: Fill = vm.pilot === 'on' ? 'lit' : vm.pilot === 'blink' && Math.floor(vm.t * 4) % 2 === 0 ? 'hold' : 'paper';
    B.box(otop([2.05, 5.1, 0.55]), otop([2.55, 5.5, 1.05]), lamp, st, 3);
    const ry = RAM.top - (RAM.top - RAM.bottom) * vm.ram;
    B.box(oram([3.05, ry + RAM.h, -0.15]), oram([3.35, 4.3, 0.15]), 'steel', st);
    B.box(oram([2.55, ry, -0.75]), oram([3.85, ry + RAM.h, 0.75]), vm.commitFlash > 0 ? 'lit' : 'ink', st);
    if (red) markEdges(B.solids.slice(pressStart), 'stop');
    const trayStyle: Style = vm.focus && vm.focus !== 'conflict' && vm.focus !== 'worker' ? 2 : 0;
    B.box(o0([2.3, 0, 1.9]), o0([4.1, 0.3, 3.1]), 'steel', trayStyle, 0);
  }

  // ---- ledger -----------------------------------------------------------------
  const ldx = 2.0 * e;
  const spread = 1 + 2.4 * e;
  const sheetY = (i: number) => SHEET.y0 + i * SHEET.step * spread;
  {
    const st = faint('ledger');
    const o = (p: V3): V3 => [p[0] + ldx, p[1], p[2]];
    B.box(o([5.5, 0, -1.25]), o([8.5, 0.9, 1.25]), 'steel', st, 0);
    B.box([4.6, 0.92, -0.55], [5.5 + ldx, 1.0, 0.55], 'steel', st, 0);
    B.box(o([5.9, 0.9, -1.16]), o([6.06, 2.3, -1.0]), 'steel', st);
    B.box(o([7.94, 0.9, -1.16]), o([8.1, 2.3, -1.0]), 'steel', st);
    for (let i = 0; i < vm.sheets; i++) {
      const y = sheetY(i);
      const top = i === vm.sheets - 1;
      B.box(o([5.8, y, -0.98]), o([8.2, y + SHEET.h, 0.98]), top && vm.newSheet > 0 ? 'lit' : 'sheet', st, 1, [], false);
    }
    if (vm.moving) {
      const p = lerp3(vm.moving.from, vm.moving.to, vm.moving.p);
      B.box(add(p, [-1.2, 0, -0.98]), add(p, [1.2, SHEET.h, 0.98]), 'lit', 0, 1, [], false);
    }
  }

  // ---- coordinator --------------------------------------------------------------
  {
    const st = faint('coord');
    const dz = -1.6 * e;
    const o = (p: V3): V3 => [p[0], p[1], p[2] + dz];
    const k = st === 2 ? 'faint' : 'ink';
    const vents: Line[] = [];
    for (let i = 0; i < 5; i++) {
      const y = 2.4 + i * 0.18;
      vents.push({ a: o([4.401, y, -3.95]), b: o([4.401, y, -3.35]), kind: k });
    }
    vents.push({ a: o([3.2, 0.25, -2.899]), b: o([3.2, 3.35, -2.899]), kind: k });
    B.box(o([2.0, 0, -4.4]), o([4.4, 3.6, -2.9]), 'paper', st, 1, vents);
    B.box(o([2.2, 3.6, -3.4]), o([2.6, 3.95, -3.0]), 'lit', st, 2);
    const lift = (p: V3): V3 => [p[0], p[1], p[2] + (p[2] < -2.0 ? dz : 0)];
    B.lines(polyline(CABLES.restart.map(lift), st === 2 ? 'faint' : 'ink'), 1, [3.2, 3.0, -2.6]);
    B.lines(polyline(CABLES.approve.map(lift), st === 2 ? 'faint' : 'ink'), 0, [-1, 0, -3.65]);
    for (const pulse of vm.pulses) {
      const pts = CABLES[pulse.path].map(lift);
      const a = along(pts, pulse.p - 0.08);
      const b = along(pts, pulse.p);
      B.lines([{ a, b, kind: pulse.path === 'restart' ? 'okpulse' : 'pulse' }], pulse.path === 'restart' ? 1 : 0, b);
    }
  }

  // ---- tokens -----------------------------------------------------------------------
  for (const tk of vm.tokens) {
    B.box(add(tk.p, TOKEN_MIN), add(tk.p, TOKEN_MAX), tk.fill, tk.style, 1, [
      { a: add(tk.p, [-0.42, 0.141, 0.12]), b: add(tk.p, [0.42, 0.141, 0.12]), kind: tk.style === 1 ? 'ghost' : 'ink' },
    ]);
  }

  // ---- six writes, one commit (architecture step) ----------------------------------
  const writeAnchors: V3[] = [];
  if (vm.writes != null) {
    const q = vm.writes;
    for (let i = 0; i < 6; i++) {
      const y = 6.05 + 1.7 * e + i * (0.5 - 0.41 * q);
      const x0 = 2.1 + 0.4 * e, x1 = 4.3 + 0.4 * e;
      B.box([x0, y, -1.05], [x1, y + 0.09, 1.05], q > 0.98 ? 'lit' : 'sheet', 0, 2, [], false);
      writeAnchors.push([x1, y + 0.05, 1.05]);
    }
  }

  const top = sheetY(Math.max(0, vm.sheets)) + 0.1;
  const anchors: Anchors = {
    agent: [-10.6 - 2.2 * e, 2.7, 0],
    gate: [-4.0 - 1.1 * e, 3.15, -1.25],
    worker: [3.2 + 0.4 * e, 6.0 + 1.7 * e, -0.4],
    ledger: [7.0 + ldx, Math.max(top, 2.35), -1.08],
    coord: [3.2, 4.0, -3.65 - 1.6 * e],
    conflict: [3.2 + 0.4 * e, 0.35, 2.5],
    reject: [-4.4 - 1.1 * e, 0.35, 2.35],
    queue: [X.queue0, 1.2, 0],
    stage: [X.stage0, 1.2, 0],
    writes: writeAnchors,
  };
  return { solids: B.solids, anchors };
}

function markEdges(solids: Solid[], kind: LineKind) {
  for (const s of solids) (s as Solid & { edge?: LineKind }).edge = kind;
}

export function edgeKind(s: Solid): LineKind | undefined {
  return (s as Solid & { edge?: LineKind }).edge;
}

export const FRAMES = {
  full: { min: [-12.4, 0, -4.6] as V3, max: [8.7, 6.1, 3.2] as V3 },
  story: { min: [-6.4, 0, -4.5] as V3, max: [8.7, 6.0, 3.2] as V3 },
  phone: { min: [-5.6, 0, -2.2] as V3, max: [8.6, 6.0, 3.1] as V3 },
  arch: { min: [-14.8, 0, -6.2] as V3, max: [10.8, 10.4, 3.2] as V3 },
};
