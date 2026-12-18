export function money(cents: number): string {
  const dollars = String(Math.floor(cents / 100)).replace(/\B(?=(\d{3})+$)/g, ',');
  const rest = String(cents % 100).padStart(2, '0');
  return `$${dollars}.${rest}`;
}

/** Elapsed sandbox time as mm:ss.t (never a wall-clock date). */
export function clock(ms: number): string {
  const t = Math.max(0, ms);
  const m = Math.floor(t / 60000);
  const s = Math.floor((t % 60000) / 1000);
  const d = Math.floor((t % 1000) / 100);
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}.${d}`;
}

/** Duration as hh:mm:ss for uptime readouts. */
export function span(ms: number): string {
  const t = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  const s = t % 60;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

export function opLabel(op: 'credit' | 'return_credit'): string {
  return op === 'credit' ? 'credit' : 'return credit';
}

export function pad4(n: number): string {
  return String(n).padStart(4, '0');
}
