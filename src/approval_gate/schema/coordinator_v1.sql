-- coordinator_v1: one file per service. Sandboxes, generation pointers and closure intents, demo leases and
-- per-sandbox breakers. It stores no visitor free text: the session is referenced only by its hash.

CREATE TABLE sandbox (
  sandbox_id TEXT PRIMARY KEY,
  session_hash TEXT NOT NULL UNIQUE,
  active_generation INTEGER NOT NULL CHECK (active_generation >= 1),
  status TEXT NOT NULL CHECK (status IN ('open', 'closing', 'inactive', 'breaker_open', 'quarantined')),
  visitor_deadline TEXT NOT NULL,
  created_at TEXT NOT NULL
) STRICT;

CREATE TABLE generation (
  sandbox_id TEXT NOT NULL REFERENCES sandbox,
  generation INTEGER NOT NULL CHECK (generation >= 1),
  file_state TEXT NOT NULL CHECK (file_state IN ('creating', 'ready', 'closed', 'drained', 'purged')),
  closure_id TEXT,
  closure_reason TEXT CHECK (closure_reason IN ('reset', 'expiry', 'schema_cutover')),
  closure_requested_at TEXT,
  closed_at TEXT, drained_at TEXT, checkpointed_at TEXT, retain_until TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (sandbox_id, generation),
  CHECK ((closure_id IS NULL) = (closure_reason IS NULL))
) STRICT;

CREATE TABLE demo_lease (
  lease_id TEXT PRIMARY KEY,
  sandbox_id TEXT NOT NULL REFERENCES sandbox,
  generation INTEGER NOT NULL,
  source_address TEXT NOT NULL, source_prefix TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('queued', 'active', 'ended', 'expired')),
  deadline TEXT NOT NULL,
  created_at TEXT NOT NULL, ended_at TEXT,
  FOREIGN KEY (sandbox_id, generation) REFERENCES generation (sandbox_id, generation)
) STRICT;
CREATE UNIQUE INDEX one_open_lease_per_sandbox ON demo_lease (sandbox_id) WHERE state IN ('queued', 'active');

CREATE TABLE breaker (
  sandbox_id TEXT PRIMARY KEY REFERENCES sandbox,
  failures INTEGER NOT NULL DEFAULT 0 CHECK (failures >= 0),
  opened_at TEXT,
  last_error TEXT
) STRICT;

-- The pointer only moves forward, one generation at a time, and only past a drained predecessor.
CREATE TRIGGER sandbox_pointer_advances_after_drain BEFORE UPDATE OF active_generation ON sandbox
WHEN NEW.active_generation IS NOT OLD.active_generation AND (
  NEW.active_generation IS NOT OLD.active_generation + 1
  OR NOT EXISTS (SELECT 1 FROM generation WHERE sandbox_id = OLD.sandbox_id
                 AND generation = OLD.active_generation AND file_state IN ('drained', 'purged')))
BEGIN SELECT RAISE(ABORT, 'pointer_advances_only_past_a_drained_generation'); END;

-- Generation file states move forward only.
CREATE TRIGGER generation_state_forward BEFORE UPDATE OF file_state ON generation
WHEN NEW.file_state IS NOT OLD.file_state AND NOT (
     (OLD.file_state = 'creating' AND NEW.file_state = 'ready')
  OR (OLD.file_state = 'ready' AND NEW.file_state = 'closed')
  OR (OLD.file_state = 'closed' AND NEW.file_state = 'drained')
  OR (OLD.file_state = 'drained' AND NEW.file_state = 'purged'))
BEGIN SELECT RAISE(ABORT, 'generation_state_moves_forward_only'); END;

-- A closure intent, once recorded, is not replaced by a different one.
CREATE TRIGGER generation_closure_intent_fixed BEFORE UPDATE ON generation
WHEN OLD.closure_id IS NOT NULL AND (NEW.closure_id IS NOT OLD.closure_id OR NEW.closure_reason IS NOT OLD.closure_reason)
BEGIN SELECT RAISE(ABORT, 'closure_intent_is_fixed'); END;

-- A generation leaves 'ready' only with a recorded closure intent.
CREATE TRIGGER generation_closes_with_intent BEFORE UPDATE OF file_state ON generation
WHEN NEW.file_state IN ('closed', 'drained', 'purged') AND (NEW.closure_id IS NULL OR NEW.closure_reason IS NULL)
BEGIN SELECT RAISE(ABORT, 'generation_closes_only_with_a_closure_intent'); END;

-- Sandboxes and generations are never deleted; a sandbox's identity and deadline never change.
CREATE TRIGGER sandbox_no_delete BEFORE DELETE ON sandbox
BEGIN SELECT RAISE(ABORT, 'sandboxes_are_permanent'); END;
CREATE TRIGGER generation_no_delete BEFORE DELETE ON generation
BEGIN SELECT RAISE(ABORT, 'generations_are_permanent'); END;
CREATE TRIGGER sandbox_identity_fixed BEFORE UPDATE ON sandbox
WHEN NEW.sandbox_id IS NOT OLD.sandbox_id OR NEW.session_hash IS NOT OLD.session_hash
  OR NEW.visitor_deadline IS NOT OLD.visitor_deadline OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT, 'sandbox_identity_is_fixed'); END;

-- A lease's deadline is set when it becomes active and doesn't move after that.
CREATE TRIGGER demo_lease_deadline_fixed BEFORE UPDATE OF deadline ON demo_lease
WHEN NEW.deadline IS NOT OLD.deadline AND NOT (OLD.state = 'queued' AND NEW.state = 'active')
BEGIN SELECT RAISE(ABORT, 'lease_deadline_is_fixed'); END;

-- Leases are never deleted (so REPLACE can't get around the deadline rule) and only move forward.
CREATE TRIGGER demo_lease_no_delete BEFORE DELETE ON demo_lease
BEGIN SELECT RAISE(ABORT, 'leases_are_permanent'); END;
CREATE TRIGGER demo_lease_state_forward BEFORE UPDATE OF state ON demo_lease
WHEN NEW.state IS NOT OLD.state AND NOT (
     (OLD.state = 'queued' AND NEW.state IN ('active', 'ended', 'expired'))
  OR (OLD.state = 'active' AND NEW.state IN ('ended', 'expired')))
BEGIN SELECT RAISE(ABORT, 'lease_state_moves_forward_only'); END;
