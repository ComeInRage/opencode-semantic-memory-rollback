import test from 'node:test';
import assert from 'node:assert/strict';
import { WriteCtxGuard } from '../dist/ctx-guard.js';

const noopLog = () => {};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

class FakeWriter {
  constructor({ busy = false, fail = false } = {}) {
    this.busy = busy;
    this.fail = fail;
    this.held = new Map();
    this.events = [];
  }
  acquire(session, lease) {
    if (this.fail) throw new Error('boom');
    this.events.push(`acquire:${session}:${lease}`);
    if (this.busy || this.held.size > 0) return false;
    this.held.set(session, lease);
    return true;
  }
  release(session) {
    this.events.push(`release:${session}`);
    this.held.delete(session);
  }
}

const opts = (writer, extra = {}) => ({
  writer,
  leaseFor: () => 60000,
  log: noopLog,
  queueTimeoutMs: 200,
  acquireTimeoutMs: 60,
  retryMs: 10,
  ...extra,
});

test('two sessions are serialised: B waits for A to finish', async () => {
  const writer = new FakeWriter();
  const guard = new WriteCtxGuard(opts(writer));
  await guard.before({ id: 'callA', sessionID: 'A', tool: 'memory_remember', input: {} });
  assert.equal(guard.owns('A'), true);
  assert.equal(guard.owns('B'), false);

  let bDone = false;
  const bPromise = guard
    .before({ id: 'callB', sessionID: 'B', tool: 'memory_remember', input: {} })
    .then(() => {
      bDone = true;
    });
  await sleep(20);
  assert.equal(bDone, false, 'B must wait while A holds the queue');
  assert.deepEqual(writer.events, ['acquire:A:60000']);

  await guard.after({ id: 'callA', sessionID: 'A', tool: 'memory_remember' });
  await bPromise;
  assert.equal(bDone, true);
  assert.deepEqual(writer.events, ['acquire:A:60000', 'release:A', 'acquire:B:60000']);
  assert.equal(guard.owns('B'), true);
  await guard.after({ id: 'callB', sessionID: 'B', tool: 'memory_remember' });
  assert.deepEqual(writer.events.slice(-1), ['release:B']);
  await guard.dispose();
});

test('non-write tools are ignored', async () => {
  const writer = new FakeWriter();
  const guard = new WriteCtxGuard(opts(writer));
  await guard.before({ id: 'c1', sessionID: 'A', tool: 'memory_search', input: {} });
  assert.equal(writer.events.length, 0);
  assert.equal(guard.owns('A'), false);
  await guard.dispose();
});

test('busy writer times out and the call runs unmarked', async () => {
  const writer = new FakeWriter({ busy: true });
  const guard = new WriteCtxGuard(opts(writer));
  const t0 = Date.now();
  await guard.before({ id: 'c1', sessionID: 'A', tool: 'memory_remember', input: {} });
  assert.ok(Date.now() - t0 >= 50);
  assert.equal(guard.owns('A'), false);
  // Slot must be free again: the next call can acquire.
  writer.busy = false;
  await guard.before({ id: 'c2', sessionID: 'A', tool: 'memory_remember', input: {} });
  assert.equal(guard.owns('A'), true);
  await guard.after({ id: 'c2', sessionID: 'A', tool: 'memory_remember' });
  await guard.dispose();
});

test('writer error is swallowed and does not block the queue', async () => {
  const writer = new FakeWriter({ fail: true });
  const guard = new WriteCtxGuard(opts(writer));
  await guard.before({ id: 'c1', sessionID: 'A', tool: 'memory_remember', input: {} });
  assert.equal(guard.owns('A'), false);
  writer.fail = false;
  await guard.before({ id: 'c2', sessionID: 'A', tool: 'memory_remember', input: {} });
  assert.equal(guard.owns('A'), true);
  await guard.after({ id: 'c2', sessionID: 'A', tool: 'memory_remember' });
  await guard.dispose();
});

test('dispose releases a held mark', async () => {
  const writer = new FakeWriter();
  const guard = new WriteCtxGuard(opts(writer));
  await guard.before({ id: 'c1', sessionID: 'A', tool: 'memory_remember', input: {} });
  assert.equal(writer.held.has('A'), true);
  await guard.dispose();
  assert.equal(writer.held.has('A'), false);
  assert.equal(guard.owns('A'), false);
});

test('after for an unknown call is a no-op', async () => {
  const writer = new FakeWriter();
  const guard = new WriteCtxGuard(opts(writer));
  await guard.after({ id: 'nope', sessionID: 'A', tool: 'memory_remember' });
  assert.equal(writer.events.length, 0);
  await guard.dispose();
});
