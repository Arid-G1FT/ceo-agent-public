import { realpathSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

/** @type {string} */
export const webRoot = realpathSync(fileURLToPath(new URL('.', import.meta.url)));

// Vitest workers resolve entry files against cwd as well as the configured root.
if (realpathSync(process.cwd()) === webRoot && process.cwd() !== webRoot) process.chdir(webRoot);
