import { useEffect, useState } from 'preact/hooks';
import type { Sim, SimState } from './illustration';

const QUERY = '(prefers-reduced-motion: reduce)';

export function prefersReduced(): boolean {
  return typeof matchMedia === 'function' && matchMedia(QUERY).matches;
}

export function useReducedMotion(): boolean {
  const [r, set] = useState(prefersReduced);
  useEffect(() => {
    const m = matchMedia(QUERY);
    const on = () => set(m.matches);
    m.addEventListener('change', on);
    return () => m.removeEventListener('change', on);
  }, []);
  return r;
}

type IdleWindow = Window & { requestIdleCallback?: (cb: () => void, o?: { timeout: number }) => number };

/** Runs `cb` once the page has loaded and the main thread is idle. Returns a function that cancels it. */
export function afterLoadIdle(cb: () => void): () => void {
  let cancelled = false;
  const fire = () => {
    if (!cancelled) cb();
  };
  const run = () => {
    const ric = (window as IdleWindow).requestIdleCallback;
    if (ric) ric(fire, { timeout: 1000 });
    else setTimeout(fire, 200);
  };
  if (document.readyState === 'complete') run();
  else addEventListener('load', run, { once: true });
  return () => {
    cancelled = true;
    removeEventListener('load', run);
  };
}

let upgrade: Promise<void> | null = null;

/** Resolves on the first interaction, or once the page has been idle for a few seconds after load. */
export function whenUpgrade(): Promise<void> {
  if (upgrade) return upgrade;
  upgrade = new Promise<void>((resolve) => {
    const events = ['pointerdown', 'keydown', 'wheel', 'touchstart', 'scroll'];
    let done = false;
    const go = () => {
      if (done) return;
      done = true;
      for (const e of events) removeEventListener(e, go, true);
      resolve();
    };
    for (const e of events) addEventListener(e, go, { capture: true, passive: true });
    const idle = () => {
      const ric = (window as IdleWindow).requestIdleCallback;
      if (ric) ric(go, { timeout: 1500 });
      else setTimeout(go, 200);
    };
    const later = () => setTimeout(idle, 3500);
    if (document.readyState === 'complete') later();
    else addEventListener('load', later, { once: true });
  });
  return upgrade;
}

/** Re-render when the simulation commits a change. */
export function useSim(sim: Sim): SimState {
  const [, set] = useState(0);
  useEffect(() => sim.subscribe(() => set((v) => v + 1)), [sim]);
  return sim.s;
}

/** Drive a simulation clock while `on` is true. */
export function useClock(sim: Sim, on: boolean, speed = 1) {
  useEffect(() => {
    if (!on) return;
    let raf = 0;
    let last = performance.now();
    const tick = (t: number) => {
      const dt = Math.min(100, t - last);
      last = t;
      if (!document.hidden) sim.advance(dt * speed);
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [sim, on, speed]);
}

/** A ticking value for readouts such as uptime. */
export function useNow(intervalMs: number, on = true): number {
  const [n, set] = useState(() => performance.now());
  useEffect(() => {
    if (!on) return;
    const id = setInterval(() => set(performance.now()), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs, on]);
  return n;
}
