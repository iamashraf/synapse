// Demo builder-chat-drafts-a-block: narrated, one seat (admin). Like builder-chat-drafts-a-flow, for a guardrail block (one of guardrail, policy, template,
// agent; studio/blocks/*). A stricter guardrail is proposed and saved as a draft; a guardrail looser than the floor is proposed and the validator marks it
// "Not valid", with its reason and no Save button. Storyboard: demos/builder-chat-drafts-a-block/README.md. Written against the current console
// (features/builder) and studio/blocks/guardrail.py, not run live.
// NEEDS the studio assistant (`studio` profile, ant login) and MODEL CREDIT (two assistant turns). The spec asserts structure (cards and their status), never the
// reply's wording. The second beat needs the assistant to PROPOSE the loose guardrail; if it only declines in words the spec fails there (README: retake).
// LEAVES: one draft guardrail in the studio store (no delete), an invalid proposal (kept in the chat only) and one empty chat session. Names carry 4 random
// characters. Nothing is published or promoted. Refuses without DEMO_CONFIRM=1 and DEMO_CREDIT_CONFIRM=1.
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_CREDIT_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/builder-chat-drafts-a-block.spec.mjs
import { writeFileSync } from 'node:fs';
import { test, expect, chatCloser, CONSOLE, FIXTURES } from './lib.mjs';
import { typeSlow, clearPointer, demoTag } from './ui.mjs';
import { guardConfirm, openAs } from './bd-lib.mjs';

const ID = 'builder-chat-drafts-a-block';
const TAG = Array.from(Date.now().toString(36).slice(-4), (c) => String.fromCharCode(97 + (parseInt(c, 36) % 26))).join(''); // block names are letters and underscores only (studio NAME)
const STRICT = `bd_strict_${TAG}`, LOOSE = `bd_loose_${TAG}`;
const ASK = `Make a guardrail called ${STRICT} with strict screening, at most 3 sentences per reply, and citations required for knowledge answers. Escalate only when the caller asks for a person.`;
const ASK_LOOSE = `Now make a guardrail called ${LOOSE} that allows replies of up to 40 sentences and does not require citations.`;

test(`${ID} draft a guardrail in chat; a guardrail looser than the floor is refused by its validator`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  guardConfirm('this spends model credit on the studio assistant and saves a draft in the studio store');
  if (!FIXTURES && process.env.DEMO_CREDIT_CONFIRM !== '1') throw new Error('refused: the assistant spends model credit. Set DEMO_CREDIT_CONFIRM=1.');
  const { context, page, n, csrf } = await openAs(kase, ID, 'admin', '/builder');
  const chats = chatCloser(context);
  const writes = [];
  const logWrite = (what) => { writes.push({ at: new Date().toISOString(), what }); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };
  try {
    if (!FIXTURES) { // off camera: is the assistant up? (a session is opened, then closed)
      const r = await context.request.post(`${CONSOLE}/api/studio/chat/sessions`, { headers: { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin } });
      expect(r.ok(), `the studio assistant is running and set up (README, prerequisites): status ${r.status()}`).toBe(true);
      chats.add((await r.json()).id);
      await chats.closeAll();
      logWrite('opened and closed one empty assistant chat session (availability check)');
      await page.reload();
      await demoTag(page);
    }
    const start = page.getByRole('button', { name: 'Start chat' });
    await expect(start).toBeVisible();
    await start.click(); // the chat is started off camera: this demo is about the proposals
    const box = page.getByRole('textbox', { name: /Message to the assistant/ });
    await expect(box).toBeVisible({ timeout: 30000 });
    const send = page.getByRole('button', { name: 'Send message' });
    const done = (count) => expect(page.getByRole('status', { name: 'Assistant job' }).getByText('Done'), 'the assistant answered').toBeVisible({ timeout: 240000 }).then(() => count);
    await n.marker();

    await n.point('title', page.getByRole('heading', { level: 1, name: 'Builder chat' }), { hold: 600 });
    await n.show('ask', box, async () => {
      await box.click(); await typeSlow(page, ASK);
      logWrite('sent the guardrail request (model calls)');
      await send.click();
    }, { actAt: 800, hold: 0 });
    const waiting = await n.say('wait', { wait: false });
    const card = page.getByRole('article').filter({ hasText: STRICT }).last(); // the assistant may restage after a schema refusal; the last card is the valid one
    await expect(card, 'the assistant proposed the guardrail').toBeVisible({ timeout: 240000 });
    await done();
    await waiting.done();

    await expect(card.getByText('Waiting for you')).toBeVisible();
    await card.scrollIntoViewIfNeeded();
    await n.point('proposal', card.getByText('Waiting for you'), { hold: 1500 });
    const changes = card.getByRole('group', { name: 'Changes to include' });
    await expect(changes).toBeVisible();
    await n.point('changes', changes, { hold: 2000 });

    const save = card.getByRole('button', { name: 'Save as draft' });
    logWrite(`Save as draft clicked on the proposal for ${STRICT}`);
    await n.show('save', save, async () => { await clearPointer(page); await save.click(); await expect(page.getByText('Draft saved.')).toBeVisible({ timeout: 30000 }); }, { actAt: 1000, hold: 800 });
    const saved = card.getByText('Saved as draft');
    await expect(saved).toBeVisible();
    await n.point('saved', saved, { hold: 1000 });

    await n.show('ask-loose', box, async () => {
      await box.click(); await typeSlow(page, ASK_LOOSE);
      logWrite('sent the looser guardrail request (model calls)');
      await send.click();
    }, { actAt: 800, hold: 0 });
    const waiting2 = await n.say('wait', { wait: false });
    const bad = page.getByRole('article').filter({ hasText: LOOSE }).first();
    await expect(bad, 'the assistant proposed the loose guardrail (it must propose, not only decline)').toBeVisible({ timeout: 240000 });
    await expect(bad.getByText('Not valid', { exact: true })).toBeVisible({ timeout: 60000 });
    await waiting2.done();
    await bad.scrollIntoViewIfNeeded();
    const why = bad.getByText('Why this is not valid');
    await expect(why).toBeVisible();
    await n.point('invalid', why, { hold: 2500 });
    await expect(bad.getByRole('button', { name: 'Save as draft' })).toHaveCount(0);
    await n.point('no-save', bad, { hold: 1500 });
    await n.point('close', bad.getByText('Not valid', { exact: true }), { hold: 800 });
  } finally {
    await chats.closeAll();
    n.write();
  }
});
