import assert from 'node:assert/strict';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const {
  resolvePythonEnvironment,
  checkPortAvailable,
} = require('./start-backend.js');

test('resolvePythonEnvironment detects incomplete .venv directory without python.exe', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'kshetra-venv-incomplete-'));
  try {
    fs.mkdirSync(path.join(tmp, '.venv'), { recursive: true });
    const res = resolvePythonEnvironment(tmp, 'win32');
    assert.equal(res.ok, false);
    assert.equal(res.source, 'venv-incomplete');
    assert.equal(res.recoveryCommand, 'npm run setup:backend');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('resolvePythonEnvironment validates healthy workspace .venv', () => {
  const root = path.resolve(import.meta.dirname, '..');
  const res = resolvePythonEnvironment(root, process.platform);
  assert.equal(res.ok, true);
  assert.equal(res.source, 'venv');
  assert.ok(res.pythonPath.toLowerCase().includes('.venv'));
});

test('checkPortAvailable detects bound port conflict cleanly', async () => {
  const server = net.createServer();
  await new Promise((resolve) => server.listen({ host: '127.0.0.1', port: 0 }, resolve));
  const addr = server.address();
  try {
    const busy = await checkPortAvailable('127.0.0.1', addr.port);
    assert.equal(busy.available, false);
    assert.equal(busy.code, 'EADDRINUSE');
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
  const free = await checkPortAvailable('127.0.0.1', addr.port);
  assert.equal(free.available, true);
});
