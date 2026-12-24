#!/usr/bin/env node
/**
 * npm postinstall dependency check.
 *
 * opencode-semantic-memory is a PyPI package, not an npm package, and the
 * add-on depends on it (never the other way around). This script checks that
 * the Python interpreter configured for the add-on (GSM_ROLLBACK_PYTHON or the
 * setup.sh virtualenv under SHARE_DIR/opencode-memory-install/.venv) can import
 * opencode_memory and fails npm install with actionable instructions when it
 * cannot. Nothing is installed automatically.
 */
import { spawnSync } from 'node:child_process';
import { homedir } from 'node:os';
import { join } from 'node:path';

function homeDir() {
  return process.env.USERPROFILE || process.env.HOME || homedir();
}

function shareDir() {
  return process.env.GSM_ROLLBACK_SHARE_DIR || join(homeDir(), '.local', 'share');
}

function pythonPath() {
  if (process.env.GSM_ROLLBACK_PYTHON) return process.env.GSM_ROLLBACK_PYTHON;
  const venv = join(shareDir(), 'opencode-memory-install', '.venv');
  return process.platform === 'win32'
    ? join(venv, 'Scripts', 'python.exe')
    : join(venv, 'bin', 'python');
}

const PROBE = [
  'import importlib.metadata as m, opencode_memory, sys',
  'print(sys.executable)',
  'print(m.version("opencode-semantic-memory"))',
].join('\n');

const command = pythonPath();
const res = spawnSync(command, ['-c', PROBE], {
  timeout: 15000,
  windowsHide: true,
  encoding: 'utf8',
});
if (!res.error && res.status === 0) {
  const [exe, version] = String(res.stdout || '').trim().split(/\r?\n/);
  console.log(
    `opencode-semantic-memory-rollback: dependency OK: opencode-semantic-memory ${version || '?'} (${exe || command})`,
  );
  process.exit(0);
}

console.error(`
opencode-semantic-memory-rollback: dependency check failed.

This plugin is an add-on to opencode-semantic-memory and requires it to be
installed in the virtualenv created by its setup.sh.

Expected interpreter:
  ${command}

Set GSM_ROLLBACK_PYTHON to a Python interpreter that can import opencode_memory,
or install opencode-semantic-memory with its setup.sh first. The add-on does
not search PATH for an interpreter.

To skip this check while developing without opencode-semantic-memory installed,
run npm install with --ignore-scripts.
`);
process.exit(1);
