-- ledger_v1: one file per (sandbox, generation). Every table is STRICT (SQLite >= 3.37).
-- The tables are the architecture's section 5 schema. The triggers below hold the invariants the code is not
-- trusted with alone; each raises with a stable message that the code maps to a refusal or an operational error.

CREATE TABLE meta (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  sandbox_id TEXT NOT NULL, generation INTEGER NOT NULL CHECK (generation >= 1),
  schema_major INTEGER NOT NULL CHECK (schema_major = 1),
  policy_version TEXT NOT NULL, threshold_cents INTEGER NOT NULL,
  visitor_deadline TEXT NOT NULL,
  admission_closed INTEGER NOT NULL DEFAULT 0 CHECK (admission_closed IN (0, 1)),
  closure_id TEXT, closure_reason TEXT CHECK (closure_reason IN ('reset', 'expiry', 'schema_cutover')),
  closed_at TEXT,
  CHECK ((admission_closed = 1) = (closure_id IS NOT NULL AND closure_reason IS NOT NULL AND closed_at IS NOT NULL)),
  CHECK (admission_closed = 1 OR (closure_id IS NULL AND closure_reason IS NULL AND closed_at IS NULL))
) STRICT;

CREATE TABLE account (account_id TEXT PRIMARY KEY, name TEXT NOT NULL) STRICT;

CREATE TABLE order_line (
  line_id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES account,
  sku TEXT NOT NULL, description TEXT NOT NULL,
  invoiced_cents INTEGER NOT NULL CHECK (invoiced_cents >= 0),
  credited_cents INTEGER NOT NULL DEFAULT 0 CHECK (credited_cents BETWEEN 0 AND invoiced_cents),
  returned INTEGER NOT NULL DEFAULT 0 CHECK (returned IN (0, 1))
) STRICT;

CREATE TABLE action (
  action_id TEXT PRIMARY KEY,
  client_request_id TEXT NOT NULL UNIQUE,
  run_id TEXT NOT NULL, ticket_id TEXT NOT NULL,
  operation TEXT NOT NULL CHECK (operation IN ('credit', 'return_credit')),
  account_id TEXT NOT NULL REFERENCES account, line_id TEXT NOT NULL REFERENCES order_line,
  amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
  currency TEXT NOT NULL CHECK (currency = 'USD'),
  policy_version TEXT NOT NULL, payload_digest TEXT NOT NULL,
  needs_person INTEGER NOT NULL CHECK (needs_person IN (0, 1)),
  state TEXT NOT NULL CHECK (state IN ('Waiting', 'Approved', 'Applied', 'DomainConflict', 'Rejected', 'Expired')),
  decided_by TEXT CHECK (decided_by IN ('visitor', 'policy')), decided_at TEXT, reason TEXT,
  created_at TEXT NOT NULL
) STRICT;
CREATE INDEX action_by_state ON action (state, decided_at, action_id);

CREATE TABLE reservation (
  action_id TEXT PRIMARY KEY REFERENCES action, line_id TEXT NOT NULL REFERENCES order_line,
  kind TEXT NOT NULL CHECK (kind IN ('credit', 'return')),
  amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
  status TEXT NOT NULL CHECK (status IN ('live', 'consumed', 'released')),
  created_at TEXT NOT NULL, settled_at TEXT
) STRICT;
CREATE UNIQUE INDEX one_live_return_per_line ON reservation (line_id) WHERE kind = 'return' AND status = 'live';
CREATE INDEX reservation_by_line ON reservation (line_id, status);

CREATE TABLE worker_run (
  worker_run_id INTEGER PRIMARY KEY, worker_instance_id TEXT NOT NULL UNIQUE,
  pid INTEGER NOT NULL, start_ticks INTEGER NOT NULL,
  started_at TEXT NOT NULL, exited_at TEXT, exit_signal INTEGER, exit_code INTEGER,
  UNIQUE (pid, start_ticks)
) STRICT;

