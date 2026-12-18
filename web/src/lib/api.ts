/**
 * API v1 of the durable approval gate (`docs/adr/0017-api-and-sessions.md`, `tests/contract/`). The console only calls
 * it; it never changes what the API does. Paths are relative to the page's base (`/support/durable-approval-gate/`),
 * except the session mint, which lives at `/session/` on the same origin.
 */
import type { Op } from './seed';
import type { ActionState } from './model';

export const API_PATH = 'api/v1';

export interface ApiError {
  error: string;
  detail?: string;
  reason?: string | null;
  demo?: string;
  retryable?: boolean;
  challenge?: { nonce: string; bits: number };
  fields?: string[];
  [k: string]: unknown;
}

export interface Reply<T> {
  status: number;
  ok: boolean;
  body: T & Partial<ApiError>;
}

export interface SandboxView {
  sandbox_id: string;
  generation: number;
  status: 'open' | 'closing' | 'inactive' | 'breaker_open';
  admission: string;
  visitor_deadline: string;
  breaker: { failures: number; opened_at: string | null };
  lease: { state: string; deadline: string; generation: number } | null;
  policy: { version: string; threshold_cents: number };
  closure_id?: string;
}

export interface ApiAction {
  action_id: string;
  client_request_id: string;
  run_id: string;
  ticket_id: string;
  operation: Op;
  account_id: string;
  line_id: string;
  amount_cents: number;
  currency: string;
  policy_version: string;
  payload_digest: string;
  needs_person: boolean;
  state: ActionState;
  decided_by: string | null;
  decided_at: string | null;
  reason: string | null;
  created_at: string;
}

export interface WorkerView {
  sandbox_id: string;
  generation: number;
  lease: { state: string; deadline: string } | null;
  worker: { pid: number; start_ticks: number; instance: string; started_at: string } | null;
  last_exit: Record<string, unknown> | null;
  controls: { available: true } | { available: false; reason: string; detail: string };
}

export interface LedgerTotals {
  states: Record<ActionState, number>;
  ledger_entries: number;
  ledger_total_cents: number;
  receipts: { applied: number; rejected_domain_conflict: number };
  balances: Record<string, number>;
  last_event_seq: number;
}

export interface LeaseReply {
  lease: { state: string; deadline: string; generation: number };
  worker: { pid: number; start_ticks: number; instance: string } | null;
}

export interface DecisionReply {
  sandbox_id: string;
  generation: number;
  outcome: 'approved' | 'refused' | 'repeat';
  action: ApiAction;
}

export class Api {
  constructor(
    /** The page's base path, ending in a slash: `/support/durable-approval-gate/`. */
    readonly base: string,
    readonly fetcher: typeof fetch = (...a) => fetch(...a),
  ) {}

  url(path: string): string {
    return path.startsWith('/') ? path : `${this.base}${API_PATH}/${path}`;
  }

  async call<T>(method: 'GET' | 'POST', path: string, body?: unknown, headers: Record<string, string> = {}): Promise<Reply<T>> {
    const init: RequestInit = {
      method,
      credentials: 'same-origin',
      cache: 'no-store',
      headers: { Accept: 'application/json', ...headers },
    };
    if (method === 'POST') {
      init.headers = { ...init.headers, 'Content-Type': 'application/json' };
      init.body = body === undefined ? '{}' : JSON.stringify(body);
    }
    const r = await this.fetcher(this.url(path), init);
    let parsed: unknown;
    try {
      parsed = await r.json();
    } catch {
      parsed = { error: 'not_json', detail: `the server answered ${r.status} without JSON` };
    }
    return { status: r.status, ok: r.ok, body: parsed as T & Partial<ApiError> };
  }

  // ---- session and sandbox ----------------------------------------------------------------------------------------
  mintSession() {
    return this.call<{ expires_ms: number; created: boolean }>('POST', '/session/');
  }
  createSandbox() {
    return this.call<SandboxView>('POST', 'sandbox');
  }
  sandbox() {
    return this.call<SandboxView>('GET', 'sandbox');
  }
  reset() {
    return this.call<SandboxView>('POST', 'sandbox/reset');
  }

  // ---- actions --------------------------------------------------------------------------------------------------
  /** Every action of a generation, following the cursor until the last page. */
  async actions(generation?: number): Promise<Reply<{ actions: ApiAction[]; generation: number }>> {
    const all: ApiAction[] = [];
    let cursor: string | null = null;
    for (;;) {
      const q = new URLSearchParams();
      if (generation) q.set('generation', String(generation));
      if (cursor) q.set('cursor', cursor);
      const r: Reply<{ actions: ApiAction[]; next_cursor: string | null; generation: number }> = await this.call(
        'GET',
        `actions${q.size ? `?${q}` : ''}`,
      );
      if (!r.ok) return { ...r, body: { ...r.body, actions: all } };
      all.push(...r.body.actions);
      cursor = r.body.next_cursor;
      if (!cursor) return { ...r, body: { ...r.body, actions: all } };
    }
  }
  propose(clientRequestId: string, runId: string, step: number) {
    return this.call<{ generation: number; action: ApiAction }>('POST', 'actions', {
      client_request_id: clientRequestId,
      run_id: runId,
      step,
    });
  }
  approve(id: string, generation: number, payloadDigest: string) {
    return this.call<DecisionReply>('POST', `actions/${encodeURIComponent(id)}/approve`, {
      generation,
      payload_digest: payloadDigest,
    });
  }
  reject(id: string, generation: number) {
    return this.call<DecisionReply>('POST', `actions/${encodeURIComponent(id)}/reject`, { generation });
  }

  // ---- ledger -----------------------------------------------------------------------------------------------------
  ledger(generation?: number) {
    return this.call<{ entries: unknown[]; totals: LedgerTotals | null; generation: number }>(
      'GET',
      `ledger${generation ? `?generation=${generation}` : ''}`,
    );
  }

  // ---- the crash demo -------------------------------------------------------------------------------------------
  worker() {
    return this.call<WorkerView>('GET', 'worker');
  }
  demoLease(proof?: string) {
    return this.call<LeaseReply>('POST', 'demo-lease', undefined, proof ? { 'X-Field-Proof': proof } : {});
  }
  kill() {
    return this.call<{ exit: Record<string, unknown> }>('POST', 'worker/kill');
  }
  restart() {
    return this.call<{ worker: { pid: number; start_ticks: number; instance: string } }>('POST', 'worker/restart');
  }
}

/** A request id for one click intent: retries of the same intent reuse it, so the server records it once. */
export function newRequestId(prefix: string): string {
  const bytes = new Uint8Array(9);
  crypto.getRandomValues(bytes);
  const hex = [...bytes].map((b) => b.toString(16).padStart(2, '0')).join('');
  return `${prefix}-${hex}`;
}

export const REQUEST_ID = /^[A-Za-z0-9_:-]{8,64}$/;
