/**
 * Session attribution around memory-writing tool calls.
 *
 * execute.before for a memory-writing tool:
 *   - waits for the in-plugin queue slot (serialises memory writes inside
 *     this OpenCode process),
 *   - takes the cross-process mark with CAS + retries (another process may
 *     hold a fresh mark),
 *   - holds the slot until execute.after.
 * execute.after releases the mark (only if it is still ours) and the slot.
 *
 * Every failure is logged and swallowed: attribution is best effort and must
 * never break a memory tool call. On failure the call runs without a mark and
 * its deltas get session_id = NULL (left untouched by automatic rollback).
 */
import type { Logger } from './log.js';
import { isMemoryWriteTool } from './tools.js';
import type { WriteCtxWriter } from './write-ctx.js';

export interface GuardEvent {
  id?: string;
  sessionID?: string;
  tool: string;
  input?: unknown;
}

export interface GuardOptions {
  writer: WriteCtxWriter;
  leaseFor: (tool: string, input: unknown) => number;
  log: Logger;
  /** Max wait for the in-process queue slot. */
  queueTimeoutMs?: number;
  /** Max wait for the cross-process mark. */
  acquireTimeoutMs?: number;
  retryMs?: number;
  sleep?: (ms: number) => Promise<void>;
}

interface Owner {
  key: string;
  sessionID: string;
  releaseSlot: () => void;
  timer?: ReturnType<typeof setTimeout>;
}

const defaultSleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

export class WriteCtxGuard {
  private readonly writer: WriteCtxWriter;
  private readonly leaseFor: (tool: string, input: unknown) => number;
  private readonly log: Logger;
  private readonly queueTimeoutMs: number;
  private readonly acquireTimeoutMs: number;
  private readonly retryMs: number;
  private readonly sleep: (ms: number) => Promise<void>;

  private locked = false;
  private readonly waiters: Array<(release: () => void) => void> = [];
  private readonly owners = new Map<string, Owner>();
  private seq = 0;

  constructor(opts: GuardOptions) {
    this.writer = opts.writer;
    this.leaseFor = opts.leaseFor;
    this.log = opts.log;
    this.queueTimeoutMs = opts.queueTimeoutMs ?? 30_000;
    this.acquireTimeoutMs = opts.acquireTimeoutMs ?? 30_000;
    this.retryMs = opts.retryMs ?? 250;
    this.sleep = opts.sleep ?? defaultSleep;
  }

  private makeReleaser(): () => void {
    let released = false;
    return () => {
      if (released) return;
      released = true;
      const next = this.waiters.shift();
      if (next) {
        next(this.makeReleaser());
      } else {
        this.locked = false;
      }
    };
  }

  private async acquireSlot(): Promise<(() => void) | null> {
    if (!this.locked) {
      this.locked = true;
      return this.makeReleaser();
    }
    return new Promise((resolve) => {
      let settled = false;
      const waiter = (release: () => void) => {
        if (settled) {
          release();
          return;
        }
        settled = true;
        clearTimeout(timer);
        resolve(release);
      };
      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        const idx = this.waiters.indexOf(waiter);
        if (idx >= 0) this.waiters.splice(idx, 1);
        resolve(null);
      }, this.queueTimeoutMs);
      timer.unref?.();
      this.waiters.push(waiter);
    });
  }

  private ownerKey(ev: GuardEvent): string {
    return ev.id ? `id:${ev.id}` : `ses:${ev.sessionID ?? ''}`;
  }

  private findOwner(ev: GuardEvent): Owner | undefined {
    const byId = this.owners.get(this.ownerKey(ev));
    if (byId) return byId;
    if (!ev.id && ev.sessionID) {
      for (const owner of this.owners.values()) {
        if (owner.sessionID === ev.sessionID) return owner;
      }
    }
    return undefined;
  }

  /** True while a tool call of this session holds the mark. */
  owns(sessionID: string): boolean {
    for (const owner of this.owners.values()) {
      if (owner.sessionID === sessionID) return true;
    }
    return false;
  }

  async before(ev: GuardEvent): Promise<void> {
    try {
      if (!ev.sessionID) return;
      if (!isMemoryWriteTool(ev.tool, ev.input)) return;

      const releaseSlot = await this.acquireSlot();
      if (!releaseSlot) {
        this.log(`[ctx] queue timeout for ${ev.tool} (${ev.sessionID}); call runs without a mark`);
        return;
      }

      const leaseMs = this.leaseFor(ev.tool, ev.input);
      const deadline = Date.now() + this.acquireTimeoutMs;
      let acquired = false;
      let lastError: unknown = null;
      for (;;) {
        try {
          acquired = await this.writer.acquire(ev.sessionID, leaseMs);
          if (acquired) break;
        } catch (err) {
          lastError = err;
          break;
        }
        if (Date.now() >= deadline) break;
        await this.sleep(this.retryMs);
      }
      if (!acquired) {
        this.log(
          `[ctx] mark not acquired for ${ev.tool} (${ev.sessionID})` +
            (lastError ? `: ${String(lastError).slice(0, 200)}` : ' (busy)') +
            '; call runs without a mark',
        );
        releaseSlot();
        return;
      }

      const key = this.ownerKey(ev);
      const owner: Owner = { key, sessionID: ev.sessionID, releaseSlot };
      owner.timer = setTimeout(() => {
        void this.forceRelease(key, 'safety timeout');
      }, leaseMs + 5000);
      owner.timer.unref?.();
      this.owners.set(key, owner);
    } catch (err) {
      this.log(`[ctx] before hook error: ${String(err).slice(0, 300)}`);
    }
  }

  async after(ev: GuardEvent): Promise<void> {
    try {
      const owner = this.findOwner(ev);
      if (!owner) return;
      await this.releaseOwner(owner);
    } catch (err) {
      this.log(`[ctx] after hook error: ${String(err).slice(0, 300)}`);
    }
  }

  private async releaseOwner(owner: Owner): Promise<void> {
    if (owner.timer) clearTimeout(owner.timer);
    this.owners.delete(owner.key);
    try {
      await this.writer.release(owner.sessionID);
    } catch (err) {
      this.log(`[ctx] release failed for ${owner.sessionID}: ${String(err).slice(0, 200)}`);
    }
    owner.releaseSlot();
  }

  private async forceRelease(key: string, reason: string): Promise<void> {
    const owner = this.owners.get(key);
    if (!owner) return;
    this.log(`[ctx] force release (${reason}) for ${owner.sessionID}`);
    await this.releaseOwner(owner);
  }

  /** Cancel timers, release held marks and slots (host shutdown). */
  async dispose(): Promise<void> {
    const owners = [...this.owners.values()];
    this.owners.clear();
    for (const owner of owners) {
      if (owner.timer) clearTimeout(owner.timer);
      try {
        await this.writer.release(owner.sessionID);
      } catch {
        /* ignore */
      }
      owner.releaseSlot();
    }
    for (const waiter of this.waiters.splice(0)) {
      waiter(() => {});
    }
    this.locked = false;
  }
}