CREATE TABLE receipt (
  action_id TEXT PRIMARY KEY REFERENCES action,
  settlement_status TEXT NOT NULL CHECK (settlement_status IN ('applied', 'rejected_domain_conflict')),
  reason TEXT, worker_run_id INTEGER NOT NULL REFERENCES worker_run, settled_at TEXT NOT NULL,
  CHECK ((settlement_status = 'applied') = (reason IS NULL))
) STRICT;

CREATE TABLE ledger_entry (
  entry_no INTEGER PRIMARY KEY,
  action_id TEXT NOT NULL UNIQUE REFERENCES receipt (action_id),
  account_id TEXT NOT NULL REFERENCES account, line_id TEXT NOT NULL REFERENCES order_line,
  amount_cents INTEGER NOT NULL CHECK (amount_cents > 0), created_at TEXT NOT NULL
) STRICT;

CREATE TABLE account_balance (
  account_id TEXT PRIMARY KEY REFERENCES account,
  credited_cents INTEGER NOT NULL DEFAULT 0 CHECK (credited_cents >= 0)
) STRICT;

CREATE TABLE event (
  seq INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL,
  action_id TEXT REFERENCES action, detail TEXT NOT NULL
    CHECK (json_valid(detail) AND json_type(detail) = 'object' AND length(detail) <= 2048)
) STRICT;
CREATE INDEX event_by_action ON event (action_id);

-- meta: one row; identity and policy never change; admission closes once and never reopens.
CREATE TRIGGER meta_no_delete BEFORE DELETE ON meta
BEGIN SELECT RAISE(ABORT, 'meta_is_permanent'); END;
CREATE TRIGGER meta_identity_fixed BEFORE UPDATE ON meta
WHEN NEW.sandbox_id IS NOT OLD.sandbox_id OR NEW.generation IS NOT OLD.generation
  OR NEW.schema_major IS NOT OLD.schema_major OR NEW.policy_version IS NOT OLD.policy_version
  OR NEW.threshold_cents IS NOT OLD.threshold_cents OR NEW.visitor_deadline IS NOT OLD.visitor_deadline
BEGIN SELECT RAISE(ABORT, 'meta_identity_is_fixed'); END;
CREATE TRIGGER meta_closure_once BEFORE UPDATE ON meta
WHEN OLD.admission_closed = 1 AND (NEW.admission_closed IS NOT 1 OR NEW.closure_id IS NOT OLD.closure_id
  OR NEW.closure_reason IS NOT OLD.closure_reason OR NEW.closed_at IS NOT OLD.closed_at)
BEGIN SELECT RAISE(ABORT, 'closure_is_final'); END;
CREATE TRIGGER meta_closure_complete BEFORE UPDATE ON meta
WHEN NEW.admission_closed = 1 AND (NEW.closure_id IS NULL OR NEW.closure_reason IS NULL OR NEW.closed_at IS NULL)
BEGIN SELECT RAISE(ABORT, 'closure_needs_id_reason_and_time'); END;

-- event and receipt are append-only.
CREATE TRIGGER event_no_update BEFORE UPDATE ON event
BEGIN SELECT RAISE(ABORT, 'event_is_append_only'); END;
CREATE TRIGGER event_no_delete BEFORE DELETE ON event
BEGIN SELECT RAISE(ABORT, 'event_is_append_only'); END;
CREATE TRIGGER receipt_no_update BEFORE UPDATE ON receipt
BEGIN SELECT RAISE(ABORT, 'receipt_is_append_only'); END;
CREATE TRIGGER receipt_no_delete BEFORE DELETE ON receipt
BEGIN SELECT RAISE(ABORT, 'receipt_is_append_only'); END;
CREATE TRIGGER receipt_needs_approved_action BEFORE INSERT ON receipt
WHEN (SELECT state FROM action WHERE action_id = NEW.action_id) IS NOT 'Approved'
BEGIN SELECT RAISE(ABORT, 'receipt_needs_approved_action'); END;

