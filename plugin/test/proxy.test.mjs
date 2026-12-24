import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { createServer } from 'node:http';
import {
  DEFAULT_PROXY_PORT,
  SERVICE_NAME,
  ensureProxy,
  getProxyHealth,
  resolveProxyPort,
} from '../dist/proxy.js';

const noopLog = () => {};

function fakeSpawn() {
  const calls = [];
  const fn = (cmd, args, opts) => {
    const child = new EventEmitter();
    child.unrefCalled = false;
    child.unref = () => {
      child.unrefCalled = true;
    };
    calls.push({ cmd, args, opts, child });
    return child;
  };
  return { calls, fn };
}

test('proxy port resolves from env with a safe default', () => {
  assert.equal(resolveProxyPort({}), DEFAULT_PROXY_PORT);
  assert.equal(resolveProxyPort({ GSM_ROLLBACK_PROXY_PORT: '9900' }), 9900);
  assert.equal(resolveProxyPort({ GSM_ROLLBACK_PROXY_PORT: 'nope' }), DEFAULT_PROXY_PORT);
  assert.equal(resolveProxyPort({ GSM_ROLLBACK_PROXY_PORT: '0' }), DEFAULT_PROXY_PORT);
  assert.equal(resolveProxyPort({ GSM_ROLLBACK_PROXY_PORT: '70000' }), DEFAULT_PROXY_PORT);
});

test('existing healthy proxy is reused without spawning', async () => {
  const { calls, fn } = fakeSpawn();
  const ok = await ensureProxy({
    python: 'python',
    script: 'proxy.py',
    port: 9825,
    log: noopLog,
    spawnFn: fn,
    getHealth: async () => ({ service: SERVICE_NAME, pid: 123 }),
  });
  assert.equal(ok, true);
  assert.equal(calls.length, 0);
});

test('missing proxy is started detached and waited for', async () => {
  const { calls, fn } = fakeSpawn();
  let checks = 0;
  const logs = [];
  const ok = await ensureProxy({
    python: 'python',
    script: '/plugin/scripts/ghmem_mcp_proxy.py',
    port: 9911,
    log: (m) => logs.push(m),
    spawnFn: fn,
    getHealth: async () => {
      checks += 1;
      return checks >= 2 ? { service: SERVICE_NAME, pid: 456 } : null;
    },
    waitMs: 1000,
    pollMs: 10,
    sleep: async () => {},
  });
  assert.equal(ok, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].cmd, 'python');
  assert.deepEqual(calls[0].args, [
    '/plugin/scripts/ghmem_mcp_proxy.py',
    'serve',
    '--port',
    '9911',
  ]);
  assert.equal(calls[0].opts.detached, true);
  assert.equal(calls[0].opts.windowsHide, true);
  assert.equal(calls[0].child.unrefCalled, true);
  assert.equal(checks, 2);
  assert.ok(logs.some((m) => m.includes('proxy] started')));
});

test('missing python does not spawn and returns false', async () => {
  const { calls, fn } = fakeSpawn();
  const logs = [];
  const ok = await ensureProxy({
    python: null,
    script: 'proxy.py',
    log: (m) => logs.push(m),
    spawnFn: fn,
    getHealth: async () => null,
  });
  assert.equal(ok, false);
  assert.equal(calls.length, 0);
  assert.ok(logs.some((m) => m.includes('cannot start MCP proxy')));
});

test('spawn throw is swallowed and logged', async () => {
  const logs = [];
  const ok = await ensureProxy({
    python: 'python',
    script: 'proxy.py',
    log: (m) => logs.push(m),
    spawnFn: () => {
      throw new Error('no process');
    },
    getHealth: async () => null,
  });
  assert.equal(ok, false);
  assert.ok(logs.some((m) => m.includes('cannot start MCP proxy')));
});

test('spawn error event is reported', async () => {
  const logs = [];
  const ok = await ensureProxy({
    python: 'python',
    script: 'proxy.py',
    log: (m) => logs.push(m),
    spawnFn: () => {
      const child = new EventEmitter();
      child.unref = () => {};
      queueMicrotask(() => child.emit('error', new Error('ENOENT')));
      return child;
    },
    getHealth: async () => null,
    waitMs: 1000,
    pollMs: 10,
    sleep: async () => {},
  });
  assert.equal(ok, false);
  assert.ok(logs.some((m) => m.includes('failed to start')));
});

test('unhealthy proxy times out without throwing', async () => {
  const { calls, fn } = fakeSpawn();
  const logs = [];
  const ok = await ensureProxy({
    python: 'python',
    script: 'proxy.py',
    log: (m) => logs.push(m),
    spawnFn: fn,
    getHealth: async () => null,
    waitMs: 20,
    pollMs: 5,
  });
  assert.equal(ok, false);
  assert.equal(calls.length, 1);
  assert.ok(logs.some((m) => m.includes('did not become healthy')));
});

test('getProxyHealth reads the proxy health marker over HTTP', async () => {
  const server = createServer((req, res) => {
    if (req.url === '/health') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', service: SERVICE_NAME, pid: 77 }));
      return;
    }
    res.writeHead(404);
    res.end();
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const address = server.address();
  assert.ok(address && typeof address === 'object');
  try {
    const health = await getProxyHealth(address.port);
    assert.equal(health?.service, SERVICE_NAME);
    assert.equal(health?.pid, 77);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

test('getProxyHealth returns null for a non-proxy or closed port', async () => {
  assert.equal(await getProxyHealth(1, 100), null);
  const server = createServer((_req, res) => {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ status: 'ok', service: 'something-else' }));
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const address = server.address();
  assert.ok(address && typeof address === 'object');
  try {
    assert.equal(await getProxyHealth(address.port), null);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});
