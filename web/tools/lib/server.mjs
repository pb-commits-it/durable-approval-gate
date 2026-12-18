// Starts the server under test for one tool run and stops it after, on loopback only, with a fresh state directory.
//   real: python -m approval_gate.serve (the coordinator, the real supervisor; on macOS worker controls are refused)
//   dev:  web/tools/dev_backend.py (the same API with the in-process stand-in; every page says so)
// A fresh state directory per run also gives the run a fresh session-mint budget (10 per address per hour).
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';

const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), '../../..');

function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.once('error', reject);
    s.listen(0, '127.0.0.1', () => {
      const { port } = s.address();
      s.close(() => resolve(port));
    });
  });
}

export async function startServer(backend = 'real', { dist = path.join(ROOT, 'web/dist') } = {}) {
  if (!['real', 'dev'].includes(backend)) throw new Error(`unknown backend ${backend}`);
  if (!fs.existsSync(path.join(dist, 'index.html'))) throw new Error(`no build at ${dist}; run npm run build`);
  const port = await freePort();
  const state = fs.mkdtempSync(path.join(os.tmpdir(), `p07-console-${backend}-`));
  const origin = `http://localhost:${port}`;
  const common = ['--listen', `127.0.0.1:${port}`, '--origin', origin, '--web-dir', dist, '--state-dir', state, '--localhost-cookie-without-secure'];
  const args =
    backend === 'real'
      ? ['run', '--locked', 'python', '-m', 'approval_gate.serve', ...common]
      : ['run', '--locked', 'python', 'web/tools/dev_backend.py', ...common];
  const log = [];
  const child = spawn('uv', args, { cwd: ROOT, stdio: ['ignore', 'pipe', 'pipe'] });
  child.stdout.on('data', (d) => log.push(String(d)));
  child.stderr.on('data', (d) => log.push(String(d)));
  const stop = async () => {
    if (child.exitCode == null) {
      child.kill('SIGTERM');
      await new Promise((r) => {
        const t = setTimeout(() => (child.kill('SIGKILL'), r()), 5000);
        child.once('exit', () => (clearTimeout(t), r()));
      });
    }
    fs.rmSync(state, { recursive: true, force: true });
  };
  for (let i = 0; i < 100; i++) {
    if (child.exitCode != null) break;
    try {
      const r = await fetch(`${origin}/support/durable-approval-gate/seed/v1/initial.json`);
      if (r.ok) return { base: origin, backend, stop, log };
    } catch {
      /* not up yet */
    }
    await new Promise((r) => setTimeout(r, 200));
  }
  await stop();
  throw new Error(`the ${backend} backend did not start:\n${log.join('')}`);
}

/** Uses --base if given (a server someone else runs), else starts one for --backend (default real) on --dist (web/dist). */
export async function serverFor(f) {
  if (f.base) return { base: String(f.base).replace(/\/$/, ''), backend: f.backend ?? 'given', stop: async () => {}, log: [] };
  return startServer(f.backend ?? 'real', f.dist ? { dist: path.resolve(String(f.dist)) } : {});
}
