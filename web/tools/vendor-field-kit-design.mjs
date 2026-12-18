// Copy the @field-kit/design files the console uses into src/vendor/field-kit-design/, byte for byte, and record the
// kit commit and each file's SHA-256 in VENDORED.json. A test (test/vendored.test.ts) fails if a copy is edited.
// Until the kit is published as a pinned package, this is how the console takes the design system without depending
// on a sibling checkout. The Python side does the same for the session module (tools/vendor_field_kit.py).
//
// Usage: node tools/vendor-field-kit-design.mjs <path to a field-kit git repository> <commit>
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

const PACKAGE = 'packages/design';
export const FILES = [
  'css/tokens.css',
  'css/fonts.css',
  'css/base.css',
  'css/plate.css',
  'css/hub-bar.css',
  'fonts/SOURCES.json',
  'fonts/instrument-sans-var.woff2',
  'fonts/martian-mono-var.woff2',
  'fonts/big-shoulders-display-var.woff2',
  'fonts/barlow-400.woff2',
  'fonts/barlow-600.woff2',
  'fonts/licenses/instrument-sans-OFL.txt',
  'fonts/licenses/martian-mono-OFL.txt',
  'fonts/licenses/big-shoulders-display-OFL.txt',
  'fonts/licenses/barlow-OFL.txt',
  'src/html.ts',
  'src/tokens.ts',
  'src/wordmarks.ts',
  'src/marks.ts',
  'src/plate.ts',
  'src/hub-bar.ts',
];

const here = path.dirname(new URL(import.meta.url).pathname);
const VENDOR = path.resolve(here, '../src/vendor/field-kit-design');

function main(argv) {
  if (argv.length !== 2) {
    console.log('usage: node tools/vendor-field-kit-design.mjs <field-kit repo> <commit>');
    return 1;
  }
  const [kit, commit] = argv;
  const git = (...args) => execFileSync('git', ['-C', kit, ...args], { maxBuffer: 64 * 1024 * 1024 });
  const full = git('rev-parse', '--verify', `${commit}^{commit}`).toString().trim();
  const record = { source: 'field-kit', package: '@field-kit/design', commit: full, files: {} };
  for (const file of FILES) {
    const body = git('show', `${full}:${PACKAGE}/${file}`);
    const dest = path.join(VENDOR, file);
    fs.mkdirSync(path.dirname(dest), { recursive: true });
    fs.writeFileSync(dest, body);
    record.files[`${PACKAGE}/${file}`] = {
      to: `web/src/vendor/field-kit-design/${file}`,
      sha256: createHash('sha256').update(body).digest('hex'),
    };
  }
  fs.writeFileSync(path.join(VENDOR, 'VENDORED.json'), JSON.stringify(record, null, 2) + '\n');
  console.log(`PASS: vendored ${FILES.length} files from field-kit ${full}`);
  return 0;
}

process.exitCode = main(process.argv.slice(2));
