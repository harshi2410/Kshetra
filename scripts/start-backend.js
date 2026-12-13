const { spawn, spawnSync } = require('child_process');
const fs = require('fs');
const net = require('net');
const path = require('path');

const ROOT_DIR = path.resolve(__dirname, '..');
const BACKEND_HOST = process.env.BACKEND_HOST || '127.0.0.1';
const BACKEND_PORT = Number(process.env.BACKEND_PORT || 8000);

const REQUIRED_MODULES = [
  { importName: 'fastapi', pkgName: 'fastapi' },
  { importName: 'uvicorn', pkgName: 'uvicorn[standard]' },
  { importName: 'pydantic', pkgName: 'pydantic' },
  { importName: 'pydantic_settings', pkgName: 'pydantic-settings' },
  { importName: 'sqlalchemy', pkgName: 'sqlalchemy' },
  { importName: 'shapely', pkgName: 'shapely' },
  { importName: 'cv2', pkgName: 'opencv-python-headless' },
  { importName: 'fitz', pkgName: 'pymupdf' },
  { importName: 'pytesseract', pkgName: 'pytesseract' },
  { importName: 'multipart', pkgName: 'python-multipart' },
  { importName: 'langgraph', pkgName: 'langgraph' },
  { importName: 'langchain_core', pkgName: 'langchain-core' },
  { importName: 'langchain_openai', pkgName: 'langchain-openai' },
];

function getVenvPythonPath(rootDir = ROOT_DIR, platform = process.platform) {
  const venvDir = path.join(rootDir, '.venv');
  const pythonPath =
    platform === 'win32'
      ? path.join(venvDir, 'Scripts', 'python.exe')
      : path.join(venvDir, 'bin', 'python');
  return { venvDir, pythonPath };
}

function checkPythonModules(pythonExec, modules = REQUIRED_MODULES) {
  const checkCode = [
    'import importlib.util, json, sys',
    `mods = ${JSON.stringify(modules.map((m) => m.importName))}`,
    'missing = [m for m in mods if importlib.util.find_spec(m) is None]',
    'print(json.dumps({"executable": sys.executable, "missing": missing}))',
  ].join('; ');

  const res = spawnSync(pythonExec, ['-c', checkCode], {
    cwd: ROOT_DIR,
    encoding: 'utf8',
    windowsHide: true,
    timeout: 15000,
  });

  if (res.error) {
    return { ok: false, error: res.error.message, missing: modules.map((m) => m.pkgName) };
  }
  if (res.status !== 0) {
    return {
      ok: false,
      error: (res.stderr || res.stdout || `Exited with code ${res.status}`).trim(),
      missing: modules.map((m) => m.pkgName),
    };
  }

  try {
    const parsed = JSON.parse((res.stdout || '').trim().split('\n').pop() || '{}');
    const missingImports = Array.isArray(parsed.missing) ? parsed.missing : [];
    const missingPkgs = missingImports.map((imp) => {
      const found = modules.find((m) => m.importName === imp);
      return found ? found.pkgName : imp;
    });
    return {
      ok: missingPkgs.length === 0,
      executable: parsed.executable || pythonExec,
      missing: missingPkgs,
      error: null,
    };
  } catch (err) {
    return {
      ok: false,
      error: `Failed to parse Python preflight output: ${err.message}`,
      missing: modules.map((m) => m.pkgName),
    };
  }
}

function resolvePythonEnvironment(rootDir = ROOT_DIR, platform = process.platform) {
  const { venvDir, pythonPath } = getVenvPythonPath(rootDir, platform);
  const venvExists = fs.existsSync(venvDir);

  if (venvExists) {
    if (!fs.existsSync(pythonPath)) {
      return {
        ok: false,
        source: 'venv-incomplete',
        pythonPath,
        reason: `Virtual environment directory '.venv' exists at "${venvDir}", but Python executable "${pythonPath}" is missing.`,
        recoveryCommand: 'npm run setup:backend',
      };
    }

    const modCheck = checkPythonModules(pythonPath);
    if (!modCheck.ok) {
      return {
        ok: false,
        source: 'venv-missing-deps',
        pythonPath,
        missing: modCheck.missing,
        reason:
          modCheck.error ||
          `Selected '.venv' Python (${pythonPath}) is missing required backend packages: ${modCheck.missing.join(', ')}`,
        recoveryCommand: 'npm run setup:backend',
      };
    }

    return {
      ok: true,
      source: 'venv',
      pythonPath: modCheck.executable || pythonPath,
    };
  }

  // No .venv directory: check system Python transparently
  const candidates = platform === 'win32' ? ['python', 'py'] : ['python3', 'python'];
  for (const cmd of candidates) {
    const modCheck = checkPythonModules(cmd);
    if (modCheck.ok) {
      return {
        ok: true,
        source: 'system',
        pythonPath: cmd,
        resolvedExecutable: modCheck.executable,
      };
    }
  }

  return {
    ok: false,
    source: 'no-valid-python',
    pythonPath: null,
    reason:
      'No .venv directory found and system Python is either unavailable or missing required backend packages.',
    recoveryCommand: 'npm run setup:backend',
  };
}

