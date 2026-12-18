import type { ComponentChildren } from 'preact';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks';
import { afterLoadIdle, useReducedMotion, whenUpgrade } from '../lib/motion';
import { fitPoints, makeView, project, type Frame, type V3, type View } from './iso';
import { buildScene, FRAMES, type Anchors, type ViewModel } from './build';
import { renderSVG } from './svg';
import { GLRenderer } from './gl';

export type FrameName = keyof typeof FRAMES;

export interface MachineProps {
  /** The scene to draw now. */
  vm: (reduced: boolean) => ViewModel;
  /** Repaint the drawing (as SVG) whenever this source reports a change. */
  subscribe?: (fn: () => void) => () => void;
  /** While this returns true, the SVG drawing repaints every frame (a transition is playing); then it stops. */
  moving?: () => boolean;
  frame: FrameName;
  rect?: [number, number, number, number];
  pad?: number;
  view?: View;
  optsKey?: string | number;
  gl?: boolean;
  label: string;
  class?: string;
  children?: ComponentChildren;
  onGl?: (on: boolean) => void;
  /** Move overlay labels apart so none overlaps another: tags rise above their neighbours, callouts change side. */
  avoid?: boolean;
  /** Elements laid over the drawing (matched inside its parent) that labels keep clear of; measured on resize. */
  keepOut?: string;
  /** Called after each SVG paint with the drawing's id (its group is `${id}-g`) and the framing used. */
  onPaint?: (id: string, f: Frame) => void;
}

let uid = 0;

const REF = new Map<string, V3[]>();

/** Points of the parts a framing should show, from a reference build with headroom for motion. */
function refPoints(name: FrameName): V3[] {
  const hit = REF.get(name);
  if (hit) return hit;
  const arch = name === 'arch';
  const vm: ViewModel = {
    t: 0, ghost: 0, killFlash: 0, pilot: 'on', ram: 0, boom: 1, holdLamp: false, recLamp: false,
    tokens: [], sheets: 10, moving: null, newSheet: 0, rollers: 0, pulses: [],
    explode: arch ? 1 : 0, focus: null, writes: arch ? 0 : null, commitFlash: 0,
  };
  const { min, max } = FRAMES[name];
  const pts: V3[] = [];
  for (const s of buildScene(vm).solids) {
    for (const f of s.faces) {
      for (const q of f.pts) {
        if (q[0] >= min[0] && q[0] <= max[0] && q[1] >= min[1] && q[1] <= max[1] && q[2] >= min[2] && q[2] <= max[2]) pts.push(q);
      }
    }
  }
  REF.set(name, pts);
  return pts;
}

type Box = [number, number, number, number];
type TagSizes = { sizes: WeakMap<Element, [number, number]>; ro: ResizeObserver | null; keep: Box[] };

const overlap = (a: Box, b: Box, m: number) => a[0] < b[2] + m && b[0] < a[2] + m && a[1] < b[3] + m && b[1] < a[3] + m;
const area = (a: Box, b: Box) =>
  Math.max(0, Math.min(a[2], b[2]) - Math.max(a[0], b[0])) * Math.max(0, Math.min(a[3], b[3]) - Math.max(a[1], b[1]));
// Callout geometry, as set in ui.css: the leader's reach, the body's height above the anchor (plus --rise), and the
// balloon's size (it sits on the leader's end, pulled back 45% of its width and down 30% of its height).
const narrowMQ = typeof matchMedia === 'function' ? matchMedia('(max-width: 899px)') : null;
const CALLOUT = { wide: { cx: 26, cy: 22, b: 26 }, narrow: { cx: 16, cy: 16, b: 22 } };
const RISES = Array.from({ length: 13 }, (_, k) => k * 8);

/**
 * Keeps labels apart and clear of `tags.keep`. Callouts that are only a balloon go first, since they mark parts.
 * Token tags follow, left to right, each raised just above anything it would cover (a leader line joins it to its
 * token). Callouts with a body go last, in document order. A callout takes the lowest rise at which a side is clear
 * of everything placed so far and inside the frame, trying its current side first, so labels don't hop as tokens move.
 */
