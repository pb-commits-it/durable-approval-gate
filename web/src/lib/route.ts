import { useEffect, useState } from 'preact/hooks';

/**
 * Hash routes within the one static page at `/support/durable-approval-gate/`. The brand board and the 12-project
 * screen belong to the hub (field-site); the hub bar links back to it.
 */
export type RouteName = 'home' | 'console' | 'proof';

export interface Route {
  name: RouteName;
  query: URLSearchParams;
}

const NAMES: RouteName[] = ['home', 'console', 'proof'];

export function parseRoute(hash = location.hash): Route {
  const raw = hash.replace(/^#\/?/, '');
  const [path, q = ''] = raw.split('?');
  const name = (NAMES.find((n) => n === path) ?? 'home') as RouteName;
  return { name, query: new URLSearchParams(q) };
}

export function useRoute(): Route {
  const [r, set] = useState(parseRoute);
  useEffect(() => {
    const on = () => set(parseRoute());
    addEventListener('hashchange', on);
    return () => removeEventListener('hashchange', on);
  }, []);
  return r;
}

export function href(name: RouteName, query?: Record<string, string>): string {
  const q = query ? `?${new URLSearchParams(query)}` : '';
  return name === 'home' ? `#/${q}` : `#/${name}${q}`;
}

/** The hub (field-site) serves these on the same host once deployed; in a local run of this repo alone they answer 404. */
export const HUB = { home: '/', engagement: '/support/' };
