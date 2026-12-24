import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { RollbackRunner, revertArgs } from '../dist/runner.js';

const noopLog = () => {};
const SCRIPT = 'ghmem_rollback.py';

function fakeSpawn() {
  const calls = [];
  const fn = (cmd, args, opts) => {
    const child = new EventEmitter();
    child.killed = false;
    child.kill = () => {
      child.killed = true;
    };
    calls.push({ cmd, args, opts, child });
    return child;
  };
  return { calls, fn };
}

test('revert args map to CLI commands', () => {
  assert.deepEqual(revertArgs({ kind: 'staged', sessionID: 's', messageID: 'm' }), [
    '--to-msg',
    'm',
    '--session',
    's',
  ]);
  assert.deepEqual(revertArgs({ kind: 'cleared', sessionID: 's' }), ['--redo', '--session', 's']);
  assert.deepEqual(revertArgs({ kind: 'committed', sessionID: 's' }), [
    '--commit',
    '--session',
    's',
  ]);
});

test('operations of one session run strictly in order', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'gsm_runner_'));
  try {
    const { calls, fn } = fakeSpawn();
    const runner = new RollbackRunner({
      python: 'py',
      script: SCRIPT,
      logFile: join(dir, 'log.txt'),
      log: noopLog,
      spawnFn: fn,
    });
    const p1 = runner.submit({ kind: 'staged', sessionID: 'A', messageID: 'm1' });
    const p2 = runner.submit({ kind: 'cleared', sessionID: 'A' });
    const p3 = runner.submit({ kind: 'staged', sessionID: 'B', messageID: 'm2' });
    await new Promise((r) => setImmediate(r));
    assert.equal(calls.length, 2, 'first A op and B op start; second A op waits');
    assert.equal(calls[0].args[0], SCRIPT);
    assert.deepEqual(calls[0].args.slice(1), ['--to-msg', 'm1', '--session', 'A']);
    assert.deepEqual(calls[1].args.slice(1), ['--to-msg', 'm2', '--session', 'B']);

    calls[0].child.emit('exit', 0, null);
    await p1;
    await new Promise((r) => setImmediate(r));
    assert.equal(calls.length, 3, 'second A op starts after the first exits');
    assert.deepEqual(calls[2].args.slice(1), ['--redo', '--session', 'A']);
    calls[1].child.emit('exit', 0, null);
    calls[2].child.emit('exit', 0, null);
    await Promise.all([p2, p3]);
    await runner.waitIdle();
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('a hanging child is killed after the timeout', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'gsm_runner_'));
  try {
    const { calls, fn } = fakeSpawn();
    const runner = new RollbackRunner({
      python: 'py',
      script: SCRIPT,
      logFile: join(dir, 'log.txt'),
      log: noopLog,
      spawnFn: fn,
      timeoutMs: 30,
    });
    const p = runner.submit({ kind: 'cleared', sessionID: 'A' });
    await new Promise((r) => setTimeout(r, 80));
    assert.equal(calls[0].child.killed, true);
    await p;
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('spawn error resolves the chain instead of rejecting', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'gsm_runner_'));
  try {
    const fn = () => {
      throw new Error('no python');
    };
    const runner = new RollbackRunner({
      python: 'missing',
      script: SCRIPT,
      logFile: join(dir, 'log.txt'),
      log: noopLog,
      spawnFn: fn,
    });
    await runner.submit({ kind: 'committed', sessionID: 'A' });
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('missing python resolves without spawning', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'gsm_runner_'));
  try {
    const { calls, fn } = fakeSpawn();
    const runner = new RollbackRunner({
      python: null,
      script: SCRIPT,
      logFile: join(dir, 'log.txt'),
      log: noopLog,
      spawnFn: fn,
    });
    await runner.submit({ kind: 'cleared', sessionID: 'A' });
    assert.equal(calls.length, 0);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
