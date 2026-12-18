// The field vernier mark, the client marks and their lockups, as SVG markup strings: no framework, no raster.
// Geometry is the design prototype's (its brand marks), drawn to the same coordinates.
import { escapeHTML, num } from './html.ts';
import { color } from './tokens.ts';
import { WORDMARKS, type WordmarkKey } from './wordmarks.ts';

export type ClientKey = 'a' | 'b' | 'c' | 'd' | 'e';
export const CLIENT_KEYS: readonly ClientKey[] = ['a', 'b', 'c', 'd', 'e'];

export interface SvgOptions {
  /** Accessible name. With one, the SVG is role="img"; without, it is hidden from assistive technology. */
  title?: string;
  className?: string;
}

/** A drawing in its own units: viewBox origin and size, and the markup inside the svg element. */
interface Art {
  x: number;
  y: number;
  w: number;
  h: number;
  body: string;
}

const attr = (name: string, value: string): string => ` ${name}="${escapeHTML(value)}"`;

function root(art: Art, width: number, height: number, opts: SvgOptions): string {
  const a11y = opts.title ? `${attr('role', 'img')}${attr('aria-label', opts.title)}` : ' aria-hidden="true"';
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${num(art.x)} ${num(art.y)} ${num(art.w)} ${num(art.h)}"` +
    ` width="${num(width)}" height="${num(height)}"${opts.className ? attr('class', opts.className) : ''}${a11y} focusable="false">` +
    `${art.body}</svg>`
  );
}

/** Places a drawing inside a larger one at x, y, scaled to width by height. */
function nest(art: Art, x: number, y: number, width: number, height: number): string {
  return (
    `<svg x="${num(x)}" y="${num(y)}" width="${num(width)}" height="${num(height)}"` +
    ` viewBox="${num(art.x)} ${num(art.y)} ${num(art.w)} ${num(art.h)}" overflow="visible">${art.body}</svg>`
  );
}

// ---- field: the vernier mark ------------------------------------------------------------------------------------

/**
 * A main scale over a vernier scale. Main ticks every 4 units, vernier ticks every 3.6; they meet once, at 18, and
 * that aligned pair is the one red line.
 */
export const FIELD_MARK = {
  size: 32,
  main: [2, 6, 10, 14, 22, 26, 30],
  vernier: [3.6, 7.2, 10.8, 14.4, 21.6, 25.2, 28.8],
  aligned: 18,
} as const;

function fieldMarkArt(ink: string, signal: string, weights = { tick: 1.6, base: 1, line: 2.4 }): Art {
  const main = FIELD_MARK.main.map((x, i) => `M${x} ${i === 0 || x === 30 ? 6 : 10}V15.2`).join('');
  const vern = FIELD_MARK.vernier.map((x, i) => `M${x} 16.8V${i === 0 ? 26 : 22}`).join('');
  const body =
    `<path d="${main}${vern}" fill="none"${attr('stroke', ink)} stroke-width="${weights.tick}"/>` +
    `<path d="M0.5 16H31.5" fill="none"${attr('stroke', ink)} stroke-width="${weights.base}"/>` +
    `<path d="M${FIELD_MARK.aligned} 3V29" fill="none"${attr('stroke', signal)} stroke-width="${weights.line}"/>`;
  return { x: 0, y: 0, w: 32, h: 32, body };
}

export function fieldMarkSVG(opts: SvgOptions & { size?: number; ink?: string; signal?: string } = {}): string {
  const size = opts.size ?? 28;
  return root(fieldMarkArt(opts.ink ?? 'currentColor', opts.signal ?? color.hub.signal), size, size, opts);
}

/** The favicon: the mark on an ink tile, drawn heavier so it holds at 16 px. */
export function fieldFaviconSVG(): string {
  const mark = fieldMarkArt(color.hub['on-ink'], color.hub.signal, { tick: 2, base: 1.2, line: 3 });
  const body = `<rect width="32" height="32" rx="5"${attr('fill', color.hub.ink)}/>${nest(mark, 3, 3, 26, 26)}`;
  return root({ x: 0, y: 0, w: 32, h: 32, body }, 32, 32, { title: 'field' });
}

// ---- wordmarks --------------------------------------------------------------------------------------------------

function wordmarkArt(key: WordmarkKey, fill: string): Art {
  const w = WORDMARKS[key];
  return { x: w.x0, y: w.y0, w: w.x1 - w.x0, h: w.y1 - w.y0, body: `<path${attr('fill', fill)} d="${w.d}"/>` };
}

/** Size of a wordmark drawn with the given cap height, in px. */
function wordmarkBox(key: WordmarkKey, capHeight: number): { w: number; h: number } {
  const wm = WORDMARKS[key];
  const s = capHeight / -wm.y0;
  return { w: (wm.x1 - wm.x0) * s, h: (wm.y1 - wm.y0) * s };
}

