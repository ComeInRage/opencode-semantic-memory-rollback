/**
 * Writing the session mark into memory_write_ctx.
 *
 * Two backends, chosen at plugin start:
 *   - NodeSqliteCtxWriter: built-in node:sqlite when the host runtime has it
 *     (a few ms per call).
 *   - PythonHelperCtxWriter: synchronous spawnSync of the resolved Python
 *     interpreter running the bundled scripts/ghmem_write_ctx.py
 *     (~100-150 ms per memory write call).
 *
 * Both use the same conditional-swap SQL, so several OpenCode processes never
 * overwrite each other's fresh mark.
 */
import { spawnSync } from 'node:child_process';
import type { Logger } from './log.js';
import { pythonEnv } from './paths.js';

export interface WriteCtxWriter {
  readonly backend: string;
  acquire(sessionID: string, leaseMs: number): boolean | Promise<boolean>;
  release(sessionID: string): void | Promise<void>;
  close?(): void;
}

export const CAS_ACQUIRE_SQL = `
INSERT INTO memory_write_ctx(id, session_id, ts_ms, lease_ms)
VALUES (1, ?, CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER), ?)
ON CONFLICT(id) DO UPDATE SET
    session_id = excluded.session_id,
    ts_ms = excluded.ts_ms,
    lease_ms = excluded.lease_ms
WHERE memory_write_ctx.session_id IS NULL
   OR memory_write_ctx.session_id = excluded.session_id
   OR memory_write_ctx.ts_ms IS NULL
   OR memory_write_ctx.ts_ms + COALESCE(memory_write_ctx.lease_ms, 60000) < excluded.ts_ms
`;

export const RELEASE_CTX_SQL =
  'UPDATE memory_write_ctx SET session_id = NULL, ts_ms = NULL, lease_ms = NULL ' +
  'WHERE id = 1 AND session_id = ?';

export class NodeSqliteCtxWriter implements WriteCtxWriter {
  readonly backend = 'node:sqlite';
  private readonly db: {
    exec(sql: string): void;
    prepare(sql: string): { run(...args: unknown[]): { changes: number | bigint } };
    close?(): void;
  };

  constructor(dbPath: string, DatabaseSyncCtor: new (path: string) => unknown) {
    this.db = new DatabaseSyncCtor(dbPath) as NodeSqliteCtxWriter['db'];
    this.db.exec('PRAGMA busy_timeout=5000');
  }

  /** Throws when the schema is missing or the database is unusable. */
  probe(): void {
    this.db.prepare('SELECT 1 FROM memory_write_ctx WHERE id = 1').run();
  }

  acquire(sessionID: string, leaseMs: number): boolean {
    const res = this.db.prepare(CAS_ACQUIRE_SQL).run(sessionID, leaseMs);
    return Number(res.changes) > 0;
  }

  release(sessionID: string): void {
    this.db.prepare(RELEASE_CTX_SQL).run(sessionID);
  }

  close(): void {
    try {
      this.db.close?.();
    } catch {
      /* ignore */
    }
  }
}

export class PythonHelperCtxWriter implements WriteCtxWriter {
  readonly backend = 'python';
  private readonly python: string;
  private readonly script: string;
  private readonly dbPath: string;
  private readonly log: Logger;

  constructor(python: string, script: string, dbPath: string, log: Logger) {
    this.python = python;
    this.script = script;
    this.dbPath = dbPath;
    this.log = log;
  }

  private run(args: string[]): number | null {
    try {
      const res = spawnSync(
        this.python,
        [this.script, ...args, '--db', this.dbPath],
        { timeout: 15_000, windowsHide: true, encoding: 'utf8', env: pythonEnv() },
      );
      if (res.error) {
        this.log(`[write-ctx] helper error: ${res.error.message}`);
        return null;
      }
      if (res.status !== 0 && res.status !== 3) {
        this.log(`[write-ctx] helper exit ${res.status}: ${(res.stderr ?? '').trim().slice(0, 300)}`);
      }
      return res.status;
    } catch (err) {
      this.log(`[write-ctx] helper spawn failed: ${String(err)}`);
      return null;
    }
  }

  acquire(sessionID: string, leaseMs: number): boolean {
    return this.run(['set', '--session', sessionID, '--lease-ms', String(leaseMs)]) === 0;
  }

  release(sessionID: string): void {
    this.run(['release', '--session', sessionID]);
  }
}

export class NullCtxWriter implements WriteCtxWriter {
  readonly backend = 'none';
  acquire(): boolean {
    return false;
  }
  release(): void {
    /* nothing */
  }
}

export interface WriterOptions {
  dbPath: string;
  /** Resolved Python command, or null when no suitable interpreter was found. */
  python: string | null;
  helperScript: string;
  log: Logger;
}

export async function createWriteCtxWriter(opts: WriterOptions): Promise<WriteCtxWriter> {
  try {
    // Dynamic import through Function: the host runtime may be Bun (no
    // node:sqlite) and TypeScript should not resolve the module at build time.
    const dynamicImport = new Function('s', 'return import(s)') as (s: string) => Promise<any>;
    const mod = await dynamicImport('node:sqlite');
    if (mod && typeof mod.DatabaseSync === 'function') {
      const writer = new NodeSqliteCtxWriter(opts.dbPath, mod.DatabaseSync);
      writer.probe();
      return writer;
    }
    opts.log('[write-ctx] node:sqlite has no DatabaseSync; falling back to python');
  } catch (err) {
    opts.log(`[write-ctx] node:sqlite unavailable (${String(err).slice(0, 160)}); falling back to python`);
  }
  if (opts.python) return new PythonHelperCtxWriter(opts.python, opts.helperScript, opts.dbPath, opts.log);
  opts.log('[write-ctx] no Python interpreter with opencode-semantic-memory found; session marks disabled');
  return new NullCtxWriter();
}
