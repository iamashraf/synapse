// Demo j5: answers from approved documents, narrated, four parts in order: the admin (upload with a topic, approve), the customer (asks in chat),
// the supervisor (opens the answer, reviews it Correct), the admin again (search settings refuse a bad value, a new edition replaces the first
// with "Replaces", the old one reads "Replaced by", the new one is withdrawn). Storyboard: demos/j5-answers-from-documents/README.md.
// Built from the old 16-doc-approve, 17-retrieval and 18-answers specs, plus K1 editions (ADR 0112) and K2 upload topics (ADR 0111).
// Proof moments: "is waiting for approval", "The agent cannot find this draft.", "Approved. The knowledge agent can now find it.", Sources naming
// the document title, Grounded, "Citation: Pass", the passage marked Cited, the review "Correct", the top-k refusal with the setting unchanged (API),
// "Approved. <old> is withdrawn ...", the old row "Withdrawn" with "Replaced by <new>", "Withdrawn. The knowledge agent can no longer find it."
// Names: a withdrawn name is never reused (docstore), so each take uploads large-print-<k> and large-print-<k+1>, k past every earlier take.
// It touches only documents it uploaded itself (`mine`): in finally it deletes their drafts and withdraws their approved copies, logged in writes.json.
// Live writes: two uploads, two approves (the second withdraws the first), one withdraw, one answer review (kept for good), one chat (model calls).
// Refuses without DEMO_CONFIRM=1. Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (no customer chapter; the fixture answer
// "how much is a swift payment" stands in for the take's answer, and the fixture's loan-rates-2025 is the edition replaced).
// Clips: scripts/demo_narration.sh j5-answers-from-documents
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/j5-answers-from-documents.spec.mjs
// Mux: see the README (four seats: admin, customer, supervisor, editor).
// Recorded live 2026-11-28 (take notes in the README).
import { test, expect, signIn, useRole, CALLER, CONSOLE, FIXTURES, pickOptionByLabel } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow, pointAt } from './ui.mjs';
import { logWrite } from './desk-common.mjs';

const ID = 'j5-answers-from-documents';
const PREFIX = 'large-print-';
const TITLE = 'Statements in large print, braille or audio'; // no bank document covers this topic (knowledge/docs), so an approved source with this title is this take's upload
// no digits: the preview hides numbers. No identifiers in headings: the loader refuses a heading that holds an id not in the file name
const body = (days) => `# ${TITLE}

## Who can ask

Any customer can ask for statements and letters in large print, in braille or as an audio recording. There is no charge for this.

## How to ask

Ask in chat, on the phone or at a service centre. The first statement in the new format arrives within ${days} working days. Later statements and letters come in the same format until you ask us to change it.
`;
const QUESTION = FIXTURES ? 'how much is a swift payment' : 'Can I get my bank statements in braille?'; // fixture: its first answer stands in
const CITED = FIXTURES ? 'Fees and charges' : TITLE;
const TOPIC = 'Service';
const BAD_TOPK = '9';

