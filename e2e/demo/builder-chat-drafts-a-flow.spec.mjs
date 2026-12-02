// Demo builder-chat-drafts-a-flow: narrated, one seat (admin). On the Builder chat the admin describes a flow in words; the assistant stages a proposal;
// only the admin's "Save as draft" click makes a draft; the draft reviews as valid and is not live. Storyboard: demos/builder-chat-drafts-a-flow/README.md.
// Written against the current console (features/builder) and its vitest cases (BuilderScreen.test.tsx), not run live.
// NEEDS the studio assistant: the `studio` profile (`scripts/stack.sh studio`) and the ant login (deploy/compose.studio-ant-login.yaml), and MODEL CREDIT
// (one assistant turn, about 1 to 3 model calls). The spec asserts structure (a proposal card, its status, the draft's review), never the reply's wording.
// LEAVES: one draft of the flow in the studio store (no delete) and one empty chat session from the off-camera check. The flow is named bd_hours_<4 letters>
// so a retake never meets an old draft. Nothing is published, promoted or bound. Refuses without DEMO_CONFIRM=1.
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_CREDIT_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/builder-chat-drafts-a-flow.spec.mjs
import { writeFileSync } from 'node:fs';
import { test, expect, chatCloser, CONSOLE, FIXTURES } from './lib.mjs';
import { typeSlow, clearPointer, demoTag } from './ui.mjs';
import { guardConfirm, openAs } from './bd-lib.mjs';

const ID = 'builder-chat-drafts-a-flow';
// the studio name rule is letters and underscores only (no digits), so the retake suffix is letters
const NAME = `bd_hours_${[...Date.now().toString(26)].slice(-4).map((c) => String.fromCharCode(97 + parseInt(c, 26))).join('')}`;
const ASK = `Make a flow called ${NAME} that greets the caller, answers branch opening hours from the documents, and hands to a person if they ask.`;

test(`${ID} describe a flow in chat, review the proposal, save it as a draft`, async ({ kase }) => {
  test.setTimeout(12 * 60 * 1000);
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
    const safe = page.getByText(/Nothing is activated by chat/);
    await expect(safe).toBeVisible();
    await n.marker();

    await n.point('title', page.getByRole('heading', { level: 1, name: 'Builder chat' }), { hold: 600 });
    await n.point('safe', safe, { hold: 800 });
    await n.show('start', start, async () => { await clearPointer(page); await start.click(); await expect(page.getByText('No messages yet')).toBeVisible({ timeout: 30000 }); }, { actAt: 900 });

    const box = page.getByRole('textbox', { name: /Message to the assistant/ });
    await n.show('ask', box, async () => {
      await box.click(); await typeSlow(page, ASK);
      logWrite('sent one message to the assistant (model calls)');
      await page.getByRole('button', { name: 'Send message' }).click();
    }, { actAt: 800, hold: 0 });
    const waiting = await n.say('wait', { wait: false });
    const card = page.getByRole('article').filter({ hasText: NAME }).first();
    await expect(card, 'the assistant proposed the flow').toBeVisible({ timeout: 240000 });
    await expect(page.getByRole('status', { name: 'Assistant job' }).getByText('Done')).toBeVisible({ timeout: 240000 });
    await waiting.done();

    await expect(card.getByText('Waiting for you')).toBeVisible();
    await card.scrollIntoViewIfNeeded();
    await n.point('proposal', card.getByText('Waiting for you'), { hold: 1500 });
    const changes = card.getByRole('group', { name: 'Changes to include' });
    await expect(changes).toBeVisible();
    await expect(card.getByText(/Raises risk|Low risk/).first()).toBeVisible();
    await n.point('changes', changes, { hold: 1500 });

    const save = card.getByRole('button', { name: 'Save as draft' });
    logWrite(`Save as draft clicked on the proposal for ${NAME}`);
    await n.show('save', save, async () => { await clearPointer(page); await save.click(); await expect(page.getByText('Draft saved.')).toBeVisible({ timeout: 30000 }); }, { actAt: 1500, hold: 1000 });
    const saved = card.getByText('Saved as draft');
    await expect(saved).toBeVisible();
    await expect(card.getByRole('link', { name: 'Open in Workflows' })).toHaveAttribute('href', new RegExp(`/workflows/flow/${NAME}$`));
    await n.point('saved', saved, { hold: 1200 });

    const review = card.getByRole('button', { name: 'Review draft' });
    await n.show('review', review, async () => { await clearPointer(page); await review.click(); await expect(card.getByText('Valid', { exact: true })).toBeVisible({ timeout: 30000 }); }, { actAt: 1500, hold: 1500 });
    await n.point('close', card.getByText(/Draft bd_hours_/).first(), { hold: 800 });
  } finally {
    await chats.closeAll();
    n.write();
  }
});
