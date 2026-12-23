/**
 * Small append-only logger with 1 MB rotation, writing to the state dir.
 */
import { appendFileSync, existsSync, mkdirSync, statSync, writeFileSync } from 'node:fs';
import { dirname } from 'node:path';

export const MAX_LOG_BYTES = 1 << 20;

export type Logger = (msg: string) => void;

export function createLogger(file: string): Logger {
  return (msg: string) => {
    try {
      mkdirSync(dirname(file), { recursive: true });
      if (existsSync(file) && statSync(file).size > MAX_LOG_BYTES) {
        writeFileSync(file, '');
      }
      appendFileSync(file, `${new Date().toISOString()} ${msg}\n`);
    } catch {
      /* logging must never break a hook */
    }
  };
}
