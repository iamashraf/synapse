// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 31: a Long wait alert. One agent (demo-agent-1) is signed in on the desk but Away, so a caller who asks for a person is queued. After the queue's target time (30 s by default) the Alerts page shows "Long wait"; Open call goes to the call.
// Spends one or two model calls, takes demo-agent-1's presence (ends Offline) and the call detail it opens writes an audit row. The chat is ended in `finally`. Refuses without DEMO_CONFIRM=1 (live caller page). Never run under DEMO_FIXTURES.
// Before the take: demo-agent-1 signed out of the desk elsewhere (as demo 03), nobody else Ready, no other open alert (the spec checks that Open call lands on its own call). The assistant must choose to hand over from the "Talk to a person" topic: [U] until a live run.
// The alert exists only between the target (sl_target_s, 30) and the maximum wait (max_wait_s, 180), while the call is still queued.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/31-alerts.spec.mjs   (clips first: scripts/demo_narration.sh 31-alerts)
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/31-alerts $DEMO_OUT/31-alerts/supervisor.webm demos/31-alerts/31-alerts-demo.mp4
import { test, expect, signIn, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { guard, begin, liveIds, openChat, endChat, newLiveCall, setAway, leaveOffline } from './sv-lib.mjs';

const ID = '31-alerts';

test(`${ID} long wait alert: nobody Ready, a caller waits for a person`, async ({ kase }) => {
  guard({ fixtures: false, consoleUrl: CONSOLE, caller: true });
  if (FIXTURES) throw new Error('demo 31 opens the live caller page: no fixture run');
  test.setTimeout(10 * 60 * 1000);
  const { context, page } = await kase.open('supervisor');
  const staff = await kase.open('agent');
  const { page: chat } = await kase.open('caller');
  const n = narrator(kase, loadLines(ID), { page });
  const logWrite = begin(kase.dir);
  let chatting = false;
  try {
    // blur call and trace ids on every render so none reaches the video
    await page.addInitScript(() => setInterval(() => { for (const el of document.querySelectorAll('h1, h2, h3, span, code, div, td, dd, strong, b')) { const own = [...el.childNodes].filter((x) => x.nodeType === 3).map((x) => x.textContent).join(' ').trim(); if (/[0-9a-f]{12,}/.test(own) || /^Call (ref )?[0-9A-Za-z]{4}$/.test(own)) el.style.filter = 'blur(8px)'; } }, 100));
    await signIn(context, 'supervisor');
    await signIn(staff.context, 'agent');
    await page.goto(`${CONSOLE}/alerts`);
    await expect(page.getByRole('heading', { name: 'Alerts' })).toBeVisible();
    const before = await liveIds(context, CONSOLE);
    await n.marker();
    await n.say('intro');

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
    // the assistant's own wording when it queues the chat
    await expect(chat.getByText(/in the queue for the team|member of our team for you/).first(), 'the assistant put the chat in the queue').toBeVisible({ timeout: 120000 });
    await setting.done();

    const waiting = await n.say('wait', { wait: false });
    // the list is pinned when the page loads: a later alert waits behind the "N new alerts, Show" button
    const fresh = page.getByTestId('alerts-new');
    await expect(fresh, 'a new alert is offered after the queue target').toBeVisible({ timeout: 90000 });
    await waiting.done();
    const listing = await n.say('list', { wait: false });
    await fresh.getByRole('button', { name: /Show$/ }).click();
    const alert = page.getByTestId('alert-row').filter({ hasText: 'Long wait' }).first();
    await expect(alert).toBeVisible();
    await expect(alert).toContainText('The caller has waited a long time for a person.');
    await listing.done();
    await n.say('alert');

    const opening = await n.say('open', { wait: false });
    await alert.getByRole('button', { name: /^Open call/ }).click();
    await expect(page).toHaveURL(new RegExp(`/wall/${cid}$`));
    await expect(page.getByTestId('call-detail')).toBeVisible();
    await opening.done();
    await n.say('end');
  } finally {
    n.write();
    if (chatting) await endChat(chat).catch(() => {});
    await leaveOffline(staff.page);
  }
});
