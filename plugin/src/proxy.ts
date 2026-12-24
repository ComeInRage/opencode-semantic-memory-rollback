/**
 * Lifecycle of the bundled local MCP proxy.
 *
 * The proxy is a detached Python process listening on 127.0.0.1:9825 and
 * forwarding /mcp to the opencode-semantic-memory daemon (127.0.0.1:9824).
 * It is shared by all OpenCode processes; the plugin only ensures that one
 * healthy instance is running and keeps the rest of the startup best-effort.
 */
import { spawn } from 'node:child_process';
import { get as httpGet } from 'node:http';
import type { Logger } from './log.js';
import { pythonEnv } from './paths.js';

export const SERVICE_NAME = 'opencode-semantic-memory-rollback-proxy';
export const PROXY_VERSION = '1';
export const DEFAULT_PROXY_PORT = 9825;

export function resolveProxyPort(env: NodeJS.ProcessEnv = process.env): number {
  const raw = env.GSM_ROLLBACK_PROXY_PORT;
  if (!raw) return DEFAULT_PROXY_PORT;
  const port = Number(raw);
  return Number.isInteger(port) && port > 0 && port <= 65535 ? port : DEFAULT_PROXY_PORT;
}

export interface ProxyHealth {
  status?: string;
  service?: string;
  version?: string;
  pid?: number;
  port?: number;
  upstream?: string;
}

export function getProxyHealth(port: number, timeoutMs = 500): Promise<ProxyHealth | null> {
  return new Promise((resolve) => {
    let settled = false;
    const done = (value: ProxyHealth | null) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    let req: ReturnType<typeof httpGet>;
    try {
      req = httpGet(
        { host: '127.0.0.1', port, path: '/health', timeout: timeoutMs },
        (res) => {
          let body = '';
          res.setEncoding('utf8');
          res.on('data', (chunk) => {
            body += String(chunk);
          });
          res.on('end', () => {
            if (res.statusCode !== 200) {
              done(null);
              return;
            }
            try {
              const data = JSON.parse(body) as ProxyHealth;
              done(data && data.service === SERVICE_NAME ? data : null);
            } catch {
              done(null);
            }
          });
          res.on('error', () => done(null));
        },
      );
    } catch {
      done(null);
      return;
    }
    req.on('timeout', () => {
      req.destroy();
      done(null);
    });
    req.on('error', () => done(null));
  });
}

export interface EnsureProxyOptions {
  python: string | null;
  script: string;
  port?: number;
  log: Logger;
  spawnFn?: typeof spawn;
  getHealth?: (port: number) => Promise<ProxyHealth | null>;
  waitMs?: number;
  pollMs?: number;
  sleep?: (ms: number) => Promise<void>;
}

export async function ensureProxy(opts: EnsureProxyOptions): Promise<boolean> {
  const port = opts.port ?? resolveProxyPort();
  const getHealth = opts.getHealth ?? ((p: number) => getProxyHealth(p));

  const existing = await getHealth(port);
  if (existing && existing.service === SERVICE_NAME) {
    if (existing.version && existing.version !== PROXY_VERSION) {
      opts.log(
        `[warn] MCP proxy on 127.0.0.1:${port} has version ${existing.version} ` +
          `(expected ${PROXY_VERSION}); restart the proxy after upgrading`,
      );
    }
    opts.log(`[proxy] already running on 127.0.0.1:${port} (pid ${existing.pid ?? '?'})`);
    return true;
  }

  if (!opts.python) {
    opts.log(
      `[warn] cannot start MCP proxy: no Python interpreter with opencode-semantic-memory ` +
        `(set GSM_ROLLBACK_PYTHON or run setup.sh)`,
    );
    return false;
  }

  const spawnFn = opts.spawnFn ?? spawn;
  let spawnError: Error | null = null;
  try {
    const child = spawnFn(
      opts.python,
      [opts.script, 'serve', '--port', String(port)],
      {
        detached: true,
        stdio: 'ignore',
        windowsHide: true,
        env: pythonEnv(),
      },
    );
    child.on('error', (err) => {
      spawnError = err;
    });
    child.unref();
  } catch (err) {
    opts.log(`[warn] cannot start MCP proxy: ${String(err).slice(0, 300)}`);
    return false;
  }

  const waitMs = opts.waitMs ?? 5000;
  const pollMs = opts.pollMs ?? 100;
  const sleep = opts.sleep ?? ((ms: number) => new Promise<void>((r) => setTimeout(r, ms)));
  const deadline = Date.now() + waitMs;
  for (;;) {
    const health = await getHealth(port);
    if (health && health.service === SERVICE_NAME) {
      opts.log(`[proxy] started on 127.0.0.1:${port} (pid ${health.pid ?? '?'})`);
      return true;
    }
    if (spawnError) {
      opts.log(`[warn] MCP proxy failed to start: ${String(spawnError).slice(0, 300)}`);
      return false;
    }
    if (Date.now() >= deadline) break;
    await sleep(pollMs);
  }
  opts.log(
    `[warn] MCP proxy did not become healthy on 127.0.0.1:${port}; ` +
      `check ${opts.script} and the proxy log`,
  );
  return false;
}
