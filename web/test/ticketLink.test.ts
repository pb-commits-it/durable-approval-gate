import { describe, expect, test } from 'vitest';
import { armTicket, readTicketLink, takeArmed } from '../src/lib/ticketLink';

const q = (s: string) => new URLSearchParams(s);
const fresh = () => 'ticket-fresh-0001';

describe('a console link with a ticket', () => {
  test('on its own only puts the ticket on the console, with a request id of its own', () => {
    takeArmed('', null);
    expect(readTicketLink(q('run=R-13&intent=ticket-from-a-link'), takeArmed, fresh)).toEqual({ ticket: { run: 'R-13', intent: 'ticket-fresh-0001', armed: false }, note: null });
  });

  test("goes by itself only for the run and request id the overview's click armed, and only once", () => {
    armTicket('R-12', 'ticket-click-0001');
    expect(readTicketLink(q('run=R-12&intent=ticket-click-0001'), takeArmed, fresh).ticket).toEqual({ run: 'R-12', intent: 'ticket-click-0001', armed: true });
    expect(readTicketLink(q('run=R-12&intent=ticket-click-0001'), takeArmed, fresh).ticket?.armed).toBe(false);
  });

  test('a link naming another run or request id than the click armed is not armed', () => {
    armTicket('R-12', 'ticket-click-0002');
    expect(readTicketLink(q('run=R-13&intent=ticket-click-0002'), takeArmed, fresh).ticket?.armed).toBe(false);
    armTicket('R-12', 'ticket-click-0003');
    expect(readTicketLink(q('run=R-12&intent=ticket-click-9999'), takeArmed, fresh).ticket?.armed).toBe(false);
    expect(takeArmed('R-12', 'ticket-click-0003')).toBe(false);
  });

  test('an unknown or empty run is answered and stages nothing', () => {
    expect(readTicketLink(q('run=R-99'), takeArmed, fresh)).toEqual({ ticket: null, note: 'No example run is called R-99. Pick a ticket on the overview.' });
    expect(readTicketLink(q('run='), takeArmed, fresh).ticket).toBeNull();
    expect(readTicketLink(q('screen=x'), takeArmed, fresh)).toEqual({ ticket: null, note: null });
  });
});
