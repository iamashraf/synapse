// Demo j5: answers from approved documents, narrated, three seats. The admin uploads a short Markdown document as a draft and approves it;
// a customer who is not verified asks about it in chat and the reply lists it under Sources; the supervisor opens the answer on the Answers page.
// Storyboard: demos/j5-answers-from-documents/README.md. Built from the old 16-doc-approve and 18-answers specs (17-retrieval is one item on the end card).
// Proof moments: "is waiting for approval", the Draft panel note, "Approved. The knowledge agent can now find it.", Sources naming the document title,
// the answer row (Grounded), "Citation: Pass", the passage of the document marked Cited.
// Changes live state for good: the approved document cannot be withdrawn from the console. Spends model calls (one chat). Refuses without DEMO_CONFIRM=1.
// Before each take: no document titled TITLE may be approved yet (the take refuses, so Sources can only name this take's document). A re-take needs the owner step in the README.
// Clips: scripts/demo_narration.sh j5-answers-from-documents
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/j5-answers-from-documents.spec.mjs
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/j5-answers-from-documents demos/j5-answers-from-documents/j5-answers-from-documents-demo.mp4 --seat admin=$DEMO_OUT/j5-answers-from-documents/admin.webm --seat customer=$DEMO_OUT/j5-answers-from-documents/customer.webm --seat supervisor=$DEMO_OUT/j5-answers-from-documents/supervisor.webm
// UNVERIFIED until a live take: the whole path. Old 16 and 18 were written but never recorded.
import { test, expect, signIn, CALLER, CONSOLE } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';
import { logWrite } from './desk-common.mjs';

const ID = 'j5-answers-from-documents';
const DOC = 'demo-accessible-statements';
const TITLE = 'Statements in large print, braille or audio'; // no bank document covers this topic (knowledge/docs), so a source with this title is this take's upload
// no digits: the preview hides numbers. No identifiers in headings: the loader refuses a heading that holds an id not in the file name
const BODY = `# ${TITLE}

## Who can ask

Any customer can ask for statements and letters in large print, in braille or as an audio recording. There is no charge for this.

## How to ask

Ask in chat, on the phone or at a service centre. The first statement in the new format arrives within ten working days. Later statements and letters come in the same format until you ask us to change it.
`;
const QUESTION = 'Can I get my bank statements in braille?';

