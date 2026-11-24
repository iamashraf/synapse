// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 26: the live wall. A supervisor watches the wall while a caller starts a chat (a new row), filters Live and Ended, and the caller ends the chat (the row turns Ended).
// Spends one or two model calls (one chat message) and leaves one ended chat on the call list and an audit row (the detail page reads the call's actions). A chat stands in for the "background call" of the plan: the wall lists chats and calls alike.
// Refuses without DEMO_CONFIRM=1 (it opens the live caller page). Never run under DEMO_FIXTURES. Needs no other caller on the stack: the new row is found by diffing the live list.
// The wall's "N new" chip appears only while the page is scrolled down, so it is not part of this demo.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/26-wall.spec.mjs   (clips first: scripts/demo_narration.sh 26-wall)
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/26-wall $DEMO_OUT/26-wall/supervisor.webm demos/26-wall/26-wall-demo.mp4
import { test, expect, signIn, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { guard, begin, liveIds, openChat, chatSend, endChat, newLiveCall } from './sv-lib.mjs';

const ID = '26-wall';

test(`${ID} live wall: a new chat appears, filters, the chat ends`, async ({ kase }) => {
  guard({ fixtures: false, consoleUrl: CONSOLE, caller: true });
  if (FIXTURES) throw new Error('demo 26 opens the live caller page: no fixture run');
  test.setTimeout(10 * 60 * 1000);
  const { context, page } = await kase.open('supervisor');
  const { page: chat } = await kase.open('caller');
  const n = narrator(kase, loadLines(ID), { page });
  const logWrite = begin(kase.dir);
  let chatting = false;
  try {
    // blur call and trace ids on every render (the wall re-renders rows) so none reaches the video
    await page.addInitScript(() => setInterval(() => { for (const el of document.querySelectorAll('h1, h2, span, code, div, td, dd')) if (!el.children.length && (/[0-9a-f]{12,}/.test(el.textContent) || /^Call [0-9a-f]{4}$/.test(el.textContent.trim()))) el.style.filter = 'blur(8px)'; }, 100));
    await signIn(context, 'supervisor');
    await page.goto(`${CONSOLE}/wall`);
    await expect(page.getByRole('heading', { name: 'Live wall' })).toBeVisible();
    const before = await liveIds(context, CONSOLE);
    await n.marker();
    await n.say('intro');
    await expect(page.getByRole('table', { name: 'Live calls' })).toBeVisible().catch(() => {}); // an empty wall shows the empty state instead of a table
    await n.say('columns');

    const talking = await n.say('start', { wait: false });
    await openChat(chat);
    chatting = true;
    await chatSend(chat, 'Hello, what are your opening hours?');
    logWrite('one chat started on the caller page');
    const cid = await newLiveCall(context, CONSOLE, before);
    const row = page.locator(`[data-testid="wall-row"][data-call-id="${cid}"]`);
    await expect(row).toBeVisible({ timeout: 30000 });
    await talking.done();

    await expect(row.getByTestId('wall-row-state')).toHaveAttribute('data-state', 'live');
    await expect(row.getByText(/^(Call|Chat)$/)).toBeVisible();
    await n.say('row');

    const filtering = await n.say('filter', { wait: false });
    const group = page.getByRole('group', { name: 'Filter calls by state' });
    await group.getByRole('button', { name: 'Live', exact: true }).click();
    await expect(row).toBeVisible();
    await group.getByRole('button', { name: 'Ended', exact: true }).click();
    await expect(row).toHaveCount(0);
    await group.getByRole('button', { name: 'All', exact: true }).click();
    await expect(row).toBeVisible();
    await filtering.done();

    const ending = await n.say('ended', { wait: false });
    await endChat(chat);
    chatting = false;
    await expect(row.getByTestId('wall-row-state')).toHaveAttribute('data-state', 'ended', { timeout: 60000 });
    await group.getByRole('button', { name: 'Ended', exact: true }).click();
    await expect(row).toBeVisible();
    await ending.done();
    const detail = await n.say('end', { wait: false });
    await row.click();
    await expect(page.getByTestId('call-detail')).toBeVisible();
    await detail.done();
  } finally {
    n.write();
    if (chatting) await endChat(chat).catch(() => {}); // a failed take must not leave the chat open
  }
});
