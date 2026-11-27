// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 3: a caller phones the "Talk to a person" line; the assistant hands the call to a staff member, who takes it on the agent desk and talks to the caller.
// Two browser contexts: the caller (:8901) and the staff user (console /desk, role agent). Both voices are WAVs played through the page-side mixer (audio-mixer.mjs).
// No verification and no persona: the person line has no bank tools, so the desk offer shows the tier label "not verified", why the caller asked (reason, trigger) and one fixed summary sentence, with no identity or account details; the captions claim only that. Spends 1 to 2 model calls and takes a staff member's call.
// Refuses without DEMO_CONFIRM=1. Before the take: the staff user (demo-agent-1) must be signed out of the desk elsewhere and no other agent may be Ready, so the call goes to this one.
// WAVs: DEMO_SET=person PKI_DIR=... scripts/demo_caller_wavs.sh results/demo-out/wav-person (see demos/03-talk-to-person/README.md).
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_WAVS=../results/demo-out/wav-person npx playwright test -c demo/playwright.config.mjs --headed demo/03-talk-to-person.spec.mjs
// Output in $DEMO_OUT/demo-03/: caller.webm, staff.webm, call-audio.* (caller side) and call-audio-staff.* , screenshots.
// UNVERIFIED until a live dry run: the whole voice handoff to a browser desk (see the README).
import { existsSync } from 'node:fs';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS, pickOption } from './lib.mjs';
import { MIXER_INIT, say, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { pause, THINK, caption } from './ui.mjs';

const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-person`;
const LINES = ['person', 'reason', 'thanks', 'staff-hello', 'staff-help', 'staff-bye'];

test('demo-03 talk to a person: the assistant hands the call to staff on the agent desk', async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this places a live call and takes a staff member\'s desk. Set DEMO_CONFIRM=1.');
  const wav = (name) => `${WAVS}/${name}.wav`;
  const missing = LINES.filter((n) => !existsSync(wav(n)));
  if (missing.length) throw new Error(`missing WAVs: ${missing.join(', ')}. Run DEMO_SET=person scripts/demo_caller_wavs.sh "${WAVS}"`);

  const staff = await kase.open('staff', { initScript: MIXER_INIT });
  const { page: desk } = staff;
  const { page } = await kase.open('caller', { initScript: MIXER_INIT });
  let saved = false;
  // one person speaks, then the other side must have heard it
  const speak = async (from, to, name) => { const { start } = await say(from, wav(name)); await waitAgentTurn(to, start); await pause(to, THINK); };
  try {
    await test.step('1 the staff member is Ready on the agent desk', async () => {
      await signIn(staff.context, 'agent');
      await desk.goto(`${CONSOLE}/desk`);
      await expect(desk.getByRole('heading', { name: 'Agent desk' })).toBeVisible();
      await caption(desk, 'Staff sign in to the agent desk and set their status to Ready');
      await desk.getByRole('button', { name: 'Ready', exact: true }).click();
      await expect(desk.getByRole('button', { name: 'Ready', exact: true })).toHaveAttribute('aria-pressed', 'true');
      await expect(desk.getByText('No one is waiting for you')).toBeVisible();
      await kase.shot(desk, '01-desk-ready');
    });

    await test.step('2 the caller opens the page and chooses Talk to a person', async () => {
      await page.goto(CALLER);
      await page.evaluate(() => { document.documentElement.style.zoom = '0.75'; });
      await caption(page, 'A caller wants to speak to a real person, not the assistant');
      const tab = page.getByRole('tab', { name: 'Call us' }); // tabs exist only on narrow viewports
      if (await tab.count()) await tab.click();
      await page.getByRole('radio', { name: /Talk to a person/ }).check();
      await pause(page, THINK);
      await kase.shot(page, '02-chose-person');
      await page.getByRole('button', { name: 'Call us', exact: true }).click();
      await expect(page.getByText('On a call')).toBeVisible({ timeout: 60000 });
      await waitAgentTurn(page, 0); // the assistant's fixed greeting
      await kase.shot(page, '03-on-a-call');
    });

    await test.step('3 the caller asks for a person; the assistant puts the call in the queue', async () => {
      await caption(page, 'The caller asks for a person. The assistant does not argue, it finds one');
      const { start } = await say(page, wav('person'));
      await waitAgentTurn(page, start); // "I'll get a member of our team for you"
      // a voice-only call has no chat stream, so the page shows no queue state: the voice and the desk carry the story
      await kase.shot(page, '04-waiting');
    });

    await test.step('4 the call is offered on the desk and the staff member takes it', async () => {
      const offer = desk.getByTestId('desk-offer');
      await expect(offer, 'the call is offered on the desk').toBeVisible({ timeout: 90000 });
      await expect(offer).toHaveAccessibleName('Voice call offer');
      // what the handoff carries: why (the reason the assistant chose), the trigger, the caller's tier label and a fixed summary sentence. No identity.
      const reason = (await offer.locator('dt', { hasText: /^Why$/ }).locator('xpath=following-sibling::dd[1]').innerText()).replace(/^Untrusted text:\s*/, '').trim();
      const trigger = (await offer.locator('dt', { hasText: /^Trigger$/ }).locator('xpath=following-sibling::dd[1]').innerText()).replace(/^Untrusted text:\s*/, '').trim();
      expect(reason, 'the offer says why').not.toBe('');
      expect(trigger, 'the offer says what triggered it').toBe('caller_request');
      const summary = (await offer.locator('dt', { hasText: /^Summary$/ }).locator('xpath=following-sibling::dd[1]').innerText()).replace(/^Untrusted text:\s*/, '').trim();
      expect(summary, 'the summary is one of the fixed sentences').toMatch(/^The (caller asked for a person|caller has a complaint|assistant could not help the caller)\.$/);
      await expect(offer.getByText('not verified', { exact: true }), 'the person line has no verify tool, so the badge says not verified').toBeVisible();
      await caption(desk, `The offer says why: "${reason.replace(/_/g, ' ')}", and its summary: "${summary}". The badge says the caller is not verified. It does not say who they are`);
      await pause(desk, THINK);
      await kase.shot(desk, '05-desk-offer');
      await offer.getByRole('button', { name: 'Accept' }).click();
      const active = desk.getByTestId('desk-active');
      await expect(active).toBeVisible({ timeout: 30000 });
      await active.getByRole('button', { name: 'Join audio' }).click(); // at once: the call goes back to the queue after 15 s without audio
      await expect(desk.getByText('You are on the call.')).toBeVisible({ timeout: 15000 });
      await caption(page, 'A staff member has joined. The assistant steps back');
      await kase.shot(page, '06-person-joined');
      await kase.shot(desk, '07-desk-on-call');
    });

    await test.step('5 the two people talk', async () => {
      await caption(desk, 'The staff member speaks to the caller. The assistant stays silent');
      await speak(desk, page, 'staff-hello');
      await caption(page, 'The caller explains why they called');
      await speak(page, desk, 'reason');
      await caption(desk, 'The staff member only knows the caller asked for a person, so the caller says what it is about and the staff member helps');
      await speak(desk, page, 'staff-help');
      await speak(page, desk, 'thanks');
      await speak(desk, page, 'staff-bye');
    });

    await test.step('6 staff end the call and save the wrap-up', async () => {
      await caption(desk, 'The staff member ends the call and records how it went', { bottom: 120 });
      await desk.getByRole('button', { name: 'Hand back to AI' }).click();
      await expect(desk.getByRole('button', { name: 'Save wrap-up' })).toBeVisible({ timeout: 30000 });
      await pickOption(desk, desk.getByRole('combobox', { name: 'How did it end' }), 'resolved');
      await kase.shot(desk, '08-wrap-up');
      await desk.getByRole('button', { name: 'Save wrap-up' }).click();
      await expect(desk.getByText('No one is waiting for you')).toBeVisible({ timeout: 30000 }); // the desk is back on the queue
      await pause(page, THINK); // the voice page has no stream to say the call ended; its room closes with the call
      await kase.shot(page, '09-caller-ended');
      const [c, s] = [await saveCallAudio(page, kase.dir), await saveCallAudio(desk, kase.dir, 'call-audio-staff')]; // before "Skip", which starts a new session
      saved = true;
      expect(c, 'the caller side audio was recorded').toBeGreaterThan(10000);
      expect(s, 'the staff side audio was recorded').toBeGreaterThan(10000);
      await desk.getByRole('button', { name: 'Offline', exact: true }).click(); // leave the staff user not Ready for the next take
      await expect(desk.getByRole('button', { name: 'Offline', exact: true })).toHaveAttribute('aria-pressed', 'true');
      const skip = page.getByRole('button', { name: 'Skip' });
      if (await skip.count()) await skip.click();
    });
  } finally {
    if (!saved) { // a failed take still keeps its audio
      await saveCallAudio(page, kase.dir).catch(() => {});
      await saveCallAudio(desk, kase.dir, 'call-audio-staff').catch(() => {});
    }
  }
  for (const [v, a, j] of [['caller', 'call-audio', 'call-audio'], ['staff', 'call-audio-staff', 'call-audio-staff']])
    console.log(`mux: scripts/demo_mux.sh ${kase.dir}/${v}.webm ${kase.dir}/${a}.webm ${kase.dir}/${v}.mp4 --meta ${kase.dir}/${j}.json`);
});
