import type { Plugin } from 'vite';
import { defineConfig } from 'vitest/config';
import { chromeMarkup } from './src/ui/chrome-markup.ts';

/** `virtual:chrome-markup`: the kit's hub bar and logos, rendered once at build time. */
function chromeMarkupModule(): Plugin {
  const id = 'virtual:chrome-markup';
  return {
    name: 'chrome-markup',
    resolveId: (s) => (s === id ? `\0${id}` : null),
    load: (s) =>
      s === `\0${id}`
        ? Object.entries(chromeMarkup())
            .map(([k, v]) => `export const ${k} = ${JSON.stringify(v)};`)
            .join('\n')
        : null,
  };
}

/** Preloads the faces the first screen sets its headings and text in, so they don't wait for the stylesheet. */
function preloadFaces(): Plugin {
  return {
    name: 'preload-faces',
    enforce: 'post',
    transformIndexHtml: {
      order: 'post',
      handler(_html, ctx) {
        const faces = Object.keys(ctx.bundle ?? {}).filter((f) => /(big-shoulders-display-var|barlow-400|instrument-sans-var)-[\w-]+\.woff2$/.test(f));
        return faces.map((f) => ({ tag: 'link', attrs: { rel: 'preload', href: `/support/durable-approval-gate/${f}`, as: 'font', type: 'font/woff2', crossorigin: '' }, injectTo: 'head' }));
      },
    },
  };
}

// A static build for nginx (production) or the coordinator's --web-dir (local runs), under the project's base path.
export default defineConfig({
  base: '/support/durable-approval-gate/',
  oxc: { jsx: { runtime: 'automatic', importSource: 'preact' } },
  plugins: [chromeMarkupModule(), preloadFaces()],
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
