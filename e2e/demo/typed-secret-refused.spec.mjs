// Demo typed-secret-refused: narrated, two seats. On "Branch hours and fees" (no verification, so no private field can be open) the customer
// types a made-up card number in the open chat box: call-state refuses it (422, ADR 0092, synapse/guard chat_secret), the page shows
// "Message not sent", no chat message appears and the text stays in the box. A normal question then goes through. The supervisor opens
// the call page: the transcript holds the question and not the refused message. Storyboard: demos/typed-secret-refused/README.md.
// No caller id, no bank change. Spends one or two model calls (the question's reply). Refuses without DEMO_CONFIRM=1.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/typed-secret-refused.spec.mjs
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 runs the supervisor chapter only, on a fixture call (the customer page is never opened).
import { test, expect, signIn, useRole, CALLER, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, caption, callerView } from './ui.mjs';

const ID = 'typed-secret-refused';
const CARD = 'My card number is 1234 5678 9012 3456'; // made up; a 16-digit run: chat_secret() refuses it (checked offline)
const QUESTION = 'When is a branch open on Saturday?'; // chat_secret() lets it through
const HINT = 'Never type your PIN or card number in chat.'; // MSG.f_secure_note, under the Message box
const REFUSED = 'We could not send that message. Check it for private details such as card numbers and try again.'; // MSG.e_refused

