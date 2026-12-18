# 0015 · Ledger storage details

Status: accepted for the build. It fills in detail the architecture's section 5 and 6 leave open, consistent with D2, D3 and D6.

## Decisions

- **Reservation capacity counts every live reservation on the line,** credit and return alike: a line's credited amount, plus all its live reservations, plus the new amount must stay within the invoiced amount. A return credit pays money out just as a credit does, so it uses the same capacity. A return line still can't hold two live return reservations (`one_live_return_per_line`).
- **Below the threshold, policy v1 decides inside the proposal's own transaction,** through the same reservation code a person's approval uses (`decided_by = 'policy'`). A sub-threshold action is never seen in `Waiting`.
- **Refusal reasons are stable strings:** `line_not_on_account`, `line_already_returned`, `return_already_reserved`, `exceeds_refundable_amount`. The code checks them first; the triggers check the same rules independently, and a trigger refusal maps to the same reason.
- **Settlement-time domain conflicts** are `line_already_returned`, `exceeds_refundable_amount` and `line_not_on_account`. Anything else that goes wrong while settling (a missing live reservation, an exited worker run, a lock timeout) raises, commits nothing, and never writes a conflict receipt.
- **Settlement order:** the oldest approval first (decision time, then action id).
- **Action identifiers** are `A-` plus a number counted from 1033 within each generation file, so the seed's example proposals get the same identifiers as the console design (A-1033 to A-1043).
- **Recursive triggers are on** for every connection, and every writer checks it. Without them, SQLite's `REPLACE` deletes a conflicting row without firing delete triggers, which would let `INSERT OR REPLACE` overwrite an append-only row or reopen a closed generation.
- **Beyond the architecture's table definitions,** `meta` has a `CHECK` that ties `admission_closed = 1` to a complete closure (id, reason, time). A conflict needs its reason, a reservation settles only while its action is `Approved`, and a reservation's line must belong to the action's account.
- **Decisions are symmetric.** Approving an action the visitor rejected is a conflicting decision, as is rejecting one already approved. Repeating an approval returns the recorded decision: the approval, or the refusal with its reason. Every decision checks the sandbox's deadline.
- **Coordinator rows are permanent.** Sandboxes and generations are never deleted. A sandbox's identity and deadline don't change. A generation leaves `ready` only with a recorded closure intent. A lease's deadline is set when it becomes active and doesn't move after that.
- **Event detail** is a JSON object of at most 2,048 bytes, enforced by a `CHECK` as well as in code.
- **Trigger order:** SQLite runs the most recently created trigger first. The transition trigger is created last among the action triggers so an illegal transition is reported as such.
- **The seed's hard case:** after the example on line 88-4762-4 is approved by policy, the seed records that the line was returned outside the gate. The worker must settle it as `DomainConflict` with no ledger change (kill-test case R6). The event log names this as part of the synthetic seed.
- **The session registry schema** moves to the session authority in `field-kit` (`session/v1`), built with the API slice, so the authority owns its own schema.
