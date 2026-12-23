/**
 * Root entrypoint shim for OpenCode V2 plugin loaders before 2.2.
 *
 * V2 before 2.2 resolves a directory plugin from a root-level index.js and
 * ignores package.json exports; V2 2.2+ resolves package.json exports["."].
 * Both point at the compiled plugin in dist/index.js.
 */
export { default } from './dist/index.js';