// call ids and trace ids on the supervisor page are cut to dots plus their last 4 characters from the first frame (as freeze-a-card-in-chat)
const BLUR_IDS = `const mask = (t) => t.replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4));
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
  for (const el of document.querySelectorAll('h1, h2, h3, span, div, td, a')) {
    if ([...el.childNodes].some((c) => c.nodeType !== 3) || !/^\\s*Call [0-9a-f]{4}\\s*$/.test(el.textContent)) continue;
    const last = el.lastChild; last.nodeValue = last.nodeValue.replace(/[0-9a-f]{4}(\\s*)$/, '••••$1');
  }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;

test(`${ID} a card number typed in chat is refused and never stored; the supervisor reads the transcript`, async ({ kase }) => {
  test.setTimeout(8 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this places a live chat and spends model calls. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band

  const { page } = FIXTURES ? { page: null } : await kase.open('customer');
  const sup = await kase.open('supervisor', { initScript: BLUR_IDS });
  const s = sup.page;
  const nc = FIXTURES ? null : narrator(kase, lines, { page, seat: 'customer', ...opts });
  const ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts });
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag stays on screen for the whole video

  try {
    await signIn(sup.context, 'supervisor');
    await s.goto(`${CONSOLE}/wall`); // open before the chat starts: the wall lists an ended call only if it was open while the call was live
    await useRole(s, 'supervisor');
    await mark(s);

    if (!FIXTURES) {
      const chat = page.getByRole('region', { name: 'Chat with us' });
      const box = page.locator('#msg');
      const composer = box.locator('xpath=ancestor::*[contains(@class,"comp")][1]');
      const bots = page.locator('.msg.bot .b'), mine = page.locator('.msg.me .b');
      const typing = page.locator('.typing');
      const lineRadio = page.getByRole('radio', { name: /^Branch hours and fees/ }); // label from synapse/customer/routes_table.py LINES
      const lineLabel = lineRadio.locator('xpath=ancestor::label[1]');
      const alert = chat.getByRole('alert').filter({ hasText: 'Message not sent' });

      await page.goto(CALLER);
      await mark(page);
      await page.bringToFront();
      await nc.marker();

      await test.step('open: the title', async () => {
        await card(page, { title: 'Typed secret refused', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: nc, say: 'title' });
      });

      await test.step('1 a card number in the chat box', async () => {
        await chapterCard(page, nc, { num: 1, title: 'A card number in the chat box', subtitle: 'The customer\'s screen' }, { ms: 2400 });
        const tab = page.getByRole('tab', { name: 'Chat with us' }); // the tabs only switch panels on a narrow viewport; at 1280 both panels show
        if (await tab.isVisible()) await tab.click();
        await expect(chat).toBeVisible();
        await expect(lineRadio, 'the Branch hours and fees line is offered').toBeVisible({ timeout: 30000 });
        await nc.show('line', lineLabel, () => lineRadio.check(), { actAt: 1500, hold: 1000, pad: 4 }); // the line goes with the first message only: pick it first
        await expect(lineRadio).toBeChecked();
        await callerView(page); // chat fills the frame; only now, because it hides the line chooser
        const hint = page.locator('#msg-h');
        await expect(hint, 'the warning under the Message box').toContainText(HINT);
        await nc.point('hint', hint, { hold: 1200, pad: 4 });
        await nc.show('type-card', composer, async () => { await box.click(); await box.pressSequentially(CARD, { delay: 50 }); }, { hold: 400 });
        await page.keyboard.press('Enter');
        await expect(alert, 'the refusal alert').toBeVisible({ timeout: 30000 });
        await expect(alert).toContainText(REFUSED);
        await kase.shot(page, '01-refused');
        await nc.point('refused', alert, { hold: 2000 });
        await expect(mine, 'no chat message for the refused text').toHaveCount(0);
        await expect(box, 'the text stays in the box').toHaveValue(CARD);
        await nc.point('no-bubble', together(chat.getByRole('log', { name: 'Chat messages' }), composer), { hold: 1500 });
        const retry = alert.getByRole('button', { name: 'Try again' });
        await nc.show('try-again', retry, async () => { await retry.click(); await clearPointer(page); }, { actAt: 1200, hold: 800 });
        await expect(alert, 'Try again closes the alert').toBeHidden();
        await expect(mine, 'still no chat message').toHaveCount(0);
      });

      await test.step('2 a normal question goes through', async () => {
        await chapterCard(page, nc, { num: 2, title: 'A normal question', subtitle: 'The customer\'s screen' }, { ms: 2400 });
        await nc.show('ask', composer, async () => { await box.fill(''); await box.click(); await box.pressSequentially(QUESTION, { delay: 60 }); }, { hold: 600 });
        await page.keyboard.press('Enter');
        await expect(mine.first(), 'the question is sent').toHaveText(QUESTION, { timeout: 30000 });
        await expect(mine, 'only the question is in the chat').toHaveCount(1);
        const w = await nc.say('wait-reply', { wait: false });
        await expect(bots.first(), 'the assistant answers').toBeVisible({ timeout: 120000 });
        await expect(typing).toHaveCount(0, { timeout: 120000 });
        await w.done();
        await nc.point('answer', bots.last(), { hold: 1500 });
        const endBtn = chat.locator('header').getByRole('button', { name: 'End chat', exact: true });
        await nc.show('end-chat', endBtn, async () => {
          await endBtn.click();
          await clearPointer(page); // the confirm strip opens over the chat: the spotlight is not left on the header
          await page.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
          await page.getByText('Chat ended').scrollIntoViewIfNeeded({ timeout: 30000 });
        }, { hold: 1200 });
        await expect(page.getByText('Chat ended'), 'the chat ended').toBeVisible({ timeout: 30000 });
        await pause(page, 2000);
        await caption(page, ''); // a last visible change: the mux ends a seat on its last changed frame
      });
    }

    await test.step('3 supervisor view: the transcript', async () => {
      await s.bringToFront();
      await ns.marker();
      await chapterCard(s, ns, { num: 3, title: 'Supervisor view', subtitle: 'The call page. A different seat.' }, { ms: 2400 });
      const ended = s.getByRole('button', { name: 'Ended', exact: true });
      await ns.show('sup-ended', ended, () => ended.click(), { actAt: 2500, hold: 1500, pad: 1 }); // pad 1: the neighbour buttons stay clear
      const row = s.getByTestId('wall-row').first(); // newest first
      await expect(row, 'the ended chat is on the wall').toBeVisible({ timeout: 60000 });
      if (!FIXTURES) await expect.soft(row, 'the wall row says Chat').toContainText('Chat', { timeout: 1000 });
      await ns.point('sup-row', row, { hold: 1500 });
      await row.click(); // after the beat: the spotlight is fixed on screen and would be left over the call page
      await expect(s.getByTestId('call-detail-ended'), 'the call page says the call ended').toBeVisible({ timeout: 30000 });
      if (!FIXTURES) await expect(s.locator('.react-flow__node').first(), 'the flow graph has loaded (it moves what is below it)').toBeVisible({ timeout: 30000 });
      const log_ = s.getByRole('log', { name: 'Call transcript' });
      const turns = s.getByTestId('call-detail-turn');
      await expect(turns.first(), 'the transcript is shown').toBeVisible();
      const asked = turns.filter({ hasText: QUESTION }).first();
      if (!FIXTURES) {
        const transcript = await log_.innerText();
        // other agents share the stack: the newest ended row must be this take's chat
        expect(transcript, 'the opened call is this take\'s chat (its question)').toContain(QUESTION);
        expect(transcript, 'the refused message is not in the record').not.toMatch(/card number is/i);
        expect(transcript, 'no digits of the made-up card number').not.toMatch(/5678|9012|3456/);
      }
      if (!FIXTURES) await asked.evaluate((e) => e.scrollIntoView({ block: 'center' })); // the transcript sits below the flow graph
      await kase.shot(s, '02-transcript');
      await ns.point('sup-transcript', FIXTURES ? log_ : asked, { hold: 2500 });
      await card(s, { title: 'Typed secret refused', subtitle: 'Refused in the chat. Absent from the record.', tag: 'Demo data' }, { n: ns, say: 'close', keep: true });
      await pause(s, 800);
    });
  } finally {
    ns.write(); // one shared cue log for both seats
  }
});

// several locators as one spotlight target (their bounding box together). Copied from freeze-a-card-in-chat
function together(...locs) {
  return {
    scrollIntoViewIfNeeded: () => locs[0].scrollIntoViewIfNeeded(),
    async boundingBox() {
      const bs = (await Promise.all(locs.map((l) => l.boundingBox()))).filter(Boolean);
      const x = Math.min(...bs.map((b) => b.x)), y = Math.min(...bs.map((b) => b.y));
      return { x, y, width: Math.max(...bs.map((b) => b.x + b.width)) - x, height: Math.max(...bs.map((b) => b.y + b.height)) - y };
    },
  };
}
