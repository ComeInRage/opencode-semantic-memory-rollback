/**
 * opencode-semantic-memory-rollback — OpenCode plugin add-on.
 *
 * Catches session.revert.staged / cleared / committed and runs the bundled
 * rollback script; marks memory-writing tool calls with the calling session so
 * the SQLite delta triggers attribute changes to the right session.
 *
 * The product (opencode-semantic-memory package, main plugin, daemon) is not
 * modified and is required to be installed and running.
 */
import { spawn } from 'node:child_process';
import { Plugin } from '@opencode/plugin';
import { WriteCtxGuard } from './ctx-guard.js';
import { createLogger } from './log.js';
import {
  dbPath,
  pluginLogFile,
  pythonEnv,
  resolvePython,
  scriptPath,
} from './paths.js';
import { parseRevertEvent, RevertScheduler } from './revert-events.js';
import { RollbackRunner } from './runner.js';
import { SessionRootResolver } from './session-root.js';
import { leaseForTool, memoryToolName } from './tools.js';
import { createWriteCtxWriter } from './write-ctx.js';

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
          `scripts/install_deltas.py with python from PATH. ${out.trim().slice(0, 400)}`);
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
        '[warn] no Python interpreter with opencode-semantic-memory found in PATH; ' +
          'activate the virtualenv with the product or install it globally',
      );
    }

    const writer = await createWriteCtxWriter({
      dbPath: dbPath(),
      python,
      helperScript: scriptPath('ghmem_write_ctx.py'),
      log,
    });
    log(`write-ctx backend: ${writer.backend} db=${dbPath()}`);

    const guard = new WriteCtxGuard({ writer, leaseFor: leaseForTool, log });
    const roots = new SessionRootResolver(ctx.session, log);

    const beforeReg = await ctx.tool.hook('execute.before', async (ev) => {
      try {
        if (process.env.OPENCODE_MEMORY_ROLLBACK_LOG_TOOLS === '1') {
          if (memoryToolName(ev.tool, ev.input) !== null) {
            log(`[tools] before ${ev.tool} session=${ev.sessionID}`);
          }
        }
        const sessionID = ev.sessionID ? await roots.resolve(ev.sessionID) : ev.sessionID;
        await guard.before({
          id: String(ev.id),
          sessionID,
          tool: ev.tool,
          input: ev.input,
        });
      } catch (err) {
        log(`[hook] execute.before failed: ${String(err).slice(0, 300)}`);
      }
    });

    const afterReg = await ctx.tool.hook('execute.after', async (ev) => {
      try {
        if (process.env.OPENCODE_MEMORY_ROLLBACK_LOG_TOOLS === '1') {
          if (memoryToolName(ev.tool, ev.input) !== null) {
            log(`[tools] after ${ev.tool} session=${ev.sessionID}`);
          }
        }
        const sessionID = ev.sessionID ? await roots.resolve(ev.sessionID) : ev.sessionID;
        await guard.after({
          id: String(ev.id),
          sessionID,
          tool: ev.tool,
          input: ev.input,
        });
      } catch (err) {
        log(`[hook] execute.after failed: ${String(err).slice(0, 300)}`);
      }
    });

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
      try {
        await guard.dispose();
      } catch {
        /* ignore */
      }
      try {
        await beforeReg.dispose();
        await afterReg.dispose();
      } catch {
        /* ignore */
      }
      writer.close?.();
      log('plugin stopped');
    };
  },
});
