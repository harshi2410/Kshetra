const { spawnSync } = require('child_process');
const fs = require('fs');
const path = require('path');
const { getVenvPythonPath, checkPythonModules } = require('./start-backend');

const ROOT_DIR = path.resolve(__dirname, '..');
const REQUIREMENTS_FILE = path.join(ROOT_DIR, 'backend', 'requirements.txt');

function findBootstrapPython() {
  const candidates = process.platform === 'win32' ? ['python', 'py'] : ['python3', 'python'];
  for (const cmd of candidates) {
    const res = spawnSync(cmd, ['--version'], { cwd: ROOT_DIR, encoding: 'utf8', windowsHide: true });
    if (res.status === 0) {
      return cmd;
    }
  }
  return null;
}

function runStep(cmd, args, label) {
  console.log(`[SETUP] ${label}...`);
  const res = spawnSync(cmd, args, { cwd: ROOT_DIR, stdio: 'inherit' });
  if (res.status !== 0) {
    console.error(`[SETUP] Failed during "${label}" (exit code ${res.status ?? 1}).`);
    process.exit(res.status || 1);
  }
}

function main() {
  if (!fs.existsSync(REQUIREMENTS_FILE)) {
    console.error(`[SETUP] Cannot find requirements file at: ${REQUIREMENTS_FILE}`);
    process.exit(1);
  }

  const { venvDir, pythonPath } = getVenvPythonPath(ROOT_DIR, process.platform);

  if (!fs.existsSync(pythonPath)) {
    const sysPy = findBootstrapPython();
    if (!sysPy) {
      console.error('[SETUP] No system Python found on PATH. Install Python 3.11+ and retry.');
      process.exit(1);
    }
    console.log(`[SETUP] Creating virtual environment at "${venvDir}" using ${sysPy}...`);
    runStep(sysPy, ['-m', 'venv', venvDir], 'Create .venv');
  } else {
    console.log(`[SETUP] Using existing virtual environment: ${pythonPath}`);
  }

  runStep(pythonPath, ['-m', 'pip', 'install', '--upgrade', 'pip'], 'Upgrade pip');
  runStep(pythonPath, ['-m', 'pip', 'install', '-r', REQUIREMENTS_FILE], 'Install backend/requirements.txt');

  const verify = checkPythonModules(pythonPath);
  if (!verify.ok) {
    console.error(`[SETUP] Verification failed; missing packages: ${verify.missing.join(', ')}`);
    process.exit(1);
  }

  // Non-fatal check for optional system Tesseract OCR binary
  const tessCheck = spawnSync('tesseract', ['--version'], { windowsHide: true, encoding: 'utf8' });
  if (tessCheck.status !== 0) {
    console.warn(
      '[SETUP] Note: Tesseract OCR binary was not found on PATH. Vector PDF text extraction and OpenCV geometry extraction work out-of-the-box; install Tesseract OCR if you need scanned raster OCR.'
    );
  }

  console.log('[SETUP] Backend environment is ready! Start the app with: npm run dev');
}

main();
