// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 1: a caller reports a lost debit card in the caller page chat; a supervisor then reviews the call in the console (transcript, actions panel, own audit rows).
// Spends model calls and changes live demo state (the card ends up frozen, a replacement is ordered). Refuses without DEMO_CONFIRM=1.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/01-lost-card-chat.spec.mjs
// Persona values (customer id, date of birth) are read at run time from the seeded callers file; nothing is hard-coded or logged.
// Before each take, reseed (the bank has no unfreeze and the persona's debit card stays frozen after a run), then clear memory:
//   podman run --rm --network none --read-only --tmpfs /tmp --user app -e SYNAPSE_DEMO_SEED=1 -e DOB_PEPPER_FILE=/run/demo/dob_pepper -v synapse_callstate_state:/state -v <repo>/.secrets/demo/dob_pepper:/run/demo/dob_pepper:ro -v <private dir holding a copy of seed-callers.env>:/out localhost/synapse-app:latest python -m synapse.callstate seed-callers --db /state/state.db --out /out/seed-callers.env --reset
//   then copy that file back over .secrets/demo/seed-callers.env (mode 0600) and clear the callers' memory (console erasure page). No safe browser read of the card status exists, so the spec cannot check it.
// The one-time code is read from the page's demo phone panel and blurred on screen. Output: $DEMO_OUT/demo-01/ (video, screenshots).
import { readFileSync } from 'node:fs';
import { test, expect, signIn, CALLER, CONSOLE } from './lib.mjs';

const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Cy Demo';

// seed-callers.env rows are `key<TAB>name<TAB>value`; returns the persona's id and date of birth (never printed)
export function personaFrom(text, name) {
  const v = {};
  for (const line of text.split('\n')) {
    const [key, who, value] = line.split('\t');
    if (who === name && value) v[key] ??= value.trim();
  }
  if (!v['customer-id'] || !v.dob) throw new Error(`persona "${name}" has no customer-id and dob in the callers file`);
  return { id: v['customer-id'], dob: v.dob };
}

const pause = (page, ms) => page.waitForTimeout(ms);
const THINK = 2500; // a viewer's beat after each agent reply
const SUP_THINK = 4000; // longer beat on the supervisor side so the captions can be read
// slow, deterministic typing: 55..95 ms per key, no randomness
async function typeSlow(page, text) {
  for (const [i, ch] of [...text].entries()) await page.keyboard.type(ch, { delay: 55 + ((i * 37) % 41) });
}
async function caption(page, text) {
  await page.evaluate((t) => {
    let el = document.getElementById('demo-caption');
    if (!el) {
      el = document.createElement('div'); el.id = 'demo-caption';
      el.style.cssText = 'position:fixed;left:50%;bottom:12px;transform:translateX(-50%);z-index:99999;background:#111;color:#fff;font:600 16px system-ui;padding:8px 16px;border-radius:8px;max-width:90vw;opacity:.92';
      document.body.append(el);
    }
    el.textContent = t;
  }, text);
}