/** A wordmark; `height` is its cap height in px. */
export function wordmarkSVG(key: WordmarkKey, opts: SvgOptions & { height?: number; fill?: string } = {}): string {
  const box = wordmarkBox(key, opts.height ?? 22);
  return root(wordmarkArt(key, opts.fill ?? 'currentColor'), box.w, box.h, opts);
}

// ---- client marks -----------------------------------------------------------------------------------------------

/** Each client mark's colours. Defaults come from the tokens. */
export const MARK_COLORS = {
  a: { green: color.a.green, key: color.a.hold, paper: color.a.paper, ink: color.a.ink },
  b: { ink: color.b.ink, accent: color.b.accent },
  c: { ink: color.c.ink, accent: color.c.accent },
  d: { ink: color.d.ink, accent: color.d.accent },
  e: { ink: color.e.ink, accent: color.e.accent },
} as const;

export type MarkColors<C extends ClientKey> = { [K in keyof (typeof MARK_COLORS)[C]]?: string };

type Colors = Record<string, string>;
const c = (colors: Colors, name: string): string => colors[name] ?? 'currentColor';

const CLIENT_ART: Record<ClientKey, (k: Colors) => Art> = {
  /** Client A: the end of a shaft with its machine key seated in the keyway. */
  a: (k) => ({
    x: 0,
    y: 0,
    w: 40,
    h: 40,
    body:
      `<circle cx="20" cy="21.5" r="16.5"${attr('fill', c(k, 'green'))}/>` +
      `<circle cx="20" cy="21.5" r="16.5" fill="none"${attr('stroke', c(k, 'ink'))} stroke-width="1.6"/>` +
      `<rect x="15.4" y="3.2" width="9.2" height="9.6"${attr('fill', c(k, 'paper'))}/>` +
      `<rect x="16.2" y="1.2" width="7.6" height="10.4"${attr('fill', c(k, 'key'))}${attr('stroke', c(k, 'ink'))} stroke-width="1.6"/>` +
      `<circle cx="20" cy="22.6" r="4.1"${attr('fill', c(k, 'paper'))}${attr('stroke', c(k, 'ink'))} stroke-width="1.6"/>` +
      `<path d="M8.6 27.8L12.2 26.4M31.4 27.8L27.8 26.4" fill="none"${attr('stroke', c(k, 'paper'))} stroke-width="1.6" stroke-linecap="round"/>`,
  }),
  /** Client B: a storm glass, its level line and the spout. */
  b: (k) => ({
    x: 0,
    y: 0,
    w: 36,
    h: 36,
    body:
      `<path d="M16 3h4v9.2a11 11 0 1 1-4 0Z" fill="none"${attr('stroke', c(k, 'ink'))} stroke-width="2.2" stroke-linejoin="round"/>` +
      `<path d="M20 9.5L29 4.5" fill="none"${attr('stroke', c(k, 'ink'))} stroke-width="2.2" stroke-linecap="round"/>` +
      `<path d="M8.4 21.5h19.2" fill="none"${attr('stroke', c(k, 'accent'))} stroke-width="2.6"/>` +
      `<path d="M9.6 25.5a9 9 0 0 0 16.8 0Z"${attr('fill', c(k, 'ink'))}/>`,
  }),
  /** Client C: a tipping foundry ladle and its pour. */
  c: (k) => ({
    x: 0,
    y: 0,
    w: 36,
    h: 36,
    body:
      `<g transform="rotate(-24 16 14)">` +
      `<path d="M5 8h20l-2.6 13H7.6Z"${attr('fill', c(k, 'ink'))}/>` +
      `<path d="M25 8h7" fill="none"${attr('stroke', c(k, 'ink'))} stroke-width="2.6" stroke-linecap="round"/>` +
      `<path d="M6.4 11.4h17.2" fill="none"${attr('stroke', c(k, 'accent'))} stroke-width="2.2"/>` +
      `</g>` +
      `<path d="M8.2 18.4c-1.6 4.6-1.2 8.4 1 12" fill="none"${attr('stroke', c(k, 'accent'))} stroke-width="2.6" stroke-linecap="round"/>` +
      `<circle cx="9.9" cy="33.4" r="1.8"${attr('fill', c(k, 'accent'))}/>`,
  }),
  /** Client D: a flight of five mitre gates stepping up a canal, the last in brass. */
  d: (k) => ({
    x: 0,
    y: 0,
    w: 36,
    h: 36,
    body:
      [0, 1, 2, 3, 4]
        .map(
          (i) =>
            `<path d="M${3 + i * 6} ${30 - i * 5}l3 -4.2l3 4.2" fill="none"${attr('stroke', c(k, i === 4 ? 'accent' : 'ink'))} stroke-width="2.4" stroke-linejoin="miter"/>`,
        )
        .join('') + `<path d="M2 32.6h32" fill="none"${attr('stroke', c(k, 'ink'))} stroke-width="2"/>`,
  }),
  /** Client E: the nib of a ruling pen over the line it rules. */
  e: (k) => ({
    x: 0,
    y: 0,
    w: 36,
    h: 36,
    body:
      `<path d="M14 3h8l-2.2 20h-3.6Z" fill="none"${attr('stroke', c(k, 'ink'))} stroke-width="2.2" stroke-linejoin="round"/>` +
      `<path d="M18 7v12" fill="none"${attr('stroke', c(k, 'ink'))} stroke-width="1.4"/>` +
      `<circle cx="18" cy="12" r="2.2"${attr('fill', c(k, 'ink'))}/>` +
      `<path d="M4 29h28" fill="none"${attr('stroke', c(k, 'accent'))} stroke-width="2.6"/>` +
      `<path d="M4 24v10M32 24v10" fill="none"${attr('stroke', c(k, 'ink'))} stroke-width="1.4"/>`,
  }),
};

