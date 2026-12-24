/**
 * Recognising memory-writing tool calls.
 *
 * MCP memory tools reach the plugin hook either directly (`memory_remember`,
 * `memory.remember`, ...) or through the lazy-mcp wrapper (`invoke_command`
 * with `{ server: 'memory', command_name: 'remember', parameters }`).
 * Code Mode scripts are not parsed: the host runs the hook for each MCP call
 * inside the script with the real tool name and sessionID.
 */

/** Tool names without the `memory_` / `memory.` prefix that may write memories. */
export const DEFAULT_WRITE_TOOLS: ReadonlySet<string> = new Set([
  // plan list
  'remember',
  'edit_memory',
  'archive_memory',
  'delete_memory',
  'bulk_archive',
  'consolidate_memory',
  'create_link',
  'extract_concepts',
  'import_memories',
  'initialize_workspace',
  'recall',
  'log_session',
  'set_reminder',
  'clear_reminder',
  'advance_reminder',
  'set_review_interval',
  'workflow',
  'subconscious_observe',
  // further tools of opencode-semantic-memory v0.71.0 that can touch memories
  'ingest_file',
  'enrich_entity',
  'resolve_blocker',
  'unresolve_blocker',
  'mark_feedback_addressed',
  'dismiss_concern',
  'bootstrap_memory',
  'session_wrap_up',
  'session_start',
]);

const INVOKE_SUFFIXES = ['invoke_command'];

function isObject(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === 'object' && !Array.isArray(v);
}

function isInvokeCommand(tool: string): boolean {
  return INVOKE_SUFFIXES.some((s) => tool === s || tool.endsWith(`_${s}`) || tool.endsWith(`.${s}`));
}

function envWriteTools(): ReadonlySet<string> | null {
  const raw = process.env.OPENCODE_MEMORY_ROLLBACK_WRITE_TOOLS;
  if (!raw) return null;
  const names = raw
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  return names.length > 0 ? new Set(names) : null;
}

/**
 * Return the memory tool name without the server prefix, or null when the
 * call is not a memory tool at all.
 */
export function memoryToolName(tool: string, input: unknown): string | null {
  if (typeof tool !== 'string' || !tool) return null;
  if (isInvokeCommand(tool)) {
    if (!isObject(input)) return null;
    if (input.server !== 'memory') return null;
    const cmd = input.command_name;
    return typeof cmd === 'string' && cmd ? cmd : null;
  }
  if (tool.startsWith('memory_')) return tool.slice('memory_'.length);
  if (tool.startsWith('memory.')) return tool.slice('memory.'.length);
  // Unprefixed forms only for names that cannot belong to another server.
  if (tool === 'workflow' || tool === 'subconscious_observe' || tool.startsWith('bg_')) {
    return tool;
  }
  return null;
}

export function isMemoryWriteTool(tool: string, input: unknown): boolean {
  const name = memoryToolName(tool, input);
  if (!name) return false;
  const extra = envWriteTools();
  if (extra) return extra.has(name);
  return name.startsWith('bg_') || DEFAULT_WRITE_TOOLS.has(name);
}

/** Lease duration for the session mark: long-running tools keep it longer. */
export function leaseForTool(tool: string, input: unknown): number {
  const name = memoryToolName(tool, input) ?? '';
  if (name === 'workflow' || name.startsWith('bg_')) return 900_000;
  return 60_000;
}
