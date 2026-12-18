export type V3 = [number, number, number];

/** Axonometric view: azimuth `theta` about +y, then elevation `phi`. Isometric is (-45°, 35.264°). */
export interface View {
  rx: V3;
  ry: V3;
  rd: V3;
}

export const ISO_THETA = -Math.PI / 4;
export const ISO_PHI = Math.atan(1 / Math.SQRT2);

export function makeView(theta = ISO_THETA, phi = ISO_PHI): View {
  const ct = Math.cos(theta);
  const st = Math.sin(theta);
  const cp = Math.cos(phi);
  const sp = Math.sin(phi);
  return {
    rx: [ct, 0, st],
    ry: [-st * sp, -cp, ct * sp],
    rd: [-st * cp, sp, ct * cp],
  };
}

export const dot = (a: V3, b: V3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
export const add = (a: V3, b: V3): V3 => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
export const sub = (a: V3, b: V3): V3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
export const scale3 = (a: V3, k: number): V3 => [a[0] * k, a[1] * k, a[2] * k];
export const lerp3 = (a: V3, b: V3, t: number): V3 => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
export function cross(a: V3, b: V3): V3 {
  return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
}
export function norm(a: V3): V3 {
  const l = Math.hypot(a[0], a[1], a[2]) || 1;
  return [a[0] / l, a[1] / l, a[2] / l];
}

/** Screen transform: pixel = (cx + s * X, cy + s * Y). */
export interface Frame {
  view: View;
  s: number;
  cx: number;
  cy: number;
  w: number;
  h: number;
}

export function project(f: Frame, p: V3): [number, number, number] {
  return [f.cx + f.s * dot(f.view.rx, p), f.cy + f.s * dot(f.view.ry, p), dot(f.view.rd, p)];
}

/** Fit projected points into a w×h viewport, optionally inside a sub-rectangle (fractions of w and h). */
export function fitPoints(
  view: View,
  pts: V3[],
  w: number,
  h: number,
  rect: [number, number, number, number] = [0, 0, 1, 1],
  pad = 0.04,
): Frame {
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (const p of pts) {
    const X = dot(view.rx, p);
    const Y = dot(view.ry, p);
    if (X < x0) x0 = X;
    if (X > x1) x1 = X;
    if (Y < y0) y0 = Y;
    if (Y > y1) y1 = Y;
  }
  const rw = rect[2] * w;
  const rh = rect[3] * h;
  const s = Math.min((rw * (1 - pad * 2)) / (x1 - x0), (rh * (1 - pad * 2)) / (y1 - y0));
  const cx = rect[0] * w + rw / 2 - (s * (x0 + x1)) / 2;
  const cy = rect[1] * h + rh / 2 - (s * (y0 + y1)) / 2;
  return { view, s, cx, cy, w, h };
}

/** Fit a world-space box into a w×h viewport, optionally inside a sub-rectangle (fractions of w and h). */
export function fit(
  view: View,
  min: V3,
  max: V3,
  w: number,
  h: number,
  rect: [number, number, number, number] = [0, 0, 1, 1],
  pad = 0.06,
): Frame {
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (let i = 0; i < 8; i++) {
    const p: V3 = [i & 1 ? max[0] : min[0], i & 2 ? max[1] : min[1], i & 4 ? max[2] : min[2]];
    const X = dot(view.rx, p);
    const Y = dot(view.ry, p);
    x0 = Math.min(x0, X); x1 = Math.max(x1, X);
    y0 = Math.min(y0, Y); y1 = Math.max(y1, Y);
  }
  const rw = rect[2] * w;
  const rh = rect[3] * h;
  const s = Math.min((rw * (1 - pad * 2)) / (x1 - x0), (rh * (1 - pad * 2)) / (y1 - y0));
  const cx = rect[0] * w + rw / 2 - s * (x0 + x1) / 2;
  const cy = rect[1] * h + rh / 2 - s * (y0 + y1) / 2;
  return { view, s, cx, cy, w, h };
}