function clientArt<C extends ClientKey>(client: C, colors?: MarkColors<C>): Art {
  return CLIENT_ART[client]({ ...MARK_COLORS[client], ...(colors as Colors | undefined) });
}

export function clientMarkSVG<C extends ClientKey>(client: C, opts: SvgOptions & { size?: number; colors?: MarkColors<C> } = {}): string {
  const size = opts.size ?? 36;
  return root(clientArt(client, opts.colors), size, size, opts);
}

// ---- lockups ----------------------------------------------------------------------------------------------------

/** Mark beside a wordmark (and, where a client has one, a tag line under it), centred on one another. */
function lockup(
  mark: Art,
  markSize: number,
  words: { key: WordmarkKey; cap: number; fill: string }[],
  gapX: number,
  gapY: number,
  opts: SvgOptions,
): string {
  const boxes = words.map((w) => wordmarkBox(w.key, w.cap));
  const colW = Math.max(...boxes.map((b) => b.w));
  const colH = boxes.reduce((sum, b) => sum + b.h, 0) + gapY * (boxes.length - 1);
  const height = Math.max(markSize, colH);
  const width = markSize + gapX + colW;
  let y = (height - colH) / 2;
  let body = nest(mark, 0, (height - markSize) / 2, markSize, markSize);
  words.forEach((w, i) => {
    const box = boxes[i] ?? { w: 0, h: 0 };
    body += nest(wordmarkArt(w.key, w.fill), markSize + gapX, y, box.w, box.h);
    y += box.h + gapY;
  });
  return root({ x: 0, y: 0, w: width, h: height, body }, width, height, opts);
}

/** The field mark and wordmark as one SVG; `height` is the wordmark's cap height in px. */
export function fieldLogoSVG(opts: SvgOptions & { height?: number; ink?: string; signal?: string } = {}): string {
  const h = opts.height ?? 22;
  const ink = opts.ink ?? 'currentColor';
  const mark = fieldMarkArt(ink, opts.signal ?? color.hub.signal);
  return lockup(mark, h * 1.25, [{ key: 'field', cap: h, fill: ink }], h * 0.28, 0, { title: 'field', ...opts });
}

/** Mark size relative to the wordmark's cap height, from the design's brand board. */
const LOGO = {
  a: { word: 'a', tag: 'a-tag', mark: 1.3, markWithTag: 1.75 },
  b: { word: 'b', tag: 'b-tag', mark: 1.47, markWithTag: 1.75 },
  c: { word: 'c', tag: null, mark: 2, markWithTag: 2 },
  d: { word: 'd', tag: 'd-tag', mark: 1.69, markWithTag: 1.9 },
  e: { word: 'e', tag: null, mark: 2.2, markWithTag: 2.2 },
} as const satisfies Record<ClientKey, { word: WordmarkKey; tag: WordmarkKey | null; mark: number; markWithTag: number }>;

/**
 * A client's mark beside its wordmark. `height` is the wordmark's cap height in px; `tag` adds the tag line where the
 * client has one (A, B and D). `ink` colours the words; `colors` the mark.
 */
export function clientLogoSVG<C extends ClientKey>(
  client: C,
  opts: SvgOptions & { height?: number; tag?: boolean; ink?: string; colors?: MarkColors<C> } = {},
): string {
  const h = opts.height ?? 26;
  const spec = LOGO[client];
  const ink = opts.ink ?? (client === 'a' ? color.a.ink : MARK_COLORS[client].ink);
  const words: { key: WordmarkKey; cap: number; fill: string }[] = [{ key: spec.word, cap: h, fill: ink }];
  const withTag = Boolean(opts.tag && spec.tag);
  if (withTag && spec.tag) words.push({ key: spec.tag, cap: Math.round(h * 0.32 * 10) / 10, fill: ink });
  const markSize = Math.round(h * (withTag ? spec.markWithTag : spec.mark));
  return lockup(clientArt(client, opts.colors), markSize, words, h * 0.3, h * 0.22, opts);
}
