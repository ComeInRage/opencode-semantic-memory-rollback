import assert from 'node:assert/strict';
import test from 'node:test';
import { SessionRootResolver } from '../dist/session-root.js';

function lookupFrom(map) {
  const calls = [];
  return {
    calls,
    lookup: {
      async get({ sessionID }) {
        calls.push(sessionID);
        if (!(sessionID in map)) throw new Error('session not found');
        return { parentID: map[sessionID] };
      },
    },
  };
}

test('top-level session resolves to itself', async () => {
  const { lookup, calls } = lookupFrom({ ses_root: undefined });
  const resolver = new SessionRootResolver(lookup);
  assert.equal(await resolver.resolve('ses_root'), 'ses_root');
  assert.deepEqual(calls, ['ses_root']);
});

test('subagent resolves to the root through a parent chain', async () => {
  const { lookup } = lookupFrom({
    ses_root: undefined,
    ses_child: 'ses_root',
    ses_grandchild: 'ses_child',
  });
  const resolver = new SessionRootResolver(lookup);
  assert.equal(await resolver.resolve('ses_grandchild'), 'ses_root');
  assert.equal(await resolver.resolve('ses_child'), 'ses_root');
});

test('resolved roots are cached and concurrent lookups are shared', async () => {
  const { lookup, calls } = lookupFrom({ ses_root: undefined, ses_child: 'ses_root' });
  const resolver = new SessionRootResolver(lookup);
  const [a, b] = await Promise.all([
    resolver.resolve('ses_child'),
    resolver.resolve('ses_child'),
  ]);
  assert.equal(a, 'ses_root');
  assert.equal(b, 'ses_root');
  assert.equal(await resolver.resolve('ses_child'), 'ses_root');
  assert.deepEqual(calls, ['ses_child', 'ses_root']);
});

test('lookup error falls back to the given session', async () => {
  const { lookup } = lookupFrom({});
  const resolver = new SessionRootResolver(lookup);
  assert.equal(await resolver.resolve('ses_missing'), 'ses_missing');
});

test('a parent cycle stops without hanging', async () => {
  const { lookup } = lookupFrom({ ses_a: 'ses_b', ses_b: 'ses_a' });
  const resolver = new SessionRootResolver(lookup);
  assert.equal(await resolver.resolve('ses_a'), 'ses_a');
});
