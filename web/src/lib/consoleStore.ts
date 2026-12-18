import { Api } from './api';
import { prefersReduced } from './motion';
import { seedNow, type SeedView } from './seed';
import { ConsoleStore } from './store';

/**
 * The console's one store for the page's life, so its sandbox, stream and state survive moving between screens. It is
 * made the first time the console opens; the seed the page fetched at load is handed to it when it arrives.
 */
let store: ConsoleStore | null = null;

export function consoleStore(seed: Promise<SeedView | null>): ConsoleStore {
  if (store) return store;
  const s = new ConsoleStore(new Api(import.meta.env.BASE_URL), seedNow(), prefersReduced);
  void seed.then(
    (v) => v && v !== s.s.seed && s.setSeed(v),
    (e: unknown) => s.note(`The example proposals could not be read: ${e instanceof Error ? e.message : String(e)}`, 'stop'),
  );
  store = s;
  return s;
}