-- ledger entries: only for an applied receipt, matching the action, and never changed.
CREATE TRIGGER ledger_entry_needs_applied_receipt BEFORE INSERT ON ledger_entry
WHEN NOT EXISTS (SELECT 1 FROM receipt WHERE action_id = NEW.action_id AND settlement_status = 'applied')
BEGIN SELECT RAISE(ABORT, 'ledger_entry_needs_applied_receipt'); END;
CREATE TRIGGER ledger_entry_matches_action BEFORE INSERT ON ledger_entry
WHEN NOT EXISTS (SELECT 1 FROM action WHERE action_id = NEW.action_id AND account_id = NEW.account_id
  AND line_id = NEW.line_id AND amount_cents = NEW.amount_cents)
BEGIN SELECT RAISE(ABORT, 'ledger_entry_must_match_action'); END;
CREATE TRIGGER ledger_entry_no_update BEFORE UPDATE ON ledger_entry
BEGIN SELECT RAISE(ABORT, 'ledger_is_append_only'); END;
CREATE TRIGGER ledger_entry_no_delete BEFORE DELETE ON ledger_entry
BEGIN SELECT RAISE(ABORT, 'ledger_is_append_only'); END;

-- action: no insert after closure; the proposal payload never changes; rows are never deleted.
CREATE TRIGGER action_insert_needs_open_admission BEFORE INSERT ON action
WHEN (SELECT admission_closed FROM meta WHERE id = 1) IS NOT 0
BEGIN SELECT RAISE(ABORT, 'admission_closed'); END;
CREATE TRIGGER action_insert_starts_waiting BEFORE INSERT ON action
WHEN NEW.state IS NOT 'Waiting' OR NEW.decided_by IS NOT NULL OR NEW.decided_at IS NOT NULL OR NEW.reason IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'action_must_start_waiting'); END;
CREATE TRIGGER action_insert_policy_pinned BEFORE INSERT ON action
WHEN NEW.policy_version IS NOT (SELECT policy_version FROM meta WHERE id = 1)
  OR NEW.needs_person IS NOT (NEW.amount_cents >= (SELECT threshold_cents FROM meta WHERE id = 1))
BEGIN SELECT RAISE(ABORT, 'action_policy_must_match_generation'); END;
CREATE TRIGGER action_no_delete BEFORE DELETE ON action
BEGIN SELECT RAISE(ABORT, 'actions_are_permanent'); END;
CREATE TRIGGER action_payload_immutable BEFORE UPDATE ON action
WHEN NEW.action_id IS NOT OLD.action_id OR NEW.client_request_id IS NOT OLD.client_request_id
  OR NEW.run_id IS NOT OLD.run_id OR NEW.ticket_id IS NOT OLD.ticket_id OR NEW.operation IS NOT OLD.operation
  OR NEW.account_id IS NOT OLD.account_id OR NEW.line_id IS NOT OLD.line_id
  OR NEW.amount_cents IS NOT OLD.amount_cents OR NEW.currency IS NOT OLD.currency
  OR NEW.policy_version IS NOT OLD.policy_version OR NEW.payload_digest IS NOT OLD.payload_digest
  OR NEW.needs_person IS NOT OLD.needs_person OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT, 'action_payload_is_immutable'); END;

CREATE TRIGGER action_decision_recorded BEFORE UPDATE ON action
WHEN OLD.state = 'Waiting' AND NEW.state IN ('Approved', 'Rejected')
  AND (NEW.decided_by IS NULL OR NEW.decided_at IS NULL)
