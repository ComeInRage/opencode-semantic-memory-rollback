/**
 * Path resolution and Python interpreter discovery for the add-on plugin.
 *
 * The plugin ships its Python scripts and shared implementation modules inside
 * its own package (<plugin>/scripts, <plugin>/scripts/impl), so installing the
 * plugin via npm delivers the whole add-on. The only Python-side prerequisite is
 * opencode-semantic-memory installed into the virtualenv created by setup.sh.
 *
 * The interpreter path can be overridden with GSM_ROLLBACK_PYTHON. By default
 * it is SHARE_DIR/opencode-memory-install/.venv/bin/python on POSIX and
 * SHARE_DIR/opencode-memory-install/.venv/Scripts/python.exe on Windows, where
 * SHARE_DIR is GSM_ROLLBACK_SHARE_DIR (default ~/.local/share). The plugin does
 * not search PATH.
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

export function bundledScriptsDir(): string {
  return join(pluginRoot(), 'scripts');
}

export function homeDir(): string {
  return process.env.USERPROFILE || process.env.HOME || homedir();
}

/** Local share root, e.g. ~/.local/share (or GSM_ROLLBACK_SHARE_DIR). */
export function shareDir(): string {
  return process.env.GSM_ROLLBACK_SHARE_DIR || join(homeDir(), '.local', 'share');
}

/** opencode-memory-install directory (clone + virtualenv + built plugin). */
export function installDir(): string {
  return join(shareDir(), 'opencode-memory-install');
}

/** Python interpreter that can import opencode_memory (or GSM_ROLLBACK_PYTHON). */
export function pythonPath(): string {
  if (process.env.GSM_ROLLBACK_PYTHON) return process.env.GSM_ROLLBACK_PYTHON;
  const venv = join(installDir(), '.venv');
  return process.platform === 'win32'
    ? join(venv, 'Scripts', 'python.exe')
    : join(venv, 'bin', 'python');
}

export function dataDir(): string {
  return process.env.GSM_ROLLBACK_DATA_DIR || join(shareDir(), 'opencode-memory');
}

export function dbPath(): string {
  return process.env.GSM_ROLLBACK_DB || join(dataDir(), 'memory.db');
}

/** Local state root, e.g. ~/.local/state (or GSM_ROLLBACK_STATE_DIR). */
export function stateRoot(): string {
  return process.env.GSM_ROLLBACK_STATE_DIR || join(homeDir(), '.local', 'state');
}

/** State directory with lock, logs and proxy pid. */
export function stateDir(): string {
  return join(stateRoot(), 'opencode-memory');
}

export function pluginLogFile(): string {
  return join(stateDir(), 'rollback-plugin.log');
}

/** Environment for Python child processes, with the bundled scripts dir on PYTHONPATH. */
export function pythonEnv(extra?: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...process.env, ...(extra ?? {}) };
  const bundled = bundledScriptsDir();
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
 * Probe the configured interpreter (GSM_ROLLBACK_PYTHON or the setup.sh
 * virtualenv default). Returns null when it is missing or cannot import
 * opencode_memory.
 */
export function resolvePython(): ResolvedPython | null {
  return probePython(pythonPath());
}
