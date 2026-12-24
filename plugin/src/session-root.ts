/**
 * Resolving the root session of a session tree.
 *
 * OpenCode subagent sessions have a `parentID`: a subagent is a child of the
 * session that spawned it. All memory writes of a session tree belong to its
 * root session, so a revert in the main session also rolls back what its
 * subagents wrote. Top-level sessions (including forks, which have no
 * `parentID`) are their own roots.
 *
 * Resolution uses the public OpenCode session API and caches the result per
 * session. Any failure falls back to the given session id: attribution must
 * never break a memory tool call.
 */
import type { Logger } from './log.js';

export interface SessionLookup {
  get(input: { sessionID: string }): Promise<{ parentID?: string | null }>;
}

export class SessionRootResolver {
  private readonly cache = new Map<string, string>();
  private readonly inflight = new Map<string, Promise<string>>();

  constructor(
    private readonly lookup: SessionLookup,
    private readonly log?: Logger,
    private readonly maxDepth = 64,
  ) {}

  async resolve(sessionID: string): Promise<string> {
    if (!sessionID) return sessionID;
    const cached = this.cache.get(sessionID);
    if (cached) return cached;
    const pending = this.inflight.get(sessionID);
    if (pending) return pending;

    const work = this.resolveUncached(sessionID).finally(() => {
      this.inflight.delete(sessionID);
    });
    this.inflight.set(sessionID, work);
    return work;
  }

  private async resolveUncached(sessionID: string): Promise<string> {
    let current = sessionID;
    const seen = new Set<string>();

    for (let depth = 0; depth < this.maxDepth; depth++) {
      const cached = this.cache.get(current);
      if (cached) {
        current = cached;
        break;
      }
      if (seen.has(current)) {
        this.log?.(`[session] parent cycle detected at ${current}; using it as root`);
        break;
      }
      seen.add(current);

      let info: { parentID?: string | null };
      try {
        info = await this.lookup.get({ sessionID: current });
      } catch (err) {
        this.log?.(`[session] cannot resolve parent of ${current}: ${String(err).slice(0, 200)}`);
        break;
      }
      const parent = typeof info?.parentID === 'string' && info.parentID ? info.parentID : null;
      if (!parent) break;
      current = parent;
    }

    for (const id of seen) this.cache.set(id, current);
    return current;
  }
}
