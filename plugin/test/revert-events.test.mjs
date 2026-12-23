import test from 'node:test';
import assert from 'node:assert/strict';
import { parseRevertEvent, RevertScheduler } from '../dist/revert-events.js';

test('revert events are parsed', () => {
  assert.deepEqual(
    parseRevertEvent('session.revert.staged', {
      sessionID: 'ses_1',
      revert: { messageID: 'msg_1' },
    }),
    { kind: 'staged', sessionID: 'ses_1', messageID: 'msg_1' },
  );
  assert.deepEqual(parseRevertEvent('session.revert.cleared', { sessionID: 'ses_1' }), {
    kind: 'cleared',
    sessionID: 'ses_1',
  });
  assert.deepEqual(parseRevertEvent('session.revert.committed', { sessionID: 'ses_1', to: 'm' }), {
    kind: 'committed',
    sessionID: 'ses_1',
  });
  assert.equal(parseRevertEvent('session.revert.staged', { sessionID: 'ses_1', revert: {} }), null);
  assert.equal(parseRevertEvent('session.revert.cleared', {}), null);
  assert.equal(parseRevertEvent('session.updated', { sessionID: 'ses_1' }), null);
});

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

test('debounce keeps the last event per session', async () => {
  const calls = [];
  const s = new RevertScheduler((ev) => calls.push(ev), { debounceMs: 20 });
  s.onEvent({ kind: 'staged', sessionID: 'a', messageID: 'm1' });
  s.onEvent({ kind: 'staged', sessionID: 'a', messageID: 'm2' });
  s.onEvent({ kind: 'staged', sessionID: 'b', messageID: 'x1' });
  s.onEvent({ kind: 'cleared', sessionID: 'a' });
  await sleep(60);
  assert.equal(calls.length, 2);
  const a = calls.find((c) => c.sessionID === 'a');
  const b = calls.find((c) => c.sessionID === 'b');
  assert.equal(a.kind, 'cleared');
  assert.equal(b.messageID, 'x1');
  s.dispose();
});

test('dispose cancels pending timers', async () => {
  const calls = [];
  const s = new RevertScheduler((ev) => calls.push(ev), { debounceMs: 20 });
  s.onEvent({ kind: 'cleared', sessionID: 'a' });
  s.dispose();
  await sleep(50);
  assert.equal(calls.length, 0);
});
