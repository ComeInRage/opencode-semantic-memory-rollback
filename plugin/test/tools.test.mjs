import test from 'node:test';
import assert from 'node:assert/strict';
import { isMemoryWriteTool, leaseForTool, memoryToolName } from '../dist/tools.js';

test('direct memory tools are recognised', () => {
  assert.equal(memoryToolName('memory_remember', {}), 'remember');
  assert.equal(memoryToolName('memory.remember', {}), 'remember');
  assert.equal(isMemoryWriteTool('memory_remember', {}), true);
  assert.equal(isMemoryWriteTool('memory.remember', {}), true);
  assert.equal(isMemoryWriteTool('memory_edit_memory', {}), true);
  assert.equal(isMemoryWriteTool('memory_archive_memory', {}), true);
  assert.equal(isMemoryWriteTool('memory_workflow', {}), true);
  assert.equal(isMemoryWriteTool('memory_bg_refresh', {}), true);
});

test('read tools are not write tools', () => {
  assert.equal(isMemoryWriteTool('memory_search', {}), false);
  assert.equal(isMemoryWriteTool('memory_get_context', {}), false);
  assert.equal(isMemoryWriteTool('memory_get_boot_context', {}), false);
  assert.equal(isMemoryWriteTool('read', {}), false);
  assert.equal(isMemoryWriteTool('memory_', {}), false);
});

test('lazy-mcp wrapper is recognised for the memory server only', () => {
  const wrap = (command_name, server = 'memory') => ({
    server,
    command_name,
    parameters: {},
  });
  assert.equal(isMemoryWriteTool('invoke_command', wrap('remember')), true);
  assert.equal(isMemoryWriteTool('lazy-mcp_invoke_command', wrap('archive_memory')), true);
  assert.equal(isMemoryWriteTool('invoke_command', wrap('remember', 'other')), false);
  assert.equal(isMemoryWriteTool('invoke_command', wrap('search')), false);
  assert.equal(isMemoryWriteTool('invoke_command', { server: 'memory' }), false);
});

test('lease is longer for workflow and background tools', () => {
  assert.equal(leaseForTool('memory_remember', {}), 60_000);
  assert.equal(leaseForTool('memory_workflow', {}), 900_000);
  assert.equal(leaseForTool('memory_bg_refresh', {}), 900_000);
  assert.equal(
    leaseForTool('invoke_command', { server: 'memory', command_name: 'workflow' }),
    900_000,
  );
});

test('env override replaces the write tool list', () => {
  const prev = process.env.OPENCODE_MEMORY_ROLLBACK_WRITE_TOOLS;
  process.env.OPENCODE_MEMORY_ROLLBACK_WRITE_TOOLS = 'remember,archive_memory';
  try {
    assert.equal(isMemoryWriteTool('memory_remember', {}), true);
    assert.equal(isMemoryWriteTool('memory_recall', {}), false);
  } finally {
    if (prev === undefined) delete process.env.OPENCODE_MEMORY_ROLLBACK_WRITE_TOOLS;
    else process.env.OPENCODE_MEMORY_ROLLBACK_WRITE_TOOLS = prev;
  }
});
