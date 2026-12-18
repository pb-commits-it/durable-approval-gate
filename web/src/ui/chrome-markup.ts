// The chrome's markup from @field-kit/design, rendered at build time (vite.config.ts serves it as the module
// `virtual:chrome-markup`), so the page ships the strings and not the kit's glyph tables.
import { clientLogoSVG, clientMarkSVG, fieldLogoSVG } from '../vendor/field-kit-design/src/marks.ts';
import { hubBarHTML } from '../vendor/field-kit-design/src/hub-bar.ts';

/** The hub (field-site) serves these on the same host once deployed; in a local run of this repo alone they answer 404. */
export const HUB = { home: '/', engagement: '/support/' };

export function chromeMarkup(): Record<'HUB_BAR' | 'CK_LOGO' | 'CK_MARK' | 'FIELD_LOGO', string> {
  return {
    /** The `field` hub bar: the mark back to the hub, where you are, the plate, and the hub link. */
    HUB_BAR: hubBarHTML({
      homeHref: HUB.home,
      homeLabel: 'field: all 12 projects',
      crumbs: ['Engagement A · Cotter & Key', 'Project 07 · Durable approval gate'],
      links: [{ href: HUB.home, label: '12 projects', widePrefix: 'All ' }],
    }),
    CK_LOGO: clientLogoSVG('a', { height: 19, tag: false, ink: '#eef0e9', colors: { paper: '#1e4a3a' } }),
    /** On the narrowest phones the client bar keeps the mark and its three tabs, without the wordmark. */
    CK_MARK: clientMarkSVG('a', { size: 26, colors: { paper: '#1e4a3a' } }),
    FIELD_LOGO: fieldLogoSVG({ height: 22, ink: '#ecece7', title: '' }),
  };
}
