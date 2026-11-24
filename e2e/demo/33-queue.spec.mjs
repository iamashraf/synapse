// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 33: the Queue and agents page. One agent (demo-agent-1) is signed in on the desk but Away, so nobody is Ready; a caller asks for a person and waits; the Queue page shows the waiting row, the agents and the counts; the Team page shows the queue target and the oldest wait.
// Spends one or two model calls and takes demo-agent-1's presence (ends Offline). The chat is ended in `finally`. Refuses without DEMO_CONFIRM=1 (live caller page). Never run under DEMO_FIXTURES.
// Before the take: demo-agent-1 signed out elsewhere (as demo 03), nobody else Ready. The assistant must hand over from the "Talk to a person" topic: [U] until a live run. The Queue page's own "Over limit" pill uses the 180 s maximum wait, so it is not shown here; the target comparison is on the Team page.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/33-queue.spec.mjs   (clips first: scripts/demo_narration.sh 33-queue)
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/33-queue $DEMO_OUT/33-queue/supervisor.webm demos/33-queue/33-queue-demo.mp4
import { test, expect, signIn, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { guard, begin, liveIds, openChat, endChat, newLiveCall, setAway, leaveOffline } from './sv-lib.mjs';

const ID = '33-queue';

test(`${ID} queue overview: a caller waits for a person, nobody is Ready`, async ({ kase }) => {
  guard({ fixtures: false, consoleUrl: CONSOLE, caller: true });
  if (FIXTURES) throw new Error('demo 33 opens the live caller page: no fixture run');
  test.setTimeout(10 * 60 * 1000);
  const { context, page } = await kase.open('supervisor');
  const staff = await kase.open('agent');
  const { page: chat } = await kase.open('caller');
  // blur the short call reference on every render so none reaches the video
  await page.addInitScript(() => setInterval(() => { for (const el of document.querySelectorAll('a, span, td')) if (!el.children.length && /^Call ref [A-Z0-9]{4}$/.test(el.textContent.trim())) el.style.filter = 'blur(8px)'; }, 100));
  const n = narrator(kase, loadLines(ID), { page });
  const logWrite = begin(kase.dir);
  let chatting = false;
  try {
    await signIn(context, 'supervisor');
    await signIn(staff.context, 'agent');
    await page.goto(`${CONSOLE}/queue`);
    await expect(page.getByRole('heading', { name: 'Queue and agents' })).toBeVisible();
    const before = await liveIds(context, CONSOLE);
    await expect(page.getByTestId('queue-stat')).toHaveCount(4);
    await n.marker();
    await n.say('intro');
    await n.say('stats');

    const setting = await n.say('setup', { wait: false });
    await staff.page.goto(`${CONSOLE}/desk`);
    await expect(staff.page.getByRole('heading', { name: 'Agent desk' })).toBeVisible();
    await setAway(staff.page);
    await expect(staff.page.getByTestId('desk-away-reason')).toBeVisible();
    logWrite('demo-agent-1 presence: not_ready (Break)');
    await openChat(chat);
    chatting = true;
    await chat.getByRole('button', { name: 'Talk to a person' }).click();
    logWrite('one chat started and asked for a person');
    const cid = await newLiveCall(context, CONSOLE, before);
    await expect(chat.getByText(/in the queue for the team|member of our team for you/).first(), 'the assistant put the chat in the queue').toBeVisible({ timeout: 120000 });
    await setting.done();

    const row = page.locator(`[data-testid="queue-waiting-row"][data-call-id="${cid}"]`);
    await expect(row, 'the queue lists our waiting call').toBeVisible({ timeout: 30000 });
    await expect(row.getByText('Queued')).toBeVisible();
    await expect(row.getByText('Asked for a person')).toBeVisible();
    await n.say('row');
    await n.say('timer');
    await expect(page.getByTestId('queue-agent-row').filter({ hasText: 'Not ready' }).first()).toBeVisible();
    await n.say('agents');

    const going = await n.say('target', { wait: false });
    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Team', exact: true }).click();
    const queues = page.getByRole('table', { name: 'Queues' });
    await expect(queues).toBeVisible();
    await expect(queues.getByText(/^Target \d+:\d\d$/).first()).toBeVisible();
    await expect(queues.getByText(/Within target|Over target/).first()).toBeVisible({ timeout: 30000 });
    await going.done();
    await n.say('end');
  } finally {
    n.write();
    if (chatting) await endChat(chat).catch(() => {});
    await leaveOffline(staff.page);
  }
});
