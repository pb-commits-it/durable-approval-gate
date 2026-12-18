// Functions the tools run inside the page (puppeteer serialises each one, so each is self-contained).

/** Everything the console shows, as text, plus GET api/v1/ledger's totals read right after (a GET creates nothing). */
export async function consoleSnap() {
  const T = (el) => (el ? el.textContent.replace(/\s+/g, ' ').trim() : null);
  const V = (el) => (el ? T(el.querySelector('.sr-only') ?? el) : null);
  const q = (s, r = document) => r.querySelector(s);
  const qa = (s, r = document) => [...r.querySelectorAll(s)];
  const con = q('.console');
  if (!con) return null;
  const dd = (i) => q(`.proc-grid > div:nth-child(${i}) dd`);
  const snap = {
    phase: con.dataset.phase,
    seq: Number(con.dataset.seq),
    generation: Number(con.dataset.generation),
    tone: [...con.classList].find((c) => c.startsWith('tone-'))?.slice(5) ?? null,
    head: T(q('.story-h')),
    sub: T(q('.story-sub')),
    gateSub: T(q('.gate-col .col-sub')),
    gateShown: !!q('.gate-col'),
    cards: qa('.gate-col .tag').map((li) => ({
      actions: !!q('.tag-actions', li),
      id: T(q('.tag-id', li)),
      amt: T(q('.tag-amt', li)),
      state: T(q('.tag-state', li)),
      kind: li.classList.contains('tag-wait') ? 'wait' : 'held',
      note: T(q('.tag-note', li)),
    })),
    settled: qa('.settled-row').map((li) => ({ id: T(q('.settled-id', li)), state: T(q('.settled-state', li)), amt: T(q('.settled-amt', li)), why: T(q('.settled-why', li)) })),
    settledMore: T(q('.settled-more')),
    ledgerShown: !!q('.ledger'),
    ledgerSub: T(q('.ledger-sub')),
    credited: V(q('.ledger-total-v')),
    next: qa('.greenbar tr.gb-next').map((tr) => qa('td', tr).map(T).join(' ')),
    rows: qa('.greenbar tbody tr:not(.gb-next)').map((tr) => qa('td', tr).map(T)),
    more: T(q('.gb-more')),
    balances: qa('.balances li').map((li) => qa('span', li).map(T)),
    receipts: T(q('.balances-note')),
    proc: q('.proc') && { state: T(q('.proc-state')), pid: V(dd(1)), started: T(dd(2)), inst: T(dd(3)), ticks: V(dd(4)), last: T(q('.proc-last')) },
    wk: q('.console-machine .callout-worker') && { k: T(q('.console-machine .callout-worker .callout-k')), v: T(q('.console-machine .callout-worker .callout-v')) },
    gateV: T(q('.console-machine [data-anchor="gate"] .callout-v')),
    ledgerV: T(q('.console-machine [data-anchor="ledger"] .callout-v')),
    tags: qa('.console-machine [data-token]')
      .filter((n) => n.style.visibility !== 'hidden')
      .map((n) => ({ id: n.dataset.token, amt: T(q('.tok-amt', n)), state: T(q('.tok-state', n)) })),
    eventsShown: !!q('.events'),
    evSub: T(q('.events-sub')),
    events: qa('.events-list .ev').map((li) => ({ t: T(q('.ev-t', li)), seq: T(q('.ev-seq', li)), k: T(q('.ev-k', li)), text: T(q('.ev-text', li)) })),
    killWhy: T(q('#kill-why')),
    restartWhy: T(q('#restart-why')),
    tabs: qa('.tabs .tab').map(T),
    notice: T(q('.story-note')),
    api: null,
  };
  if (snap.phase === 'live') {
    try {
      const r = await fetch(`${document.baseURI.replace(/#.*$/, '').replace(/[^/]*$/, '')}api/v1/ledger`, { credentials: 'same-origin', cache: 'no-store' });
      if (r.ok) snap.api = (await r.json()).totals;
    } catch {
      /* read again next time */
    }
  }
  return snap;
}