function checkPortAvailable(host, port) {
  return new Promise((resolve) => {
    const server = net.createServer();
    server.unref();
    server.on('error', (err) => {
      resolve({ available: false, code: err.code, message: err.message });
    });
    server.listen({ host, port }, () => {
      server.close(() => resolve({ available: true }));
    });
  });
}

function terminateChildTree(child) {
  if (!child || child.killed || child.exitCode !== null) return;
  try {
    child.kill('SIGTERM');
  } catch {
    // ignore
  }
  if (process.platform === 'win32' && child.pid) {
    setTimeout(() => {
      if (child.exitCode === null) {
        spawnSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], {
          windowsHide: true,
          stdio: 'ignore',
        });
      }
    }, 1200);
  }
}

async function main() {
  const isCheckOnly = process.argv.includes('--check');

  const envPath = path.join(ROOT_DIR, '.env');
  if (!fs.existsSync(envPath)) {
    console.warn(
      '[BACKEND] Warning: Root .env file not found. Copy .env.example to .env if custom settings are needed.'
    );
  }

  const pyEnv = resolvePythonEnvironment();
  if (!pyEnv.ok) {
    console.error('\n[BACKEND] Startup aborted: Python environment check failed.');
    console.error(`[BACKEND] Reason: ${pyEnv.reason}`);
    if (pyEnv.missing && pyEnv.missing.length > 0) {
      console.error(`[BACKEND] Missing packages: ${pyEnv.missing.join(', ')}`);
    }
    console.error('[BACKEND] To initialize/repair the backend environment, run in PowerShell:');
    console.error(`          ${pyEnv.recoveryCommand}`);
    console.error('          (or: .\\.venv\\Scripts\\python.exe -m pip install -r backend\\requirements.txt)\n');
    process.exit(1);
  }

  if (pyEnv.source === 'system') {
    console.warn(
      `[BACKEND] No .venv found; using system Python (${pyEnv.resolvedExecutable || pyEnv.pythonPath}).`
    );
  } else {
    console.log(`[BACKEND] Using virtual environment Python: ${pyEnv.pythonPath}`);
  }

  const portStatus = await checkPortAvailable(BACKEND_HOST, BACKEND_PORT);
  if (!portStatus.available) {
    console.error(`\n[BACKEND] Startup aborted: http://${BACKEND_HOST}:${BACKEND_PORT} is already in use (${portStatus.code || portStatus.message}).`);
    if (process.platform === 'win32') {
      console.error(`[BACKEND] Check the occupying process in PowerShell: Get-NetTCPConnection -LocalPort ${BACKEND_PORT}`);
    }
    console.error('[BACKEND] Stop the existing process or set BACKEND_PORT before running npm run dev.\n');
    process.exit(1);
  }

  if (isCheckOnly) {
    console.log(`[BACKEND] Preflight OK (${pyEnv.pythonPath}, port ${BACKEND_PORT} available).`);
    process.exit(0);
  }

  const args = [
    '-m',
    'uvicorn',
    'app.main:app',
    '--app-dir',
    'backend',
    '--host',
    BACKEND_HOST,
    '--port',
    String(BACKEND_PORT),
    '--reload',
  ];

  console.log(`[BACKEND] Starting FastAPI on http://${BACKEND_HOST}:${BACKEND_PORT} ...`);
  const child = spawn(pyEnv.pythonPath, args, {
    stdio: 'inherit',
    cwd: ROOT_DIR,
    windowsHide: false,
  });

  const handleSignal = (signal) => {
    console.log(`\n[BACKEND] Received ${signal}, stopping Uvicorn...`);
    terminateChildTree(child);
  };

  process.on('SIGINT', () => handleSignal('SIGINT'));
  process.on('SIGTERM', () => handleSignal('SIGTERM'));

  child.on('error', (err) => {
    console.error(`[BACKEND] Failed to launch backend process: ${err.message}`);
    process.exit(1);
  });

  child.on('close', (code, signal) => {
    if (code && code !== 0) {
      console.error(`[BACKEND] Uvicorn exited with code ${code}${signal ? ` (signal ${signal})` : ''}.`);
    }
    process.exit(code ?? 0);
  });
}

if (require.main === module) {
  main();
}

module.exports = {
  REQUIRED_MODULES,
  getVenvPythonPath,
  checkPythonModules,
  resolvePythonEnvironment,
  checkPortAvailable,
};