function separate(f: Frame, toks: { n: HTMLElement; x: number; y: number; s: [number, number] }[], callouts: { n: HTMLElement; x: number; y: number }[], tags: TagSizes) {
  const placed: Box[] = [...tags.keep];
  const C = narrowMQ?.matches ? CALLOUT.narrow : CALLOUT.wide;
  const balloonBox = (c: { x: number; y: number }, side: string, rise: number): Box => {
    const x0 = side === 'l' ? c.x - C.cx + 0.45 * C.b - C.b : c.x + C.cx - 0.45 * C.b;
    const y1 = c.y - C.cy - rise + 0.3 * C.b;
    return [x0, y1 - C.b, x0 + C.b, y1];
  };
  const choose = (n: HTMLElement, boxOf: (side: string, rise: number) => Box) => {
    const first = n.dataset.place ?? (n.classList.contains('callout-left') ? 'l' : 'r');
    const sides = first === 'l' ? ['l', 'r'] : ['r', 'l'];
    let best: [string, number] = [first, 0];
    let bestCost = Infinity;
    search: for (const rise of RISES) {
      for (const side of sides) {
        const b = boxOf(side, rise);
        const out = Math.max(0, 2 - b[0]) + Math.max(0, b[2] - (f.w - 2)) + Math.max(0, 2 - b[1]) + Math.max(0, b[3] - (f.h - 2));
        let cost = out * 1e4;
        for (const o of placed) if (overlap(b, o, 4)) cost += 1 + area(b, o);
        if (cost < bestCost) {
          best = [side, rise];
          bestCost = cost;
        }
        if (cost === 0) break search;
      }
    }
    const [side, rise] = best;
    if (n.dataset.place !== side) n.dataset.place = side;
    const v = `${rise}px`;
    if (n.style.getPropertyValue('--rise') !== v) n.style.setProperty('--rise', v);
    placed.push(boxOf(side, rise));
  };
  for (const c of callouts) if (!c.n.querySelector('.callout-body')) choose(c.n, (side, rise) => balloonBox(c, side, rise));
  toks.sort((p, q) => p.x - q.x);
  for (const t of toks) {
    const [w, h] = t.s;
    const box = (lift: number): Box => [t.x - w / 2, t.y - 6 - lift - h, t.x + w / 2, t.y - 6 - lift];
    let lift = 0;
    for (let k = 0; k < 6; k++) {
      const o = placed.find((b) => overlap(box(lift), b, 3));
      if (!o) break;
      lift = t.y - 6 - (o[1] - 3);
    }
    const b = box(lift);
    if (b[1] < 0) t.n.style.visibility = 'hidden';
    else placed.push(b);
    const v = `${Math.round(lift)}px`;
    if (t.n.style.getPropertyValue('--lift') !== v) t.n.style.setProperty('--lift', v);
  }
  for (const c of callouts) {
    const body = c.n.querySelector('.callout-body');
    if (!body) continue;
    tags.ro?.observe(body);
    const s = tags.sizes.get(body);
    if (!s) continue;
    const [w, h] = s;
    const withBalloon = !!c.n.querySelector('.balloon');
    choose(c.n, (side, rise) => {
      const x0 = side === 'l' ? c.x - C.cx - w : c.x + C.cx;
      const b: Box = [x0, c.y - C.cy - rise - h, x0 + w, c.y - C.cy - rise];
      if (!withBalloon) return b;
      const k = balloonBox(c, side, rise);
      return [Math.min(b[0], k[0]), Math.min(b[1], k[1]), Math.max(b[2], k[2]), Math.max(b[3], k[3])];
    });
  }
}

