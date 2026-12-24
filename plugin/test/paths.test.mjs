import test from 'node:test';
import assert from 'node:assert/strict';
import { join } from 'node:path';
import { dataDir, installDir, pythonPath, shareDir, stateDir, stateRoot } from '../dist/paths.js';

function withEnv(overrides, fn) {
  const saved = {};
  const keys = [
    'GSM_ROLLBACK_SHARE_DIR',
    'GSM_ROLLBACK_STATE_DIR',
    'GSM_ROLLBACK_DATA_DIR',
    'GSM_ROLLBACK_PYTHON',
  ];
  for (const key of keys) {
    saved[key] = process.env[key];
    if (overrides[key] === undefined) delete process.env[key];
    else process.env[key] = overrides[key];
  }
  try {
    fn();
  } finally {
    for (const key of keys) {
      if (saved[key] === undefined) delete process.env[key];
      else process.env[key] = saved[key];
    }
  }
}

function expectedPython(install) {
  const venv = join(install, '.venv');
  return process.platform === 'win32'
    ? join(venv, 'Scripts', 'python.exe')
    : join(venv, 'bin', 'python');
}

test('share dir defaults to ~/.local/share and derives data/install/python', () => {
  withEnv({}, () => {
    const share = shareDir();
    assert.ok(share.endsWith(join('.local', 'share')));
    assert.equal(dataDir(), join(share, 'opencode-memory'));
    assert.equal(installDir(), join(share, 'opencode-memory-install'));
    assert.equal(pythonPath(), expectedPython(installDir()));
    assert.ok(stateRoot().endsWith(join('.local', 'state')));
    assert.equal(stateDir(), join(stateRoot(), 'opencode-memory'));
  });
});

test('GSM_ROLLBACK_STATE_DIR moves the state directory under its opencode-memory subdir', () => {
  const root = join('/var', 'state');
  withEnv({ GSM_ROLLBACK_STATE_DIR: root }, () => {
    assert.equal(stateRoot(), root);
    assert.equal(stateDir(), join(root, 'opencode-memory'));
  });
});

test('GSM_ROLLBACK_SHARE_DIR derives data dir, install dir and interpreter', () => {
  const share = join('/srv', 'share');
  withEnv({ GSM_ROLLBACK_SHARE_DIR: share }, () => {
    assert.equal(shareDir(), share);
    assert.equal(dataDir(), join(share, 'opencode-memory'));
    assert.equal(installDir(), join(share, 'opencode-memory-install'));
    assert.equal(pythonPath(), expectedPython(join(share, 'opencode-memory-install')));
  });
});

test('GSM_ROLLBACK_DATA_DIR and GSM_ROLLBACK_PYTHON override independently', () => {
  const share = join('/srv', 'share');
  const data = join('/data', 'memory');
  withEnv(
    {
      GSM_ROLLBACK_SHARE_DIR: share,
      GSM_ROLLBACK_DATA_DIR: data,
      GSM_ROLLBACK_PYTHON: '/opt/py/bin/python3',
    },
    () => {
      assert.equal(dataDir(), data);
      assert.equal(shareDir(), share);
      assert.equal(installDir(), join(share, 'opencode-memory-install'));
      assert.equal(pythonPath(), '/opt/py/bin/python3');
    },
  );
});