BEGIN SELECT RAISE(ABORT, 'decision_needs_who_and_when'); END;
CREATE TRIGGER action_policy_decides_only_below_threshold BEFORE UPDATE ON action
WHEN OLD.state = 'Waiting' AND NEW.state = 'Approved' AND NEW.decided_by = 'policy' AND OLD.needs_person = 1
BEGIN SELECT RAISE(ABORT, 'policy_cannot_approve_above_threshold'); END;
CREATE TRIGGER action_rejection_has_reason_or_visitor BEFORE UPDATE ON action
WHEN OLD.state = 'Waiting' AND NEW.state = 'Rejected' AND NEW.decided_by = 'policy' AND NEW.reason IS NULL
BEGIN SELECT RAISE(ABORT, 'policy_rejection_needs_reason'); END;
CREATE TRIGGER action_settlement_keeps_decision BEFORE UPDATE ON action
WHEN OLD.state = 'Approved' AND (NEW.decided_by IS NOT OLD.decided_by OR NEW.decided_at IS NOT OLD.decided_at)
BEGIN SELECT RAISE(ABORT, 'settlement_cannot_change_decision'); END;
CREATE TRIGGER action_expiry_keeps_no_decision BEFORE UPDATE ON action
WHEN NEW.state = 'Expired' AND (NEW.decided_by IS NOT NULL OR NEW.decided_at IS NOT NULL)
BEGIN SELECT RAISE(ABORT, 'expiry_is_not_a_decision'); END;
CREATE TRIGGER action_approval_needs_open_admission BEFORE UPDATE ON action
WHEN NEW.state = 'Approved' AND (SELECT admission_closed FROM meta WHERE id = 1) IS NOT 0
BEGIN SELECT RAISE(ABORT, 'admission_closed'); END;
CREATE TRIGGER action_expiry_needs_closure BEFORE UPDATE ON action
WHEN NEW.state = 'Expired' AND (SELECT admission_closed FROM meta WHERE id = 1) IS NOT 1
BEGIN SELECT RAISE(ABORT, 'expiry_needs_closure'); END;
CREATE TRIGGER action_approval_needs_live_reservation BEFORE UPDATE ON action
WHEN NEW.state = 'Approved' AND NOT EXISTS (
  SELECT 1 FROM reservation WHERE action_id = NEW.action_id AND status = 'live')
BEGIN SELECT RAISE(ABORT, 'approval_needs_live_reservation'); END;
CREATE TRIGGER action_refusal_reserves_nothing BEFORE UPDATE ON action
WHEN NEW.state IN ('Rejected', 'Expired') AND EXISTS (SELECT 1 FROM reservation WHERE action_id = NEW.action_id)
BEGIN SELECT RAISE(ABORT, 'refused_action_cannot_hold_a_reservation'); END;
CREATE TRIGGER action_applied_is_complete BEFORE UPDATE ON action
WHEN NEW.state = 'Applied' AND NOT (
  EXISTS (SELECT 1 FROM receipt WHERE action_id = NEW.action_id AND settlement_status = 'applied')
  AND EXISTS (SELECT 1 FROM ledger_entry WHERE action_id = NEW.action_id)
  AND EXISTS (SELECT 1 FROM reservation WHERE action_id = NEW.action_id AND status = 'consumed'))
BEGIN SELECT RAISE(ABORT, 'applied_needs_receipt_entry_and_consumed_reservation'); END;
CREATE TRIGGER action_conflict_is_complete BEFORE UPDATE ON action
WHEN NEW.state = 'DomainConflict' AND NOT (NEW.reason IS NOT NULL AND
  EXISTS (SELECT 1 FROM receipt WHERE action_id = NEW.action_id AND settlement_status = 'rejected_domain_conflict')
  AND NOT EXISTS (SELECT 1 FROM ledger_entry WHERE action_id = NEW.action_id)
  AND EXISTS (SELECT 1 FROM reservation WHERE action_id = NEW.action_id AND status = 'released'))
BEGIN SELECT RAISE(ABORT, 'conflict_needs_receipt_no_entry_and_released_reservation'); END;

-- action: exactly the five transitions of the state machine, and nothing else. Created last among the action
-- triggers so SQLite runs it first: an illegal transition is reported as such, not by a later check.
CREATE TRIGGER action_transition_allowed BEFORE UPDATE ON action
WHEN NOT ((OLD.state = 'Waiting' AND NEW.state IN ('Approved', 'Rejected', 'Expired'))
       OR (OLD.state = 'Approved' AND NEW.state IN ('Applied', 'DomainConflict')))
