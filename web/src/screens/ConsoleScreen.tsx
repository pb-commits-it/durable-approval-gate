import { useEffect } from 'preact/hooks';
import { consoleStore } from '../lib/consoleStore';
import type { Route } from '../lib/route';
import { seedPromise } from '../lib/seed';
import { Console } from './Console';

/** The console with its page-long store; leaving the screen closes the event stream, coming back reopens it. */
export function ConsoleScreen({ route }: { route: Route }) {
  const store = consoleStore(seedPromise());
  useEffect(() => {
    store.resume();
    return () => store.stop();
  }, [store]);
  return <Console route={route} store={store} />;
}
