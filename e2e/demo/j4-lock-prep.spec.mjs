// Prep for demo j4 (not a demo, no narration): puts a date-of-birth lock on the demo customer Bo Demo, so j4 can lift it on camera.
// A lock needs 5 wrong dates in a rolling day, at most 3 per chat (callstate MAX_DOB_FAILURES_PER_CUSTOMER, MAX_DOB_FAILURES): up to 3 chats.
// Bo Demo's stored date is a decoy (callstate demo_seed), so every date fails; the spec types a fixed wrong date, never a real one.
// The id is read from the seeded callers file at run time and never printed. The lock is checked by the supervisor's Customer locks API.
// Spends model calls (each chat asks the assistant about a lost card first). Refuses without DEMO_CONFIRM=1. Run it before j4, off camera:
//   cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs demo/j4-lock-prep.spec.mjs
// j4 lifts the lock (and the unlock clears the failure log), so each j4 take needs this prep again.
import { readFileSync } from 'node:fs';
import { test, expect, signIn, CALLER, CONSOLE } from './lib.mjs';
import { endCallerChat, logWrite } from './desk-common.mjs';

const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_LOCK_PERSONA ?? 'Bo Demo (DOB check fails)';
const WRONG = '1970-01-01'; // ISO, so parse_spoken_dob reads it; any date fails for this persona

test('j4-lock-prep a date-of-birth lock on the demo customer, for j4', async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this runs up to three chats with wrong dates and locks a demo customer. Set DEMO_CONFIRM=1.');
  let cid;
  for (const line of readFileSync(CALLERS, 'utf8').split('\n')) { const [key, who, value] = line.split('\t'); if (key === 'customer-id' && who === PERSONA && value) cid = value.trim(); }
  if (!cid) throw new Error(`persona "${PERSONA}" has no customer-id in the callers file`);
  const sup = await kase.open('supervisor');
  const csrf = await signIn(sup.context, 'supervisor');
  const locked = async () => {
    const r = await sup.context.request.post(`${CONSOLE}/api/customers/locks`, { data: { customer_id: cid }, headers: { origin: new URL(CONSOLE).origin, 'x-csrf-token': csrf } });
    expect(r.status(), 'the lock check answers').toBe(200);
    return (await r.json()).dob_locked;
  };
  if (await locked()) { console.log('already locked: nothing to do'); return; }
  for (let chat = 1; chat <= 3 && !(await locked()); chat += 1) {
    const { page } = await kase.open(`chat-${chat}`);
    try {
      await page.goto(CALLER);
      const tab = page.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
      if (await tab.count()) await tab.click();
      await page.getByRole('group', { name: 'Common topics' }).getByRole('button', { name: 'Lost or stolen card' }).click();
      const idField = page.getByLabel('Customer ID', { exact: true });
      if (!(await idField.waitFor({ state: 'visible', timeout: 45000 }).then(() => true, () => false))) { // the assistant may first ask "Is that okay?": say yes once
        await page.locator('#msg').fill('Yes, please.');
        await page.keyboard.press('Enter');
      }
      await expect(idField, 'the assistant asks for the customer ID').toBeVisible({ timeout: 120000 });
      await page.locator('#secret').fill(cid);
      await page.keyboard.press('Enter');
      for (let tries = 0; tries < 3; tries += 1) {
        const dob = page.getByLabel('Date of birth', { exact: true });
        if (!(await dob.waitFor({ state: 'visible', timeout: 60000 }).then(() => true, () => false))) break; // isVisible() does not wait // the chat stopped asking (3 misses end the check)
        const said = await page.locator('.msg.bot').count();
        await page.locator('#secret').fill(WRONG);
        await page.keyboard.press('Enter');
        logWrite(kase.dir, `chat ${chat}: one wrong date of birth`);
        await expect.poll(() => page.locator('.msg.bot').count(), { message: 'the assistant answered the date', timeout: 60000 }).toBeGreaterThan(said); // "That didn't match" or the refusal
        if (await locked()) break;
      }
    } finally { await endCallerChat(page); }
  }
  expect(await locked(), 'the demo customer has a date-of-birth lock').toBe(true);
  logWrite(kase.dir, 'the demo customer is date-of-birth locked');
});
