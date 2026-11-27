// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 30: a supervisor (demo-sup-1, Team Alpha) opens a live voice call between a caller and a staff member (demo-agent-1, same team), listens in, then whispers to the agent.
// Three contexts: caller (:8901) and staff (console /desk) as in demo 03, both with the audio mixer and the demo 03 "person" WAVs; the supervisor page is the recording. The video is the supervisor screen plus the narrator: no call audio is mixed (the supervisor page has no mixer).
// Spends 1 to 2 model calls, takes demo-agent-1's desk (ends Offline) and the call detail it opens writes an audit row. Refuses without DEMO_CONFIRM=1. Never run under DEMO_FIXTURES.
// Before the take: demo-agent-1 signed out of the desk elsewhere and no other agent Ready (as demo 03). WAVs: DEMO_SET=person PKI_DIR=... scripts/demo_caller_wavs.sh results/demo-out/wav-person.
// UNVERIFIED until a live run: the supervisor's LiveKit join from the console page (wsUrl reachable), and the desk banner of the whisper (asserted, not narrated).
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_WAVS=../results/demo-out/wav-person npx playwright test -c demo/playwright.config.mjs --headed demo/30-monitor.spec.mjs   (clips first: scripts/demo_narration.sh 30-monitor)
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/30-monitor $DEMO_OUT/30-monitor/supervisor.webm demos/30-monitor/30-monitor-demo.mp4
import { existsSync } from 'node:fs';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS, FIXTURES, pickOption } from './lib.mjs';
import { MIXER_INIT, say, waitAgentTurn } from './audio-mixer.mjs';
import { pause, THINK } from './ui.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { guard, begin, liveIds, newLiveCall, setReady, leaveOffline } from './sv-lib.mjs';