/** The visible text of the page (no screen-reader-only text, nothing inside closed disclosures). */
export function visibleText() {
  const out = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const el = n.parentElement;
    if (!el || !n.textContent.trim() || !el.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
    if (el.closest('.sr-only, .fk-sr-only, [aria-hidden="true"] .sr-only')) continue;
    out.push(n.textContent);
  }
  return out.join(' ');
}

/**
 * Page-level horizontal overflow, text past the viewport edge, text cut by an overflow:hidden box, and pairs of
 * visible text boxes that overlap (the design prototype's overflow scan, kept as it was).
 */
export function layoutScan() {
  const de = document.documentElement;
  const vw = de.clientWidth;
  const visible = (el) => {
    if (!el.checkVisibility()) return false;
    for (let e = el; e && e !== document.body; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) return false;
      if (e.classList.contains('sr-only') || e.classList.contains('fk-sr-only')) return false;
    }
    return true;
  };
  // Every clipping ancestor, nearest first: text is visible only inside all of them (a card inside a scrolling column is
  // clipped by the column too).
  const clippers = (el) => {
    const out = [];
    for (let e = el; e && e !== document.body; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.overflowX !== 'visible' || cs.overflowY !== 'visible' || cs.contain.includes('paint')) out.push({ e, scrolls: /auto|scroll/.test(cs.overflowX + cs.overflowY) });
    }
    return out;
  };
  const ellipsized = (el) => {
    for (let e = el; e && e !== document.body; e = e.parentElement) if (getComputedStyle(e).textOverflow === 'ellipsis') return true;
    return false;
  };
  const label = (el) => {
    const c = el.className && typeof el.className === 'string' ? '.' + el.className.trim().split(/\s+/).join('.') : '';
    return `${el.tagName.toLowerCase()}${c}`;
  };
  const cut = [];
  const boxes = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    if (!n.textContent.trim()) continue;
    const el = n.parentElement;
    if (!el || !visible(el)) continue;
    const range = document.createRange();
    range.selectNodeContents(n);
    for (const rc of range.getClientRects()) {
      if (rc.width < 1 || rc.height < 1) continue;
      let { left, top, right, bottom } = rc;
      let gone = false;
      for (const c of clippers(el)) {
        const cr = c.e.getBoundingClientRect();
        const l = Math.max(left, cr.left);
        const r = Math.min(right, cr.right);
        const t = Math.max(top, cr.top);
        const b = Math.min(bottom, cr.bottom);
        if (r - l < 1 || b - t < 1) {
          gone = true;
          break;
        }
        // Text a scrolling box hides is the reader's to scroll to; text a non-scrolling box cuts is lost.
        const lost = Math.max(right - r, l - left, bottom - b, t - top);
        if (!c.scrolls && lost > 1.5 && !ellipsized(el)) cut.push(`${label(el)} "${n.textContent.trim().slice(0, 40)}" cut ${Math.round(lost)}px by ${label(c.e)}`);
        [left, right, top, bottom] = [l, r, t, b];
      }
      if (gone) continue;
      boxes.push({ el, left, top: top + scrollY, right, bottom: bottom + scrollY, text: n.textContent.trim().slice(0, 40) });
    }
  }
  const offscreen = [];
  for (const b of boxes) if (b.right > vw + 0.5 || b.left < -0.5) offscreen.push(`${label(b.el)} "${b.text}" [${Math.round(b.left)}..${Math.round(b.right)}]`);
  const layer = (el) => {
    for (let e = el; e && e !== document.body; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.position === 'sticky' || cs.position === 'fixed') return e;
    }
    return null;
  };
  const opaque = (el) => {
    const cs = getComputedStyle(el);
    if (cs.backgroundImage !== 'none') return true;
    const m = cs.backgroundColor.match(/rgba?\(([^)]+)\)/);
    if (!m) return false;
    const parts = m[1].split(/[ ,/]+/).filter(Boolean);
    return parts.length < 4 || Number(parts[3]) >= 0.98;
  };
  const overlaps = [];
  let underLayer = 0;
  for (let i = 0; i < boxes.length; i++) {
    for (let j = i + 1; j < boxes.length; j++) {
      const a = boxes[i];
      const b = boxes[j];
      if (a.el === b.el || a.el.contains(b.el) || b.el.contains(a.el)) continue;
      const ix = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const iy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (!(ix > 2 && iy > 2)) continue;
      const la = layer(a.el);
      const lb = layer(b.el);
      if (la !== lb && ((la && !lb?.contains(la) && opaque(la)) || (lb && !la?.contains(lb) && opaque(lb)))) {
        underLayer++;
        continue;
      }
      overlaps.push(`${label(a.el)} "${a.text}" × ${label(b.el)} "${b.text}" (${Math.round(ix)}×${Math.round(iy)})`);
    }
  }
  return { scrollWidth: de.scrollWidth, clientWidth: vw, textBoxes: boxes.length, offscreen: offscreen.slice(0, 20), cut: cut.slice(0, 20), overlaps: overlaps.slice(0, 30), underStickyLayer: underLayer };
}

