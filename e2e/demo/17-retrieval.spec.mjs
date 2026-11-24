// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 17: an admin changes how the General help knowledge agent searches (top-k), sees a bad value refused, then restores the original.
// Writes the live retrieval settings file (the knowledge service re-reads it, no restart). The original is read at run time, logged to writes.json, and restored in the page and again in finally.
// Run (from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/17-retrieval.spec.mjs   (offline: DEMO_FIXTURES=1, demos/narration-kit.md)
import { writeFileSync } from 'node:fs';
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { pause } from './ui.mjs';

const ID = '17-retrieval';
const SCOPE = 'General help'; // scope general_help

test(`${ID} change a retrieval setting and restore it`, async ({ kase }) => {
  test.setTimeout(5 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this changes live retrieval settings (restored at the end). Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  const writes = [];
  const logWrite = (what, extra = {}) => { writes.push({ at: new Date().toISOString(), what, ...extra }); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };
  let hdr = null, original = null, dirty = false;
  try {
    const csrf = await signIn(context, 'admin');
    if (!FIXTURES) {
      hdr = { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin };
      const r = await context.request.get(`${CONSOLE}/api/retrieval/settings`);
      expect(r.status(), 'read the settings').toBe(200);
      original = (await r.json()).items.find((i) => i.scope === 'general_help').settings; // numbers and flags only, no secrets
      logWrite('original general_help settings (restore these by hand if the take dies)', { settings: original });
    }
    await page.goto(`${CONSOLE}/policies`);
    await useRole(page, 'admin');
    const panel = page.getByRole('region', { name: SCOPE });
    const topK = panel.getByRole('textbox', { name: /Passages per answer/ });
    const save = panel.getByRole('button', { name: `Save settings for ${SCOPE}` });
    await expect(topK).toBeVisible({ timeout: 30000 });
    const was = await topK.inputValue(); // read the live value at run time
    const next = was === '3' ? '4' : '3';
    await n.marker();

    await n.say('intro');
    await n.say('scopes');
    await expect(page.getByRole('region', { name: 'Products and loans' })).toBeVisible();

    const speakChange = await n.say('change', { wait: false });
    await topK.fill(next);
    await pause(page, 600);
    logWrite(`save top_k ${was} -> ${next} for general_help`);
    dirty = true;
    await save.click();
    await expect(page.getByText(`${SCOPE} settings saved.`)).toBeVisible({ timeout: 15000 });
    await expect(topK).toHaveValue(next);
    await speakChange.done();

    const speakBad = await n.say('bad', { wait: false });
    await topK.fill('9');
    await pause(page, 600);
    await save.click();
    await expect(panel.getByText('Passages per answer must be a whole number from 1 to 6.')).toBeVisible();
    await speakBad.done();

    await page.reload();
    await useRole(page, 'admin'); // fixtures forget the role on reload; live: no-op
    if (!FIXTURES) await expect(topK).toHaveValue(next, { timeout: 30000 }); // the refused 9 was never saved (fixtures answer in memory, a reload forgets the save)
    else await expect(topK).toBeVisible({ timeout: 30000 });
    await n.say('reload');

    const speakLocked = await n.say('locked', { wait: false });
    const loans = page.getByRole('region', { name: 'Products and loans' });
    await expect(loans.getByRole('combobox', { name: 'Citations' })).toBeDisabled();
    await expect(loans.getByText(/Always required here/)).toBeVisible();
    await loans.scrollIntoViewIfNeeded();
    await speakLocked.done();

    const speakRestore = await n.say('restore', { wait: false });
    await panel.scrollIntoViewIfNeeded();
    await topK.fill(was);
    await pause(page, 600);
    logWrite(`restore top_k ${next} -> ${was} for general_help`);
    await save.click();
    await expect(page.getByText(`${SCOPE} settings saved.`)).toBeVisible({ timeout: 15000 });
    dirty = false;
    await speakRestore.done();
  } finally {
    if (dirty && hdr && original) { // the page restore did not finish: put the original back over the API
      logWrite('cleanup: restore original general_help settings over the API');
      await context.request.put(`${CONSOLE}/api/retrieval/settings/general_help`, { headers: hdr, data: original }).catch(() => {});
    }
    n.write();
  }
});