/** Positions the overlay labels. It never reads layout: tag and callout sizes come from `tags`, an observer. */
function placeOverlay(el: HTMLElement | null, f: Frame, a: Anchors, vm: ViewModel, tags: TagSizes, avoid = false) {
  if (!el) return;
  const nodes = el.querySelectorAll<HTMLElement>('[data-anchor],[data-token]');
  const toks: { n: HTMLElement; x: number; y: number; s: [number, number] }[] = [];
  const callouts: { n: HTMLElement; x: number; y: number }[] = [];
  for (const n of nodes) {
    let p: V3 | undefined;
    const key = n.dataset.anchor;
    const tok = n.dataset.token;
    if (key) p = key.startsWith('write') ? a.writes[Number(key.slice(5))] : (a as unknown as Record<string, V3>)[key];
    else if (tok) {
      const t = vm.tokens.find((x) => x.id === tok);
      if (t) p = [t.p[0], t.p[1] + 0.16, t.p[2]];
    }
    if (!p) {
      if (n.style.visibility !== 'hidden') n.style.visibility = 'hidden';
      continue;
    }
    const [x, y] = project(f, p);
    let hide = false;
    if (tok != null) {
      tags.ro?.observe(n);
      const s = tags.sizes.get(n);
      // A token's tag hangs centred above it; while the token is entering or leaving the frame, the tag would be cut.
      // A tag the observer hasn't measured yet stays hidden for that one frame rather than risk showing cut.
      hide = !s || x - s[0] / 2 < 2 || x + s[0] / 2 > f.w - 2 || y - s[1] - 8 < 0;
      if (avoid && !hide) toks.push({ n, x, y, s: s! });
    } else if (avoid && n.classList.contains('callout')) callouts.push({ n, x, y });
    n.style.visibility = hide ? 'hidden' : '';
    n.style.transform = `translate3d(${Math.round(x)}px,${Math.round(y)}px,0)`;
  }
  if (avoid) separate(f, toks, callouts, tags);
}

