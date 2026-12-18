import { ATTRACT_BEATS, Sim } from './illustration';

export const LOOP_MS = 15600;
export const STILL_BEAT = 2;

/** A fresh hero simulation, advanced to `beat` (plus `after` ms) of the scripted loop. */
export function attractAt(beat: number, after = 1000): Sim {
  const sim = new Sim('attract');
  Sim.attractScript(sim);
  sim.advance(ATTRACT_BEATS[beat].at + after);
  return sim;
}

/** A stage's finished frame: what the hero shows for it while paused or with reduced motion. */
export function attractSettled(beat: number): Sim {
  return attractAt(beat, ATTRACT_BEATS[beat].settle);
}

export function beatAt(loopMs: number): number {
  let b = 0;
  for (let i = 0; i < ATTRACT_BEATS.length; i++) if (ATTRACT_BEATS[i].at <= loopMs) b = i;
  return b;
}
