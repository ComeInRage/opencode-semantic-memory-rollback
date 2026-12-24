/**
 * Path resolution and Python interpreter discovery for the add-on plugin.
 *
 * The plugin ships its Python scripts and library inside its own package
 * (<plugin>/scripts, <plugin>/python), so installing the plugin via npm
 * delivers the whole add-on. The only Python-side prerequisite is the product
 * opencode-semantic-memory itself, which must already be installed in the
 * chosen interpreter.
 *
 * The plugin never assumes a fixed virtualenv path: it uses the interpreter
 * from
 *   1. plugin option `python` (OpenCode plugin tuple options),
 *   2. env OPENCODE_MEMORY_ROLLBACK_PYTHON,
 *   3. the first `python3` / `python` on PATH that can import opencode_memory.
 */
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));

/** Plugin package root: <plugin>/dist -> <plugin>. */
export function pluginRoot(): string {
  return resolve(HERE, '..');
}

export function scriptPath(name: string): string {
  return join(pluginRoot(), 'scripts', name);
}

export function bundledPythonDir(): string {
  return join(pluginRoot(), 'python');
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

/** Environment for Python child processes, with the bundled package on PYTHONPATH. */
export function pythonEnv(extra?: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...process.env, ...(extra ?? {}) };
  const bundled = bundledPythonDir();
  if (existsSync(bundled)) {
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
  'import opencode_memory',
  'print(sys.executable)',
  'print(m.version("opencode-semantic-memory"))',
].join('\n');

function probePython(command: string): ResolvedPython | null {
  try {
    const res = spawnSync(command, ['-c', PROBE], {
      timeout: 15_000,
      windowsHide: true,
      encoding: 'utf8',
      env: pythonEnv(),
    });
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
 * Find a Python interpreter that has opencode-semantic-memory importable.
 * Returns null when none is found.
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
