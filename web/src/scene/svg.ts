import { dot, project, type Frame } from './iso';
import type { Face, LineKind, Solid } from './build';
import { edgeKind } from './build';
import { FILLS, FILL_ORDER, type Fill } from './palette';

export const HATCH = 4.2;

export function faceTone(f: Frame, n: [number, number, number]): 0 | 1 | 2 {
  if (n[1] > 0.6) return 0;
  return dot(f.view.rx, n) < 0 ? 1 : 2;
}

function mixHex(a: string, b: string, t: number): string {
  const pa = parseInt(a.slice(1), 16);
  const pb = parseInt(b.slice(1), 16);
  const ch = (s: number) => {
    const x = (pa >> s) & 255;
    const y = (pb >> s) & 255;
    return Math.round(x + (y - x) * t);
  };
  return `#${((1 << 24) | (ch(16) << 16) | (ch(8) << 8) | ch(0)).toString(16).slice(1)}`;
}

export function flatTone(fill: Fill, tone: 0 | 1 | 2): string {
  const c = FILLS[fill];
  return tone === 0 ? c.top : mixHex(c.base, '#151a18', tone === 1 ? 0.06 : 0.15);
}

function defs(id: string): string {
  let out = '';
  for (const fill of FILL_ORDER) {
    const c = FILLS[fill];
    const h = HATCH;
    out += `<pattern id="${id}-${fill}-1" patternUnits="userSpaceOnUse" width="${h}" height="${h}" patternTransform="rotate(45)"><rect width="${h}" height="${h}" fill="${c.base}"/><path d="M${h / 2} 0V${h}" stroke="${c.hatch}" stroke-opacity=".5" stroke-width=".8"/></pattern>`;
    out += `<pattern id="${id}-${fill}-2" patternUnits="userSpaceOnUse" width="${h}" height="${h}" patternTransform="rotate(45)"><rect width="${h}" height="${h}" fill="${c.base}"/><path d="M${h / 2} 0V${h}M0 ${h / 2}H${h}" stroke="${c.hatch}" stroke-opacity=".5" stroke-width=".8"/></pattern>`;
  }
  return `<defs>${out}</defs>`;
}

const LINE_CLASS: Record<LineKind, string> = {
  ink: 'l-ink',
  ghost: 'l-ghost',
  faint: 'l-faint',
  stop: 'l-stop',
  pulse: 'l-pulse',
  roller: 'l-roller',
  okpulse: 'l-ok',
};

const r1 = (n: number) => Math.round(n * 10) / 10;

function path(f: Frame, pts: [number, number, number][]): string {
  let d = '';
  for (let i = 0; i < pts.length; i++) {
    const [x, y] = project(f, pts[i]);
    d += `${i ? 'L' : 'M'}${r1(x)} ${r1(y)}`;
  }
  return d + 'Z';
}

function faceMarkup(f: Frame, face: Face, id: string, edge: LineKind | undefined): string {
  const visible = dot(face.n, f.view.rd) > 1e-6;
  if (face.style === 1) {
    return `<path class="f-ghost${visible ? '' : ' f-back'}" d="${path(f, face.pts)}"/>`;
  }
  if (!visible) return '';
  const tone = faceTone(f, face.n);
  let fill: string;
  if (face.style === 2) fill = tone === 0 ? '#f4f5f0' : tone === 1 ? '#eceee8' : '#e3e6df';
  else if (!face.hatch || tone === 0) fill = flatTone(face.fill, tone);
  else fill = `url(#${id}-${face.fill}-${tone})`;
  const cls = face.style === 2 ? 'f-faint' : edge === 'stop' ? 'f-stop' : 'f';
  return `<path class="${cls}" fill="${fill}" d="${path(f, face.pts)}"/>`;
}

export function sortSolids(solids: Solid[], f: Frame): Solid[] {
  return solids
    .map((s, i) => ({ s, k: s.layer * 1e5 + dot(f.view.rd, s.key) * 10 + i * 1e-6 }))
    .sort((a, b) => a.k - b.k)
    .map((x) => x.s);
}

export function renderSVG(solids: Solid[], f: Frame, id: string): string {
  let body = '';
  for (const s of sortSolids(solids, f)) {
    const edge = edgeKind(s);
    for (const face of s.faces) body += faceMarkup(f, face, id, edge);
    for (const l of s.lines) {
      const [ax, ay] = project(f, l.a);
      const [bx, by] = project(f, l.b);
      body += `<path class="${LINE_CLASS[l.kind]}" d="M${r1(ax)} ${r1(ay)}L${r1(bx)} ${r1(by)}"/>`;
    }
  }
  const w = Math.round(f.w);
  const h = Math.round(f.h);
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" aria-hidden="true" focusable="false">${defs(id)}<g class="mach" id="${id}-g">${body}</g></svg>`;
}