test('demo-01 lost card in chat: verify, freeze, order a replacement, supervisor review', async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model calls and changes live demo state (freezes a card). Set DEMO_CONFIRM=1.');
  const persona = personaFrom(readFileSync(CALLERS, 'utf8'), PERSONA);

  const { page } = await kase.open('caller');
  const bots = page.locator('.msg.bot .b');
  const reply = async (n, what) => { // wait for the n-th agent message, the typing dots to go, then a beat
    await expect(bots.nth(n - 1), what).toBeVisible({ timeout: 120000 });
    await settle();
    return (await bots.last().innerText()).trim();
  };
  const settle = async () => {
    await expect(page.locator('.typing')).toHaveCount(0, { timeout: 120000 });
    await page.evaluate(() => window.scrollTo(0, 0)); // keep the top of the chat in frame
    await pause(page, THINK);
  };
  // the agent's latest message once the typing dots are gone and it matches `re`; the last message, not a count, so a hand-over line or a repeat cannot shift it
  const lastMatching = async (re, what, timeout = 120000) => {
    let text = '';
    await expect.poll(async () => {
      text = (await bots.last().innerText().catch(() => '')).trim();
      return re.test(text) && (await page.locator('.typing').count()) === 0;
    }, { message: what, timeout, intervals: [500] }).toBe(true);
    await settle();
    return text;
  };
  const say = async (text) => { await page.locator('#msg').click(); await typeSlow(page, text); await page.keyboard.press('Enter'); };
  const secret = async (label, value, why) => {
    await expect(page.getByLabel(label, { exact: true }), why).toBeVisible({ timeout: 120000 });
    await page.locator('#secret').click(); await typeSlow(page, value); await page.keyboard.press('Enter'); // a password field: the screen shows dots
  };

  await test.step('1 open the caller page', async () => {
    await page.goto(CALLER);
    await page.evaluate(() => { document.documentElement.style.zoom = '0.75'; }); // CSSOM is allowed by the page's CSP, a style tag is not; the whole chat panel fits the frame
    await caption(page, 'A caller opens the help page');
    await expect(page.getByText('Not yet verified')).toBeVisible();
    await pause(page, THINK);
    const tab = page.getByRole('tab', { name: 'Chat with us' }); // exists only on narrow viewports
    if (await tab.count()) await tab.click();
    await expect(page.getByRole('region', { name: 'Chat with us' })).toBeVisible();
    await kase.shot(page, '01-chat-tab');
  });

  await test.step('2 report the lost card with the topic button', async () => {
    await caption(page, 'The caller says they lost their debit card');
    await page.getByRole('button', { name: 'Lost or stolen card' }).click();
    await expect(page.locator('.msg.me .b').first()).toHaveText('I lost my debit card.');
    await reply(1, 'the agent answers');
    await kase.shot(page, '02-first-reply');
  });

  await test.step('3 verify: customer id, date of birth, one-time code', async () => {
    await caption(page, 'The agent asks who the caller is: customer ID');
    await secret('Customer ID', persona.id, 'the id field appears');
    await expect(page.getByText('[customer ID withheld]')).toBeVisible();
    await caption(page, 'Date of birth (typed in a private field, never shown in the chat)');
    await secret('Date of birth', persona.dob, 'the date of birth field appears');
    await expect(page.getByText('[date of birth withheld]')).toBeVisible();
    await caption(page, 'A one-time code arrives on the caller\'s demo phone');
    await expect(page.getByRole('group', { name: /^Demo phone/ }), 'the demo phone panel is missing: the customer bundle must be built with VITE_DEMO_PHONE=1 (podman build --build-arg VITE_DEMO_PHONE=1)').toBeVisible({ timeout: 120000 });
    const code = page.locator('.phone .code'); // present only in the demo build; blurred so the recording shows no code
    await expect(code, 'the demo phone shows a code').toBeVisible({ timeout: 120000 });
    await code.evaluate((el) => { el.style.filter = 'blur(8px)'; });
    const digits = (await code.innerText()).trim();
    await pause(page, THINK);
    await secret('One-time code', digits, 'the code field appears');
    await expect(page.getByText('We have confirmed it is you')).toBeVisible({ timeout: 120000 });
    await expect(page.getByText(digits)).toHaveCount(0); // the code is not echoed in the chat
    await pause(page, THINK);
    await kase.shot(page, '03-verified');
  });

  await test.step('4 hand over to the lost-card team and freeze the card after a read-back', async () => {
    await caption(page, 'Verified. The agent goes straight to freezing the card');
    // the topic button already said the card is lost; the model sometimes adds a hand-over line first, then the code-driven read-back
    let readback = await lastMatching(/freeze/i, 'the read-back', 45000).catch(async () => {
      await say('Please freeze my debit card.');
      return lastMatching(/freeze/i, 'the read-back after asking');
    });
    expect(readback, 'the agent reads the card back and asks').toMatch(/go ahead|do you want me|would you like me/i);
    await caption(page, 'The agent reads it back. Nothing changes until the caller says yes');
    await say('Yes, freeze it.');
    const done = await lastMatching(/frozen|already|sorry|can't tell/i, 'the freeze outcome');
    expect(done, 'the freeze is confirmed').toMatch(/frozen/i);
    await kase.shot(page, '04-frozen');
  });

  await test.step('5 order a replacement after a second read-back', async () => {
    // the agent does not offer a replacement after the freeze: the caller asks. Its yes must be a plain one: "yes, please order it" is judged unclear (order is not a restating word)
    await caption(page, 'The caller asks for a replacement card');
    await say('I would also like a replacement card, please.');
    const readback = await lastMatching(/(replacement|new card)[\s\S]*go ahead/i, 'the order read-back');
    await caption(page, 'The agent reads the order back. Nothing happens until the caller says yes');
    await say('Yes, please go ahead.');
    const done = await lastMatching(/on its way|already|sorry|plain yes|can't tell/i, 'the order outcome');
    expect(done, 'reseed needed: stale order').not.toMatch(/already been ordered/i); // a card_orders row left by an earlier run
    expect(done, 'the order is placed').toMatch(/replacement[^.]*on its way/i);
    expect(done, 'a new message, not the read-back again').not.toBe(readback);
    await kase.shot(page, '05-replacement-ordered');
  });

  // a second browser context: the supervisor, who never sees the caller's date of birth or codes.
  // The wall loads live calls only; an ended call shows under "Ended" only if the page was open while it was live, so open it before the chat ends.
  const sup = await kase.open('supervisor');
  await signIn(sup.context, 'supervisor');
  const s = sup.page;
  await s.goto(`${CONSOLE}/wall`);
  // the console's call list does not carry the channel yet (CallBase in console/calls_api.py has no channel field), so a chat shows as "Call": pick the newest row, not a "Chat" one
  await expect(s.getByTestId('wall-row').first(), 'the live chat is on the wall').toBeVisible({ timeout: 60000 });
  await caption(s, 'A supervisor watches the live wall: is the agent handling this call correctly?');

  await test.step('6 end the chat', async () => {
    await caption(page, 'The caller ends the chat');
    await page.getByRole('button', { name: 'End chat' }).first().click();
    await page.getByRole('alert').getByRole('button', { name: 'End chat' }).click();
    await expect(page.getByText('Chat ended')).toBeVisible({ timeout: 30000 });
    await pause(page, THINK);
    await kase.shot(page, '06-ended');
  });

  await test.step('7 supervisor reviews the call in the console', async () => {
    await s.getByRole('button', { name: 'Ended' }).click(); // the wall's state filter
    const row = s.getByTestId('wall-row').first(); // newest first; one click opens a row
    await expect(row, 'the ended chat is on the wall').toBeVisible({ timeout: 60000 });
    await row.click();
    await expect(s.getByText('Call ended')).toBeVisible({ timeout: 30000 });
    await expect(s.getByTestId('call-detail-turn').first(), 'the transcript is shown').toBeVisible();
    const transcript = await s.getByRole('log', { name: 'Call transcript' }).innerText();
    expect(transcript, 'the date of birth is masked').not.toContain(persona.dob);
    expect(transcript, 'the customer id is masked').not.toContain(persona.id);
    await caption(s, 'After the chat: the full transcript. Their date of birth and customer ID are masked.');
    await pause(s, SUP_THINK);
    await kase.shot(s, '07-call-detail');
    const actions = s.getByTestId('call-actions'); // what the agent did to the account
    await expect(actions, 'the actions panel is shown').toBeVisible({ timeout: 30000 });
    await expect(actions.locator('[data-testid=call-actions-row][data-action=freeze_card][data-outcome=done]')).toBeVisible();
    await expect(actions.locator('[data-testid=call-actions-row][data-action=order_card][data-outcome=done]')).toBeVisible();
    await actions.scrollIntoViewIfNeeded();
    await caption(s, 'What the agent actually did to the caller\'s account: froze the card, ordered a replacement.');
    await pause(s, SUP_THINK);
    await kase.shot(s, '07-call-actions');
  });

  await test.step('8 the audit log records the supervisor\'s own views', async () => {
    await s.goto(`${CONSOLE}/audit`);
    await caption(s, 'Every supervisor view is logged too.');
    const table = s.getByRole('table', { name: 'Audit log' });
    await expect(table).toBeVisible({ timeout: 30000 });
    // the console audit lists staff actions, not the caller's tool calls; the demo server has no tool-call chain to verify
    await expect(table.getByRole('cell', { name: 'calls.watch', exact: true }).first(), 'the actions panel view is audited').toBeVisible();
    await expect(table.getByRole('cell', { name: 'login', exact: true }).first(), "the supervisor's sign-in is logged").toBeVisible();
    await pause(s, SUP_THINK);
    await kase.shot(s, '08-audit');
  });
});
