import { REQUEST_ID, newRequestId } from './api';
import { runById } from './runs';
import type { PendingTicket } from './store';

/**
 * A ticket reaches the console as `#/console?run=R-12&intent=<request id>`. Nothing is sent without the visitor
 * asking: a link on its own only puts the ticket on the console with a "Send it to the gate" button. Only the
 * overview's "Take it to the gate" click arms that one ticket to go by itself. The arming lives in this page's memory,
 * is used once, and must name the same run and request id as the link, so a link from anywhere else can't stand in
 * for the click.
 */
let armed: { run: string; intent: string } | null = null;

/** Called by the overview's "Take it to the gate" click, just before it opens the console. */
export function armTicket(run: string, intent: string): void {
  armed = { run, intent };
}

/** True once, for the run and request id the click armed; the arming is spent either way. */
export function takeArmed(run: string, intent: string | null): boolean {
  const ok = !!armed && !!intent && armed.run === run && armed.intent === intent;
  armed = null;
  return ok;
}

export interface TicketLink {
  ticket: PendingTicket | null;
  note: string | null;
}

/** What a console link asks for. An armed link keeps the click's request id; any other gets a fresh one of its own. */
export function readTicketLink(query: URLSearchParams, take: typeof takeArmed = takeArmed, fresh: () => string = () => newRequestId('ticket')): TicketLink {
  const run = query.get('run');
  if (run == null) return { ticket: null, note: null };
  if (!runById(run)) {
    take('', null);
    return { ticket: null, note: run ? `No example run is called ${run.slice(0, 24)}. Pick a ticket on the overview.` : 'The link named no example run. Pick a ticket on the overview.' };
  }
  const intent = query.get('intent');
  const valid = intent != null && REQUEST_ID.test(intent);
  const isArmed = valid && take(run, intent);
  return { ticket: { run, intent: isArmed ? intent! : fresh(), armed: isArmed }, note: null };
}
