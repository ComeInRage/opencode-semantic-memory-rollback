/**
 * Path resolution and Python interpreter discovery for the add-on plugin.
 *
 * The add-on Python package (and its dependency opencode-semantic-memory) is
 * installed into some Python environment. The plugin never assumes a fixed
 * virtualenv path: it uses the interpreter from
 *   1. plugin option `python` (OpenCode plugin tuple options),
 *   2. env OPENCODE_MEMORY_ROLLBACK_PYTHON,
 *   3. the first `python3` / `python` on PATH that can import both packages.
 *
 * When running from a source checkout, <repo>/python is added to PYTHONPATH
 * so the Python part works without pip install.
 */
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));

/** Repository root: <repo>/plugin/dist -> <repo>. */
export function repoRoot(): string {
  return resolve(HERE, '..', '..');
}

export function homeDir(): string {
  return process.env.USERPROFILE || process.env.HOME || homedir();
}

export function dataDir(): string {
  return (
    process.env.GSM_ROLLBACK_DATA_DIR ||
    join(homeDir(), '.local', 'share', 'opencode-memory')
  );
}

export function dbPath(): string {
  return process.env.GSM_ROLLBACK_DB || join(dataDir(), 'memory.db');
}

export function stateDir(): string {
  return (
    process.env.GSM_ROLLBACK_STATE_DIR ||
    join(homeDir(), '.local', 'state', 'opencode-memory')
  );
}

export function pluginLogFile(): string {
  return join(stateDir(), 'rollback-plugin.log');
}

/** Directory with the Python package in a source checkout (may not exist in an npm install). */
export function bundledPythonDir(): string | null {
  const dir = join(repoRoot(), 'python');
  return existsSync(join(dir, 'ghmem_rollback')) ? dir : null;
}

/** Environment for Python child processes, with the checkout package on PYTHONPATH. */
export function pythonEnv(extra?: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...process.env, ...(extra ?? {}) };
  const bundled = bundledPythonDir();
  if (bundled) {
    const prev = env.PYTHONPATH;
    env.PYTHONPATH = prev ? `${bundled}${process.platform === 'win32' ? ';' : ':'}${prev}` : bundled;
  }
  return env;
}

export interface ResolvedPython {
  command: string;
  executable: string;
  version: string;
}

const PROBE = [
  'import importlib.metadata as m, sys',
  'print(sys.executable)',
  'try:',
  '    print(m.version("opencode-semantic-memory"))',
  'except Exception:',
  '    print("unknown")',
].join('\n');

function probePython(command: string): ResolvedPython | null {
  try {
    const res = spawnSync(
      command,
      ['-c', 'import opencode_memory, ghmem_rollback;' + PROBE],
      { timeout: 15_000, windowsHide: true, encoding: 'utf8', env: pythonEnv() },
    );
    if (res.error || res.status !== 0) return null;
    const lines = String(res.stdout ?? '').trim().split(/\r?\n/);
    return {
      command,
      executable: lines[0] || command,
      version: lines[1] || 'unknown',
    };
  } catch {
    return null;
  }
}

/**
 * Find a Python interpreter that has opencode-semantic-memory and the add-on
 * package importable. Returns null when none is found.
 */
export function resolvePython(explicit?: string): ResolvedPython | null {
  const candidates: string[] = [];
  const add = (c?: string) => {
    if (c && !candidates.includes(c)) candidates.push(c);
  };
  add(explicit);
  add(process.env.OPENCODE_MEMORY_ROLLBACK_PYTHON);
  if (process.platform !== 'win32') add('python3');
  add('python');
  if (process.platform !== 'win32') add('python');
  for (const command of candidates) {
    const found = probePython(command);
    if (found) return found;
  }
  return null;
}
