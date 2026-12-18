// The `field` hub bar: the mark back to the hub, a crumbs slot saying where you are, the demo plate and a links slot.
// It sits above any client's own chrome on every page (the hub's identity). Markup only; css/hub-bar.css styles it.
import { escapeHTML } from './html.ts';
import { fieldLogoSVG } from './marks.ts';
import { plateHTML } from './plate.ts';
import { color } from './tokens.ts';

export interface HubLink {
  href: string;
  label: string;
  /** Words shown before the label on wider screens only, such as "All " in "All 12 projects". */
  widePrefix?: string;
  /** Marks the link to the page being shown. */
  current?: boolean;
}

export interface HubBarOptions {
  /** Where the field mark leads: the hub. */
  homeHref: string;
  /** The home link's accessible name. */
  homeLabel: string;
  /** Where you are, outermost first. Shown on wider screens. */
  crumbs?: readonly string[];
  /** Portfolio links. */
  links?: readonly HubLink[];
  /** The links' landmark name. */
  linksLabel?: string;
  /** Markup for the plate slot; the plain "Demo · fictional client" plate by default. */
  plate?: string;
}

const attr = (name: string, value: string): string => ` ${name}="${escapeHTML(value)}"`;

function link(l: HubLink): string {
  const prefix = l.widePrefix ? `<span class="fk-hub-wide">${escapeHTML(l.widePrefix)}</span>` : '';
  return `<a${attr('href', l.href)}${l.current ? ' aria-current="page"' : ''}>${prefix}${escapeHTML(l.label)}</a>`;
}

export function hubBarHTML(opts: HubBarOptions): string {
  const crumbs = (opts.crumbs ?? [])
    .map((c) => `<span>${escapeHTML(c)}</span>`)
    .join('<span class="fk-hub-crumbs-sep" aria-hidden="true"></span>');
  const links = opts.links?.length
    ? `<nav class="fk-hub-links"${attr('aria-label', opts.linksLabel ?? 'Portfolio')}>${opts.links.map(link).join('')}</nav>`
    : '';
  return (
    `<header class="fk-hub-bar fk-on-dark">` +
    `<a class="fk-hub-home"${attr('href', opts.homeHref)}${attr('aria-label', opts.homeLabel)}>` +
    fieldLogoSVG({ height: 15, ink: color.hub['on-ink'], title: '' }) +
    `</a>` +
    (crumbs ? `<p class="fk-hub-crumbs">${crumbs}</p>` : '') +
    (opts.plate ?? plateHTML()) +
    links +
    `</header>`
  );
}
