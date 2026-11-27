// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 38: a caller asks for a person in the chat; the assistant hands the chat over; staff accept it on the desk, reply, end it and save the wrap-up.
// Two browser contexts: the staff desk (console /desk, role agent; this is the narrated video, agent.webm) and the caller page (chat only, caller.webm, not narrated).
// Spends 1 to 2 model calls (the assistant decides to hand over) and takes one chat offer. Refuses without DEMO_CONFIRM=1.
// Before the take: demo-agent-1 must be signed out of the desk elsewhere and no other agent may be Ready, so the offer goes to this one.
// UNVERIFIED until a live run: that the main line hands a chat over after the topic button (the spec asks once more if it does not). Clips: scripts/demo_narration.sh 38-desk-chat.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/38-desk-chat.spec.mjs
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/38-desk-chat $DEMO_OUT/38-desk-chat/agent.webm demos/38-desk-chat/38-desk-chat-demo.mp4
// DEMO_FIXTURES=1 dry run: the fixture console offers a chat by itself, so the caller page is skipped.
import { test, expect, signIn, useRole, CONSOLE, CALLER, FIXTURES, pickOption } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { caption } from './ui.mjs';
import { setStatus, statusButton, callerAsksForPerson, awaitOffer, offerField, endCallerChat, logWrite } from './desk-common.mjs';

const ID = '38-desk-chat';
const REPLY = 'Hello, I am a member of the team. How can I help?';

test(`${ID} desk chat: offer, accept, reply, wrap-up`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a chat, spends model calls and takes a staff desk. Set DEMO_CONFIRM=1.');
  const { context, page: desk } = await kase.open('agent');
  const caller = FIXTURES ? undefined : (await kase.open('caller')).page;
  const n = narrator(kase, loadLines(ID), { page: desk });
  try {
    await signIn(context, 'agent');
    await desk.goto(`${CONSOLE}/desk`);
    await useRole(desk, 'agent');
    await expect(desk.getByRole('heading', { name: 'Agent desk' })).toBeVisible();
    await n.marker();
    await n.say('intro');

    await setStatus(desk, kase.dir, 'Ready');
    await expect(desk.getByText('No one is waiting for you')).toBeVisible();
    const waiting = await n.say('ready', { wait: false });
    if (caller) await callerAsksForPerson(caller, kase.dir, CALLER); // offscreen: the caller side is not narrated
    await waiting.done();

    const offer = await awaitOffer(desk, caller);
    const why = await offerField(offer, 'Why'), summary = await offerField(offer, 'Summary');
    expect(why, 'the offer says why').not.toBe('');
    expect(summary, 'the offer has a summary').not.toBe('');
    const offerLine = await n.say('offer', { wait: false }); // caption after say() starts, or say() overwrites it
    await caption(desk, `Why: "${why.replace(/_/g, ' ')}". Summary: "${summary}"`, { bottom: 60 });
    await offerLine.done();
    await offer.getByRole('button', { name: 'Accept' }).click();
    const active = desk.getByTestId('desk-active');
    await expect(active).toBeVisible({ timeout: 30000 });
    await expect(active.getByText('Sensitive values are hidden', { exact: false })).toBeVisible();
    await expect(active.getByRole('region', { name: 'Transcript' })).toBeVisible();
    await n.say('accept');

    const box = desk.getByRole('textbox', { name: 'Your reply to the caller' });
    await box.fill(REPLY);
    await desk.getByRole('button', { name: 'Send', exact: true }).click();
    await expect(desk.getByText('Sent.')).toBeVisible({ timeout: 15000 });
    if (caller) await expect(caller.locator('.msg.agent .b').last(), 'the caller sees the staff reply').toHaveText(REPLY, { timeout: 30000 });
    await n.say('reply');

    await desk.getByRole('button', { name: 'Hand back to AI', exact: true }).click();
    await expect(desk.getByRole('button', { name: 'Save wrap-up' })).toBeVisible({ timeout: 30000 });
    await pickOption(desk, desk.getByRole('combobox', { name: 'How did it end' }), 'resolved');
    await n.say('end');
    await desk.getByRole('button', { name: 'Save wrap-up' }).click();
    if (!FIXTURES) await expect(desk.getByText('No one is waiting for you')).toBeVisible({ timeout: 30000 }); // the fixture console keeps a second (voice) offer
    logWrite(kase.dir, 'one chat taken, replied to and wrapped up as resolved');
    await n.say('done');
  } finally {
    n.write();
    if (caller) await endCallerChat(caller);
    // status changes are refused during a call or wrap-up: finish them first
    await desk.getByRole('button', { name: 'Hand back to AI', exact: true }).click({ timeout: 2000 }).catch(() => {});
    if (await desk.getByRole('button', { name: 'Save wrap-up' }).isVisible().catch(() => false)) {
      await pickOption(desk, desk.getByRole('combobox', { name: 'How did it end' }), 'resolved').catch(() => {});
      await desk.getByRole('button', { name: 'Save wrap-up' }).click({ timeout: 5000 }).catch(() => {});
    }
    await statusButton(desk, 'Offline').click({ timeout: 5000 }).catch(() => {}); // leave the staff user not Ready for the next take
  }
});