const ID = '30-monitor';
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-person`;
const LINES = ['person', 'reason', 'thanks', 'staff-hello', 'staff-help', 'staff-bye'];

test(`${ID} monitor: listen in and whisper on a live call`, async ({ kase }) => {
  guard({ fixtures: false, consoleUrl: CONSOLE, caller: true });
  if (FIXTURES) throw new Error('demo 30 places a live call: no fixture run');
  test.setTimeout(15 * 60 * 1000);
  const wav = (name) => `${WAVS}/${name}.wav`;
  const missing = LINES.filter((l) => !existsSync(wav(l)));
  if (missing.length) throw new Error(`missing WAVs: ${missing.join(', ')}. Run DEMO_SET=person scripts/demo_caller_wavs.sh "${WAVS}"`);

  const sup = await kase.open('supervisor');
  const staff = await kase.open('staff', { initScript: MIXER_INIT });
  const caller = await kase.open('caller', { initScript: MIXER_INIT });
  const [page, desk, cp] = [sup.page, staff.page, caller.page];
  // blur call and trace ids on every render so none reaches the video
  await page.addInitScript(() => setInterval(() => { for (const el of document.querySelectorAll('h1, h2, span, code, div, td, dd')) if (!el.children.length && (/[0-9a-f]{12,}/.test(el.textContent) || /^Call [0-9a-f]{4}$/.test(el.textContent.trim()))) el.style.filter = 'blur(8px)'; }, 100));
  const n = narrator(kase, loadLines(ID), { page });
  const logWrite = begin(kase.dir);
  const speak = async (from, to, name) => { const { start } = await say(from, wav(name)); await waitAgentTurn(to, start); await pause(to, THINK); };
  const monitor = page.getByRole('heading', { name: 'Monitor this call' });
  const stop = page.getByRole('button', { name: 'Stop monitoring' });
  let called = false;
  try {
    await signIn(sup.context, 'supervisor');
    await signIn(staff.context, 'agent');
    await desk.goto(`${CONSOLE}/desk`);
    await expect(desk.getByRole('heading', { name: 'Agent desk' })).toBeVisible();
    await setReady(desk);
    logWrite('demo-agent-1 presence: ready');
    await expect(desk.getByText('No one is waiting for you')).toBeVisible();

    // set the call up first: everything before the sync marker is cut from the recording
    const before = await liveIds(sup.context, CONSOLE);
    await cp.goto(CALLER);
    await cp.evaluate(() => { document.documentElement.style.zoom = '0.75'; });
    const tab = cp.getByRole('tab', { name: 'Call us' });
    if (await tab.count()) await tab.click();
    await cp.getByRole('radio', { name: /Talk to a person/ }).check();
    await cp.getByRole('button', { name: 'Call us', exact: true }).click();
    called = true;
    logWrite('one voice call placed on the person line');
    await expect(cp.getByText('On a call')).toBeVisible({ timeout: 60000 });
    await waitAgentTurn(cp, 0);
    const { start } = await say(cp, wav('person'));
    await waitAgentTurn(cp, start);
    const offer = desk.getByTestId('desk-offer');
    await expect(offer, 'the call is offered on the desk').toBeVisible({ timeout: 90000 });
    await offer.getByRole('button', { name: 'Accept' }).click();
    const active = desk.getByTestId('desk-active');
    await expect(active).toBeVisible({ timeout: 30000 });
    await active.getByRole('button', { name: 'Join audio' }).click(); // at once: the call returns to the queue after 15 s without audio
    await expect(desk.getByText('You are on the call.')).toBeVisible({ timeout: 15000 });
    const cid = await newLiveCall(sup.context, CONSOLE, before);

    await page.goto(`${CONSOLE}/wall`);
    await expect(page.getByRole('heading', { name: 'Live wall' })).toBeVisible();
    const row = page.locator(`[data-testid="wall-row"][data-call-id="${cid}"]`);
    await expect(row).toBeVisible({ timeout: 30000 });
    await n.marker();
    const intro = await n.say('intro', { wait: false });
    await speak(desk, cp, 'staff-hello'); // the two people keep talking while the supervisor is introduced
    await speak(cp, desk, 'reason');
    await intro.done();
    const opening = await n.say('row', { wait: false });
    await row.click();
    await expect(monitor).toBeVisible();
    await opening.done();
    await monitor.scrollIntoViewIfNeeded();
    await expect(page.getByText('Listen is silent: the caller and the agent cannot hear or see you.')).toBeVisible();
    await n.say('panel');

    const listening = await n.say('listen', { wait: false });
    await page.getByRole('button', { name: /^Listen in/ }).click();
    logWrite('supervisor listen-in started (audited by the server)');
    await expect(page.getByText('You are listening. Nobody can hear you.')).toBeVisible({ timeout: 30000 });
    await speak(desk, cp, 'staff-help');
    await listening.done();

    const whispering = await n.say('whisper', { wait: false });
    await stop.click();
    await page.getByRole('button', { name: /^Whisper to agent/ }).click();
    logWrite('supervisor whisper started (audited by the server)');
    await expect(page.getByText('Whisper is open. Your microphone is off until you press Talk.')).toBeVisible({ timeout: 30000 });
    await expect(desk.getByText('A supervisor is whispering to you. The caller cannot hear it.'), 'the desk shows the whisper banner').toBeVisible({ timeout: 45000 });
    await whispering.done();
    await speak(cp, desk, 'thanks');

    const talking = await n.say('talk', { wait: false });
    const talk = page.getByRole('button', { name: 'Talk', exact: true });
    await talk.click();
    await expect(page.getByText('You are talking to the agent only.')).toBeVisible({ timeout: 15000 });
    await pause(page, THINK);
    await talk.click();
    await expect(talk).toHaveAttribute('aria-pressed', 'false');
    await stop.click();
    await talking.done();
    await expect(page.getByRole('button', { name: /^Listen in/ })).toBeVisible();
    await n.say('audited');
    await n.say('end');
    await speak(desk, cp, 'staff-bye');
  } finally {
    n.write();
    if (await stop.isVisible().catch(() => false)) await stop.click().catch(() => {}); // the lease would end it within 90 s anyway
    if (called) { // end the call the staff way: Hand back to AI, wrap-up, then Offline
      const end = desk.getByRole('button', { name: 'Hand back to AI' });
      if (await end.isVisible().catch(() => false)) {
        await end.click().catch(() => {});
        await pickOption(desk, desk.getByRole('combobox', { name: 'How did it end' }), 'resolved').catch(() => {});
        await desk.getByRole('button', { name: 'Save wrap-up' }).click().catch(() => {});
        await expect(desk.getByText('No one is waiting for you')).toBeVisible({ timeout: 30000 }).catch(() => {}); // the desk is back on the queue
      }
      await cp.getByRole('button', { name: 'Skip' }).click({ timeout: 3000 }).catch(() => {});
    }
    await leaveOffline(desk);
  }
});
