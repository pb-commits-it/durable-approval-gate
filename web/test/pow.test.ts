import { createHash } from 'node:crypto';
import { describe, expect, test } from 'vitest';
import { leadingZeroBits, sha256Short, solve } from '../src/lib/pow';

const hex = (w: Uint32Array) => [...w].map((x) => (x >>> 0).toString(16).padStart(8, '0')).join('');

describe('the proof-of-work solver', () => {
  test('hashes short strings exactly as SHA-256 does', () => {
    for (const s of ['', 'a', 'abc', '0123456789abcdef0123456789abcdef:123456', 'x'.repeat(55)]) {
      expect(hex(sha256Short(s)), s).toBe(createHash('sha256').update(s).digest('hex'));
    }
  });

  test('refuses input it cannot hash in one block', () => {
    expect(() => sha256Short('x'.repeat(56))).toThrow();
    expect(() => sha256Short('é')).toThrow();
  });

  test('finds a solution the server would accept (pow.py: leading zero bits of sha256(nonce:solution))', async () => {
    const nonce = '0f1e2d3c4b5a69788796a5b4c3d2e1f0';
    const solution = await solve(nonce, 12);
    const digest = createHash('sha256').update(`${nonce}:${solution}`).digest();
    let bits = 0;
    for (const b of digest) {
      if (b === 0) bits += 8;
      else {
        bits += Math.clz32(b) - 24;
        break;
      }
    }
    expect(bits).toBeGreaterThanOrEqual(12);
    expect(leadingZeroBits(sha256Short(`${nonce}:${solution}`))).toBeGreaterThanOrEqual(12);
  });

  test('rejects a nonce that is not the server’s hex', async () => {
    await expect(solve('<script>', 4)).rejects.toThrow();
  });
});
