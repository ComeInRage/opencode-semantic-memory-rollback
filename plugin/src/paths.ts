/**
 * Path resolution for the add-on plugin (mirrors python/ghmem_rollback/paths.py).
 */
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

export function installDir(): string {
  return (
    process.env.OPENCODE_MEMORY_INSTALL_DIR ||
    join(homeDir(), '.local', 'share', 'opencode-memory-install')
  );
}

export function pythonExecutable(): string {
  const override = process.env.OPENCODE_MEMORY_PYTHON;
  if (override) return override;
  const base = join(installDir(), '.venv');
  return process.platform === 'win32'
    ? join(base, 'Scripts', 'python.exe')
    : join(base, 'bin', 'python');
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

export function scriptPath(name: string): string {
  return join(repoRoot(), 'scripts', name);
}

export function pythonExists(): boolean {
  return existsSync(pythonExecutable());
}
