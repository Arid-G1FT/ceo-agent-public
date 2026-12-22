import { spawn } from 'node:child_process';
import { realpathSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = realpathSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..'));
const web = path.join(root, 'apps', 'web');
const ownerReturn = process.argv.slice(2).includes('--owner-return')
const args = process.argv.slice(2).filter(arg => arg !== '--owner-return');
const portIndex = args.indexOf('--port');
const port = portIndex >= 0 ? args[portIndex + 1] : args.find((arg) => arg.startsWith('--port='))?.split('=')[1] || '7100';
const hostIndex = args.indexOf('--host');
const host = hostIndex >= 0 ? args[hostIndex + 1] : args.find((arg) => arg.startsWith('--host='))?.split('=')[1] || '127.0.0.1';
if (!['127.0.0.1', 'localhost'].includes(host)) throw new Error('CEO Agent V1 only binds to 127.0.0.1');

const python = path.join(root, '.venv', 'Scripts', 'python.exe');
const backend = spawn(python, ['-m', 'uvicorn', 'services.control_plane.main:app', '--host', '127.0.0.1', '--port', '8000'], {
  cwd: root, env: { ...process.env, PYTHONUNBUFFERED: '1',
    ...(ownerReturn ? { CEO_AGENT_OWNER_RETURN_RECEIPTS: '1' } : {}) }, stdio: 'inherit',
});
const frontend = spawn(process.execPath, [path.join(web, 'node_modules', 'vite', 'bin', 'vite.js'), '--config', path.join(web, 'vite.config.ts'), '--host', host, '--port', String(port), '--strictPort'], {
  cwd: web, env: process.env, stdio: 'inherit',
});

let stopping = false;
function stop(code = 0) {
  if (stopping) return;
  stopping = true;
  backend.kill();
  frontend.kill();
  setTimeout(() => process.exit(code), 200);
}
process.on('SIGINT', () => stop());
process.on('SIGTERM', () => stop());
backend.on('exit', (code) => { if (!stopping) stop(code || 1); });
frontend.on('exit', (code) => { if (!stopping) stop(code || 1); });
