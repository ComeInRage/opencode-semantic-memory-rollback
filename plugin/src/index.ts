/**
 * opencode-semantic-memory-rollback — OpenCode plugin add-on.
 *
 * Catches session.revert.staged / cleared / committed and runs the bundled
 * rollback script. Memory-writing MCP calls are intercepted by the bundled
 * local MCP proxy, which attributes them to the calling session before the
 * tool response reaches OpenCode; the plugin itself only ensures the proxy is
 * running and checks the add-on schema.
 *
 * The product (opencode-semantic-memory package, main plugin, daemon) is not
 * modified and is required to be installed and running.
 */
import { spawn } from 'node:child_process';
import { Plugin } from '@opencode/plugin';
import { createLogger } from './log.js';
import {
  pluginLogFile,
  pythonEnv,
  pythonPath,
  resolvePython,
  scriptPath,
} from './paths.js';
import { ensureProxy, resolveProxyPort } from './proxy.js';
import { parseRevertEvent, RevertScheduler } from './revert-events.js';
import { RollbackRunner } from './runner.js';
import { SessionRootResolver } from './session-root.js';

function checkSchemaAsync(python: string, installScript: string, log: (m: string) => void): void {
  try {
    const child = spawn(python, [installScript, '--check'], {
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
      env: pythonEnv(),
    });
    let out = '';
    child.stdout?.on('data', (d) => {
      out += String(d);
    });
    child.stderr?.on('data', (d) => {
      out += String(d);
    });
    child.on('error', (err) => log(`[schema] check failed to start: ${String(err)}`));
    child.on('exit', (code) => {
      if (code !== 0) {
        log(`[schema] add-on schema is missing or outdated (exit ${code}); run the bundled ` +
          `scripts/install_deltas.py with the GSM_ROLLBACK_PYTHON interpreter. ${out.trim().slice(0, 400)}`);
      } else {
        log('[schema] add-on schema is up to date');
      }
    });
  } catch (err) {
    log(`[schema] check failed: ${String(err)}`);
  }
}

export default Plugin.define({
  id: 'opencode-semantic-memory-rollback',
  async setup(ctx) {
    const log = createLogger(pluginLogFile());
    log('plugin starting');

    const resolved = resolvePython();
    const python = resolved?.command ?? null;
    if (resolved) {
      log(`python: ${resolved.executable} (opencode-semantic-memory ${resolved.version})`);
    } else {
      log(
        `[warn] no Python interpreter with opencode-semantic-memory at ${pythonPath()}; ` +
          'set GSM_ROLLBACK_PYTHON or install opencode-semantic-memory with its setup.sh',
      );
    }

    const proxyPort = resolveProxyPort();
    try {
      await ensureProxy({
        python,
        script: scriptPath('ghmem_mcp_proxy.py'),
        port: proxyPort,
        log,
      });
    } catch (err) {
      log(`[proxy] startup error: ${String(err).slice(0, 300)}`);
    }

    const roots = new SessionRootResolver(ctx.session, log);

    const runner = new RollbackRunner({
      python,
      script: scriptPath('ghmem_rollback.py'),
      logFile: pluginLogFile(),
      log,
    });
    const scheduler = new RevertScheduler(
      (ev) => {
        void (async () => {
          const root = await roots.resolve(ev.sessionID);
          const normalized =
            root === ev.sessionID ? ev : { ...ev, sessionID: root };
          log(
            `[revert] ${normalized.kind} session=${normalized.sessionID}` +
              (root === ev.sessionID ? '' : ` (from ${ev.sessionID})`) +
              ` message=${normalized.messageID ?? '-'}`,
          );
          await runner.submit(normalized);
        })().catch((err) => log(`[revert] run failed: ${String(err)}`));
      },
      { debounceMs: 300, log },
    );

    const controller = new AbortController();
    void (async () => {
      try {
        const stream = ctx.event.subscribe({ signal: controller.signal }) as unknown as AsyncIterable<{
          type: string;
          data?: Record<string, unknown>;
        }>;
        for await (const ev of stream) {
          const revert = parseRevertEvent(ev.type, ev.data);
          if (revert) scheduler.onEvent(revert);
        }
      } catch (err) {
        const name = (err as { name?: string } | null)?.name;
        if (name !== 'AbortError') log(`[events] subscription error: ${String(err).slice(0, 300)}`);
      }
    })();

    if (python) checkSchemaAsync(python, scriptPath('install_deltas.py'), log);

    return async () => {
      log('plugin stopping');
      scheduler.dispose();
      controller.abort();
      log('plugin stopped');
    };
  },
});