/** For the reduced-motion check: WebGL contexts made, drawings upgraded, running animations, frames and readouts. */
export function motionSnap() {
  return {
    glContexts: window.__gl ?? 0,
    glMachines: document.querySelectorAll('.machine.is-gl').length,
    machines: document.querySelectorAll('.machine').length,
    running: document
      .getAnimations()
      .filter((a) => a.playState === 'running')
      .map((a) => `${a.animationName ?? a.transitionProperty ?? a.constructor.name} on ${a.effect?.target?.className?.toString().slice(0, 40) ?? '?'}`),
    frames: [...document.querySelectorAll('.machine-svg')].map((n) => n.innerHTML.length + ':' + n.innerHTML.slice(-200)),
    readouts: [...document.querySelectorAll('.readouts, .proc, .ledger-total, .story, .events-list')].map((n) => n.textContent).join('|'),
  };
}

/** Counts WebGL contexts; installed before any page script runs. */
export function countGl() {
  window.__gl = 0;
  const orig = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (type, ...rest) {
    if (/webgl/.test(String(type))) window.__gl++;
    return orig.call(this, type, ...rest);
  };
}

/** The overview hero's illustration: its strip, worker callout, tags, stage and the architecture's write list. */
export function heroSnap() {
  const T = (el) => (el ? el.textContent.replace(/\s+/g, ' ').trim() : null);
  const q = (s, r = document) => r.querySelector(s);
  const qa = (s, r = document) => [...r.querySelectorAll(s)];
  const cell = (label) => qa('.readouts .ro').find((d) => T(q('dt', d)) === label);
  const val = (d) => (d ? T(q('dd .sr-only', d) ?? q('dd', d)) : null);
  return {
    state: T(q('.readouts .ro-state dd')),
    pid: val(cell('Pid')),
    upLabel: T(q('.readouts .ro-up dt')),
    queue: val(cell('Queue')),
    held: val(cell('Held')),
    ledgerN: T(q('.readouts .ro-ledger dd > .scr > .sr-only')),
    ledgerTotal: T(q('.readouts .ro-ledger .ro-sub .sr-only')),
    kills: val(cell('Kills')),
    worker: T(q('.hero-machine [data-anchor="worker"] .callout-v')),
    tags: qa('.hero-machine [data-token]')
      .filter((n) => n.style.visibility !== 'hidden')
      .map((n) => ({ id: n.dataset.token, amt: T(q('.tok-amt', n)), state: T(q('.tok-state', n)) })),
    beat: qa('.beat-btn').findIndex((b) => b.getAttribute('aria-pressed') === 'true'),
    caption: T(q('.beat-caption')),
    plate: T(q('.hero-machine .sim-plate')),
    illus: T(q('.hero-illus')),
    archEntry: /ledger_entry (#\d{4})/.exec(T(q('.arch .writes-list')) ?? '')?.[1] ?? null,
    archAmt: /account_balance \+ (\$[\d,.]+)/.exec(T(q('.arch .writes-list')) ?? '')?.[1] ?? null,
  };
}
