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
import { App } from './app';
import { Api } from './lib/api';
import { loadSeed } from './lib/seed';
import { ConsoleStore } from './lib/store';
import { prefersReduced } from './lib/motion';

const BASE = import.meta.env.BASE_URL;
const store = new ConsoleStore(new Api(BASE), null, prefersReduced);

// The first view is the static seed (seed/v1/initial.json), fetched before any session exists. The faces load beside
// it; a first frame set in fallback faces would reflow every screen when they swap in, so wait for them, but never
// longer than the cap.
const seed = loadSeed(BASE).then(
  (s) => store.setSeed(s),
  (e: unknown) => store.note(`The example proposals could not be read: ${e instanceof Error ? e.message : String(e)}`, 'stop'),
);
const faces = Promise.all([...document.fonts].map((f) => f.load().catch(() => f)));
Promise.all([Promise.race([faces, new Promise((r) => setTimeout(r, 600))]), seed]).then(() =>
  render(<App store={store} />, document.getElementById('app')!),
);
