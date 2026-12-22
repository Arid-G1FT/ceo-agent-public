import path from 'node:path';
import { build } from 'vite';
import react from '@vitejs/plugin-react';
import { webRoot } from './config-root.mjs';

const output = process.argv[2];
if (!output || !path.isAbsolute(output)) throw new Error('Expected absolute release output path');
await build({
  root: webRoot,
  configFile: false,
  envFile: false,
  base: '/dashboard/',
  publicDir: false,
  plugins: [react()],
  build: {
    outDir: output,
    emptyOutDir: false,
    sourcemap: false,
    rollupOptions: { input: path.join(webRoot, 'cloud-dashboard.html') },
  },
});
