/** Engraving palette for the machine. Base fill, hatch ink and edge colour per material. */
export type Fill = 'paper' | 'enamel' | 'ink' | 'hold' | 'stop' | 'sheet' | 'lit' | 'steel' | 'glass';

export interface MatColors {
  base: string;
  top: string;
  hatch: string;
}

export const INK = '#151a18';
export const PAPER = '#eef0e9';

export const FILLS: Record<Fill, MatColors> = {
  paper: { base: '#f7f8f3', top: '#fbfcf8', hatch: '#151a18' },
  steel: { base: '#dfe3dc', top: '#eceee8', hatch: '#151a18' },
  enamel: { base: '#2f6450', top: '#4a7f69', hatch: '#0d2a1f' },
  ink: { base: '#262c29', top: '#3a413d', hatch: '#000000' },
  hold: { base: '#f2c12e', top: '#f7d45e', hatch: '#6b5000' },
  stop: { base: '#c92a1c', top: '#e04a36', hatch: '#4a0c06' },
  sheet: { base: '#ffffff', top: '#ffffff', hatch: '#2f6450' },
  lit: { base: '#7fe0a6', top: '#b9f5cf', hatch: '#1f6b43' },
  glass: { base: '#d7dcd4', top: '#e6e9e2', hatch: '#151a18' },
};

export const FILL_ORDER: Fill[] = ['paper', 'steel', 'enamel', 'ink', 'hold', 'stop', 'sheet', 'lit', 'glass'];

export function hexToRgb(hex: string): [number, number, number] {
  const n = parseInt(hex.slice(1), 16);
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
}
