#!/usr/bin/env node
/**
 * npm postinstall dependency check.
 *
 * The Python package opencode-semantic-memory is published on PyPI, not on
 * npm, so npm cannot install it from a package.json dependency. This script
 * checks that the plugin's runtime Python environment can import
 * opencode-semantic-memory and the add-on package, and fails npm install with
 * actionable instructions when it cannot.
 */
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, '..', '..');

function pythonEnv() {
  const env = { ...process.env };
  const bundled = join(REPO_ROOT, 'python');
  if (existsSync(join(bundled, 'ghmem_rollback'))) {
    const sep = process.platform === 'win32' ? ';' : ':';
    env.PYTHONPATH = env.PYTHONPATH ? `${bundled}${sep}${env.PYTHONPATH}` : bundled;
  }
  return env;
}

function candidates() {
  const list = [];
  const add = (c) => {
    if (c && !list.includes(c)) list.push(c);
  };
  add(process.env.OPENCODE_MEMORY_ROLLBACK_PYTHON);
  if (process.platform !== 'win32') add('python3');
  add('python');
  if (process.platform !== 'win32') add('python');
  return list;
}

const PROBE = [
  'import importlib.metadata as m, opencode_memory, ghmem_rollback, sys',
  'print(sys.executable)',
  'print(m.version("opencode-semantic-memory"))',
].join('\n');

for (const command of candidates()) {
  const res = spawnSync(command, ['-c', PROBE], {
    timeout: 15000,
    windowsHide: true,
    encoding: 'utf8',
    env: pythonEnv(),
  });
  if (!res.error && res.status === 0) {
    const [exe, version] = String(res.stdout || '').trim().split(/\r?\n/);
    console.log(
      `opencode-semantic-memory-rollback: dependency OK: opencode-semantic-memory ${version || '?'} (${exe || command})`,
    );
    process.exit(0);
  }
}

console.error(`
opencode-semantic-memory-rollback: dependency check failed.

This plugin is an add-on to opencode-semantic-memory (PyPI) and needs a Python
environment where both packages are importable:
  - opencode-semantic-memory (installed and running)
  - opencode-semantic-memory-rollback (the add-on's Python part)

Install the add-on Python package from the repository root:
  python -m pip install .

If you use a non-default Python, point the plugin to it:
  set OPENCODE_MEMORY_ROLLBACK_PYTHON=/path/to/python   (Linux/macOS)
  set OPENCODE_MEMORY_ROLLBACK_PYTHON=C:\\path\\to\\python.exe   (Windows)
or pass the "python" plugin option in opencode.jsonc.

To skip this check while developing without the product installed, run
npm install with --ignore-scripts.
`);
process.exit(1);
