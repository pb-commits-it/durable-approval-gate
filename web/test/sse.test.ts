import { describe, expect, test } from 'vitest';
import { SseParser } from '../src/lib/events';

describe('the event stream parser', () => {
  test('reads id, event and data, across chunk boundaries', () => {
    const p = new SseParser();
    expect(p.push('id: 1:4\nevent: action.prop')).toEqual([]);
    expect(p.push('osed\ndata: {"seq":4}\n\n: keepalive\n\nevent: generation\ndata: {"generation":2}\n\n')).toEqual([
      { id: '1:4', event: 'action.proposed', data: '{"seq":4}' },
      { id: null, event: 'generation', data: '{"generation":2}' },
    ]);
  });

  test('joins multi-line data and accepts CRLF', () => {
    const p = new SseParser();
    expect(p.push('data: a\r\ndata: b\r\n\r\n')).toEqual([{ id: null, event: 'message', data: 'a\nb' }]);
  });

  test('ignores comment-only blocks', () => {
    expect(new SseParser().push(': keepalive\n\n')).toEqual([]);
  });
});
