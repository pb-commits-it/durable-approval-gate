import type { ComponentType } from 'preact';
import { useEffect, useRef, useState } from 'preact/hooks';
import { useRoute, type Route, type RouteName } from './lib/route';
import { ClientBar, HubBar, HubFooter, LabelsStrip } from './ui/Chrome';

const TITLES: Record<RouteName, string> = {
  home: 'Durable approval gate · Cotter & Key · field',
  console: 'Approval console · Cotter & Key · field',
  proof: 'Planned crash tests · Cotter & Key · field',
};

type Screen = ComponentType<{ route: Route }>;

// Each screen is its own chunk, so the overview doesn't download the console and the console doesn't download the
// overview's illustration. The other screens are fetched once the page is idle, so moving between them is immediate.
const LOADERS: Record<RouteName, () => Promise<Screen>> = {
  home: () => import('./screens/Engagement').then((m) => m.Engagement as Screen),
  console: () => import('./screens/ConsoleScreen').then((m) => m.ConsoleScreen),
  proof: () => import('./screens/Proof').then((m) => m.Proof as Screen),
};
const loaded: Partial<Record<RouteName, Screen>> = {};

export function loadScreen(name: RouteName): Promise<Screen> {
  const hit = loaded[name];
  return hit ? Promise.resolve(hit) : LOADERS[name]().then((c) => (loaded[name] = c));
}

export function App({ first: firstScreen }: { first: { name: RouteName; screen: Screen } }) {
  const route = useRoute();
  const [shown, setShown] = useState({ ...firstScreen, route });
  const first = useRef(true);

  useEffect(() => {
    let live = true;
    void loadScreen(route.name).then((screen) => live && setShown((s) => (s.name === route.name && s.screen === screen ? s : { name: route.name, screen, route })));
    return () => {
      live = false;
    };
  }, [route.name]);

  useEffect(() => {
    document.title = TITLES[shown.name];
    if (first.current) {
      first.current = false;
      return;
    }
    scrollTo(0, 0);
    document.querySelector<HTMLElement>('main h1')?.focus({ preventScroll: true });
  }, [shown.name]);

  const skip = (e: Event) => {
    e.preventDefault();
    const m = document.getElementById('main');
    m?.focus();
    m?.scrollIntoView();
  };
  const Screen = shown.screen;
  // While the next screen loads, the one still shown keeps its own route: a link meant for another screen (or for no
  // screen) never reaches it.
  const screenRoute = route.name === shown.name ? route : shown.route;

  return (
    <>
      <a class="skip fk-skip" href="#main" onClick={skip}>
        Skip to content
      </a>
      <HubBar />
      <ClientBar route={route} />
      <main id="main" tabIndex={-1} class={`main main-${shown.name}`}>
        <LabelsStrip />
        <Screen route={screenRoute} />
      </main>
      <HubFooter />
    </>
  );
}
