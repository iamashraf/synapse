// Demo builder-chat-drafts-a-flow: narrated, one seat (admin). The admin describes a new flow in the flow workspace; the assistant stages a proposal; only "Save as draft" makes a draft.
// NEEDS the studio assistant: the `studio` profile (`scripts/stack.sh studio`), the ant login (deploy/compose.studio-ant-login.yaml) and MODEL CREDIT (one assistant turn). Asserts structure, never the reply's wording.
// LEAVES: one draft of the flow in the studio store (no delete) and one empty chat session from the off-camera check. The flow is named bd_hours_<4 letters>
// so a retake never meets an old draft. Nothing is published, promoted or bound. Refuses without DEMO_CONFIRM=1.
import { writeFileSync } from 'node:fs';
import { test, expect, chatCloser, CONSOLE, FIXTURES } from './lib.mjs';
import { typeSlow, clearPointer, demoTag } from './ui.mjs';
import { guardConfirm, openAs } from './bd-lib.mjs';

const ID = 'builder-chat-drafts-a-flow';
const NAME = `bd_hours_${[...Date.now().toString(26)].slice(-4).map((c) => String.fromCharCode(97 + parseInt(c, 26))).join('')}`;
const ASK = `Make a flow called ${NAME} that greets the caller, answers branch opening hours from the documents, and hands to a person if they ask.`;

test(`${ID} describe a flow in chat, review the proposal, save it as a draft`, async ({ kase }) => {
  test.setTimeout(12 * 60 * 1000);
  guardConfirm('this spends model credit on the studio assistant and saves a draft in the studio store');
  if (!FIXTURES && process.env.DEMO_CREDIT_CONFIRM !== '1') throw new Error('refused: the assistant spends model credit. Set DEMO_CREDIT_CONFIRM=1.');
  const { context, page, n, csrf } = await openAs(kase, ID, 'admin', `/builder/flows/${NAME}`);
  const chats = chatCloser(context);
  const writes = [];
  const logWrite = (what) => { writes.push({ at: new Date().toISOString(), what }); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };
  try {
    if (!FIXTURES) {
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
    const empty = page.getByRole('region', { name: 'Flow workspace' }).getByText('No draft yet', { exact: true });
    await expect(empty).toBeVisible();
    await n.marker();

    await n.point('title', page.getByRole('heading', { level: 1, name: NAME }), { hold: 600 });
    await n.point('empty', empty, { hold: 1000 });
    await n.show('start', start, async () => { await clearPointer(page); await start.click(); await expect(page.getByText('No messages yet')).toBeVisible({ timeout: 30000 }); }, { actAt: 900 });

    const box = page.getByRole('textbox', { name: /Message to the assistant/ });
    await n.show('ask', box, async () => {
      await box.click(); await typeSlow(page, ASK);
      logWrite('sent one message to the assistant (model calls)');
      await page.getByRole('button', { name: 'Send message' }).click();
    }, { actAt: 800, hold: 0 });
    const waiting = await n.say('wait', { wait: false });
    const card = page.getByRole('article', { name: new RegExp(`Proposed change to .*${NAME}$`) }).last();
    await expect(card, 'the assistant proposed the flow').toBeVisible({ timeout: 240000 });
    await expect(page.getByRole('status', { name: 'Assistant job' }).getByText('Done')).toBeVisible({ timeout: 240000 });
    await waiting.done();

    const save = card.getByRole('button', { name: 'Save as draft' });
    await expect(save).toBeVisible();
    await card.scrollIntoViewIfNeeded();
    await n.point('proposal', card, { hold: 1500 });
    const changes = card.getByRole('group', { name: 'Changes to include' });
    await expect(changes).toBeVisible();
    await n.point('changes', changes, { hold: 1500 });

    logWrite(`Save as draft clicked on the proposal for ${NAME}`);
    await n.show('save', save, async () => { await clearPointer(page); await save.click(); }, { actAt: 1500, hold: 1000 });
    const pill = page.getByRole('region', { name: 'Flow workspace' }).getByText(/^Draft rev \d+$/);
    await expect(pill, 'the canvas shows the saved draft').toBeVisible({ timeout: 30000 });
    await expect(empty).toBeHidden();
    const draft = await page.request.get(`${CONSOLE}/api/studio/drafts/flow/${NAME}`);
    expect(draft.status(), `the draft of ${NAME} exists`).toBe(200);
    expect((await draft.json()).rev, 'the first revision is saved').toBeGreaterThanOrEqual(1);
    await n.point('redraw', pill, { hold: 1800 });
    const saved = page.getByText('Saved (1)', { exact: true });
    await expect(saved).toBeVisible();
    await n.point('saved', saved, { hold: 1200 });

    const submit = page.getByRole('button', { name: 'Submit', exact: true });
    await expect(submit).toBeVisible();
    await n.point('close', submit, { hold: 1500 });
  } finally {
    await chats.closeAll();
    n.write();
  }
});