BEGIN SELECT RAISE(ABORT, 'action_transition_not_allowed'); END;
-- reservations: made only for a Waiting action, matching it, within the line's capacity; then consumed or
-- released exactly once.
CREATE TRIGGER reservation_matches_waiting_action BEFORE INSERT ON reservation
WHEN NOT EXISTS (SELECT 1 FROM action a WHERE a.action_id = NEW.action_id AND a.state = 'Waiting'
  AND a.line_id = NEW.line_id AND a.amount_cents = NEW.amount_cents
  AND ((a.operation = 'credit' AND NEW.kind = 'credit') OR (a.operation = 'return_credit' AND NEW.kind = 'return')))
  OR NEW.status IS NOT 'live' OR NEW.settled_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'reservation_must_match_waiting_action'); END;
CREATE TRIGGER reservation_line_on_account BEFORE INSERT ON reservation
WHEN (SELECT account_id FROM order_line WHERE line_id = NEW.line_id)
  IS NOT (SELECT account_id FROM action WHERE action_id = NEW.action_id)
BEGIN SELECT RAISE(ABORT, 'line_not_on_account'); END;
CREATE TRIGGER reservation_needs_open_admission BEFORE INSERT ON reservation
WHEN (SELECT admission_closed FROM meta WHERE id = 1) IS NOT 0
BEGIN SELECT RAISE(ABORT, 'admission_closed'); END;
CREATE TRIGGER reservation_return_line_not_returned BEFORE INSERT ON reservation
WHEN NEW.kind = 'return' AND (SELECT returned FROM order_line WHERE line_id = NEW.line_id) IS NOT 0
BEGIN SELECT RAISE(ABORT, 'line_already_returned'); END;
CREATE TRIGGER reservation_within_capacity BEFORE INSERT ON reservation
WHEN (SELECT credited_cents FROM order_line WHERE line_id = NEW.line_id)
   + (SELECT COALESCE(SUM(amount_cents), 0) FROM reservation WHERE line_id = NEW.line_id AND status = 'live')
   + NEW.amount_cents > (SELECT invoiced_cents FROM order_line WHERE line_id = NEW.line_id)
BEGIN SELECT RAISE(ABORT, 'exceeds_refundable_amount'); END;
CREATE TRIGGER reservation_settles_once BEFORE UPDATE ON reservation
WHEN NOT (OLD.status = 'live' AND NEW.status IN ('consumed', 'released') AND NEW.settled_at IS NOT NULL)
  OR (SELECT state FROM action WHERE action_id = NEW.action_id) IS NOT 'Approved'
  OR NEW.action_id IS NOT OLD.action_id OR NEW.line_id IS NOT OLD.line_id OR NEW.kind IS NOT OLD.kind
  OR NEW.amount_cents IS NOT OLD.amount_cents OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT, 'reservation_settles_once'); END;
CREATE TRIGGER reservation_no_delete BEFORE DELETE ON reservation
BEGIN SELECT RAISE(ABORT, 'reservations_are_permanent'); END;

-- worker runs: identity is evidence and never changes; an exit is recorded once.
CREATE TRIGGER worker_run_identity_fixed BEFORE UPDATE ON worker_run
WHEN NEW.worker_run_id IS NOT OLD.worker_run_id OR NEW.worker_instance_id IS NOT OLD.worker_instance_id
  OR NEW.pid IS NOT OLD.pid OR NEW.start_ticks IS NOT OLD.start_ticks OR NEW.started_at IS NOT OLD.started_at
  OR OLD.exited_at IS NOT NULL OR NEW.exited_at IS NULL
BEGIN SELECT RAISE(ABORT, 'worker_run_exit_recorded_once'); END;
CREATE TRIGGER worker_run_no_delete BEFORE DELETE ON worker_run
BEGIN SELECT RAISE(ABORT, 'worker_runs_are_permanent'); END;
