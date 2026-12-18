import type { ApiEvent } from './model';

/**
 * Reads `GET api/v1/events` with fetch rather than EventSource, so the console sees every event name, and so a
 * reconnect resumes after the last sequence number it applied (the API reads `?after=`, not `Last-Event-ID`).
 * Event ids are `<generation>:<seq>`. On `event: generation` the stream has moved to a new generation and counts from 0.
 */

export interface SseMessage {
  id: string | null;
  event: string;
  data: string;
}

/** Splits an SSE byte stream's text into messages. Keeps a partial trailing message for the next chunk. */
export class SseParser {
  private buf = '';

  push(chunk: string): SseMessage[] {
    this.buf += chunk.replace(/\r\n?/g, '\n');
    const out: SseMessage[] = [];
    for (;;) {
      const end = this.buf.indexOf('\n\n');
      if (end < 0) break;
      const block = this.buf.slice(0, end);
      this.buf = this.buf.slice(end + 2);
      let id: string | null = null;
      let event = 'message';
      const data: string[] = [];
      let any = false;
      for (const line of block.split('\n')) {
        if (!line || line.startsWith(':')) continue;
        const i = line.indexOf(':');
        const field = i < 0 ? line : line.slice(0, i);
        let value = i < 0 ? '' : line.slice(i + 1);
        if (value.startsWith(' ')) value = value.slice(1);
        if (field === 'id') id = value;
        else if (field === 'event') event = value;
        else if (field === 'data') data.push(value);
        else continue;
        any = true;
      }
      if (any) out.push({ id, event, data: data.join('\n') });
    }
    return out;
  }
}

export type StreamNote =
  | { kind: 'event'; event: ApiEvent }
  | { kind: 'generation'; generation: number }
  | { kind: 'end' }
  | { kind: 'status'; status: number; error: string }
  | { kind: 'open' }
  | { kind: 'dropped' };

export interface StreamOptions {
  url: (after: number) => string;
  /**
   * Runs before each connection and returns the sequence number already applied for the generation the stream will
   * open on (the caller re-reads the sandbox, so a generation that moved while disconnected starts again from 0), or
   * null to stop.
   */
  prepare: () => Promise<number | null>;
  onNote: (n: StreamNote) => void;
  fetcher?: typeof fetch;
}

/**
 * Keeps one event stream open until stopped. After a dropped connection it reconnects with a doubling wait (1 s to
 * 16 s): reconnecting at once in a loop would load the shared host for nothing while it is down.
 */
export function openStream(o: StreamOptions): () => void {
  const f = o.fetcher ?? ((...a: Parameters<typeof fetch>) => fetch(...a));
  let stopped = false;
  let ctl: AbortController | null = null;
  let wait = 1000;
  let timer: ReturnType<typeof setTimeout> | null = null;

  const again = () => {
    if (stopped) return;
    timer = setTimeout(run, wait);
    wait = Math.min(16_000, wait * 2);
  };

  async function run() {
    timer = null;
    if (stopped) return;
    let after: number | null;
    try {
      after = await o.prepare();
    } catch {
      again();
      return;
    }
    if (after == null || stopped) return;
    ctl = new AbortController();
    let r: Response;
    try {
      r = await f(o.url(after), { credentials: 'same-origin', cache: 'no-store', signal: ctl.signal, headers: { Accept: 'text/event-stream' } });
    } catch {
      if (!stopped) o.onNote({ kind: 'dropped' });
      again();
      return;
    }
    if (!r.ok || !r.body) {
      let error = 'http_error';
      try {
        error = ((await r.json()) as { error?: string }).error ?? error;
      } catch {
        /* not JSON */
      }
      o.onNote({ kind: 'status', status: r.status, error });
      // 401 and 404 mean no session or no sandbox: reconnecting can't help. Other refusals (429) are retried.
      if (r.status !== 401 && r.status !== 404) again();
      return;
    }
    wait = 1000;
    o.onNote({ kind: 'open' });
    const parser = new SseParser();
    const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        for (const msg of parser.push(value)) {
          if (msg.event === 'end') {
            o.onNote({ kind: 'end' });
            stopped = true;
            return;
          }
          if (msg.event === 'generation') {
            const g = Number((JSON.parse(msg.data) as { generation: number }).generation);
            o.onNote({ kind: 'generation', generation: g });
            continue;
          }
          const ev = JSON.parse(msg.data) as ApiEvent;
          o.onNote({ kind: 'event', event: ev });
        }
      }
    } catch {
      /* aborted or dropped */
    }
    if (!stopped) {
      o.onNote({ kind: 'dropped' });
      again();
    }
  }

  void run();
  return () => {
    stopped = true;
    if (timer) clearTimeout(timer);
    ctl?.abort();
  };
}
