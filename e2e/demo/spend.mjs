// Books a demo's model spend in the ledger before the take, through spend_gate.py's CLI. Fail-closed: any refusal throws.
import { spawnSync } from 'node:child_process';
import { homedir } from 'node:os';
import { fileURLToPath } from 'node:url';

export function bookSpend(label, est) {
  const ledger = process.env.DEMO_SPEND_LEDGER || `${homedir()}/notes/synapse/sdd/reports/demo-spend.md`;
  const r = spawnSync('python3', [fileURLToPath(new URL('./spend_gate.py', import.meta.url)), 'reserve', '--label', label, '--live', '--est', String(est), '--ledger', ledger],
    { cwd: fileURLToPath(new URL('..', import.meta.url)), env: { ...process.env, DEMO_LLM_OK: '1' }, encoding: 'utf8', timeout: 30000 });
  if (r.status !== 0) throw new Error(`refused: spend not booked (${ledger}): ${r.stderr || r.error?.message}`);
}
