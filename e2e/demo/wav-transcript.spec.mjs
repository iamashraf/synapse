// Reads the masked transcript (as the API returns it) of each call made by wav_caller.py, as supervisor. Needs result.json with call_id.
import { test as base } from '@playwright/test';
import { CONSOLE, ARTIFACTS, signIn } from './lib.mjs';
import { readdirSync, readFileSync, writeFileSync, existsSync } from 'node:fs';

const DIR = `${ARTIFACTS}/${process.env.WAV_DIR ?? 'WAV-caller'}`;
base('WAV-transcript supervisor reads wav_caller calls', async ({ browser }) => {
  const context = await browser.newContext();
  await signIn(context, 'supervisor');
  for (const d of readdirSync(DIR)) {
    const rf = `${DIR}/${d}/result.json`;
    if (!existsSync(rf)) continue;
    const id = JSON.parse(readFileSync(rf, 'utf8')).call_id;
    if (!id) continue;
    const out = {};
    for (const p of [`/api/calls/${id}`, `/api/reviews/${id}`]) {
      const r = await context.request.get(`${CONSOLE}${p}`);
      out[p.split('/')[2]] = { status: r.status(), body: r.status() === 200 ? await r.json() : null };
    }
    writeFileSync(`${DIR}/${d}/transcript.json`, JSON.stringify(out, null, 1));
  }
});
