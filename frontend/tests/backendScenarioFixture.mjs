// Produce bytes from the real authenticated backend route and controlled registered baseline.
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

export function backendScenarioResponse() {
  const temp = mkdtempSync(path.join(tmpdir(), 'member5-contract-'));
  const file = path.join(temp, 'response.json');
  try {
    const backend = path.resolve(process.cwd(), '../backend');
    const venvPython = path.join(backend, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
    const python = process.env.MEMBER5_TEST_PYTHON || (existsSync(venvPython) ? venvPython : 'python');
    execFileSync(python,
      ['-m', 'pytest', 'tests/test_receipt_verification.py', '-q', '-p', 'no:cacheprovider',
       '-k', 'test_export_registered_scenarios_for_frontend'],
      { cwd: backend, env: { ...process.env, MEMBER5_SCENARIO_RESPONSE_FILE: file }, timeout: 60000 });
    return readFileSync(file, 'utf8');
  } finally { rmSync(temp, { recursive: true, force: true }); }
}
