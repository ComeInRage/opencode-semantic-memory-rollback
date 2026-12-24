/**
 * Running the rollback CLI for revert events.
 *
 * Operations of one session are strictly chained: the next one starts only
 * after the previous child process exited. Different sessions are serialised
 * by the script's lock file. The child is NOT detached, so ordering is
 * guaranteed; a child that runs longer than timeoutMs is killed and the chain
 * continues (pending_json repairs any half-done vector work later).
 */
import { spawn } from 'node:child_process';
import { closeSync, existsSync, mkdirSync, openSync, statSync } from 'node:fs';
import { dirname } from 'node:path';
import type { Logger } from './log.js';
import { MAX_LOG_BYTES } from './log.js';
import { pythonEnv } from './paths.js';
import type { RevertEvent } from './revert-events.js';

export interface RunnerOptions {
  /** Resolved Python command, or null when no suitable interpreter was found. */
  python: string | null;
  /** Path to the bundled scripts/ghmem_rollback.py. */
  script: string;
  logFile: string;
  log: Logger;
  timeoutMs?: number;
  spawnFn?: typeof spawn;
}

export function revertArgs(ev: RevertEvent): string[] {
  if (ev.kind === 'staged' && ev.messageID) {
    return ['--to-msg', ev.messageID, '--session', ev.sessionID];
  }
  if (ev.kind === 'cleared') {
    return ['--redo', '--session', ev.sessionID];
  }
  return ['--commit', '--session', ev.sessionID];
}

export class RollbackRunner {
  private readonly chains = new Map<string, Promise<void>>();
  private readonly python: string | null;
  private readonly script: string;
  private readonly logFile: string;
  private readonly log: Logger;
  private readonly timeoutMs: number;
  private readonly spawnFn: typeof spawn;

  constructor(opts: RunnerOptions) {
    this.python = opts.python;
    this.script = opts.script;
    this.logFile = opts.logFile;
    this.log = opts.log;
    this.timeoutMs = opts.timeoutMs ?? 10 * 60_000;
    this.spawnFn = opts.spawnFn ?? spawn;
  }

  private openLog(): number | undefined {
    try {
      mkdirSync(dirname(this.logFile), { recursive: true });
      if (existsSync(this.logFile) && statSync(this.logFile).size > MAX_LOG_BYTES) {
        closeSync(openSync(this.logFile, 'w'));
      }
      return openSync(this.logFile, 'a');
    } catch {
      return undefined;
    }
  }

  /** Queue an operation for the session; resolves when the child exits. */
  submit(ev: RevertEvent): Promise<void> {
    const args = revertArgs(ev);
    const prev = this.chains.get(ev.sessionID) ?? Promise.resolve();
    const next = prev.catch(() => {}).then(() => this.spawnOne(args, ev));
    this.chains.set(ev.sessionID, next);
    void next.finally(() => {
      if (this.chains.get(ev.sessionID) === next) this.chains.delete(ev.sessionID);
    });
    return next;
  }

  private spawnOne(args: string[], ev: RevertEvent): Promise<void> {
    return new Promise<void>((resolve) => {
      if (!this.python) {
        this.log(`[rollback] no Python interpreter resolved; cannot run ${ev.kind} for ${ev.sessionID}`);
        resolve();
        return;
      }
      this.log(`[rollback] spawn: ${this.python} ${this.script} ${args.join(' ')}`);
      const out = this.openLog();
      let settled = false;
      let timer: ReturnType<typeof setTimeout> | undefined;
      const finish = (msg: string) => {
        if (settled) return;
        settled = true;
        if (timer) clearTimeout(timer);
        this.log(`[rollback] ${msg} (${ev.kind} ${ev.sessionID})`);
        resolve();
      };
      let child: ReturnType<typeof spawn>;
      try {
        child = this.spawnFn(this.python, [this.script, ...args], {
          stdio: ['ignore', out ?? 'ignore', out ?? 'ignore'],
          windowsHide: true,
          env: pythonEnv(),
        });
      } catch (err) {
        if (out !== undefined) {
          try {
            closeSync(out);
          } catch {
            /* ignore */
          }
        }
        this.log(`[rollback] spawn failed: ${String(err)}`);
        resolve();
        return;
      }
      if (out !== undefined) {
        try {
          closeSync(out);
        } catch {
          /* ignore */
        }
      }
      timer = setTimeout(() => {
        this.log(`[rollback] timeout after ${this.timeoutMs} ms, killing child`);
        try {
          child.kill();
        } catch {
          /* ignore */
        }
        finish('killed after timeout');
      }, this.timeoutMs);
      timer.unref?.();
      child.on('error', (err) => finish(`spawn error: ${String(err)}`));
      child.on('exit', (code, signal) => finish(`exit code=${code} signal=${signal}`));
    });
  }

  /** Wait for all queued operations (used by cleanup and tests). */
  async waitIdle(): Promise<void> {
    await Promise.allSettled([...this.chains.values()]);
  }
}
