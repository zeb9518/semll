import { existsSync } from 'node:fs';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = fileURLToPath(new URL('../', import.meta.url));
const envFile = path.join(root, '.env');
if (existsSync(envFile)) process.loadEnvFile(envFile);

const localUv = path.join(root, '.tools/bootstrap/bin/uv');
const uv = process.env.UV_BIN || (existsSync(localUv) ? localUv : 'uv');
const args = process.argv.slice(2);
if (!args.length) throw new Error('Usage: node scripts/backend.mjs <uv arguments>');

const child = spawn(uv, args, {
  cwd: path.join(root, 'services/backend'),
  stdio: 'inherit',
  env: process.env,
});
child.on('error', (error) => {
  console.error(`Cannot start uv: ${error.message}. Install uv or set UV_BIN.`);
  process.exitCode = 1;
});
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => child.kill(signal));
}
child.on('exit', (code, signal) => {
  process.exitCode = code ?? (signal ? 1 : 0);
});
