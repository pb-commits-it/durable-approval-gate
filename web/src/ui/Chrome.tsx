import { clientLogoSVG, clientMarkSVG, fieldLogoSVG } from '../vendor/field-kit-design/src/marks.ts';
import { hubBarHTML } from '../vendor/field-kit-design/src/hub-bar.ts';
import { HUB, href, type Route } from '../lib/route';

/** The labels every screen carries (rule 14 and the console's honesty rule). The plate holds the first. */
export const LABELS = ['Demo · fictional client', 'Synthetic data', 'Example proposals'] as const;

/** The `field` hub bar from @field-kit/design: the mark back to the hub, where you are, the plate, and hub links. */
const HUB_BAR = hubBarHTML({
  homeHref: HUB.home,
  homeLabel: 'field: all 12 projects',
  crumbs: ['Engagement A · Cotter & Key', 'Project 07 · Durable approval gate'],
  links: [{ href: HUB.home, label: '12 projects', widePrefix: 'All ' }],
});

export function HubBar() {
  return <div class="hub-wrap" dangerouslySetInnerHTML={{ __html: HUB_BAR }} />;
}

const CK_LOGO = clientLogoSVG('a', { height: 19, tag: false, ink: '#eef0e9', colors: { paper: '#1e4a3a' } });
/** On the narrowest phones the bar keeps the mark and its three tabs, without the wordmark. */
const CK_MARK = clientMarkSVG('a', { size: 26, colors: { paper: '#1e4a3a' } });

/** On phones the client bar has no room for the labels, so they open the page's main content instead. */
export function LabelsStrip() {
  return <p class="labels-strip">{LABELS.slice(1).join(' · ')}</p>;
}

export function ClientBar({ route }: { route: Route }) {
  const tab = (name: Route['name'], label: string) => (
    <a href={href(name)} class="ck-tab" aria-current={route.name === name ? 'page' : undefined}>
      {label}
    </a>
  );
  return (
    <>
    <nav class="ck-bar" aria-label="Cotter & Key engagement">
      <a class="ck-home" href={href('home')} aria-label="Cotter & Key Industrial Supply: project overview">
        <span class="ck-logo ck-logo-full" aria-hidden="true" dangerouslySetInnerHTML={{ __html: CK_LOGO }} />
        <span class="ck-logo ck-logo-mark" aria-hidden="true" dangerouslySetInnerHTML={{ __html: CK_MARK }} />
      </a>
      <div class="ck-tabs">
        {tab('home', 'Overview')}
        {tab('console', 'Console')}
        {tab('proof', 'Tests')}
      </div>
      <p class="ck-bar-note labels-note">
        <span class="ck-bar-dot" aria-hidden="true" />
        {LABELS.slice(1).join(' · ')}
      </p>
    </nav>
    </>
  );
}

const FIELD_LOGO = fieldLogoSVG({ height: 22, ink: '#ecece7', title: '' });

export function HubFooter() {
  return (
    <footer class="hub-foot on-dark fk-on-dark">
      <div class="hub-foot-mark">
        <span aria-hidden="true" dangerouslySetInnerHTML={{ __html: FIELD_LOGO }} />
        <p class="hub-foot-line">Field deployment portfolio. Five fictional clients, twelve projects.</p>
      </div>
      <div class="hub-foot-fine">
        <p class="fk-plate" role="note">
          {LABELS.join(' · ')}
        </p>
        <p>
          Cotter &amp; Key is a fictional client. Every account, order and amount here is synthetic. The agent's proposals
          are example runs written for this demo; no model runs anywhere in it. The console runs the approval gate's
          service through its API, and words you type in the ticket box are never sent or kept.
        </p>
      </div>
      <nav class="hub-foot-nav" aria-label="Portfolio footer">
        <a href={HUB.home}>All 12 projects</a>
        <a href={HUB.engagement}>Cotter &amp; Key engagement</a>
        <a href={href('home')}>Project 07 overview</a>
      </nav>
    </footer>
  );
}
