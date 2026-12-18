import { useLayoutEffect, useRef, useState } from 'preact/hooks';
import { useReducedMotion } from '../lib/motion';

const SETTLES = /[0-9A-Za-z]/;

/**
 * Scrambles only when the value changes, so motion always means "this just changed". The new value settles left to
 * right; characters not settled yet show as empty slots, never as other digits, so no frame shows a number that
 * disagrees with the rest of the screen. Each render reads the current value, so the old one never lingers.
 */
export function Scramble({ value, class: cls, sr = true }: { value: string; class?: string; sr?: boolean }) {
  const reduced = useReducedMotion();
  const [settled, setSettled] = useState(Infinity);
  const prev = useRef(value);

  useLayoutEffect(() => {
    if (value === prev.current) return;
    prev.current = value;
    if (reduced) {
      setSettled(Infinity);
      return;
    }
    setSettled(0);
    const start = performance.now();
    const dur = 480;
    let raf = 0;
    const tick = (t: number) => {
      const k = Math.min(1, (t - start) / dur);
      setSettled(k >= 1 ? Infinity : Math.floor(k * value.length));
      if (k < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [value, reduced]);

  const shown =
    settled >= value.length
      ? value
      : value.split('').map((ch, i) =>
          i < settled || !SETTLES.test(ch) ? (
            ch
          ) : (
            <span key={i} class="scr-slot">
              ·
            </span>
          ),
        );

  if (!sr) return <span class={`scr ${cls ?? ''}`}>{shown}</span>;
  return (
    <span class={`scr ${cls ?? ''}`}>
      <span aria-hidden="true">{shown}</span>
      <span class="sr-only">{value}</span>
    </span>
  );
}
