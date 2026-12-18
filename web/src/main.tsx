import { render } from 'preact';
import './vendor/field-kit-design/css/tokens.css';
import './vendor/field-kit-design/css/fonts.css';
import './vendor/field-kit-design/css/base.css';
import './vendor/field-kit-design/css/plate.css';
import './vendor/field-kit-design/css/hub-bar.css';
import './styles/base.css';
import './styles/machine.css';
import './styles/chrome.css';
import './styles/ui.css';
import './styles/engagement.css';
import './styles/console.css';
import './styles/proof.css';
import { App, loadScreen } from './app';
import { parseRoute, type RouteName } from './lib/route';
import { seedPromise } from './lib/seed';

// The first view of the console is the static seed (seed/v1/initial.json), fetched at load before any session exists
// (index.html preloads it), so the console screen waits for it. The faces load beside it; a first frame set in
// fallback faces would reflow every screen when they swap in, so wait for them, but never longer than the cap.
const seed = seedPromise();
const name: RouteName = parseRoute().name;
const faces = Promise.all([...document.fonts].map((f) => f.load().catch(() => f)));
const screen = loadScreen(name);
Promise.all([Promise.race([faces, new Promise((r) => setTimeout(r, 600))]), screen, name === 'console' ? seed.catch(() => null) : null]).then(([, s]) => {
  render(<App first={{ name, screen: s }} />, document.getElementById('app')!);
  // Fetch the other screens once the page is idle, so moving to them doesn't wait on the network.
  const later = () => (['home', 'console', 'proof'] as RouteName[]).forEach((n) => void loadScreen(n));
  if ('requestIdleCallback' in window) requestIdleCallback(later, { timeout: 4000 });
  else setTimeout(later, 2000);
});
