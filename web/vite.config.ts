import { defineConfig } from 'vitest/config';

// A static build for nginx (production) or the coordinator's --web-dir (local runs), under the project's base path.
export default defineConfig({
  base: '/support/durable-approval-gate/',
  oxc: { jsx: { runtime: 'automatic', importSource: 'preact' } },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'es2022',
    modulePreload: { polyfill: false },
    assetsInlineLimit: 0,
    reportCompressedSize: true,
  },
  test: {
    include: ['test/**/*.test.ts', 'tools/test/**/*.test.mjs'],
    environment: 'node',
  },
});
