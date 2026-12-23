/**
 * Parsing session.revert.* events and debouncing them per session.
 *
 * OpenCode v2.4+ stages a revert instead of deleting messages immediately:
 *
 *   session.revert.staged    { sessionID, revert: { messageID, ... } }
 *                            Boundary moved: roll memory back to this message.
 *   session.revert.cleared   { sessionID }
 *                            Revert abandoned ("redo"): replay the branch.
 *   session.revert.committed { sessionID, to }
 *                            New prompt after the revert: drop the branch.
 */
import type { Logger } from './log.js';

export interface RevertEvent {
  kind: 'staged' | 'cleared' | 'committed';
  sessionID: string;
  messageID?: string;
}

export function parseRevertEvent(
  type: string,
  data: Record<string, unknown> | undefined,
): RevertEvent | null {
  const d = (data ?? {}) as {
    sessionID?: unknown;
    revert?: { messageID?: unknown } | null;
  };
  const sessionID = typeof d.sessionID === 'string' && d.sessionID ? d.sessionID : null;
  if (!sessionID) return null;
  switch (type) {
    case 'session.revert.staged': {
      const messageID = d.revert && typeof d.revert.messageID === 'string' ? d.revert.messageID : null;
      if (!messageID) return null;
      return { kind: 'staged', sessionID, messageID };
    }
    case 'session.revert.cleared':
      return { kind: 'cleared', sessionID };
    case 'session.revert.committed':
      return { kind: 'committed', sessionID };
    default:
      return null;
  }
}

export interface SchedulerOptions {
  debounceMs?: number;
  log?: Logger;
}

export class RevertScheduler {
  private readonly timers = new Map<string, ReturnType<typeof setTimeout>>();
  private readonly debounceMs: number;
  private readonly log?: Logger;
  private disposed = false;

  constructor(private readonly run: (ev: RevertEvent) => void, opts: SchedulerOptions = {}) {
    this.debounceMs = opts.debounceMs ?? 300;
    this.log = opts.log;
  }

  /** Debounced, last event per session wins. */
  onEvent(ev: RevertEvent): void {
    if (this.disposed) return;
    const existing = this.timers.get(ev.sessionID);
    if (existing) clearTimeout(existing);
    const timer = setTimeout(() => {
      this.timers.delete(ev.sessionID);
      if (this.disposed) return;
      try {
        this.run(ev);
      } catch (err) {
        this.log?.(`[revert] run failed: ${String(err)}`);
      }
    }, this.debounceMs);
    timer.unref?.();
    this.timers.set(ev.sessionID, timer);
  }

  dispose(): void {
    this.disposed = true;
    for (const t of this.timers.values()) clearTimeout(t);
    this.timers.clear();
  }
}