// call ids, trace ids and the document hash are cut to dots plus their last 4 characters as they enter the DOM. Same as j1
const BLUR_IDS = `const mask = (t) => t.replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4));
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;

// small text that a beat names is zoomed with a constructed sheet (a <style> tag may be blocked by the CSP)
const zoom = (page, css) => page.evaluate((c) => { const sh = new CSSStyleSheet(); sh.replaceSync(c); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; }, css);

test(`${ID} answers from approved documents: upload, approve, a customer asks, review, a new edition, withdraw`, async ({ kase }) => {
  test.setTimeout(20 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this approves and withdraws documents, reviews an answer and spends model calls. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };

  const adm = await kase.open('admin', { initScript: BLUR_IDS });
  const a = adm.page;
  const { page: c } = await kase.open('customer');
  const sup = await kase.open('supervisor', { initScript: BLUR_IDS });
  const s = sup.page;
  const ed = await kase.open('editor', { initScript: BLUR_IDS }); // the admin again: one video per part, so the mux plays admin, customer, supervisor, admin
  const e = ed.page;
  for (const p of [a, c, s, e]) p.setDefaultTimeout(30000); // no action may hang the take: a hang past the run's alarm would skip `finally`
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band
  const na = narrator(kase, lines, { page: a, seat: 'admin', ...opts });
  const nc = narrator(kase, lines, { page: c, seat: 'customer', ...opts });
  const ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts });
  const ne = narrator(kase, lines, { page: e, seat: 'editor', ...opts });
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag stays on screen for the whole video
  const nav = (p, name) => p.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: new RegExp(`^${name}`) });

  let hdr = null, chatOpen = false;
  const mine = new Set(); // documents this take uploaded
  const api = (path, init = {}) => adm.context.request.fetch(`${CONSOLE}/api${path}`, { headers: hdr, ...init });
  const docs = async () => (await (await api('/documents')).json()).documents;
  const generalTopK = async () => (await (await api('/retrieval/settings')).json()).items.find((x) => /general/.test(x.scope)).settings.top_k;
  // off camera, in finally: this take's own drafts are deleted and its approved uploads withdrawn (never reused, never searchable again)
  const tidy = async (keep) => {
    for (const d of (await docs()).filter((x) => x.id.startsWith(PREFIX) && keep(x.id))) {
      if (d.status === 'draft') { logWrite(kase.dir, `delete draft ${d.id}`); expect((await api(`/documents/${d.id}`, { method: 'DELETE' })).status(), `delete ${d.id}`).toBe(200); }
      if (d.status === 'approved') { logWrite(kase.dir, `withdraw ${d.id}`); expect((await api(`/documents/${d.id}/withdraw`, { method: 'POST', data: { confirm: true, confirm_id: d.id } })).status(), `withdraw ${d.id}`).toBe(200); }
    }
  };
  const endChat = async () => {
    await c.getByRole('button', { name: 'End chat', exact: true }).first().click();
    await c.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
    await expect(c.getByText('Chat ended')).toBeVisible({ timeout: 30000 });
    chatOpen = false;
  };
  const docRow = (p, name) => p.getByRole('table', { name: 'Knowledge documents' }).getByRole('row').filter({ has: p.getByRole('cell', { name, exact: true }) });
  const banner = (p, text) => p.locator('[aria-live="polite"]').filter({ has: text }); // the whole banner, not only its bold title (rehearsal 4: the second line was cut)
  const confirmBox = (dialog) => dialog.getByLabel(/^Type .+ to confirm$/);
  const typeName = async (p, dialog, name) => { await confirmBox(dialog).click(); await typeSlow(p, name); };
  const upload = (p, name, days) => p.getByLabel('File', { exact: true }).setInputFiles({ name: `${name}.md`, mimeType: 'text/markdown', buffer: Buffer.from(body(days)) });

  try {
    // off camera, before any marker: read the live state, refuse a take that cannot show the story. It never touches a document it did not upload
    let k = 1, origTopK = null;
    if (!FIXTURES) {
      const csrf = await signIn(adm.context, 'admin');
      hdr = { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin };
      const all = await docs();
      const other = all.find((d) => d.status === 'approved' && d.title === TITLE);
      if (other) throw new Error(`${other.id} is approved with the title "${TITLE}", so Sources could name it instead of this take's upload. Withdraw it on its Documents page first. Nothing else was changed.`);
      k = 1 + Math.max(0, ...all.map((d) => d.id).filter((id) => id.startsWith(PREFIX)).map((id) => Number(id.slice(PREFIX.length)) || 0));
      origTopK = await generalTopK();
      await signIn(sup.context, 'supervisor');
      await signIn(ed.context, 'admin'); // a second session for the same user: sessions are per browser context, none is revoked by another login
    }
    const DOC1 = `${PREFIX}${k}`, DOC2 = `${PREFIX}${k + 1}`;
    const OLD = FIXTURES ? 'loan-rates-2025' : DOC1; // fixture state is per page: the editor page never saw DOC1, so it replaces the fixture's approved upload

    await a.goto(`${CONSOLE}/knowledge/documents`);
    await useRole(a, 'admin');
    await expect(a.getByText(/^\d+ documents?$/)).toBeVisible({ timeout: 30000 });
    await s.goto(`${CONSOLE}/knowledge/answers`);
    await useRole(s, 'supervisor');
    const answers = s.getByRole('table', { name: 'Knowledge answers' });
    await expect(answers).toBeVisible({ timeout: 30000 });
    const asked = () => answers.getByRole('row').filter({ hasText: QUESTION });
    const before = FIXTURES ? 0 : await asked().count(); // earlier takes leave rows; the new one is waited for below
    if (!FIXTURES) {
      await c.goto(CALLER);
      await zoom(c, '.msg .srcs li { zoom: 1.4 }'); // Sources is 12 px: about 17 px in the video
      await mark(c);
    }
    await mark(a);
    await a.bringToFront();
    await na.marker();

    await test.step('open: the outcome, the title, the problem', async () => {
      await card(a, { title: 'An answer from a document approved today', subtitle: 'Checked by a supervisor, then replaced by a new edition', tag: 'Demo data' }, { n: na, say: ['cold-1', 'cold-2'] });
      await card(a, { title: 'Answers from approved documents', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: na, say: ['title', 'problem', 'seats'] });
    });

    await test.step('1 upload a draft', async () => {
      await chapterCard(a, na, { num: 1, title: 'Upload a draft', subtitle: 'The admin\'s screen' }, { ms: 2400 });
      await na.point('docs-page', a.getByText('Policy documents the knowledge agent may quote.', { exact: false }), { hold: 1500 });
      await na.show('pick-file', a.getByLabel('File', { exact: true }), () => upload(a, DOC1, 'ten'), { actAt: 2200, hold: 1500 });
      const who = a.getByRole('group', { name: 'Who may hear it' });
      const everyone = who.getByRole('button', { name: 'Everyone' });
      await expect(who.getByRole('button', { name: 'Verified callers only' }), 'the audience starts at Verified callers only').toHaveAttribute('aria-pressed', 'true');
      await na.show('audience', who, () => everyone.click(), { actAt: 2600, hold: 1500 });
      await expect(everyone).toHaveAttribute('aria-pressed', 'true');
      const topic = a.getByRole('checkbox', { name: TOPIC });
      await na.show('topic', a.locator('label').filter({ has: topic }), () => topic.check(), { actAt: 1800, hold: 1500 }); // the label: the box alone left the word Service at the cut's edge
      await expect(topic).toBeChecked();
      const send = a.getByRole('button', { name: 'Upload as draft' });
      logWrite(kase.dir, `upload ${DOC1}.md as a draft, audience Everyone, topic ${TOPIC}`);
      mine.add(DOC1);
      await na.show('upload', send, () => send.click(), { actAt: 1500, hold: 1200 });
      const waiting = a.getByText(`${DOC1} is waiting for approval.`, { exact: false });
      await expect(waiting).toBeVisible({ timeout: 30000 });
      await kase.shot(a, '01-draft');
      await na.point('waiting', waiting, { hold: 2000 });
      const row = docRow(a, DOC1); // a cell or pill is lit, never the row: the Documents table is wider than 1280, so a lit row's ring runs off the right edge
      await expect(row.getByText('Draft', { exact: true }), 'the new row is a draft').toBeVisible({ timeout: 30000 });
      await expect(row, 'the row lists its topic').toContainText(TOPIC);
      await na.show('open-draft', row.getByText('Draft', { exact: true }), async () => { await clearPointer(a); await row.getByRole('cell', { name: DOC1, exact: true }).click(); }, { actAt: 2200, hold: 1200 }); // released first: the page changes on the click
      await expect(a.getByRole('heading', { name: DOC1 })).toBeVisible({ timeout: 30000 });
    });

    await test.step('2 approve it', async () => {
      await chapterCard(a, na, { num: 2, title: 'Approve it', subtitle: 'The admin\'s screen' }, { ms: 2400 });
      const preview = a.getByRole('region', { name: 'Preview' });
      await expect(preview.getByText('Document text, untrusted')).toBeVisible();
      if (!FIXTURES) await expect(preview).toContainText('braille'); // the fixture preview is a fixed line
      await na.point('preview', preview, { hold: 2500 });
      const note = a.getByText('The agent cannot find this draft.', { exact: false });
      await expect(note).toBeVisible();
      await na.point('draft-note', note, { hold: 1500 });
      const approve = a.getByRole('button', { name: 'Approve', exact: true });
      await na.show('approve', approve, () => approve.click(), { actAt: 1800, hold: 1000 });
      const dialog = a.getByRole('dialog', { name: 'Approve this document?' });
      await expect(dialog.getByText(/becomes searchable now for Everyone/)).toBeVisible();
      await na.show('type-name', confirmBox(dialog), () => typeName(a, dialog, DOC1), { actAt: 1500, hold: 800 });
      const yes = dialog.getByRole('button', { name: 'Approve', exact: true });
      logWrite(kase.dir, `approve ${DOC1}`);
      await na.show('confirm', yes, async () => { await clearPointer(a); await yes.click(); }, { actAt: 1300, hold: 800 }); // released first: the dialog closes on the click
      const done = a.getByText('Approved. The knowledge agent can now find it.');
      await expect(done, 'the approve answers at once (about 0.1 s live)').toBeVisible({ timeout: 5000 });
      await expect(a.getByRole('button', { name: 'Approve', exact: true })).toHaveCount(0);
      await kase.shot(a, '02-approved');
      await na.point('approved', banner(a, done), { hold: 3000 });
    });

    await test.step('3 a customer asks', async () => {
      if (FIXTURES) return; // no customer page offline
      await c.bringToFront();
      await nc.marker();
      await chapterCard(c, nc, { num: 3, title: 'A customer asks', subtitle: 'The customer\'s screen. A different person.' }, { ms: 2400 });
      const tab = c.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
      if (await tab.count()) await tab.click();
      await expect(c.getByRole('region', { name: 'Chat with us' })).toBeVisible({ timeout: 30000 });
      chatOpen = true;
      const status = c.getByRole('status', { name: 'Verification status' });
      await expect(status.getByText('Not yet verified')).toBeVisible();
      await nc.point('status', status, { hold: 2000 });
      const msg = c.locator('#msg');
      await nc.show('ask', msg, async () => { await msg.click(); await typeSlow(c, QUESTION); }, { actAt: 1500, hold: 0 }); // typing outlasts the line: no hold (rehearsal 3: 3.3 s quiet)
      await c.keyboard.press('Enter'); // after the line: the question stays lit while it is named
      const sources = c.getByRole('list', { name: 'Sources' });
      const typing = c.locator('.typing');
      // 'sourced' once a reply lists sources and the typing dots are gone; 'refused' if a reply says "Not in my sources"
      const state = async () => ((await c.locator('.msg .nosrc').count()) ? 'refused' : (await sources.count()) && !(await typing.count()) ? 'sourced' : 'wait');
      const soon = (ms) => expect.poll(state, { timeout: ms, intervals: [300] }).not.toBe('wait').then(() => true, () => false);
      await nc.say('wait-1');
      if (!(await soon(2000))) { await nc.say('wait-2'); await nc.clearCaption(); } // one more line if no reply 2 s after the first (rehearsal 3: 4.9 s quiet with a 6 s threshold)
      await expect.poll(state, { message: 'a reply that lists sources (a refusal or a reply without sources fails the take; it is not retried on camera)', timeout: 120000, intervals: [500] }).toBe('sourced');
      await pause(c, 1000); // a second reply may follow the first
      expect(await sources.count(), 'one reply with sources').toBe(1);
      const reply = c.locator('.msg.bot').filter({ has: sources });
      logWrite(kase.dir, `bot bubbles: ${JSON.stringify(await c.locator('.msg.bot').allInnerTexts())}`); // read off camera: a "Sorry" bubble before the reply means a retake
      await expect(sources, 'Sources names the approved document').toContainText(TITLE);
      await kase.shot(c, '03-sources');
      await sources.evaluate((el) => el.scrollIntoView({ block: 'end' })); // rehearsal 3: the reply and Sources sat at the fold, the list cut by the Demo data strip
      await c.evaluate(() => window.scrollBy(0, 60));
      await nc.point('reply', reply.locator('.b'), { hold: 1500 });
      await nc.point('sources', sources, { hold: 3000 });
      const endBtn = c.getByRole('button', { name: 'End chat', exact: true }).first();
      await nc.show('end-chat', endBtn, async () => { await clearPointer(c); await endChat(); }, { actAt: 1300, hold: 1500 });
    });

    await test.step('4 check the answer, 5 review it', async () => {
      // off camera: the answer row is written when the chat ends (about 1 s); reload until it is there, before this seat's marker
      if (!FIXTURES) await expect(async () => { await s.reload(); await expect(answers).toBeVisible({ timeout: 15000 }); expect(await asked().count()).toBeGreaterThan(before); }).toPass({ timeout: 60000, intervals: [2000] });
      await zoom(s, '.an .pill { zoom: 1.25 }'); // the Checks and Cited pills are 12 px
      await mark(s);
      await s.bringToFront();
      await ns.marker();
      await chapterCard(s, ns, { num: 4, title: 'Check the answer', subtitle: 'The supervisor\'s screen. A different seat.' }, { ms: 2400 });
      const row = asked().first(); // newest first
      const outcome = row.getByRole('cell').nth(2);
      await expect(outcome, 'the answer is grounded').toContainText('Grounded');
      await ns.point('sv-list', row, { hold: 1500, pad: 1 });
      await ns.point('sv-grounded', outcome, { hold: 2000 });
      await ns.show('sv-open', row, async () => { await clearPointer(s); await row.getByRole('cell').nth(1).click(); }, { actAt: 1200, hold: 1200 }); // released first: the page changes on the click
      await expect(s.getByRole('heading', { name: 'Checks' })).toBeVisible({ timeout: 30000 });
      await ns.point('sv-said', s.getByRole('region', { name: 'What the agent said' }), { hold: 2000 });
      await kase.shot(s, '04-checks'); // before the assertion: a failed take still shows which checks failed
      const citation = s.locator('#main').getByText('Citation: Pass', { exact: true }); // #main: the caption band may read the same words
      await expect(citation, 'the citation check passed').toBeVisible();
      await ns.point('sv-citation', citation, { hold: 2000 });
      const passages = s.getByRole('table', { name: 'Passages shown' });
      const cited = passages.getByRole('row').filter({ hasText: CITED }).filter({ has: s.getByText('Cited', { exact: true }) }).first();
      await cited.scrollIntoViewIfNeeded();
      await expect(cited, 'a passage of the approved document is cited').toBeVisible();
      await kase.shot(s, '04-answer');
      await ns.point('sv-passage', cited, { hold: 3000, pad: 1 });

      await chapterCard(s, ns, { num: 5, title: 'Review the answer', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      const review = s.getByRole('region', { name: 'Your review' });
      const verdict = review.getByRole('group', { name: 'Verdict' });
      await ns.show('sv-verdict', verdict, () => verdict.getByRole('button', { name: 'Correct', exact: true }).click(), { actAt: 3800, hold: 1200 });
      const save = review.getByRole('button', { name: 'Save review' });
      await expect(save).not.toHaveAttribute('aria-disabled', 'true');
      logWrite(kase.dir, 'review the answer: Correct');
      await ns.show('sv-save', save, async () => { await clearPointer(s); await save.click(); await expect(s.getByText('Review saved')).toBeVisible({ timeout: 20000 }); }, { actAt: 1000, hold: 1000 });
      const latest = review.getByText('Latest review').locator('..');
      await expect(latest, 'the panel shows the saved verdict').toContainText('Correct', { timeout: 20000 });
      await kase.shot(s, '05-reviewed');
      await ns.point('sv-saved', latest, { hold: 2500 });
    });

    await test.step('6 search settings refuse a bad value', async () => {
      await e.goto(`${CONSOLE}/policies`);
      await useRole(e, 'admin');
      const general = e.getByRole('region', { name: 'General help' });
      await expect(general).toBeVisible({ timeout: 30000 });
      await mark(e);
      await e.bringToFront();
      await ne.marker();
      await chapterCard(e, ne, { num: 6, title: 'How many passages an answer reads', subtitle: 'The admin\'s screen again' }, { ms: 2400 });
      await ne.point('pol-page', e.getByRole('heading', { name: 'Policies', level: 1 }), { hold: 1500 });
      const topk = general.getByLabel('Passages per answer (top-k)');
      const old = await topk.inputValue();
      await ne.show('pol-topk', topk, async () => { await topk.fill(''); await typeSlow(e, BAD_TOPK); }, { actAt: 4000, hold: 800, pad: 4 }); // pad 4: a wider ring crossed the label and help text
      const save = general.getByRole('button', { name: 'Save settings for General help' });
      await ne.show('pol-save', save, async () => { await save.click(); await clearPointer(e); }, { actAt: 1000, hold: 800 }); // released on the click: the refusal pushes the button down (take 7: the light drifted)
      const refused = general.getByText('Passages per answer must be a whole number from 1 to 6.');
      await expect(refused).toBeVisible();
      if (!FIXTURES) expect(await generalTopK(), 'nothing was saved').toBe(origTopK);
      await kase.shot(e, '06-topk-refused');
      await ne.point('pol-refused', refused, { hold: 3000 });
      await ne.show('pol-back', topk, async () => { await topk.fill(''); await pointAt(e, topk, { pad: 4 }); await typeSlow(e, old); }, { actAt: 1500, hold: 0, pad: 4 }); // not saved: the value is the stored one. Re-lit after clearing: the refusal goes and the field moves up
      await expect(topk).toHaveValue(old);
    });

    await test.step('7 a new edition', async () => {
      await chapterCard(e, ne, { num: 7, title: 'A new edition', subtitle: 'The admin\'s screen' }, { ms: 2400 });
      await nav(e, 'Documents').click(); // in-app click keeps the page and its marker
      const panel = e.getByRole('region', { name: 'Upload a document' });
      await expect(panel).toBeVisible({ timeout: 30000 });
      mine.add(DOC2);
      logWrite(kase.dir, `upload ${DOC2}.md as a draft, audience Everyone, topic ${TOPIC}`);
      await ne.show('ed-upload', panel, async () => {
        await upload(e, DOC2, 'five');
        await panel.getByRole('group', { name: 'Who may hear it' }).getByRole('button', { name: 'Everyone' }).click();
        await panel.getByRole('checkbox', { name: TOPIC }).check();
        await panel.getByRole('button', { name: 'Upload as draft' }).click();
        await expect(e.getByText(`${DOC2} is waiting for approval.`, { exact: false })).toBeVisible({ timeout: 30000 });
      }, { actAt: 3000, hold: 1200 });
      const row = docRow(e, DOC2);
      await ne.show('ed-open', row.getByRole('cell', { name: DOC2, exact: true }), async () => { await clearPointer(e); await row.getByRole('cell', { name: DOC2, exact: true }).click(); }, { actAt: 1000, hold: 1000 });
      await expect(e.getByRole('heading', { name: DOC2 })).toBeVisible({ timeout: 30000 });
      const preview = e.getByRole('region', { name: 'Preview' });
      if (!FIXTURES) await expect(preview).toContainText('five working days');
      await ne.point('ed-preview', preview, { hold: 2500 });
      const approve = e.getByRole('button', { name: 'Approve', exact: true });
      await ne.show('ed-approve', approve, () => approve.click(), { actAt: 800, hold: 800 });
      const dialog = e.getByRole('dialog', { name: 'Approve this document?' });
      const replaces = dialog.getByRole('combobox', { name: 'Replaces (optional)' });
      await ne.show('ed-replaces', replaces, () => pickOptionByLabel(e, replaces, OLD), { actAt: 1500, hold: 1200 });
      const consequence = dialog.getByText(new RegExp(`${OLD} is withdrawn for good`));
      await expect(consequence).toBeVisible();
      await ne.point('ed-dialog', consequence, { hold: 2500 });
      await ne.show('ed-type', confirmBox(dialog), () => typeName(e, dialog, DOC2), { actAt: 1500, hold: 600 });
      const yes = dialog.getByRole('button', { name: 'Approve and withdraw the old one' });
      logWrite(kase.dir, `approve ${DOC2} replacing ${OLD} (withdraws ${OLD})`);
      await ne.show('ed-confirm', yes, async () => { await clearPointer(e); await yes.click(); }, { actAt: 1600, hold: 800 });
      const done = e.getByText(`Approved. ${OLD} is withdrawn and the knowledge agent now finds this edition.`);
      await expect(done).toBeVisible({ timeout: 60000 });
      await kase.shot(e, '07-edition');
      await ne.point('ed-done', banner(e, done), { hold: 3000 });
      const oldRow = docRow(e, OLD);
      await ne.show('ed-old', nav(e, 'Documents'), async () => {
        await clearPointer(e); await nav(e, 'Documents').click();
        await expect(oldRow.getByText('Withdrawn', { exact: true })).toBeVisible({ timeout: 30000 });
        await oldRow.getByRole('cell', { name: OLD, exact: true }).click();
        await expect(e.getByRole('heading', { name: OLD })).toBeVisible({ timeout: 30000 });
        await pointAt(e, e.locator('.page-h-title')); // the name and its Withdrawn pill. Not the list row: the Documents table is wider than 1280 and cuts its Status column
      }, { actAt: 1200, hold: 1200 });
      const by = e.locator('dt').filter({ hasText: /^Replaced by$/ });
      const link = by.locator('xpath=following-sibling::dd[1]').getByRole('link', { name: DOC2 });
      await expect(link, 'the old edition links its replacement').toBeVisible();
      await ne.point('ed-link', by.locator('xpath=..'), { hold: 2500 });
      await ne.show('wd-open', link, async () => { await clearPointer(e); await link.click(); }, { actAt: 2200, hold: 200 }); // released first: the page changes on the click. Short hold: the chapter card follows
      await expect(e.getByRole('heading', { name: DOC2 })).toBeVisible({ timeout: 30000 });
    });

    await test.step('8 withdraw', async () => {
      await chapterCard(e, ne, { num: 8, title: 'Withdraw a document', subtitle: 'The admin\'s screen' }, { ms: 2400 });
      const withdraw = e.getByRole('button', { name: 'Withdraw', exact: true });
      await ne.show('wd-press', withdraw, () => withdraw.click(), { actAt: 3000, hold: 800 });
      const dialog = e.getByRole('dialog', { name: 'Withdraw this document?' });
      const text = dialog.getByText(/The agent stops finding it at once\. Answers already given keep their record\./);
      await expect(text).toBeVisible();
      await ne.point('wd-dialog', text, { hold: 2500 });
      await ne.show('wd-type', confirmBox(dialog), () => typeName(e, dialog, DOC2), { actAt: 1200, hold: 600 });
      const yes = dialog.getByRole('button', { name: 'Withdraw document' });
      logWrite(kase.dir, `withdraw ${DOC2}`);
      await ne.show('wd-confirm', yes, async () => { await clearPointer(e); await yes.click(); }, { actAt: 1000, hold: 800 });
      const done = e.getByText('Withdrawn. The knowledge agent can no longer find it.');
      await expect(done).toBeVisible({ timeout: 30000 });
      if (!FIXTURES) expect((await docs()).filter((d) => mine.has(d.id)).map((d) => d.status), 'both editions withdrawn').toEqual(['withdrawn', 'withdrawn']);
      await kase.shot(e, '08-withdrawn');
      await ne.point('wd-done', banner(e, done), { hold: 3000 });
    });

    await test.step('close: recap, then what this does not show', async () => {
      await ne.say('recap');
      const tail = { title: 'Answers from approved documents', subtitle: 'What this does not show: a question asked before approval or after the withdraw, the new edition quoted in a chat, a refused answer, a document for verified callers only, the audit log, a phone call.', tag: 'Demo data' };
      await card(e, tail, { n: ne, say: ['limits', 'next'], keep: true }); // one end card; the video ends on it
      await pause(e, 800);
    });
  } finally {
    try {
      if (chatOpen) await endChat().catch(() => {}); // leave no open chat behind
      if (!FIXTURES && hdr && mine.size) await tidy((id) => mine.has(id)).catch(() => {}); // a failed take leaves nothing searchable or pending
    } finally { na.write(); }
  }
});
