import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, test } from 'vitest';

const VENDOR = path.resolve(import.meta.dirname, '../src/vendor/field-kit-design');
const WEB = path.resolve(import.meta.dirname, '..');
const record = JSON.parse(fs.readFileSync(path.join(VENDOR, 'VENDORED.json'), 'utf8')) as {
  source: string;
  commit: string;
  files: Record<string, { to: string; sha256: string }>;
};

function walk(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? walk(path.join(dir, e.name)) : [path.join(dir, e.name)]));
}

describe('vendored @field-kit/design files', () => {
  test('name the kit commit they came from', () => {
    expect(record.source).toBe('field-kit');
    expect(record.commit).toMatch(/^[0-9a-f]{40}$/);
  });

  test.each(Object.entries(record.files))('%s is byte for byte the copy VENDORED.json lists', (_src, spec) => {
    const body = fs.readFileSync(path.join(WEB, '..', spec.to));
    expect(createHash('sha256').update(body).digest('hex')).toBe(spec.sha256);
  });

  test('nothing in the vendor folder is unrecorded', () => {
    const listed = new Set(Object.values(record.files).map((f) => path.resolve(WEB, '..', f.to)));
    const extra = walk(VENDOR).filter((f) => !f.endsWith('VENDORED.json') && !listed.has(f));
    expect(extra).toEqual([]);
  });
});
