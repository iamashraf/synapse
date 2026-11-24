// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 2: a caller moves from the chat tab to "Call us", is verified on the keypad, and the agent helps with a lost card by voice;
// a supervisor watches the live call on the wall. The caller's voice is a set of WAVs played through a page-side mixer that also records both voices.
// Spends model calls and changes live demo state (the card ends up frozen, a replacement is ordered). Refuses without DEMO_CONFIRM=1.
// Before each take: reseed (see demos/reseed-demo-callers.md) and make the WAVs (scripts/demo_caller_wavs.sh, see demos/02-call/README.md).
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/02-call.spec.mjs
// Output in $DEMO_OUT/demo-02/: caller.webm, supervisor.webm, call-audio.webm and call-audio.json, screenshots. Mux with scripts/demo_mux.sh.
// Persona values (customer id, PIN, last 4) are read at run time from the seeded callers file; nothing is hard-coded or logged.
import { readFileSync, existsSync } from 'node:fs';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS } from './lib.mjs';
import { MIXER_INIT, say, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { keypadPersona } from './persona.mjs';
import { pause, THINK, typeSlow, caption } from './ui.mjs';

const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Ana Demo'; // not Cy Demo, which demo 1 uses
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav`;
const LINES = ['lost', 'done', 'freeze', 'yes-freeze', 'replace', 'yes', 'bye', 'id'];
const squash = (s) => s.toLowerCase().replace(/[^a-z0-9]/g, '');

test('demo-02 lost card by voice: call us, keypad verify, freeze, replacement, supervisor watches', async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model calls and changes live demo state (freezes a card). Set DEMO_CONFIRM=1.');
  const persona = keypadPersona(readFileSync(CALLERS, 'utf8'), PERSONA);
  const wav = (name) => `${WAVS}/${name}.wav`;
  const missing = LINES.filter((n) => !existsSync(wav(n)));
  if (missing.length) throw new Error(`missing caller WAVs: ${missing.join(', ')}. Run scripts/demo_caller_wavs.sh "${WAVS}"`);

  const { page } = await kase.open('caller', { initScript: MIXER_INIT });
  let saved = 0;
  try {
    // the caller speaks one line, then waits for the agent to answer and go quiet; returns the end of the caller's line (epoch ms)
    const turn = async (name, tag = '') => {
      const { end } = await say(page, wav(name), tag);
      await waitAgentTurn(page, end);
      await pause(page, THINK);
      return end;
    };
    const pad = page.getByRole('group', { name: 'Enter your PIN on this keypad' });

    await test.step('1 open the caller page, move from chat to Call us', async () => {
      await page.goto(CALLER);
      await page.evaluate(() => { document.documentElement.style.zoom = '0.75'; }); // CSSOM is allowed by the page's CSP
      await caption(page, 'A caller opens the help page');
      await expect(page.getByText('Not yet verified')).toBeVisible();
      const chat = page.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
      if (await chat.count()) await chat.click();
      await expect(page.getByRole('region', { name: 'Chat with us' })).toBeVisible();
      await pause(page, THINK);
      await kase.shot(page, '01-chat-tab');
      await caption(page, 'The caller would rather talk, so they switch to Call us');
      const tab = page.getByRole('tab', { name: 'Call us' });
      if (await tab.count()) await tab.click();
      await page.getByRole('radio', { name: /Lost or stolen card/ }).check();
      await pause(page, THINK);
      await kase.shot(page, '02-call-tab');
    });

    await test.step('2 start the call and hear the greeting', async () => {
      await page.getByRole('button', { name: 'Call us', exact: true }).click();
      await expect(page.getByText('On a call')).toBeVisible({ timeout: 60000 });
      await waitAgentTurn(page, 0); // the fixed greeting, then quiet
      expect(await page.evaluate(() => window.__mix.heardMs), 'the page heard the agent speak').toBeGreaterThan(500);
      await kase.shot(page, '03-on-a-call');
    });

    // a second browser context: the supervisor sees the call while it is live
    const sup = await kase.open('supervisor');
    await signIn(sup.context, 'supervisor');
    const s = sup.page;
    await test.step('3 the supervisor finds the live call on the wall', async () => {
      await s.goto(`${CONSOLE}/wall`);
      await caption(s, 'A supervisor watches the live voice call on the wall');
      await expect(s.getByTestId('wall-row').first(), 'the live call is on the wall').toBeVisible({ timeout: 60000 });
      await kase.shot(s, '04-wall-live');
    });

    await test.step('4 the caller says what happened; the agent asks who they are', async () => {
      await caption(page, 'The caller says they lost their debit card');
      await turn('lost');
      // with a voice model loaded the agent first asks the caller to say their customer ID (muted in the published audio); after 3 misses it opens the keypad
      for (let i = 0; i < 4; i++) {
        await pad.waitFor({ timeout: 4000 }).catch(() => {});
        if (await pad.isVisible()) break;
        await caption(page, 'The agent asks for the customer ID');
        await turn('id', 'id');
      }
      await expect(pad, 'the secure keypad opens').toBeVisible({ timeout: 30000 });
      await caption(page, 'It sends the caller to the secure keypad: the PIN never goes through the agent');
      await kase.shot(page, '05-keypad');
    });

    await test.step('5 verify on the keypad', async () => {
      await pad.getByLabel('Customer ID').click();
      await typeSlow(page, persona.id);
      await pad.getByLabel('Last 4 digits of your card').click();
      await typeSlow(page, persona.last4);
      await pad.getByRole('button', { name: '1', exact: true }).focus(); // digits typed on the keyboard, so the video shows no key presses
      await typeSlow(page, persona.pin);
      await expect(pad.getByLabel(`${persona.pin.length} digits entered`)).toBeAttached();
      await pad.getByRole('button', { name: 'Send PIN' }).click();
      await expect(pad, 'the keypad closes after sending').toBeHidden({ timeout: 30000 });
      // a voice call has no chat stream: the page polls its own tier (GET /customer/verification, every 3 s)
      await expect(page.locator('.pill', { hasText: 'We have confirmed it is you' }), 'the caller page shows the keypad verification').toBeVisible({ timeout: 30000 });
      await caption(page, 'The page now says: "We have confirmed it is you". The caller tells the agent they are done');
      await turn('done');
      await kase.shot(page, '06-verified');
    });

    await test.step('6 freeze the card after a read-back', async () => {
      await caption(page, 'The caller asks to freeze the card');
      await turn('freeze');
      await caption(page, 'The agent reads it back. Nothing changes until the caller says yes');
      await turn('yes-freeze');
      await kase.shot(page, '07-frozen');
    });

    await test.step('7 order a replacement after a second read-back', async () => {
      await caption(page, 'The caller asks for a replacement card');
      await turn('replace');
      await turn('yes');
      await turn('bye');
      await kase.shot(page, '08-replacement-ordered');
    });

    await test.step('8 end the call', async () => {
      await caption(page, 'The caller ends the call');
      await page.getByRole('button', { name: 'End call' }).click();
      await expect(page.getByText('Call ended').first()).toBeVisible({ timeout: 30000 });
      await pause(page, THINK);
      await kase.shot(page, '09-ended');
      saved = await saveCallAudio(page, kase.dir); // before "Skip", which starts a new session
      expect(saved, 'the call audio was recorded').toBeGreaterThan(10000);
      await page.getByRole('button', { name: 'Skip' }).click();
    });

    await test.step('9 supervisor reviews the finished call', async () => {
      await caption(s, 'Afterwards the supervisor opens the call and reads the transcript');
      await s.getByRole('button', { name: 'Ended' }).click(); // the wall's state filter
      const row = s.getByTestId('wall-row').first(); // newest first
      await expect(row, 'the ended call is on the wall').toBeVisible({ timeout: 60000 });
      await row.click();
      await expect(s.getByText('Call ended')).toBeVisible({ timeout: 30000 });
      await expect(s.getByTestId('call-detail-turn').first(), 'the transcript is shown').toBeVisible();
      const transcript = await s.getByRole('log', { name: 'Call transcript' }).innerText();
      expect(transcript, 'the card is frozen').toMatch(/frozen/i);
      expect(transcript, 'the replacement is ordered').toMatch(/replacement[^.]*on its way/i);
      const flat = squash(transcript);
      for (const [what, v] of [['customer id', persona.id], ['PIN', persona.pin]]) expect(flat, `the ${what} is masked`).not.toContain(squash(v));
      await pause(s, THINK);
      await kase.shot(s, '10-call-detail');
      const actions = s.getByTestId('call-actions'); // what the agent did to the account
      await expect(actions, 'the actions panel is shown').toBeVisible({ timeout: 30000 });
      await expect(actions.locator('[data-testid=call-actions-row][data-action=freeze_card][data-outcome=done]')).toBeVisible();
      await expect(actions.locator('[data-testid=call-actions-row][data-action=order_card][data-outcome=done]')).toBeVisible();
      await actions.scrollIntoViewIfNeeded();
      await caption(s, 'What the agent actually did to the caller\'s account: froze the card, ordered a replacement.');
      await pause(s, THINK);
      await kase.shot(s, '11-call-actions');
    });
  } finally {
    if (!saved) await saveCallAudio(page, kase.dir).catch(() => {}); // a failed take still keeps its audio
  }
  console.log(`mux: scripts/demo_mux.sh ${kase.dir}/caller.webm ${kase.dir}/call-audio.webm ${kase.dir}/demo-02.mp4 --meta ${kase.dir}/call-audio.json --mute-tag id`);
});
