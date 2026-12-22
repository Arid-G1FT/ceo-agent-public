import { defineConfig } from 'vitest/config';
import { webRoot } from './config-root.mjs';

export default defineConfig({
  root: webRoot,
  test: { include: ['src/**/*.test.ts', 'src/**/*.test.tsx'], css: { include: [/personal\.css/] } },
});
