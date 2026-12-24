#!/usr/bin/env node
/**
 * npm postinstall dependency check.
 *
 * opencode-semantic-memory is a PyPI package, not an npm package, and the
 * add-on depends on it (never the other way around). This script checks that
 * the Python interpreter available on PATH can import opencode_memory and
 * fails npm install with actionable instructions when it cannot. Nothing is
 * installed automatically.
 */
import { spawnSync } from 'node:child_process';

function candidates() {
  const list = [];
  const add = (c) => {
    if (c && !list.includes(c)) list.push(c);
  };
  if (process.platform !== 'win32') add('python3');
  add('python');
  return list;
}

const PROBE = [
  'import importlib.metadata as m, opencode_memory, sys',
  'print(sys.executable)',
  'print(m.version("opencode-semantic-memory"))',
].join('\n');

for (const command of candidates()) {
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
}

console.error(`
opencode-semantic-memory-rollback: dependency check failed.

This plugin is an add-on to opencode-semantic-memory and requires it to be
installed and configured already. No Python interpreter with
opencode-semantic-memory was found on PATH (checked: python3, python).

Install opencode-semantic-memory first, for example:
  python -m pip install opencode-semantic-memory
or use the product's install script.

If opencode-semantic-memory is installed in a virtual environment, activate
that virtualenv (or put its python first on PATH) before running npm install
and before launching OpenCode.

To skip this check while developing without the product installed, run
npm install with --ignore-scripts.
`);
process.exit(1);
