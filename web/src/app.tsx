import { useEffect, useRef } from 'preact/hooks';
import { useRoute, type RouteName } from './lib/route';
import { ClientBar, HubBar, HubFooter, LabelsStrip } from './ui/Chrome';
import { Engagement } from './screens/Engagement';
import { Console } from './screens/Console';
import { Proof } from './screens/Proof';
import type { ConsoleStore } from './lib/store';

const TITLES: Record<RouteName, string> = {
  home: 'Durable approval gate · Cotter & Key · field',
  console: 'Approval console · Cotter & Key · field',
  proof: 'Planned crash tests · Cotter & Key · field',
};

export function App({ store }: { store: ConsoleStore }) {
  const route = useRoute();
  const first = useRef(true);

  useEffect(() => {
    document.title = TITLES[route.name];
    if (first.current) {
      first.current = false;
      return;
    }
    scrollTo(0, 0);
    document.querySelector<HTMLElement>('main h1')?.focus({ preventScroll: true });
  }, [route.name]);

  useEffect(() => {
    if (route.name !== 'console') store.stop();
  }, [route.name]);

  const skip = (e: Event) => {
    e.preventDefault();
    const m = document.getElementById('main');
    m?.focus();
    m?.scrollIntoView();
  };

  return (
    <>
      <a class="skip fk-skip" href="#main" onClick={skip}>
        Skip to content
      </a>
      <HubBar />
      <ClientBar route={route} />
      <main id="main" tabIndex={-1} class={`main main-${route.name}`}>
        <LabelsStrip />
        {route.name === 'home' ? <Engagement /> : route.name === 'console' ? <Console route={route} store={store} /> : <Proof />}
      </main>
      <HubFooter />
    </>
  );
}
