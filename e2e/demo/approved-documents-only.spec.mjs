// Demo approved-documents-only: a draft is invisible to the assistant, approval makes it answerable, and a supervisor reviews the answer.
// Five seats, one video each, in this order: admin (upload a draft for Everyone, "is waiting for approval", "The agent cannot find this draft."),
// customer (asks in chat before approval: the reply does not name the draft), approver (the admin again: Approve, type the name,
// "Approved. The knowledge agent can now find it."), customer2 (the same question in a new chat: Sources names the document),
// supervisor (Answers page: the earlier answer "Refused" when it is, the newer "Grounded", "Citation: Pass", the passage "Cited", review Correct).
// Built from the recorded j5 spec (documents, answers and review selectors) and j1's chat pattern. Storyboard: demos/approved-documents-only/README.md.
// PERMANENT: the approved document stays approved (withdraw is permanent and a withdrawn name is never reused), and the review stays.
// Each take therefore picks the next free name braille-statements-<word> with a title that names the word ("..., Cedar guide").
// Refuses before any write when a document about braille is already approved (an earlier take's): it would answer the question before approval.
// Every refusal comes before the approve. `finally` deletes this take's draft if it was never approved, and never withdraws anything.
// Live writes: one upload, one approve (permanent), two chats (model calls), one answer review (permanent).
// Rehearse without DEMO_APPROVE=1 first: one upload (deleted again), two chats, no approve, no review. The take sets DEMO_APPROVE=1.
// Live only: the customer page has no fixture. Refuses without DEMO_CONFIRM=1.
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md npx playwright test -c demo/playwright.config.mjs --headed demo/approved-documents-only.spec.mjs
// Mux: see the README (seats admin, customer, approver, customer2, supervisor).
import { test, expect, signIn, CALLER, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';
import { logWrite } from './desk-common.mjs';
import { liveIds, newLiveCall, getJson } from './sv-lib.mjs';

const ID = 'approved-documents-only';
const PREFIX = 'braille-statements-';
// one word per take, never a digit: titles pass the display masker and the loader's heading rule (an identifier in a heading must be in the file name)
const WORDS = ['amber', 'birch', 'cedar', 'delta', 'ember', 'fern', 'garnet', 'hazel', 'iris', 'juniper', 'kestrel', 'linden', 'maple',
  'nutmeg', 'olive', 'pine', 'quartz', 'rowan', 'sage', 'thyme', 'umber', 'violet', 'willow', 'yarrow', 'zinnia'];
const QUESTION = 'Can I get my bank statements in braille?';
// the approve is the write that lasts: only DEMO_APPROVE=1 clicks it. Without it (the rehearsal) the dialog is cancelled after the typed name,
// finally deletes the draft, customer2 asks again (still unapproved) and the supervisor seat shows the Answers page, so the five-seat mux order is still tested
const APPROVE_FOR_GOOD = process.env.DEMO_APPROVE === '1'; // j5's recorded question: it found j5's document of the same topic
// no digits in the body: the preview hides numbers
const body = (title) => `# ${title}

## Who can ask

Any customer can ask for statements and letters in braille, in large print or as an audio recording. There is no charge for this.

## How to ask

Ask in chat, on the phone or at a service centre. The first statement in the new format arrives within ten working days. Later statements and letters come in the same format until you ask us to change it.
`;

// call ids, trace ids and the document hash are cut to dots plus their last 4 characters as they enter the DOM (j5's pattern)
const BLUR_IDS = `const mask = (t) => t.replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4));
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;
const zoom = (page, css) => page.evaluate((c) => { const sh = new CSSStyleSheet(); sh.replaceSync(c); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; }, css);

test(`${ID} approved documents only: a draft is not used, approve it, the answer cites it, a supervisor reviews it`, async ({ kase }) => {
  test.setTimeout(20 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: live only. The customer page has no fixture that serves Sources.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this approves a document for good, reviews an answer for good and spends model calls. Set DEMO_CONFIRM=1.');
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band

  const adm = await kase.open('admin', { initScript: BLUR_IDS });
  const sup = await kase.open('supervisor', { initScript: BLUR_IDS });
  const a = adm.page, s = sup.page;
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag stays for the whole video
  const say = (page, seat) => narrator(kase, lines, { page, seat, ...opts });

  let hdr = null, DOC = '', approved = false;
  const open = new Set(); // end() of each chat still open, for finally
  const api = (path, init = {}) => adm.context.request.fetch(`${CONSOLE}/api${path}`, { headers: hdr, ...init });
  const docs = async () => (await (await api('/documents')).json()).documents;
  const docRow = (p, name) => p.getByRole('table', { name: 'Knowledge documents' }).getByRole('row').filter({ has: p.getByRole('cell', { name, exact: true }) });
  const banner = (p, text) => p.locator('[aria-live="polite"]').filter({ has: text }); // the whole banner, not only its bold title (j5 rehearsal 4)

  // one customer seat: a fresh browser on the customer page, one chat with QUESTION. Returns the call id and what the reply showed
  const customerChat = async (label, ids) => {
    const { page: c } = await kase.open(label);
    c.setDefaultTimeout(30000);
    const n = say(c, label);
    await c.goto(CALLER);
    await zoom(c, '.msg .srcs li, .msg .nosrc { zoom: 1.4 }'); // Sources and the "Not in my sources" tag are 12 px
    await mark(c);
    const tab = c.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports
    if (await tab.isVisible()) await tab.click();
    const chat = c.getByRole('region', { name: 'Chat with us' });
    await expect(chat).toBeVisible({ timeout: 30000 });
    const bots = c.locator('.msg.bot .b'), typing = c.locator('.typing');
    const settle = async () => { // typing dots gone and no new agent message for 1 s
      let seen = -1;
      for (;;) {
        await expect(typing).toHaveCount(0, { timeout: 120000 });
        const k = await bots.count();
        if (k === seen) return;
        seen = k;
        await pause(c, 1000);
      }
    };
    const end = async () => {
      await chat.locator('header').getByRole('button', { name: 'End chat', exact: true }).click();
      await clearPointer(c);
      await c.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
      await expect(chat.getByText('Chat ended'), 'the chat ended').toBeVisible({ timeout: 30000 });
      open.delete(end);
    };
    await c.bringToFront();
    await n.marker();
    await chapterCard(c, n, ids.chapter, { ms: 2400 });
    const live = await liveIds(sup.context, CONSOLE);
    const msg = c.locator('#msg');
    await n.show(ids.ask, msg, async () => { await msg.click(); await typeSlow(c, QUESTION); }, { actAt: 1500, hold: 0 }); // typing outlasts the line: no hold (j5 rehearsal 3)
    await c.keyboard.press('Enter'); // after the line: the question stays lit while it is named
    open.add(end);
    const call = await newLiveCall(sup.context, CONSOLE, live);
    const sources = c.getByRole('list', { name: 'Sources' }), nosrc = c.locator('.msg .nosrc');
    const state = async () => ((await nosrc.count()) ? 'none' : (await sources.count()) && !(await typing.count()) ? 'sourced' : 'wait');
    await n.say('wait-reply');
    let seen = 'wait';
    await expect.poll(async () => (seen = await state()), { timeout: ids.wait, intervals: [500] }).not.toBe('wait').catch(() => {});
    await settle();
    seen = await state();
    const reply = bots.last();
    await reply.evaluate((el) => el.scrollIntoView({ block: 'center' }));
    return { c, n, call, seen, sources, nosrc, reply, end, endBtn: chat.locator('header').getByRole('button', { name: 'End chat', exact: true }) };
  };

  try {
    // off camera, before any marker and any write: read the live state and refuse a take that cannot show the story
    const csrf = await signIn(adm.context, 'admin');
    hdr = { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin };
    await signIn(sup.context, 'supervisor');
    const all = await docs();
    const other = all.find((d) => d.status === 'approved' && /braille/i.test(d.title));
    if (other) throw new Error(`refused before any write: ${other.id} ("${other.title}") is approved and would answer the question before approval. Withdraw it on its Documents page first (permanent; README, Reset). Nothing was changed.`);
    const left = all.find((d) => d.status === 'draft' && d.id.startsWith(PREFIX));
    if (left) throw new Error(`refused before any write: a draft ${left.id} is left from an earlier take. Delete it on its Documents page (README, Reset). Nothing was changed.`);
    const word = WORDS.find((w) => !all.some((d) => d.id === `${PREFIX}${w}`));
    if (!word) throw new Error(`refused: every name ${PREFIX}<word> is used. Add words to WORDS in this spec.`);
    DOC = `${PREFIX}${word}`;
    const TITLE = `Statements in braille or audio, ${word[0].toUpperCase()}${word.slice(1)} guide`;
    console.log(`this take's document: ${DOC} ("${TITLE}")`);

    await a.goto(`${CONSOLE}/knowledge/documents`);
    await expect(a.getByText(/^\d+ documents?$/)).toBeVisible({ timeout: 30000 });
    await mark(a);
    await a.bringToFront();
    const na = say(a, 'admin');
    await na.marker();

    await test.step('open: the outcome and the title', async () => {
      await card(a, { title: 'No answer from a draft', subtitle: 'A document counts only once a person approves it', tag: 'Demo data' }, { n: na, say: 'cold' });
      await card(a, { title: 'Approved documents only', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: na, say: 'title' });
    });

    await test.step('1 upload a draft', async () => {
      await chapterCard(a, na, { num: 1, title: 'Upload a draft', subtitle: 'The admin\'s screen' }, { ms: 2400 });
      await na.point('docs-page', a.getByText('Policy documents the knowledge agent may quote.', { exact: false }), { hold: 1500 });
      const file = a.getByLabel('File', { exact: true });
      await na.show('pick-file', file, () => file.setInputFiles({ name: `${DOC}.md`, mimeType: 'text/markdown', buffer: Buffer.from(body(TITLE)) }), { actAt: 2200, hold: 1500 });
      const who = a.getByRole('group', { name: 'Who may hear it' });
      const everyone = who.getByRole('button', { name: 'Everyone' });
      await expect(who.getByRole('button', { name: 'Verified callers only' }), 'the audience starts at Verified callers only').toHaveAttribute('aria-pressed', 'true');
      await na.show('audience', who, () => everyone.click(), { actAt: 2600, hold: 1500 });
      await expect(everyone).toHaveAttribute('aria-pressed', 'true');
      const send = a.getByRole('button', { name: 'Upload as draft' });
      logWrite(kase.dir, `upload ${DOC}.md as a draft, audience Everyone`);
      await na.show('upload', send, () => send.click(), { actAt: 1200, hold: 1200 });
      const waiting = a.getByText(`${DOC} is waiting for approval.`, { exact: false });
      await expect(waiting).toBeVisible({ timeout: 30000 });
      // the stored draft is this take's: its title, status and audience, read back before anything else happens
      const mine = (await docs()).find((d) => d.id === DOC);
      if (!mine || mine.status !== 'draft' || mine.title !== TITLE || mine.audience !== 'public') {
        throw new Error(`the stored draft does not match this take (${JSON.stringify(mine && { status: mine.status, title: mine.title, audience: mine.audience })}); finally deletes the draft`);
      }
      await kase.shot(a, '01-draft');
      await na.point('waiting', waiting, { hold: 2000 });
      const row = docRow(a, DOC); // a cell or pill is lit, never the row: the Documents table is wider than 1280 (j5)
      await expect(row.getByText('Draft', { exact: true }), 'the new row is a draft').toBeVisible({ timeout: 30000 });
      await na.show('open-draft', row.getByText('Draft', { exact: true }), async () => { await clearPointer(a); await row.getByRole('cell', { name: DOC, exact: true }).click(); }, { actAt: 900, hold: 1200 });
      await expect(a.getByRole('heading', { name: DOC })).toBeVisible({ timeout: 30000 });
      const note = a.getByText('The agent cannot find this draft.', { exact: false });
      await expect(note).toBeVisible();
      await na.point('draft-note', note, { hold: 2000 });
    });

    let before = null;
    await test.step('2 a customer asks before approval', async () => {
      before = await customerChat('customer', { chapter: { num: 2, title: 'Ask before approval', subtitle: 'The customer\'s screen. Not signed in.' }, ask: 'ask', wait: 45000 });
      const { c, n, seen, sources, nosrc, reply } = before;
      if (seen === 'sourced') await expect(sources.last(), 'a draft must never be a source').not.toContainText(TITLE);
      await kase.shot(c, '02-before');
      if (seen === 'none') await n.point('before-none', nosrc.last(), { hold: 2000 });
      else if (seen === 'sourced') await n.point('before-other', sources.last(), { hold: 2000 });
      else { await expect(c.locator('.msg.bot').last().getByRole('list', { name: 'Sources' })).toHaveCount(0); await n.point('before-plain', reply, { hold: 2000 }); }
      console.log(`before approval the reply showed: ${seen}`);
      await n.show('end-chat', before.endBtn, () => before.end(), { actAt: 900, hold: 1500 });
    });

    await test.step('3 approve it', async () => {
      const ap = await kase.open('approver', { initScript: BLUR_IDS }); // the admin again: one video per part, so the mux plays the seats in order
      const p = ap.page;
      p.setDefaultTimeout(30000);
      await signIn(ap.context, 'admin'); // a second session for the same user: sessions are per browser context (j5's editor seat)
      await p.goto(`${CONSOLE}/knowledge/documents/${DOC}`);
      await expect(p.getByRole('heading', { name: DOC })).toBeVisible({ timeout: 30000 });
      await mark(p);
      await p.bringToFront();
      const n = say(p, 'approver');
      await n.marker();
      await chapterCard(p, n, { num: 3, title: 'Approve it', subtitle: 'The admin\'s screen again' }, { ms: 2400 });
      const approve = p.getByRole('button', { name: 'Approve', exact: true });
      await n.show('approve', approve, () => approve.click(), { actAt: 1800, hold: 1000 });
      const dialog = p.getByRole('dialog', { name: 'Approve this document?' });
      await expect(dialog.getByText(/becomes searchable now for Everyone/)).toBeVisible();
      const box = dialog.getByLabel(/^Type .+ to confirm$/);
      const yes = dialog.getByRole('button', { name: 'Approve', exact: true });
      if (!APPROVE_FOR_GOOD) { // rehearsal: the name is typed, the dialog is cancelled, nothing is approved
        await n.show('type-name', box, async () => { await box.click(); await typeSlow(p, DOC); }, { actAt: 1500, hold: 800 });
        await expect(yes).toBeEnabled();
        await clearPointer(p);
        await p.keyboard.press('Escape');
        await expect(dialog).toHaveCount(0);
        console.log('rehearsal: stopped before the approve (DEMO_APPROVE=1 approves for good)');
        return;
      }
      logWrite(kase.dir, `approve ${DOC} (permanent: stays approved)`);
      await n.show('type-name', box, async () => { await box.click(); await typeSlow(p, DOC); await clearPointer(p); await yes.click(); approved = true; }, { actAt: 1500, hold: 800 }); // released before the click: the dialog closes on it
      const done = p.getByText('Approved. The knowledge agent can now find it.');
      await expect(done, 'the approve answers at once (about 0.1 s live)').toBeVisible({ timeout: 5000 });
      expect((await docs()).find((d) => d.id === DOC)?.status, 'the document is approved').toBe('approved');
      await kase.shot(p, '03-approved');
      await n.point('approved', banner(p, done), { hold: 2500 });
    });

    let after = null;
    await test.step('4 the same question after approval', async () => {
      if (!APPROVE_FOR_GOOD) { // rehearsal: the same question again, still unapproved; only the lines true either way are said
        const r = await customerChat('customer2', { chapter: { num: 4, title: 'Ask again', subtitle: 'The customer\'s screen, a new chat' }, ask: 'ask-2', wait: 45000 });
        console.log(`rehearsal: the second chat's reply showed: ${r.seen}`);
        await r.n.show('end-chat', r.endBtn, () => r.end(), { actAt: 900, hold: 1500 });
        return;
      }
      after = await customerChat('customer2', { chapter: { num: 4, title: 'Ask again', subtitle: 'The customer\'s screen, a new chat' }, ask: 'ask-2', wait: 120000 });
      const { c, n, seen, sources, reply } = after;
      expect(seen, 'a reply that lists Sources (a refusal or a reply without them fails the take; it is not retried on camera)').toBe('sourced');
      await expect(sources.last(), 'Sources names the approved document').toContainText(TITLE);
      await kase.shot(c, '04-after');
      await n.point('reply-2', reply, { hold: 1500 });
      await n.point('sources-2', sources.last(), { hold: 2500 });
      await n.show('end-chat', after.endBtn, () => after.end(), { actAt: 900, hold: 1500 });
    });

    await test.step('5 the supervisor reviews', async () => {
      if (!APPROVE_FOR_GOOD) { // rehearsal: the seat's marker, card and end card only (no answer cites a draft, so there is nothing to review)
        await s.goto(`${CONSOLE}/knowledge/answers`);
        await mark(s);
        await s.bringToFront();
        const n = say(s, 'supervisor');
        await n.marker();
        await chapterCard(s, n, { num: 5, title: 'Check and review the answer', subtitle: 'The supervisor\'s screen. A different seat.' }, { ms: 2400 });
        await n.point('sv-list', s.getByRole('heading', { name: 'Answers', level: 1 }), { hold: 1500 });
        await card(s, { title: 'Approved documents only', subtitle: 'Rehearsal: nothing was approved or reviewed.', tag: 'Demo data' }, { ms: 2000, keep: true });
        return;
      }
      // off camera, before this seat's marker: the answer records of both chats (written about 1 s after each chat ends), the API proof
      const recs = async (call) => (await getJson(sup.context, CONSOLE, `/api/answers?call_id=${call}`)).answers;
      const citesDoc = (x) => x.cited.some((pid) => pid.startsWith(`${DOC}#`));
      let good = null;
      await expect.poll(async () => Boolean(good = (await recs(after.call)).find((x) => x.status === 'cited' && citesDoc(x))),
        { message: 'the second chat has a grounded answer that cites this take\'s document', timeout: 60000, intervals: [2000] }).toBe(true);
      const early = await recs(before.call);
      expect(early.some(citesDoc), 'no answer of the first chat cites the draft').toBe(false);
      const refused = early.find((x) => x.status === 'refused_in_code' || x.status === 'not_in_context') ?? null;
      const list = (await getJson(sup.context, CONSOLE, '/api/answers?unreviewed=true&limit=50')).answers.filter((x) => x.question.includes(QUESTION));
      const at = (rec) => (rec ? list.findIndex((x) => x.answer_id === rec.answer_id) : -1);
      expect(at(good), 'the answer is on the Needs review list').toBeGreaterThanOrEqual(0);

      await s.goto(`${CONSOLE}/knowledge/answers`);
      const answers = s.getByRole('table', { name: 'Knowledge answers' });
      await expect(answers).toBeVisible({ timeout: 30000 });
      const asked = () => answers.getByRole('row').filter({ hasText: QUESTION });
      const row = asked().nth(at(good));
      await expect(row).toBeVisible({ timeout: 30000 });
      await zoom(s, '.an .pill { zoom: 1.25 }'); // the Checks and Cited pills are 12 px
      await mark(s);
      await s.bringToFront();
      const n = say(s, 'supervisor');
      await n.marker();
      await chapterCard(s, n, { num: 5, title: 'Check and review the answer', subtitle: 'The supervisor\'s screen. A different seat.' }, { ms: 2400 });
      await n.point('sv-list', s.getByRole('heading', { name: 'Answers', level: 1 }), { hold: 1500 });
      if (at(refused) >= 0) { // only when the first chat's answer is on the list as Refused: otherwise the line is not said
        const old = asked().nth(at(refused)).getByRole('cell').nth(2);
        await expect(old, 'the answer before approval is refused').toContainText('Refused');
        await n.point('sv-before', old, { hold: 1500 });
      }
      const outcome = row.getByRole('cell').nth(2);
      await expect(outcome, 'the answer after approval is grounded').toContainText('Grounded');
      await n.point('sv-grounded', outcome, { hold: 1500 });
      await n.show('sv-open', row.getByRole('cell').nth(1), async () => { await clearPointer(s); await row.getByRole('cell').nth(1).click(); }, { actAt: 900, hold: 1200 }); // released first: the page changes on the click
      await expect(s.getByRole('heading', { name: 'Checks' })).toBeVisible({ timeout: 30000 });
      await kase.shot(s, '05-checks'); // before the assertion: a failed take still shows which checks failed
      const citation = s.locator('#main').getByText('Citation: Pass', { exact: true }); // #main: the caption band may read the same words
      await expect(citation, 'the citation check passed').toBeVisible();
      await n.point('sv-citation', citation, { hold: 2000 });
      const cited = s.getByRole('table', { name: 'Passages shown' }).getByRole('row').filter({ hasText: TITLE }).filter({ has: s.getByText('Cited', { exact: true }) }).first();
      await cited.scrollIntoViewIfNeeded();
      await expect(cited, 'a passage of the approved document is cited').toBeVisible();
      await n.point('sv-passage', cited, { hold: 2500, pad: 1 });
      const review = s.getByRole('region', { name: 'Your review' });
      const verdict = review.getByRole('group', { name: 'Verdict' });
      const save = review.getByRole('button', { name: 'Save review' });
      logWrite(kase.dir, 'review the answer: Correct (permanent)');
      await n.show('sv-verdict', verdict, async () => {
        await verdict.getByRole('button', { name: 'Correct', exact: true }).click();
        await expect(save).not.toHaveAttribute('aria-disabled', 'true');
        await clearPointer(s);
        await save.click();
        await expect(s.getByText('Review saved')).toBeVisible({ timeout: 20000 });
      }, { actAt: 2600, hold: 1000 });
      const latest = review.getByText('Latest review').locator('..');
      await expect(latest, 'the panel shows the saved verdict').toContainText('Correct', { timeout: 20000 });
      await kase.shot(s, '06-reviewed');
      await n.point('sv-saved', latest, { hold: 2000 });
      const tail = { title: 'Approved documents only', subtitle: 'A draft stays out of answers until a person approves it. Every answer can be checked.', tag: 'Demo data' };
      await card(s, tail, { n, say: 'close', keep: true }); // the video ends on it
      await pause(s, 800);
    });
  } finally {
    for (const end of open) await end().catch(() => {}); // leave no open chat behind
    try { // a take stopped before the approve leaves no draft behind; an approved document is never withdrawn here (README, State)
      if (hdr && DOC && !approved) {
        const d = (await docs().catch(() => [])).find((x) => x.id === DOC);
        if (d?.status === 'draft') { logWrite(kase.dir, `delete draft ${DOC}`); await api(`/documents/${DOC}`, { method: 'DELETE' }).catch(() => {}); }
      }
    } finally { writeCueLog(kase.dir, log); }
  }
});
