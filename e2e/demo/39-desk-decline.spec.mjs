// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 39: a caller asks for a person in the chat; the offer reaches the desk and the staff member declines it.
// Two browser contexts: the staff desk (console /desk, role agent; the narrated video, agent.webm) and the caller page (chat only, caller.webm, not narrated).
// Spends 1 to 2 model calls and leaves one test chat: the spec ends it from the caller side. Refuses without DEMO_CONFIRM=1.
// Before the take: demo-agent-1 must be signed out of the desk elsewhere and no other agent may be Ready.
// UNVERIFIED until a live run: that the main line hands a chat over after the topic button (the spec asks once more if it does not). Clips: scripts/demo_narration.sh 39-desk-decline.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/39-desk-decline.spec.mjs
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/39-desk-decline $DEMO_OUT/39-desk-decline/agent.webm demos/39-desk-decline/39-desk-decline-demo.mp4
// DEMO_FIXTURES=1 dry run: the fixture console offers a chat by itself, so the caller page is skipped.
import { test, expect, signIn, useRole, CONSOLE, CALLER, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { caption } from './ui.mjs';
import { setStatus, statusButton, callerAsksForPerson, awaitOffer, offerField, endCallerChat, logWrite } from './desk-common.mjs';

const ID = '39-desk-decline';

test(`${ID} desk decline: the staff member declines an offer`, async ({ kase }) => {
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
    await expect(offer.getByRole('button', { name: 'Accept' })).toBeVisible();
    await expect(offer.getByRole('button', { name: 'Decline' })).toBeVisible();
    const why = await offerField(offer, 'Why');
    await expect(offer.getByText(/Offer ends in/)).toBeVisible();
    const offerLine = await n.say('offer', { wait: false }); // caption after say() starts, or say() overwrites it
    await caption(desk, `Why: "${why.replace(/_/g, ' ')}". Accept or Decline`, { bottom: 60 });
    await offerLine.done();

    await offer.getByRole('button', { name: 'Decline' }).click();
    await expect(offer).toHaveCount(0, { timeout: 30000 });
    if (!FIXTURES) await expect(desk.getByText('No one is waiting for you')).toBeVisible(); // the fixture console keeps a second (voice) offer
    logWrite(kase.dir, 'one offer declined');
    await n.say('decline');

    await expect(statusButton(desk, 'Ready')).toHaveAttribute('aria-pressed', 'true');
    await n.say('outro');
  } finally {
    n.write();
    if (caller) await endCallerChat(caller); // the test chat stays queued after a decline: close it
    await statusButton(desk, 'Offline').click({ timeout: 5000 }).catch(() => {}); // leave the staff user not Ready for the next take
  }
});