export function Machine(p: MachineProps) {
  const host = useRef<HTMLDivElement>(null);
  const svgHost = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const overlay = useRef<HTMLDivElement>(null);
  const reduced = useReducedMotion();
  const [size, setSize] = useState<[number, number] | null>(null);
  const [glOn, setGlOn] = useState(false);
  const [near, setNear] = useState(false);
  const id = useMemo(() => `m${++uid}`, []);
  const props = useRef(p);
  props.current = p;
  const sizeRef = useRef(size);
  sizeRef.current = size;
  const last = useRef<{ f: Frame; a: Anchors; vm: ViewModel } | null>(null);
  const renderer = useRef<GLRenderer | null>(null);
  const visible = useRef(true);
  const resized = useRef(false);
  const tags = useRef<TagSizes>({ sizes: new WeakMap(), ro: null, keep: [] });

  const paint = (useGl: boolean) => {
    const sz = sizeRef.current;
    if (!sz) return;
    const pr = props.current;
    const f = fitPoints(pr.view ?? makeView(), refPoints(pr.frame), sz[0], sz[1], pr.rect, pr.pad ?? 0.04);
    const vm = pr.vm(reduced);
    const { solids, anchors } = buildScene(vm);
    if (useGl && renderer.current) renderer.current.draw(solids, f, Math.min(2, window.devicePixelRatio || 1));
    else if (svgHost.current) {
      svgHost.current.innerHTML = renderSVG(solids, f, id);
      pr.onPaint?.(id, f);
    }
    last.current = { f, a: anchors, vm };
    placeOverlay(overlay.current, f, anchors, vm, tags.current, pr.avoid);
    if (host.current) host.current.dataset.placed = '';
  };

  useLayoutEffect(() => {
    const el = host.current!;
    const measure = () => {
      const r = el.getBoundingClientRect();
      const w = Math.round(r.width);
      const h = Math.round(r.height);
      const sel = props.current.keepOut;
      const keepEls = sel && el.parentElement ? [...el.parentElement.querySelectorAll<HTMLElement>(sel)] : [];
      for (const k of keepEls) ro.observe(k);
      tags.current.keep = keepEls.flatMap((k) => {
        const b = k.getBoundingClientRect();
        return b.width > 0 && b.height > 0 ? [[b.left - r.left, b.top - r.top, b.right - r.left, b.bottom - r.top] as Box] : [];
      });
      if (w > 0 && h > 0) setSize((s) => (s && s[0] === w && s[1] === h ? s : ((resized.current = true), [w, h])));
      const l = last.current;
      if (l) placeOverlay(overlay.current, l.f, l.a, l.vm, tags.current, props.current.avoid);
    };
    // Both observers report once after the first layout, so mounting never forces one.
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    // A machine further down the page builds when it comes within a screen of the viewport, or once the page is idle,
    // whichever is first; either way in a task of its own rather than the first render's.
    const settle = afterLoadIdle(() => setNear(true));
    const io = new IntersectionObserver((es) => {
      visible.current = es.some((e) => e.isIntersecting);
    });
    io.observe(el);
    const ahead = new IntersectionObserver((es) => {
      if (es.some((e) => e.isIntersecting)) setNear(true);
    }, { rootMargin: '100% 0px' });
    ahead.observe(el);
    // Token tags report their sizes the same way, and the labels are placed again whenever one changes.
    const tagRO = new ResizeObserver((es) => {
      for (const e of es) {
        const b = e.borderBoxSize?.[0];
        const n = e.target as HTMLElement;
        tags.current.sizes.set(n, b ? [b.inlineSize, b.blockSize] : [n.offsetWidth, n.offsetHeight]);
      }
      const l = last.current;
      if (l) placeOverlay(overlay.current, l.f, l.a, l.vm, tags.current, props.current.avoid);
    });
    tags.current.ro = tagRO;
    return () => {
      settle();
      ro.disconnect();
      io.disconnect();
      ahead.disconnect();
      tagRO.disconnect();
      tags.current.ro = null;
    };
  }, []);

  useEffect(() => {
    if (!size || glOn || !near) return;
    let raf = 0;
    const frame = () => {
      raf = 0;
      paint(false);
      if (!reduced && props.current.moving?.()) raf = requestAnimationFrame(frame);
    };
    frame();
    const off = p.subscribe?.(() => {
      if (!raf) frame();
    });
    return () => {
      cancelAnimationFrame(raf);
      off?.();
    };
  }, [size, glOn, near, p.optsKey, reduced, p.subscribe, p.frame]);

  useEffect(() => {
    if (reduced || !p.gl || !size || !near) return;
    let cancelled = false;
    let raf = 0;
    whenUpgrade().then(async () => {
      if (cancelled || !canvas.current) return;
      const r = GLRenderer.create(canvas.current);
      if (!r) return;
      const ok = await r.init();
      if (!ok || cancelled) {
        r.dispose();
        return;
      }
      renderer.current = r;
      paint(true);
      setGlOn(true);
      props.current.onGl?.(true);
      const loop = () => {
        // Offscreen the drawing doesn't repaint, except once after a resize so its labels match its new size.
        if ((visible.current && !document.hidden) || resized.current) {
          resized.current = false;
          paint(true);
        }
        raf = requestAnimationFrame(loop);
      };
      raf = requestAnimationFrame(loop);
    });
    return () => {
      cancelled = true;
      cancelAnimationFrame(raf);
      renderer.current?.dispose();
      renderer.current = null;
      setGlOn(false);
      props.current.onGl?.(false);
    };
  }, [reduced, p.gl, !!size, near]);

  useLayoutEffect(() => {
    const l = last.current;
    if (l) placeOverlay(overlay.current, l.f, l.a, l.vm, tags.current, props.current.avoid);
  });

  return (
    <div ref={host} class={`machine ${glOn ? 'is-gl' : 'is-svg'} ${p.class ?? ''}`} role="img" aria-label={p.label}>
      <div ref={svgHost} class="machine-svg" aria-hidden="true" />
      <canvas ref={canvas} class="machine-gl" aria-hidden="true" />
      <div ref={overlay} class="machine-overlay" aria-hidden="true">
        {p.children}
      </div>
    </div>
  );
}