// call ids and trace ids (the answer's Ids panel), and the document hash, are cut to dots plus their last 4 characters as soon as they enter the DOM. Same as j1
const BLUR_IDS = `const mask = (t) => t.replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4));
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;

// small text that a beat names is zoomed with a constructed sheet (a <style> tag may be blocked by the CSP)
const zoom = (page, css) => page.evaluate((c) => { const sh = new CSSStyleSheet(); sh.replaceSync(c); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; }, css);

test(`${ID} answers from approved documents: upload, approve, a customer asks, the supervisor checks`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this approves a document that cannot be withdrawn and spends model calls. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };

  const adm = await kase.open('admin', { initScript: BLUR_IDS });
  const a = adm.page;
  const { page: c } = await kase.open('customer');
  const sup = await kase.open('supervisor', { initScript: BLUR_IDS });
  const s = sup.page;
  const top = { top: 12 }, tailMs = 1100; // >= 1.0 s between lines; captions in the top band
  const na = narrator(kase, lines, { page: a, dir: kase.dir, seat: 'admin', log, captionPos: top, tailMs, gap: 0 });
  const nc = narrator(kase, lines, { page: c, dir: kase.dir, seat: 'customer', log, captionPos: top, tailMs, gap: 0 });
  const ns = narrator(kase, lines, { page: s, dir: kase.dir, seat: 'supervisor', log, captionPos: top, tailMs, gap: 0 });
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag stays on screen for the whole video
  const captionPx = async (p) => { const px = await p.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize); expect(px, 'captions are 22 px').toBe('22px'); };

  let hdr = null, uploaded = false, approved = false, chatOpen = false;
  const endChat = async () => {
    await c.getByRole('button', { name: 'End chat', exact: true }).first().click();
    await c.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
    await expect(c.getByText('Chat ended')).toBeVisible({ timeout: 30000 });
    chatOpen = false;
  };

  try {
    // off camera, before any marker: read the live state, refuse a take that cannot show the story
    const csrf = await signIn(adm.context, 'admin');
    hdr = { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin };
    await a.goto(`${CONSOLE}/knowledge/documents`);
    const table = a.getByRole('table', { name: 'Knowledge documents' });
    await expect(a.getByText(/^\d+ documents?$/)).toBeVisible({ timeout: 30000 });
    const rowOf = (name) => table.getByRole('row').filter({ has: a.getByRole('cell', { name, exact: true }) });
    const sameTitle = table.getByRole('row').filter({ has: a.getByRole('cell', { name: TITLE, exact: true }) }).filter({ hasText: 'Approved' });
    if (await sameTitle.count()) throw new Error(`a document titled "${TITLE}" is already approved, so Sources could name it instead of this take's upload. The console cannot withdraw it. Nothing was changed. See the README (Reproduce).`);
    if (await rowOf(DOC).count()) { // only a draft can be left here (an approved one has the title above): never searchable, safe to delete
      logWrite(kase.dir, `delete leftover draft ${DOC}`);
      expect((await adm.context.request.delete(`${CONSOLE}/api/documents/${DOC}`, { headers: hdr })).status(), 'delete the leftover draft').toBe(200);
      await a.reload();
      await expect(rowOf(DOC)).toHaveCount(0, { timeout: 30000 });
    }
    await signIn(sup.context, 'supervisor');
    await s.goto(`${CONSOLE}/knowledge/answers`);
    const answers = s.getByRole('table', { name: 'Knowledge answers' });
    await expect(answers).toBeVisible({ timeout: 30000 });
    const asked = () => answers.getByRole('row').filter({ hasText: QUESTION });
    const before = await asked().count(); // earlier takes leave rows; the new one is waited for below
    await c.goto(CALLER);
    await zoom(c, '.msg .srcs li { zoom: 1.4 }'); // Sources is 12 px: about 17 px in the video
    await mark(c); await mark(a);
    await a.bringToFront();
    await na.marker();

    await test.step('open: the outcome, the title, the problem', async () => {
      await card(a, { title: 'An answer from a document approved today', subtitle: 'Then opened by a supervisor', tag: 'Demo data' }, { n: na, say: ['cold-1', 'cold-2'] });
      await captionPx(a);
      await card(a, { title: 'Answers from approved documents', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: na, say: ['title', 'problem', 'seats'] });
    });

    await test.step('1 upload a draft', async () => {
      await chapterCard(a, na, { num: 1, title: 'Upload a draft', subtitle: 'The admin\'s screen' }, { ms: 2400 });
      await na.point('docs-page', a.getByText('Policy documents the knowledge agent may quote.', { exact: false }), { hold: 1500 });
      const file = a.getByLabel('File', { exact: true });
      await na.show('pick-file', file, () => file.setInputFiles({ name: `${DOC}.md`, mimeType: 'text/markdown', buffer: Buffer.from(BODY) }), { actAt: 1800, hold: 1500 });
      const who = a.getByRole('group', { name: 'Who may hear it' });
      const everyone = who.getByRole('button', { name: 'Everyone' });
      await expect(who.getByRole('button', { name: 'Verified callers only' }), 'the audience starts at Verified callers only').toHaveAttribute('aria-pressed', 'true');
      await na.show('audience', who, () => everyone.click(), { actAt: 2600, hold: 1500 });
      await expect(everyone).toHaveAttribute('aria-pressed', 'true');
      const send = a.getByRole('button', { name: 'Upload as draft' });
      logWrite(kase.dir, `upload ${DOC}.md as a draft, audience Everyone`);
      uploaded = true;
      await na.show('upload', send, () => send.click(), { actAt: 1500, hold: 1200 });
      const waiting = a.getByText(`${DOC} is waiting for approval.`, { exact: false });
      await expect(waiting).toBeVisible({ timeout: 30000 });
      await kase.shot(a, '01-draft');
      await na.point('waiting', waiting, { hold: 2000 });
      const row = rowOf(DOC);
      await expect(row.getByText('Draft', { exact: true }), 'the new row is a draft').toBeVisible({ timeout: 30000 });
      await na.show('open-draft', row, async () => { await clearPointer(a); await row.getByRole('cell', { name: DOC, exact: true }).click(); }, { actAt: 2200, hold: 1200 }); // released first: the page changes on the click
      await expect(a.getByRole('heading', { name: DOC })).toBeVisible({ timeout: 30000 });
    });

    await test.step('2 approve it', async () => {
      await chapterCard(a, na, { num: 2, title: 'Approve it', subtitle: 'The admin\'s screen' }, { ms: 2400 });
      const preview = a.getByRole('region', { name: 'Preview' });
      await expect(preview.getByText('Document text, untrusted')).toBeVisible();
      await expect(preview).toContainText('braille');
      await na.point('preview', preview, { hold: 2500 });
      const note = a.getByText('The agent cannot find this draft.', { exact: false });
      await expect(note).toBeVisible();
      await na.point('draft-note', note, { hold: 1500 });
      const approve = a.getByRole('button', { name: 'Approve', exact: true });
      await na.show('approve', approve, () => approve.click(), { actAt: 1800, hold: 1000 });
      const dialog = a.getByRole('dialog');
      await expect(dialog.getByText(/becomes searchable now for Everyone/)).toBeVisible();
      const box = dialog.getByRole('textbox');
      await na.show('type-name', box, async () => { await box.click(); await typeSlow(a, DOC); }, { actAt: 1500, hold: 800 });
      const yes = dialog.getByRole('button', { name: 'Approve', exact: true });
      logWrite(kase.dir, `approve ${DOC}`);
      await na.show('confirm', yes, async () => { await clearPointer(a); await yes.click(); }, { actAt: 1300, hold: 800 }); // released first: the dialog closes on the click
      const done = a.getByText('Approved. The knowledge agent can now find it.');
      // approving rebuilds the search index: a wait line only if the banner is not up in 3 s, then the caption clears so none stays over 10 s
      if (!(await done.waitFor({ timeout: 3000 }).then(() => true, () => false))) { await na.say('wait-approve'); await na.clearCaption(); }
      await expect(done).toBeVisible({ timeout: 60000 });
      approved = true;
      await expect(a.getByRole('button', { name: 'Approve', exact: true })).toHaveCount(0);
      await kase.shot(a, '02-approved');
      await na.point('approved', done, { hold: 3000 });
    });

    await test.step('3 a customer asks', async () => {
      await c.bringToFront();
      await nc.marker();
      await chapterCard(c, nc, { num: 3, title: 'A customer asks', subtitle: 'The customer\'s screen. A different person.' }, { ms: 2400 });
      await captionPx(c);
      const tab = c.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
      if (await tab.count()) await tab.click();
      await expect(c.getByRole('region', { name: 'Chat with us' })).toBeVisible({ timeout: 30000 });
      chatOpen = true;
      const status = c.getByRole('status', { name: 'Verification status' });
      await expect(status.getByText('Not yet verified')).toBeVisible();
      await nc.point('status', status, { hold: 2000 });
      const msg = c.locator('#msg');
      await nc.show('ask', msg, async () => { await msg.click(); await typeSlow(c, QUESTION); }, { actAt: 1500, hold: 600 });
      await c.keyboard.press('Enter'); // after the line: the question stays lit while it is named
      const sources = c.getByRole('list', { name: 'Sources' });
      const typing = c.locator('.typing');
      // 'sourced' once a reply lists sources and the typing dots are gone; 'refused' if a reply says "Not in my sources"
      const state = async () => ((await c.locator('.msg .nosrc').count()) ? 'refused' : (await sources.count()) && !(await typing.count()) ? 'sourced' : 'wait');
      const soon = (ms) => expect.poll(state, { timeout: ms, intervals: [300] }).not.toBe('wait').then(() => true, () => false);
      await nc.say('wait-1');
      if (!(await soon(6000))) { await nc.say('wait-2'); await nc.clearCaption(); } // one more line only if no reply 6 s after the first, so no caption stays up over 10 s
      await expect.poll(state, { message: 'a reply that lists sources (a refusal or a reply without sources fails the take; it is not retried on camera)', timeout: 120000, intervals: [500] }).toBe('sourced');
      await pause(c, 1000); // a second reply may follow the first
      expect(await sources.count(), 'one reply with sources').toBe(1);
      const reply = c.locator('.msg.bot').filter({ has: sources });
      await expect(sources, 'Sources names the approved document').toContainText(TITLE);
      await kase.shot(c, '03-sources');
      await nc.point('reply', reply.locator('.b'), { hold: 1500 });
      await nc.point('sources', sources, { hold: 3000 });
      const endBtn = c.getByRole('button', { name: 'End chat', exact: true }).first();
      await nc.show('end-chat', endBtn, async () => { await clearPointer(c); await endChat(); }, { actAt: 1300, hold: 1500 });
    });

    await test.step('4 check the answer', async () => {
      // off camera: the answer row is written after the chat; reload until it is there, before this seat's marker
      await expect(async () => { await s.reload(); await expect(answers).toBeVisible({ timeout: 15000 }); expect(await asked().count()).toBeGreaterThan(before); }).toPass({ timeout: 60000, intervals: [2000] }); // the table renders once its rows are fetched
      await zoom(s, '.an .pill { zoom: 1.25 }'); // the Checks and Cited pills are 12 px
      await mark(s);
      await s.bringToFront();
      await ns.marker();
      await chapterCard(s, ns, { num: 4, title: 'Check the answer', subtitle: 'The supervisor\'s screen. A different seat.' }, { ms: 2400 });
      await captionPx(s);
      const row = asked().first(); // newest first
      const outcome = row.getByRole('cell').nth(2);
      await expect(outcome, 'the answer is grounded').toContainText('Grounded');
      await ns.point('sv-list', row, { hold: 1500, pad: 1 });
      await ns.point('sv-grounded', outcome, { hold: 2000 });
      await ns.show('sv-open', row, async () => { await clearPointer(s); await row.getByRole('cell').nth(1).click(); }, { actAt: 1200, hold: 1200 }); // released first: the page changes on the click
      await expect(s.getByRole('heading', { name: 'Checks' })).toBeVisible({ timeout: 30000 });
      const said = s.getByRole('region', { name: 'What the agent said' });
      await ns.point('sv-said', said, { hold: 2000 });
      const citation = s.getByText('Citation: Pass', { exact: true });
      await expect(citation, 'the citation check passed').toBeVisible();
      await ns.point('sv-citation', citation, { hold: 2000 });
      const passages = s.getByRole('table', { name: 'Passages shown' });
      const cited = passages.getByRole('row').filter({ hasText: TITLE }).filter({ has: s.getByText('Cited', { exact: true }) }).first();
      await cited.scrollIntoViewIfNeeded();
      await expect(cited, 'a passage of the approved document is cited').toBeVisible();
      await kase.shot(s, '04-answer');
      await ns.point('sv-passage', cited, { hold: 3000, pad: 1 });
    });

    await test.step('close: recap, then what this does not show', async () => {
      await ns.say('recap');
      const tail = { title: 'Answers from approved documents', subtitle: 'What this does not show: search settings, a question asked before approval, a refused answer, marking an answer correct, a document for verified callers only, the audit log, a phone call.', tag: 'Demo data' };
      await card(s, tail, { n: ns, say: ['limits', 'next'], keep: true }); // one end card, each line with its caption; the video ends on it
      await pause(s, 800);
    });
  } finally {
    // the one thing to undo: a draft this run uploaded but did not approve. An approved document stays (the console has no withdraw)
    if (uploaded && !approved && hdr) {
      logWrite(kase.dir, `cleanup: delete unapproved draft ${DOC}`);
      await adm.context.request.delete(`${CONSOLE}/api/documents/${DOC}`, { headers: hdr }).catch(() => {});
    }
    if (chatOpen) await endChat().catch(() => {}); // leave no open chat behind
    na.write();
  }
});
