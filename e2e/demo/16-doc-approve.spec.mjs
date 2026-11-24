// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 16: an admin uploads a Markdown document, reads the draft, approves it. Narrated; see demos/16-doc-approve/README.md.
// Changes live state for good: the approved document cannot be withdrawn from the console. Fixed name demo-holiday-hours.md, audience Everyone.
// A leftover draft of that name is deleted first (a draft is never searchable). An already approved one stops the take.
// Run (from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/16-doc-approve.spec.mjs   (offline: DEMO_FIXTURES=1, demos/narration-kit.md)
import { writeFileSync } from 'node:fs';
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { pause, typeSlow } from './ui.mjs';

const ID = '16-doc-approve';
const DOC = 'demo-holiday-hours';
const FILE = `${DOC}.md`;
// no digits or identifiers in headings: the loader refuses a heading that holds an id not in the file name
export const BODY = `# Holiday opening hours

## Branches

Branches are closed on public holidays. Normal opening hours start again on the next working day.

## Telephone banking

Telephone banking is open on public holidays, from ten in the morning until two in the afternoon.
`;

test(`${ID} upload a document, then approve it`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this drives the live console and approves a document that cannot be withdrawn. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  const writes = [];
  const logWrite = (what) => { writes.push({ at: new Date().toISOString(), what }); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };
  let hdr = null, uploaded = false, approved = false;
  try {
    const csrf = await signIn(context, 'admin');
    if (!FIXTURES) hdr = { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin };
    await page.goto(`${CONSOLE}/knowledge/documents`);
    await useRole(page, 'admin');
    const table = page.getByRole('table', { name: 'Knowledge documents' });
    await expect(page.getByText(/^\d+ documents?$/)).toBeVisible({ timeout: 30000 });
    const mine = table.getByRole('row').filter({ has: page.getByRole('cell', { name: DOC, exact: true }) });
    if (await mine.count()) { // read the state at run time
      const state = await mine.innerText();
      if (/Approved/.test(state)) throw new Error(`${FILE} is already approved. The console cannot withdraw it, so this take cannot show the upload. Nothing was changed.`);
      if (hdr) { // a draft from an earlier take: never searchable, safe to delete
        logWrite(`delete leftover draft ${DOC}`);
        expect((await context.request.delete(`${CONSOLE}/api/documents/${DOC}`, { headers: hdr })).status(), 'delete the leftover draft').toBe(200);
        await page.reload();
        await expect(page.getByText(/^\d+ documents?$/)).toBeVisible({ timeout: 30000 });
      }
    }
    await n.marker();

    await n.say('intro');

    const speakUpload = await n.say('upload', { wait: false });
    await page.locator('input[type=file]').setInputFiles({ name: FILE, mimeType: 'text/markdown', buffer: Buffer.from(BODY) });
    await pause(page, 800);
    const audience = page.getByRole('group', { name: 'Who may hear it' });
    await audience.getByRole('button', { name: 'Everyone' }).click();
    await expect(audience.getByRole('button', { name: 'Everyone' })).toHaveAttribute('aria-pressed', 'true');
    await speakUpload.done();
    logWrite(`upload ${FILE} as a draft, audience public`);
    uploaded = true;
    await page.getByRole('button', { name: 'Upload as draft' }).click();
    await expect(page.getByText('Uploaded as a draft.')).toBeVisible({ timeout: 30000 });
    await expect(page.getByText(`${DOC} is waiting for approval.`)).toBeVisible();

    const speakDraft = await n.say('draft', { wait: false });
    await table.getByRole('cell', { name: DOC, exact: true }).click();
    await expect(page.getByRole('heading', { name: DOC })).toBeVisible({ timeout: 30000 });
    await expect(page.getByText('Draft', { exact: true }).first()).toBeVisible();
    await expect(page.getByText('Document text, untrusted')).toBeVisible();
    await expect(page.getByText('The agent cannot find this draft.')).toBeVisible();
    await speakDraft.done();

    await n.say('facts');
    await expect(page.getByText('not yet approved')).toBeVisible();

    const speakApprove = await n.say('approve', { wait: false });
    await page.getByRole('button', { name: 'Approve', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog.getByText(/becomes searchable now for Everyone/)).toBeVisible();
    await dialog.getByRole('textbox').click();
    await typeSlow(page, DOC);
    await speakApprove.done();
    logWrite(`approve ${DOC}`);
    await dialog.getByRole('button', { name: 'Approve', exact: true }).click();
    await expect(page.getByText('Approved. The knowledge agent can now find it.')).toBeVisible({ timeout: 30000 });
    approved = true;
    await expect(page.getByRole('button', { name: 'Approve', exact: true })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Reject' })).toHaveCount(0);
    await n.say('done');

    await page.getByRole('link', { name: 'Back to Documents' }).click();
    await expect(table.getByRole('row').filter({ has: page.getByRole('cell', { name: DOC, exact: true }) }).getByText('Approved', { exact: true })).toBeVisible({ timeout: 30000 });
    await n.say('list');
  } finally {
    // the one thing to undo: a draft this run uploaded but did not approve. An approved document stays (the console has no withdraw).
    if (uploaded && !approved && hdr) {
      logWrite(`cleanup: delete unapproved draft ${DOC}`);
      await context.request.delete(`${CONSOLE}/api/documents/${DOC}`, { headers: hdr }).catch(() => {});
    }
    n.write();
  }
});
