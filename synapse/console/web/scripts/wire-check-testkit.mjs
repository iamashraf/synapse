// Temp-folder helpers for wireCheck.test.ts (the test layer has no Node types, so the fs calls live here).
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

export function makeFolder(files) {
  const dir = mkdtempSync(join(tmpdir(), 'wire-check-'));
  for (const [name, body] of Object.entries(files)) writeFileSync(join(dir, name), JSON.stringify(body));
  return dir;
}

export const removeFolder = (dir) => {
  rmSync(dir, { recursive: true });
};
