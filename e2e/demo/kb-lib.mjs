// Shared by the knowledge demos (KB02 to KB04): the admin's document API, and one customer chat seat on a line.
// The office-file builders are in kb-files.mjs (pure, tested offline). This file needs the live stack.
import { expect, CALLER, CONSOLE } from './lib.mjs';
import { narrator } from './narrate.mjs';
import { chapterCard } from './cards.mjs';
export { makePdf, makeDocx } from './kb-files.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';

// call ids, trace ids and the document hash are cut to dots plus their last 4 characters as they enter the DOM (j5's pattern)
export const BLUR_IDS = `const mask = (t) => t.replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4));
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;
export const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag stays for the whole video

// ---- the admin's document API (cookies from signIn on this context; hdr from its csrf token) ----
export function adminApi(context, csrf) {
  const hdr = { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin };
  const api = (path, init = {}) => context.request.fetch(`${CONSOLE}/api${path}`, { headers: hdr, ...init });
  return { api, docs: async () => (await (await api('/documents')).json()).documents, remove: (id) => api(`/documents/${id}`, { method: 'DELETE' }) };
}
export const docRow = (p, name) => p.getByRole('table', { name: 'Knowledge documents' }).getByRole('row').filter({ has: p.getByRole('cell', { name, exact: true }) });

// The customer page shows no citation, so a reply is judged by its words. lines.knowledge_refusal() starts the only "no answer" reply.
export const REFUSAL = /Sorry, I don't have that in our bank.s information/;
// the newest bot message after `before` that is the refusal ('none') or matches `expected` ('answered'); the greeting is neither
export async function replyState(bots, typing, before, expected) {
  const texts = await bots.allInnerTexts();
  for (let index = texts.length - 1; index >= before; index--) {
    if (REFUSAL.test(texts[index])) return { seen: 'none', index };
    if (expected.test(texts[index]) && !(await typing.count())) return { seen: 'answered', index };
  }
  return { seen: 'wait', index: texts.length - 1 };
}

// ---- one customer seat: a fresh browser on the customer page, anonymous (no sign-in), one chat at a time on a line ----
export async function customerSeat(kase, lines, log, label) {
  const { page } = await kase.open(label);
  page.setDefaultTimeout(30000);
  const n = narrator(kase, lines, { page, seat: label, dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  await page.goto(CALLER);
  await mark(page);
  const tab = page.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
  if (await tab.isVisible()) await tab.click();
  const chat = page.getByRole('region', { name: 'Chat with us' });
  await expect(chat).toBeVisible({ timeout: 30000 });
  const bots = page.locator('.msg.bot .b'), typing = page.locator('.typing');
  let open = false;
  const settle = async () => { // typing dots gone and no new agent message for 1 s
    let seen = -1;
    for (;;) {
      await expect(typing).toHaveCount(0, { timeout: 120000 });
      const k = await bots.count();
      if (k === seen) return;
      seen = k;
      await pause(page, 1000);
    }
  };
  const seat = {
    page, n, chat, bots,
    async pickLine(id, name) { // the line radio sets the line the next chat starts on
      const radio = page.getByRole('radio', { name: new RegExp(`^${name}`) });
      await expect(radio, `the line "${name}" is offered`).toBeVisible({ timeout: 30000 });
      await n.show(id, radio.locator('xpath=ancestor::label[1]'), () => radio.check(), { actAt: 1800, hold: 1000, pad: 4 });
      await expect(radio).toBeChecked();
    },
    // types the question on the current line and waits for the reply. `seen` is 'answered' (matches `expected`), 'none' (the refusal) or 'wait'
    async ask(id, text, expected) {
      const before = await bots.count();
      await page.evaluate(() => window.scrollTo(0, 0));
      const msg = page.locator('#msg');
      await n.show(id, msg, async () => { await msg.click(); await typeSlow(page, text); }, { actAt: 1500, hold: 0 });
      await page.keyboard.press('Enter');
      open = true;
      await expect.poll(async () => (await replyState(bots, typing, before, expected)).seen, { timeout: 120000, intervals: [500] }).not.toBe('wait').catch(() => {});
      await settle();
      const { seen, index } = await replyState(bots, typing, before, expected);
      const reply = bots.nth(index);
      await reply.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      return { seen, reply, text: (await reply.innerText()).trim() };
    },
    async end() {
      await chat.locator('header').getByRole('button', { name: 'End chat', exact: true }).click();
      await clearPointer(page);
      await page.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
      await expect(chat.getByText('Chat ended'), 'the chat ended').toBeVisible({ timeout: 30000 });
      open = false;
    },
    async newChat() { await chat.getByRole('button', { name: 'Start a new chat' }).click(); await pause(page, 600); },
    isOpen: () => open,
    chapter: (spec) => chapterCard(page, n, spec, { ms: 2400 }),
  };
  return seat;
}
